"""Tenant suspension (E18-S06, TEN-007, D-69), through the production app and real sessions."""

import asyncio
import importlib.util
import re
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from fastapi.routing import APIRoute

from flo.api.health import app
from flo.kernel.migrate import apply_migrations, discover_migrations
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.kernel.tenancy.suspension import access_state
from flo.modules.org import suspension
from tests.identity.test_demo_status import PERSON, member_of
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import create
from tests.requisitions import test_expiry
from tests.requisitions.test_expiry import approved_aged, run_job, set_days
from tests.requisitions.test_expiry import header_db_job as header_db_job  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401

# DECISIONS 317, held here as a second literal copy: the gate and this list must agree.
GRACE_ALLOWED = {
    # Cookieless (E30-S14 P7): no session, so no organization to refuse; a token's use is P9's.
    ("POST", "/api/v1/oauth/token"),
    ("POST", "/api/v1/oauth/revoke"),
    ("POST", "/api/v1/mcp"),  # E30-S15: by token only; it reads in grace and is refused after
    ("DELETE", "/api/v1/auth/assistants/{id}"),  # E30-S14 P10
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/organization"),
    ("POST", "/api/v1/auth/mfa/enroll"),
    ("POST", "/api/v1/auth/mfa/confirm"),
    ("POST", "/api/v1/auth/mfa/verify"),
    ("DELETE", "/api/v1/auth/mfa"),
    ("POST", "/api/v1/auth/reset"),
    ("POST", "/api/v1/auth/reset-request"),
    ("POST", "/api/v1/auth/google/start"),
    ("POST", "/api/v1/auth/google/disconnect"),
    ("POST", "/api/v1/signup/google"),
    ("POST", "/api/v1/invitations/accept"),
    ("POST", "/api/v1/notifications/read-all"),
    ("POST", "/api/v1/notifications/{id}/read"),
    ("POST", "/api/v1/reporting/exports"),
    ("POST", "/api/v1/reporting/exports/{id}/cancel"),
    ("POST", "/api/v1/organization/export"),
}
# P4 after grace, a second literal copy: sign-in, the chooser and the Access Ended screen.
ENDED_ALLOWED = {
    # Cookieless (E30-S14 P7): no session, so no organization to refuse; a token's use is P9's.
    ("POST", "/api/v1/oauth/token"),
    ("POST", "/api/v1/oauth/revoke"),
    ("POST", "/api/v1/mcp"),  # E30-S15: by token only; it reads in grace and is refused after
    ("DELETE", "/api/v1/auth/assistants/{id}"),  # E30-S14 P10
    ("POST", "/api/v1/auth/login"),
    ("POST", "/api/v1/auth/logout"),
    ("POST", "/api/v1/auth/organization"),
    ("POST", "/api/v1/auth/mfa/enroll"),
    ("POST", "/api/v1/auth/mfa/confirm"),
    ("POST", "/api/v1/auth/mfa/verify"),
    ("DELETE", "/api/v1/auth/mfa"),
    ("POST", "/api/v1/auth/reset"),
    ("POST", "/api/v1/auth/reset-request"),
    ("GET", "/api/v1/auth/me"),
    ("GET", "/api/v1/auth/sessions"),
    ("GET", "/api/v1/auth/organizations"),
    ("GET", "/api/v1/auth/csrf"),
    ("POST", "/api/v1/auth/google/start"),
    ("POST", "/api/v1/auth/google/disconnect"),
    ("GET", "/api/v1/auth/google"),
    ("GET", "/api/v1/auth/google/callback"),
    ("POST", "/api/v1/signup/google"),
    ("GET", "/api/v1/signup/google"),
    ("POST", "/api/v1/invitations/accept"),
    ("GET", "/api/v1/invitations/by-token"),
}
SUSPEND = ["suspend", "--org-code", "FIRST"]


def row(conn, code="FIRST"):
    return conn.execute(
        "SELECT suspended_at, suspension_grace_days FROM organization_code WHERE code=%s", (code,)
    ).fetchone()


def audits(db):
    with tenant_transaction(db[0], Scope(db[1])):
        return (
            db[0]
            .execute(
                "SELECT action, before, after FROM audit_log WHERE action LIKE 'org.%sumed' "
                "OR action = 'org.suspended' ORDER BY id"
            )
            .fetchall()
        )


