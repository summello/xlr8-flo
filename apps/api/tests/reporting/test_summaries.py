"""E15-S02 (ARCH-004, RPT-014, PERF-003): the daily ledger summary on real Postgres."""

import asyncio
import logging
import random
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from threading import Event
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg import sql as pg_sql

from flo.api import internal
from flo.api.health import app
from flo.api.origin_auth import get_origin_settings, require_origin_secret
from flo.kernel.authz import GrantedScopes, granted_params
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.migrate import discover_migrations
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.models import LedgerType
from flo.modules.budget.schemas import AllocationCreate
from flo.modules.budget.service import (
    allocate,
    balance_query,
    budget_summary,
    daily_movements,
    ledger_entry_count,
    post_entry,
    release_reservation,
)
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from flo.modules.reporting import service, summaries
from tests.gates.test_gates_bite import (
    assert_accepts,
    assert_rejects,
    copy_import_linter_project,
    run_import_linter,
)
from tests.isolation.test_real_sessions import client, login
from tests.org.test_bootstrap import ROOT, connection_url, settings
from tests.requisitions.test_approval_effects import approve, grant, standalone
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import project, unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_sub_funding import cancel

DAY = date(2026, 5, 10)
ALL = GrantedScopes(uuid4(), True, frozenset(), frozenset())


@pytest.fixture
def db(header_db):
    return header_db


def active(db, bu=None, org=None, currency="USD", parent=None):
    org = org or db[1]
    if currency == "USD" and parent is None:
        row = project(db, bu, org=org)
    else:
        row = ProjectService(db[0], Scope(org), db[3], settings(db[0])).create(
            ProjectCreate(
                bu_id=bu.id,
                name=uuid4().hex,
                department_code="D",
                ledger_account_code="L",
                parent_id=parent.id if parent else None,
            )
        )
    with tenant_transaction(db[0], Scope(org)):
        db[0].execute("UPDATE project SET status='active' WHERE id=%s", (row.id,))
        if currency != row.currency:  # D-22 (E15-S10): a non-base project predates the rule
            for table, key in (("project", "id"), ("project_balance", "project_id")):
                db[0].execute(f"UPDATE {table} SET currency=%s WHERE {key}=%s", (currency, row.id))
            row = row.model_copy(update={"currency": currency})
    return row


def post(db, row, kind="allocation", amount="100", day=DAY, org=None, conn=None):
    return post_entry(
        conn or db[0],
        Scope(org or db[1]),
        project_id=row.id,
        entry_type=LedgerType(kind),
        amount=Decimal(amount),
        currency=row.currency,
        source_type="system",
        source_id=None,
        effective_date=day,
        actor_id=db[3],
        department_code="D",
        ledger_account_code="L",
        idempotency_key=uuid4().hex,
        reason="Summary test posting",
    )


def connect(db):
    return psycopg.connect(connection_url(db[0]))


@contextmanager
def app_role(conn):
    """The test login is a superuser; refresh as a plain role so row-level security applies."""
    role = pg_sql.Identifier("summary_probe_" + uuid4().hex)
    conn.execute(pg_sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(role))
    try:
        for grant_sql in (
            "GRANT USAGE ON SCHEMA public TO {}",
            "GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO {}",
        ):
            conn.execute(pg_sql.SQL(grant_sql).format(role))
        conn.execute(pg_sql.SQL("SET ROLE {}").format(role))
        yield
    finally:
        conn.execute("RESET ROLE")
        conn.execute(pg_sql.SQL("DROP OWNED BY {}").format(role))
        conn.execute(pg_sql.SQL("DROP ROLE {}").format(role))


def refresh(db, org=None, conn=None, **kwargs):
    return service.refresh_org(conn or db[0], Scope(org or db[1]), **kwargs)


def totals(db, unit_id=None, start=None, end=None, org=None, conn=None):
    return service.ledger_day_totals(
        conn or db[0], Scope(org or db[1]), unit_id, start, end, granted=ALL
    )


def amounts(result):
    return {t.currency: (t.allocated, t.reserved, t.committed, t.actual) for t in result.totals}


def live(db, unit_id=None):
    return amounts(budget_summary(db[0], Scope(db[1]), unit_id, granted=ALL))


def status(db, org=None):
    return service.summary_status(db[0], Scope(org or db[1]))


