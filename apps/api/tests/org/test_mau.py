"""E18-S03: MAU metering (TEN-003) - the write in authenticate, the report and the route."""

import asyncio
import logging
import threading
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
from fastapi import FastAPI

from flo.api import internal
from flo.api.auth import get_session_store
from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.errors import install_problem_details
from flo.kernel.session.store import SessionStore
from flo.modules.org.mau import mau_for_org, mau_report
from flo.modules.org.provisioning import withdraw
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, connection_url, create
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_provisioning import DEVICE
from tests.session.test_http import client_for

NOW = datetime(2026, 12, 11, 23, 30, tzinfo=UTC)
TODAY = NOW.date()


def store(conn, now=NOW):
    return SessionStore(
        conn,
        idle_timeout=timedelta(days=3),
        absolute_timeout=timedelta(days=3),
        clock=lambda: now,
    )


def rows(conn):
    return conn.execute(
        "SELECT org_id, identity_id, day FROM mau_day ORDER BY day, org_id"
    ).fetchall()


def add(conn, org, identity, days_ago):
    conn.execute(
        "INSERT INTO mau_day VALUES (%s, %s, %s)",
        (org, identity, TODAY - timedelta(days=days_ago)),
    )


def person(conn, email):
    identity = uuid4()
    conn.execute(
        "INSERT INTO identity (id, email, password_hash) "
        "VALUES (%s, %s, '$argon2id$test-placeholder')",
        (identity, email),
    )
    return identity


def test_authenticated_request_adds_one_row_per_day(bootstrap_db, caplog):
    conn = bootstrap_db
    org = create(conn).org_id
    identity = admin_id(conn)
    token = store(conn).issue(identity, DEVICE, mfa_verified=True).cookie_value()
    assert rows(conn) == []  # issuing is not activity; the next request is
    for _ in range(2):
        assert store(conn).authenticate(token, DEVICE) is not None
    assert rows(conn) == [(org, identity, TODAY)]
    assert "mau.record_failed" not in caplog.text  # the repeat is a no-op, not a swallowed error
    tomorrow = NOW + timedelta(days=1)
    assert store(conn, tomorrow).authenticate(token, DEVICE) is not None
    assert rows(conn) == [(org, identity, TODAY), (org, identity, tomorrow.date())]


def test_mfa_pending_unselected_revoked_and_expired_sessions_are_not_counted(bootstrap_db):
    conn = bootstrap_db
    create(conn)
    identity = admin_id(conn)
    sessions = store(conn)

    pending = sessions.issue(identity, DEVICE)
    assert sessions.authenticate(pending.cookie_value(), DEVICE) is not None

    unselected = sessions.issue(identity, DEVICE, mfa_verified=True)
    conn.execute("UPDATE auth_session SET org_id = NULL WHERE id = %s", (unselected.session.id,))
    assert sessions.authenticate(unselected.cookie_value(), DEVICE) is not None

    revoked = sessions.issue(identity, DEVICE, mfa_verified=True)
    sessions.revoke(revoked.session.id, identity)
    assert sessions.authenticate(revoked.cookie_value(), DEVICE) is None

    expired = sessions.issue(identity, DEVICE, mfa_verified=True)
    later = store(conn, NOW + timedelta(days=4))
    assert later.authenticate(expired.cookie_value(), DEVICE) is None
    assert rows(conn) == []


def test_switching_organization_counts_in_each_and_once_in_the_total(bootstrap_db):
    conn = bootstrap_db
    first = create(conn).org_id
    second = create(conn, code="OTHER", email="other@example.test").org_id
    identity = admin_id(conn)
    issued = store(conn).issue(identity, DEVICE, mfa_verified=True)
    for org in (first, second):
        conn.execute("UPDATE auth_session SET org_id = %s WHERE id = %s", (org, issued.session.id))
        assert store(conn).authenticate(issued.cookie_value(), DEVICE) is not None
    report = mau_report(conn, now=NOW)
    assert [t.mau for t in report.tenants] == [1, 1]
    assert report.total == 1


def test_window_boundaries_distinct_counts_and_ordering(bootstrap_db):
    conn = bootstrap_db
    assert mau_report(conn, now=NOW).model_dump(include={"total", "tenants"}) == {
        "total": 0,
        "tenants": [],
    }
    first = create(conn).org_id
    zed = create(conn, code="ZED", email="zed@example.test").org_id
    abc = create(conn, code="ABC", email="abc@example.test").org_id
    one, two, old = (person(conn, f"{n}@example.test") for n in ("one", "two", "old"))
    for days_ago in (0, 1, 2, 3, 29):
        add(conn, first, one, days_ago)
    add(conn, first, two, 29)
    add(conn, first, old, 30)  # one day outside the window
    add(conn, zed, one, 0)
    add(conn, abc, two, 0)
    report = mau_report(conn, now=NOW)
    assert (report.window_days, report.as_of, report.total) == (30, TODAY, 2)
    assert [(t.code, t.name, t.mau) for t in report.tenants] == [
        ("FIRST", "First tenant", 2),
        ("ABC", "First tenant", 1),
        ("ZED", "First tenant", 1),
    ]
    assert mau_for_org(conn, first, now=NOW) == 2
    assert mau_for_org(conn, zed, now=NOW) == 1