def backdate(conn, days, grace=30, code="FIRST"):
    conn.execute(
        "UPDATE organization_code SET suspended_at = now() - make_interval(days => %s), "
        "suspension_grace_days = %s WHERE code = %s",
        (days, grace, code),
    )


def unsafe_routes():
    return [r for r in api_routes() if r[0] != "GET"]


def api_routes():
    every = [
        inner
        for r in app.routes
        for inner in (r.original_router.routes if hasattr(r, "original_router") else [r])
    ]
    return sorted(
        {
            (method, route.path)
            for route in every
            if isinstance(route, APIRoute) and route.path.startswith("/api/v1/")
            for method in route.methods - {"HEAD", "OPTIONS"}
        }
    )


def test_migration_up_down_up_leaves_existing_tenants_active(empty_database):
    path = next(MIGRATIONS.glob("*_tenant_suspension.py"))
    spec = importlib.util.spec_from_file_location("tenant_suspension_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    revisions = discover_migrations(MIGRATIONS)
    apply_migrations([r for r in revisions if r.revision < migration.revision], empty_database)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        create(conn)
        for _ in range(2):
            migration.upgrade(conn)
            assert row(conn) == (None, 30)
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute("UPDATE organization_code SET suspension_grace_days = 3651")
            migration.downgrade(conn)
            assert conn.execute("SELECT count(*) FROM organization_code").fetchone() == (1,)


def test_grace_end_is_inclusive_and_a_missing_row_never_suspends():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + timedelta(days=30)
    assert access_state(start, 30, end - timedelta(seconds=1)) == "suspended"
    assert access_state(start, 30, end) == "ended"  # `>` here would fail this
    assert access_state(start, 0, start) == "ended"
    assert access_state(None, 30, end) == "active"


def test_cli_suspend_resume_defaults_repeat_and_audit(header_db):
    db = header_db
    conn = db[0]
    assert row(conn) == (None, 30)
    assert suspension.main(SUSPEND) == 0
    first, days = row(conn)
    assert first is not None and days == 30
    assert suspension.main(SUSPEND) == 0  # a repeat moves nothing and writes nothing
    assert suspension.main([*SUSPEND, "--grace-days", "30"]) == 0
    assert row(conn) == (first, 30) and len(audits(db)) == 1
    assert suspension.main([*SUSPEND, "--grace-days", "7"]) == 0
    assert row(conn) == (first, 7) and len(audits(db)) == 2
    assert suspension.main(SUSPEND) == 0  # no flag keeps the stored value
    assert row(conn) == (first, 7)
    assert row(conn, "SECOND") == (None, 30)

    assert suspension.main(["resume", "--org-code", "FIRST"]) == 0
    assert row(conn) == (None, 30)
    assert [a[0] for a in audits(db)] == ["org.suspended", "org.suspended", "org.resumed"]
    assert suspension.main(["resume", "--org-code", "FIRST"]) == 0
    assert len(audits(db)) == 3  # not suspended: exit 0, no audit row

    assert suspension.main(["suspend", "--org-code", "NOPE"]) == 2
    assert suspension.main(["resume", "--org-code", "NOPE"]) == 2
    for bad in ("-1", "3651", "x"):
        with pytest.raises(SystemExit) as exit_:
            suspension.main([*SUSPEND, "--grace-days", bad])
        assert exit_.value.code == 2
    assert row(conn) == (None, 30)
    assert suspension.main([*SUSPEND, "--grace-days", "0"]) == 0 and row(conn)[1] == 0


def test_grace_refuses_every_unsafe_route_outside_the_list_and_claims_no_key(header_db):
    db = header_db
    routes = unsafe_routes()
    assert len(routes) > 100
    assert GRACE_ALLOWED <= set(routes)
    refused_paths = []

    async def scenario():
        async with client(app) as a, client(app) as b:
            await login(a)
            await login(b, "second@example.test")
            assert suspension.main(SUSPEND) == 0

            def keys():
                return db[0].execute("SELECT count(*) FROM idempotency_key").fetchone()

            # reads pass during grace
            assert (await a.get("/api/v1/org/units")).status_code == 200
            # logout ends the session and MFA routes change it, so allowed routes go last
            ordered = sorted(routes, key=lambda r: (r in GRACE_ALLOWED, r[1].endswith("/logout")))
            for method, path in ordered:
                url = re.sub(r"\{[^}]+\}", str(uuid4()), path)
                before = keys()
                response = await a.request(method, url, json={}, headers=headers(a, uuid4().hex))
                problem = ((response.json() if response.content else {}).get("checks") or {}).get(
                    "problem"
                )
                if (method, path) in GRACE_ALLOWED:
                    assert problem != "organization_suspended", (method, path)
                else:
                    assert response.status_code == 403, (method, path, response.text)
                    assert problem == "organization_suspended", (method, path)
                    assert keys() == before, (method, path)  # a refusal claims no key
                    refused_paths.append(path)
            # the other organization of the platform is untouched
            assert (await b.get("/api/v1/auth/me")).status_code == 200
            assert (
                await b.post(
                    "/api/v1/org/units",
                    headers=headers(b, "u"),
                    json={"code": "BU", "name": "Unit", "kind": "bu"},
                )
            ).status_code == 201

    asyncio.run(scenario())
    assert len(refused_paths) > 100


def test_a_replayed_key_from_before_suspension_is_refused_not_replayed(header_db):
    """The gate sits outside idempotency: inside it, the stored 201 would come back."""

    async def scenario():
        async with client(app) as a:
            await login(a)
            unit = {"code": "BU", "name": "Unit", "kind": "bu"}
            first = await a.post("/api/v1/org/units", headers=headers(a, "same"), json=unit)
            assert first.status_code == 201
            assert suspension.main(SUSPEND) == 0
            replay = await a.post("/api/v1/org/units", headers=headers(a, "same"), json=unit)
            assert replay.status_code == 403, replay.text
            assert replay.json()["checks"]["problem"] == "organization_suspended"

    asyncio.run(scenario())


def test_resume_restores_writes_at_once_and_me_reports_the_state(header_db):
    async def scenario():
        async with client(app) as a:
            await login(a)
            organization = (await a.get("/api/v1/auth/me")).json()["organization"]
            assert organization["suspended"] is None and organization["access_ended"] is False
            assert organization["administrator"] is True
            assert suspension.main([*SUSPEND, "--grace-days", "10"]) == 0
            organization = (await a.get("/api/v1/auth/me")).json()["organization"]
            assert organization["suspended"]["read_only_until"] and not organization["access_ended"]
            listed = (await a.get("/api/v1/auth/organizations")).json()["items"]
            assert [i["status"] for i in listed] == ["suspended"]
            refused = await a.post(
                "/api/v1/org/units",
                headers=headers(a, "x"),
                json={"code": "X", "name": "X", "kind": "bu"},
            )
            assert refused.status_code == 403
            assert refused.json()["detail"] == (
                "Your organization is suspended and read-only. Nothing was saved."
            )
            assert suspension.main(["resume", "--org-code", "FIRST"]) == 0
            done = await a.post(
                "/api/v1/org/units",
                headers=headers(a, "x"),
                json={"code": "X", "name": "X", "kind": "bu"},
            )
            assert done.status_code == 201, done.text

    asyncio.run(scenario())


def test_after_grace_reads_are_refused_but_sign_in_and_the_probe_work(header_db):
    db = header_db
    clock = {"now": datetime.now(UTC)}
    app.state.suspension_clock = lambda: clock["now"]

    async def scenario():
        async with client(app) as a:
            await login(a)
            assert suspension.main([*SUSPEND, "--grace-days", "30"]) == 0
            started = row(db[0])[0]
            clock["now"] = started + timedelta(days=30) - timedelta(seconds=1)
            assert (await a.get("/api/v1/org/units")).status_code == 200
            clock["now"] = started + timedelta(days=30)
            backdate(db[0], 31)  # /me and the chooser read the real clock
            ended = await a.get("/api/v1/org/units")
            assert ended.status_code == 403
            assert ended.json()["checks"]["problem"] == "organization_access_ended"
            assert ended.json()["detail"] == "Access to this organization has ended."
            export = await a.post("/api/v1/reporting/exports", headers=headers(a, "e"), json={})
            assert (
                export.json()["checks"]["problem"] == "organization_access_ended"
            )  # no export either
            assert (await a.get("/api/v1/auth/sessions")).status_code == 200
            assert (await a.get("/api/v1/auth/organizations")).status_code == 200
            me = (await a.get("/api/v1/auth/me")).json()["organization"]
            assert me["access_ended"] is True
            listed = (await a.get("/api/v1/auth/organizations")).json()["items"]
            assert [i["status"] for i in listed] == ["ended"]
            relogin = await a.post(
                "/api/v1/auth/login",
                headers=headers(a, "again"),
                json={
                    "email": "admin@example.test",
                    "password": "disposable bootstrap test passphrase",
                },
            )
            assert relogin.status_code == 204, relogin.text
            assert (await a.get("/api/v1/notifications")).status_code == 403

    try:
        asyncio.run(scenario())
    finally:
        del app.state.suspension_clock


def test_after_grace_refuses_every_route_outside_the_list(header_db):
    routes = api_routes()
    assert sum(method == "GET" for method, _ in routes) > 50
    assert ENDED_ALLOWED <= set(routes)

    async def scenario():
        async with client(app) as a:
            await login(a)
            assert suspension.main([*SUSPEND, "--grace-days", "0"]) == 0
            # logout ends the session and MFA routes change it, so allowed routes go last
            ordered = sorted(routes, key=lambda r: (r in ENDED_ALLOWED, r[1].endswith("/logout")))
            for method, path in ordered:
                url = re.sub(r"\{[^}]+\}", str(uuid4()), path)
                sent = {} if method == "GET" else {"json": {}, "headers": headers(a, uuid4().hex)}
                response = await a.request(method, url, **sent)
                json_body = response.headers.get("content-type", "").endswith("json")
                body = response.json() if json_body else {}
                problem = (body.get("checks") if isinstance(body, dict) else None) or {}
                if (method, path) in ENDED_ALLOWED:
                    assert problem.get("problem") != "organization_access_ended", (method, path)
                else:
                    assert response.status_code == 403, (method, path, response.text)
                    assert problem.get("problem") == "organization_access_ended", (method, path)

    asyncio.run(scenario())


def test_a_person_in_two_organizations_writes_in_the_active_one(header_db):
    db = header_db
    ids = dict(db[0].execute("SELECT code, org_id FROM organization_code").fetchall())
    member_of(db[0], ids["FIRST"], ids["SECOND"])
    grid = "/api/v1/me/grid-preferences/projects.list"

    async def scenario():
        async with client(app) as a:
            await login(a, PERSON, enroll=False)

            async def save(org):
                chosen = await a.post(
                    "/api/v1/auth/organization",
                    headers=headers(a, uuid4().hex),
                    json={"org_id": str(org)},
                )
                assert chosen.status_code == 204, chosen.text
                return await a.put(
                    grid, headers=headers(a, uuid4().hex), json={"density": "comfortable"}
                )

            assert suspension.main(SUSPEND) == 0
            refused = await save(ids["FIRST"])
            assert refused.json()["checks"]["problem"] == "organization_suspended", refused.text
            saved = await save(ids["SECOND"])
            assert saved.status_code < 300, saved.text

    asyncio.run(scenario())


def test_cron_still_runs_for_a_suspended_tenant(header_db_job, monkeypatch):
    db = header_db_job
    set_days(db, 30)
    _, old = approved_aged(db, 45)
    assert suspension.main(SUSPEND) == 0
    done = run_job()
    assert done.status_code == 200, done.text
    assert done.json()["expired"] == 1
    monkeypatch.setattr(test_expiry, "PATH", "/internal/jobs/budget-reconcile")
    reconciled = run_job()
    assert reconciled.status_code == 200, reconciled.text
    org = db[0].execute("SELECT org_id FROM organization_code WHERE code = 'FIRST'").fetchone()
    ran = db[0].execute("SELECT count(*) FROM reconcile_run WHERE org_id = %s", org).fetchone()
    assert ran == (1,)