def rows(db):
    return sql(db, "SELECT * FROM reporting_ledger_day ORDER BY 1,2,5,6,7")


def entry_totals(db):
    return sql(
        db,
        "SELECT org_id,project_id,currency,bucket,effective_date,sum(amount),count(*) "
        "FROM ledger_entry WHERE org_id=%s GROUP BY 1,2,3,4,5 ORDER BY 1,2,3,4,5",
        (db[1],),
    )


def summary_totals(db):
    return sql(
        db,
        "SELECT org_id,project_id,currency,bucket,effective_date,amount,entries::bigint "
        "FROM reporting_ledger_day WHERE org_id=%s ORDER BY 1,2,3,4,5",
        (db[1],),
    )


def entries_match(db):
    stored = sql(
        db,
        "SELECT (SELECT sum(entries) FROM reporting_ledger_day WHERE org_id=%(o)s),"
        "(SELECT ledger_entries FROM reporting_summary_state WHERE org_id=%(o)s)",
        {"o": db[1]},
    )[0]
    return stored == (ledger_entry_count(db[0], Scope(db[1])),) * 2


def state_row(db):
    return sql(
        db,
        "SELECT as_of,last_attempt,last_error_class FROM reporting_summary_state WHERE org_id=%s",
        (db[1],),
    )[0]


@contextmanager
def paused_refresh(db, pause_in=None, monkeypatch=None):
    """Hold a refresh on its own connection, in `after_write` or inside `daily_movements`."""
    reached, release = Event(), Event()

    def hold():
        if not reached.is_set():
            reached.set()
            assert release.wait(30)

    kwargs = {}
    if pause_in == "read":

        def held(conn, scope):
            hold()
            return daily_movements(conn, scope)

        monkeypatch.setattr(summaries, "daily_movements", held)
    else:
        kwargs["after_write"] = hold

    def run():
        with connect(db) as conn:
            return refresh(db, conn=conn, **kwargs)

    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(run)
        try:
            assert reached.wait(30), future.result(timeout=1)
            yield future, release
        finally:
            release.set()


# Calculation


def test_golden_totals_equal_the_live_rollup(lifecycle_db):
    db, _ = lifecycle_db
    request = standalone(db, price="60")  # a Project Request, approved and then abandoned
    grant(db, "budget.allocate")
    approve(db, request)
    cancel(db, request)
    bu_a, bu_b = unit(db, "A"), unit(db, "B")
    usd = active(db, bu_a)
    eur = active(db, bu_b, currency="EUR")
    sub = active(db, bu_b, parent=usd)  # another unit than its root's
    for row, kind, amount in [
        (usd, "allocation", "1000.1000"),
        (usd, "reservation", "100"),
        (usd, "commitment", "50.5"),
        (usd, "actual", "20"),
        (sub, "allocation", "300"),
        (eur, "allocation", "700"),
        (eur, "reservation", "70"),
    ]:
        post(db, row, kind, amount)
    with app_role(db[0]):
        assert refresh(db) == "refreshed"
    assert set(live(db)) == {"USD", "EUR"}
    for unit_id in (None, bu_a.id, bu_b.id):
        assert amounts(totals(db, unit_id)) == live(db, unit_id)
    # The sub-project sits under its root's unit; the other unit's projects are excluded.
    assert amounts(totals(db, bu_a.id))["USD"][0] == "1300.1000"
    assert set(amounts(totals(db, bu_a.id))) == {"USD"}
    assert set(amounts(totals(db, bu_b.id))) == {"EUR"}
    abandoned = budget_summary(db[0], Scope(db[1]), granted=ALL).abandoned
    assert [a.allocated for a in abandoned] == ["60.0000"]  # present, and not in the totals
    assert sql(db, "SELECT count(*) > 0 FROM reporting_ledger_day WHERE abandoned") == [(True,)]
    assert entries_match(db)