def test_withdrawn_tenant_leaves_the_report_and_the_total(bootstrap_db):
    conn = bootstrap_db
    gone = create(conn).org_id
    kept = create(conn, code="OTHER", email="other@example.test").org_id
    only_gone, both = (person(conn, f"{n}@example.test") for n in ("gone", "both"))
    add(conn, gone, only_gone, 0)
    add(conn, gone, both, 0)
    add(conn, kept, both, 0)
    assert mau_report(conn, now=NOW).total == 2
    withdraw(conn, org_code="FIRST")
    report = mau_report(conn, now=NOW)
    assert [(t.org_id, t.mau) for t in report.tenants] == [(kept, 1)]
    assert report.total == 1
    assert mau_for_org(conn, gone, now=NOW) == 0


def test_a_failing_insert_never_takes_authentication_down(bootstrap_db, caplog):
    conn = bootstrap_db
    org = create(conn).org_id
    identity = admin_id(conn)
    issued = store(conn).issue(identity, DEVICE, mfa_verified=True)
    conn.execute(
        "ALTER TABLE mau_day ADD CONSTRAINT planted CHECK (day < DATE '2000-01-01') NOT VALID"
    )
    with caplog.at_level(logging.ERROR), conn.transaction():
        record = store(conn).authenticate(issued.cookie_value(), DEVICE)
        assert record is not None
        # the outer transaction is still usable
        assert conn.execute("SELECT count(*) FROM mau_day").fetchone() == (0,)
    messages = [r.getMessage() for r in caplog.records]
    assert "mau.record_failed" in messages
    assert str(identity) not in caplog.text and str(org) not in caplog.text
    assert conn.execute(
        "SELECT last_seen_at FROM auth_session WHERE id = %s", (issued.session.id,)
    ).fetchone() == (NOW,)


def test_twenty_concurrent_requests_make_exactly_one_row(bootstrap_db, caplog):
    conn = bootstrap_db
    create(conn)
    token = store(conn).issue(admin_id(conn), DEVICE, mfa_verified=True).cookie_value()
    url = connection_url(conn)
    barrier = threading.Barrier(20)
    results: list[object] = []

    def request():
        with psycopg.connect(url, autocommit=True) as own:
            barrier.wait(20)
            results.append(store(own).authenticate(token, DEVICE))

    threads = [threading.Thread(target=request) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert len(results) == 20 and all(results)
    assert len(rows(conn)) == 1
    assert "mau.record_failed" not in caplog.text


def test_internal_mau_route_needs_the_origin_secret_and_no_session_will_do(
    bootstrap_db, monkeypatch
):
    conn = bootstrap_db
    org = create(conn).org_id
    identity = person(conn, "member@example.test")  # unprivileged: no MFA gate before the route
    conn.execute(
        "INSERT INTO identity_membership (identity_id, org_id) VALUES (%s, %s)", (identity, org)
    )
    issued = store(conn, datetime.now(UTC)).issue(identity, DEVICE, mfa_verified=True)
    assert store(conn, datetime.now(UTC)).authenticate(issued.cookie_value(), DEVICE)
    token = "A" * 32
    monkeypatch.setenv("ORIGIN_SHARED_SECRET", token)
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.delitem(app.dependency_overrides, require_origin_secret, raising=False)
    monkeypatch.delitem(app.dependency_overrides, get_session_store, raising=False)
    path = "/internal/metrics/mau"
    secret = {"X-FLO-Origin-Secret": token}

    async def scenario():
        async with await client_for(app) as browser:
            assert (await browser.get(path)).status_code == 404
            wrong = {"X-FLO-Origin-Secret": "incorrect"}
            assert (await browser.get(path, headers=wrong)).status_code == 404
            browser.cookies.set("__Host-flo_session", issued.cookie_value())
            signed_in = await browser.get(path)
            assert signed_in.status_code == 404
            browser.cookies.clear()
            ok = await browser.get(path, headers=secret)
            assert ok.status_code == 200, ok.text
            assert ok.json() == {
                "window_days": 30,
                "as_of": datetime.now(UTC).date().isoformat(),
                "total": 1,
                "tenants": [
                    {"org_id": str(org), "code": "FIRST", "name": "First tenant", "mau": 1}
                ],
            }
            assert "example.test" not in ok.text and issued.cookie_value() not in ok.text
            monkeypatch.setenv("DATABASE_URL", "postgresql://flo:x@127.0.0.1:1/none")
            down = await browser.get(path, headers=secret)
            assert down.status_code == 503 and "127.0.0.1" not in down.text

    # health.app also checks the secret globally; the router's own guard must hold alone.
    bare = FastAPI()
    bare.include_router(internal.router)
    install_problem_details(bare)

    async def router_alone():
        async with await client_for(bare) as browser:
            assert (await browser.get(path)).status_code == 404

    asyncio.run(scenario())
    asyncio.run(router_alone())
    assert path not in app.openapi()["paths"]