def test_range_totals_equal_balance_queries_with_inclusive_bounds(db):
    one, two = active(db, unit(db, "A")), active(db, unit(db, "B"))
    for row in (one, two):
        for day, amount in [
            (date(2026, 3, 31), "1"),
            (date(2026, 4, 1), "20"),
            (date(2026, 6, 30), "300"),
            (date(2026, 7, 1), "4000"),
        ]:
            post(db, row, amount=amount, day=day)
    assert refresh(db) == "refreshed"
    start, end = date(2026, 4, 1), date(2026, 6, 30)
    expected = sum(
        Decimal(balance_query(db[0], Scope(db[1]), r.id, "range", None, start, end).allocated)
        for r in (one, two)
    )
    assert amounts(totals(db, None, start, end))["USD"][0] == format(expected, ".4f") == "640.0000"
    assert amounts(totals(db, None, start, None))["USD"][0] == "8640.0000"
    assert amounts(totals(db, None, None, end))["USD"][0] == "642.0000"


def test_foreign_unit_is_not_found(db):
    foreign = unit(db, org=db[2])
    with pytest.raises(ProblemError) as error:
        totals(db, foreign.id)
    assert error.value.code == ErrorCode.NOT_FOUND


def test_status_lifecycle(db):
    row = active(db)
    post(db, row)
    never = totals(db)
    assert (never.status.status, never.status.as_of, never.totals) == ("never", None, [])
    assert refresh(db) == "refreshed"
    first = totals(db)
    assert first.status.status == "current" and first.status.last_attempt == "ok"
    assert entries_match(db)
    post(db, row, amount="5")
    stale = totals(db)
    assert stale.status.status == "stale" and stale.totals == first.totals
    assert stale.status.as_of == first.status.as_of
    assert status(db).status == "stale"
    assert refresh(db) == "refreshed"
    second = totals(db)
    assert second.status.status == "current"
    assert amounts(second)["USD"][0] == "105.0000"
    assert refresh(db) == "skipped"
    assert status(db).as_of == second.status.as_of


def test_failed_refresh_keeps_rows_and_raises_the_monitor(db, monkeypatch, caplog):
    row = active(db)
    post(db, row)
    refresh(db)
    before, as_of = rows(db), status(db).as_of
    post(db, row, amount="5")

    def broken(conn, scope):
        raise ZeroDivisionError

    monkeypatch.setattr(summaries, "daily_movements", broken)
    with caplog.at_level(logging.ERROR):
        assert refresh(db) == "failed"
    assert rows(db) == before
    assert state_row(db) == (as_of, "failed", "ZeroDivisionError")
    assert status(db).last_attempt == "failed" and status(db).status == "stale"
    monitors = [
        r
        for r in caplog.records
        if getattr(r, "business_monitor", None) == "reporting_refresh_failed"
    ]
    assert len(monitors) == 1


def jobs(db, org):
    with tenant_transaction(db[0], Scope(org)):
        return (
            db[0]
            .execute(
                "SELECT count(*) FROM job WHERE org_id=%s AND kind=%s", (org, service.JOB_KIND)
            )
            .fetchone()[0]
        )


def test_enqueue_due_queues_only_never_and_stale_organizations(db):
    row = active(db)
    post(db, row)
    refresh(db)
    assert service.enqueue_due(db[0]) == 1  # the second organization has never refreshed
    assert (jobs(db, db[1]), jobs(db, db[2])) == (0, 1)
    refresh(db, org=db[2])
    assert service.enqueue_due(db[0]) == 0
    post(db, row, amount="5")
    assert service.enqueue_due(db[0]) == 1
    assert (jobs(db, db[1]), jobs(db, db[2])) == (1, 1)


def test_production_tick_leaves_a_stale_organization_current(db):
    row = active(db)
    post(db, row)
    refresh(db)
    post(db, row, amount="5")
    assert status(db).status == "stale"
    # Test-only origin credential, never a production secret.
    configured = Settings(
        origin_shared_secret="summary-test-origin-credential-32-bytes!",
        database_url=connection_url(db[0]),
    )
    app.dependency_overrides.pop(require_origin_secret)
    app.dependency_overrides[get_origin_settings] = lambda: configured
    app.dependency_overrides[internal.get_internal_settings] = lambda: configured
    app.middleware_stack = None
    pair = "cron-csrf-pair-0123456789abcdef"

    async def tick():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://test"
        ) as browser:
            return await browser.post(
                "/internal/jobs/tick",
                headers={
                    "X-FLO-Origin-Secret": configured.origin_shared_secret.get_secret_value(),
                    "Idempotency-Key": "summary-tick",
                    "Cookie": f"flo_csrf={pair}",
                    "X-CSRF-Token": pair,
                },
            )

    response = asyncio.run(tick())
    assert response.status_code == 200, response.text
    assert status(db).status == "current"
    assert amounts(totals(db))["USD"][0] == "105.0000"


# Concurrency


def test_no_false_freshness_for_an_entry_posted_during_a_refresh(db, monkeypatch):
    row = active(db)
    post(db, row)
    during = []

    def read_then_post(conn, scope):
        found = daily_movements(conn, scope)
        with connect(db) as other, correlation_context("during-refresh"):
            during.append(post(db, row, amount="7", conn=other))
        return found

    monkeypatch.setattr(summaries, "daily_movements", read_then_post)
    with paused_refresh(db) as (future, release):
        during.append(post(db, row, amount="5"))
        release.set()
        assert future.result(30) == "refreshed"
    assert amounts(totals(db))["USD"][0] == "100.0000"
    after = status(db)
    assert after.status == "stale"
    assert all(after.as_of < entry.posted_at for entry in during)


def test_status_never_claims_current_when_an_entry_lands_before_the_read(db, monkeypatch):
    row = active(db)
    post(db, row)
    refresh(db)
    original = db[0].execute
    for read in (lambda: totals(db).status, lambda: status(db)):
        refresh(db)
        fired = []

        def post_first(query, *args, **kwargs):
            if "reporting_summary_state" in str(query) and not fired:
                fired.append(1)
                with connect(db) as other, correlation_context("before-read"):
                    post(db, row, amount="1", conn=other)
            return original(query, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(db[0], "execute", post_first)
            assert read().status == "stale"
        assert fired


def test_a_refresh_never_blocks_money(db):
    row = active(db)
    post(db, row)
    with paused_refresh(db) as (future, release):
        with connect(db) as other, correlation_context("money-during-refresh"):
            other.execute("SET lock_timeout = '2s'")
            other.commit()
            allocate(
                other,
                Scope(db[1]),
                row.id,
                AllocationCreate(
                    amount="10", currency="USD", effective_date=DAY, reason="During a refresh"
                ),
                db[3],
                uuid4().hex,
            )
            other.commit()
            post(db, row, "reservation", "5", conn=other)
            other.commit()
        assert not future.done()
        release.set()
        assert future.result(30) == "refreshed"


def test_readers_see_one_version_during_a_refresh(db):
    row = active(db)
    post(db, row)
    refresh(db)
    before = totals(db)
    post(db, row, amount="5")
    with paused_refresh(db) as (future, release):
        during = totals(db)
        assert during.totals == before.totals and during.status.as_of == before.status.as_of
        release.set()
        assert future.result(30) == "refreshed"
    after = totals(db)
    assert amounts(after)["USD"][0] == "105.0000" and after.status.as_of > before.status.as_of


def test_cancelling_a_project_request_goes_stale_without_a_ledger_entry(lifecycle_db):
    db, _ = lifecycle_db
    request = standalone(db, price="60")
    grant(db, "budget.allocate")
    approve(db, request)
    # Release the request's reservation first, so the cancellation itself posts nothing.
    [(reservation,)] = sql(
        db, "SELECT reservation_entry_id FROM requisition WHERE id=%s", (request.id,)
    )
    release_reservation(
        db[0],
        Scope(db[1]),
        reservation_entry_id=reservation,
        amount=None,
        actor_id=db[3],
        reason="Released before cancelling",
        idempotency_key=uuid4().hex,
    )
    refresh(db)
    assert status(db).status == "current"
    assert amounts(totals(db))["USD"][0] == "60.0000"
    count = ledger_entry_count(db[0], Scope(db[1]))
    cancel(db, request)
    assert ledger_entry_count(db[0], Scope(db[1])) == count
    assert status(db).status == "stale"
    before = jobs(db, db[1])
    service.enqueue_due(db[0])
    assert jobs(db, db[1]) == before + 1
    assert refresh(db) == "refreshed"
    assert totals(db).totals == [] and status(db).status == "current"


def test_refresh_reads_one_repeatable_read_snapshot(db, monkeypatch):
    row = active(db)
    post(db, row)

    def post_then_read(conn, scope):
        with connect(db) as other, correlation_context("inside-refresh"):
            post(db, row, amount="5", conn=other)
        return daily_movements(conn, scope)

    monkeypatch.setattr(summaries, "daily_movements", post_then_read)
    assert refresh(db) == "refreshed"
    assert amounts(totals(db))["USD"][0] == "100.0000"
    assert sql(
        db,
        "SELECT ledger_entries,(SELECT sum(entries) FROM reporting_ledger_day WHERE org_id=%s) "
        "FROM reporting_summary_state WHERE org_id=%s",
        (db[1], db[1]),
    ) == [(1, 1)]
    assert status(db).status == "stale"


def lock_waiting(db, pid):
    return db[0].execute(
        "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid=%s", (pid,)
    ).fetchone() == (True,)


@pytest.mark.parametrize("pause_in", ["after_write", "read"])
def test_two_refreshers_one_refreshes_and_one_skips(db, monkeypatch, pause_in):
    row = active(db)
    post(db, row)
    with (
        paused_refresh(db, pause_in, monkeypatch) as (first, release),
        connect(db) as other,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        pid = other.info.backend_pid
        second = pool.submit(refresh, db, None, other)
        deadline = time.monotonic() + 20
        while not (second.done() or lock_waiting(db, pid)):
            assert time.monotonic() < deadline
            time.sleep(0.02)
        release.set()
        assert sorted((first.result(30), second.result(30))) == ["refreshed", "skipped"]
    assert state_row(db)[1:] == ("ok", None)
    assert entries_match(db) and status(db).status == "current"


def test_refreshes_under_posting_load_converge_on_the_ledger(db):
    projects = [active(db, unit(db, f"U{n}")) for n in range(3)]
    for row in projects:
        post(db, row, amount="10000")

    def poster(seed):
        choose = random.Random(seed)
        with connect(db) as conn, correlation_context(f"load-{seed}"):
            for _ in range(13 if seed < 2 else 12):
                post(
                    db,
                    choose.choice(projects),
                    choose.choice(["allocation", "reservation"]),
                    "1.0001",
                    day=date(2026, 5, choose.randint(1, 3)),
                    conn=conn,
                )
                conn.commit()

    def refresher():
        with connect(db) as conn:
            return [refresh(db, conn=conn) for _ in range(5)]

    with ThreadPoolExecutor(max_workers=5) as pool:
        posting = [pool.submit(poster, n) for n in range(4)]
        outcomes = pool.submit(refresher).result(60)
        for future in posting:
            future.result(60)
    assert set(outcomes) <= {"refreshed", "skipped"}
    refresh(db)
    assert ledger_entry_count(db[0], Scope(db[1])) == 53
    assert summary_totals(db) == entry_totals(db)
    assert status(db).status == "current"


# Guards, tenancy, API


def test_rows_and_state_are_invisible_to_another_tenant(db):
    row = active(db)
    post(db, row)
    with app_role(db[0]):
        assert refresh(db) == "refreshed"
        for table in ("reporting_ledger_day", "reporting_summary_state"):
            query = f"SELECT count(*) FROM {table}"
            with tenant_transaction(db[0], Scope(db[1])):
                assert db[0].execute(query).fetchone()[0] == 1
            with tenant_transaction(db[0], Scope(db[2])):
                assert db[0].execute(query).fetchone()[0] == 0


def test_summaries_route_roles_and_foreign_tenant(db):
    row = active(db)
    post(db, row)
    refresh(db)
    as_of = status(db).as_of
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = identity.seed_baseline_roles()

    def only(role):
        with tenant_transaction(db[0], Scope(db[1])):
            db[0].execute("DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1]))
        from flo.modules.identity.service import AuthorizationTarget

        identity.grant_role(db[3], roles[role].id, AuthorizationTarget.organization(db[1]))

    async def get(email):
        async with client(app) as browser:
            await login(browser, email, enroll=email not in enrolled)
            enrolled.add(email)
            return await browser.get("/api/v1/reporting/summaries")

    enrolled: set[str] = set()
    foreign = asyncio.run(get("second@example.test"))
    assert foreign.status_code == 200, foreign.text
    assert foreign.json()[0]["status"] == "never" and foreign.json()[0]["as_of"] is None

    async def own():
        async with client(app) as browser:
            await login(browser)
            only("executive-viewer")
            allowed = await browser.get("/api/v1/reporting/summaries")
            only("requestor")
            return allowed, await browser.get("/api/v1/reporting/summaries")

    allowed, denied = asyncio.run(own())
    assert allowed.status_code == 200, allowed.text
    [entry] = allowed.json()
    assert (entry["summary"], entry["status"]) == ("ledger_day", "current")
    assert entry["as_of"].startswith(as_of.strftime("%Y-%m-%dT%H:%M"))
    assert denied.status_code == 403


def test_totals_sum_the_summary_not_the_ledger(db):
    # ledger_entry appears only in the status count the same statement must carry (RPT-014).
    params = {"org_id": db[1], "unit": None, "start": None, "end": None, **granted_params(ALL)}
    plan = "\n".join(r[0] for r in sql(db, "EXPLAIN " + summaries._TOTALS, params))
    assert "reporting_ledger_day" in plan and "ledger_entry" not in plan


TABLES = ("reporting_ledger_day", "reporting_summary_state")


def table_name_offenders(root):
    allowed = ("apps/api/src/flo/modules/reporting/", "apps/api/tests/")
    found = []
    for top in ("apps/api/src", "apps/api/scripts", "apps/web/src", "migrations", "infra"):
        for path in (root / top).rglob("*"):
            relative = path.relative_to(root).as_posix()
            if (
                path.suffix not in {".py", ".ts", ".tsx", ".sql", ".sh"}
                or "node_modules" in relative
                or relative.startswith(allowed)
                or relative.endswith("_reporting_summaries.py")
            ):
                continue
            text = path.read_text(encoding="utf-8")
            if relative == "apps/api/src/flo/modules/ops/retention_map.py":
                # E18-S08: every table is classified there. One mention each, no query.
                for name in TABLES:
                    text = text.replace(name, "", 1)
            if any(name in text for name in TABLES):
                found.append(relative)
    return found


def test_only_reporting_names_the_summary_tables(tmp_path):
    assert table_name_offenders(ROOT) == []
    planted = tmp_path / "apps/api/src/flo/modules/budget/service.py"
    planted.parent.mkdir(parents=True)
    planted.write_text("SELECT 1 FROM reporting_ledger_day", encoding="utf-8")
    assert table_name_offenders(tmp_path) == ["apps/api/src/flo/modules/budget/service.py"]
    planted.unlink()
    retention = tmp_path / "apps/api/src/flo/modules/ops/retention_map.py"
    retention.parent.mkdir(parents=True)
    retention.write_text("reporting_ledger_day", encoding="utf-8")
    assert table_name_offenders(tmp_path) == []
    retention.write_text("reporting_ledger_day reporting_ledger_day", encoding="utf-8")
    assert table_name_offenders(tmp_path) == ["apps/api/src/flo/modules/ops/retention_map.py"]


@pytest.mark.parametrize(
    "module", ["budget", "requisitions", "purchasing", "sourcing", "approvals"]
)
def test_money_modules_cannot_import_reporting(tmp_path, module):
    project_copy = copy_import_linter_project(tmp_path)
    assert_accepts(run_import_linter(project_copy))
    (project_copy / "flo" / "modules" / "reporting" / "service.py").write_text("VALUE = 1\n")
    (project_copy / "flo" / "modules" / module / "violation.py").write_text(
        "from flo.modules.reporting import service\n"
    )
    assert_rejects(run_import_linter(project_copy), "Money modules never import reporting")


def test_migration_down_and_up_rebuilds_the_same_rows(db):
    row = active(db)
    post(db, row)
    post(db, row, "reservation", "5")
    refresh(db)
    summary = rows(db)

    def money():
        return (
            sql(db, "SELECT * FROM ledger_entry ORDER BY id"),
            sql(db, "SELECT * FROM project_balance ORDER BY project_id"),
        )

    before = money()
    migration = next(
        m for m in discover_migrations(ROOT / "migrations") if m.revision == "20261203_0102"
    )
    with db[0].transaction():
        migration.downgrade(db[0])
    assert sql(db, "SELECT to_regclass('reporting_ledger_day')") == [(None,)]
    assert money() == before
    with db[0].transaction():
        migration.upgrade(db[0])
    assert money() == before and status(db).status == "never"
    assert refresh(db) == "refreshed"
    assert rows(db) == summary
