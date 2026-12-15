"""Billing hookpoint (E18-S05, TEN-006): the columns, the operator command, and no behaviour."""

import asyncio
import importlib.util
from datetime import date
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.migrate import discover_migrations
from flo.modules.ops.graduation import dashboard
from flo.modules.org import billing, plans
from flo.modules.org.provisioning import withdraw
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url, create
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import unit

START, END = date(2020, 1, 1), date(2020, 1, 31)  # long past: a lapsed period changes nothing
AUDITS = "SELECT count(*) FROM audit_log WHERE action='org.billing_changed'"
STATE = "SELECT billing_status, billing_period_start, billing_period_end FROM organization_code"


def one(conn, query, *params):
    with conn.transaction():
        return conn.execute(query, params).fetchone()


def state(conn, code="FIRST"):
    return one(conn, STATE + " WHERE code=%s", code)


def run(*args, code="FIRST"):
    return billing.main(["set", "--org-code", code, "--status", *args])


PERIOD = ("--period-start", "2020-01-01", "--period-end", "2020-01-31")


@pytest.fixture
def cli(bootstrap_db, monkeypatch):
    create(bootstrap_db)
    monkeypatch.setenv("DATABASE_URL", connection_url(bootstrap_db))
    return bootstrap_db


def test_migration_up_down_up_defaults_to_none_and_enforces_the_checks(empty_database):
    path = next(MIGRATIONS.glob("*_billing_hookpoint.py"))
    spec = importlib.util.spec_from_file_location("billing_hookpoint_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    insert = "INSERT INTO organization_code (code, org_id, display_name) VALUES (%s, %s, 'Co')"
    with psycopg.connect(empty_database, autocommit=True) as conn:
        for revision in discover_migrations(MIGRATIONS):
            if revision.path == path:
                break
            revision.upgrade(conn)
        conn.execute("SET session_replication_role = replica")  # a code row needs no parents here
        conn.execute(insert, ("OLD", uuid4()))
        for _ in range(2):
            migration.upgrade(conn)
            conn.execute(insert, ("NEW", uuid4()))
            assert conn.execute(STATE).fetchall() == [("none", None, None)] * 2
            for change in (
                "billing_status='trial'",
                "billing_period_start='2020-01-01'",
                "billing_period_end='2020-01-01'",
                "billing_period_start='2020-01-02', billing_period_end='2020-01-01'",
                "billing_status='active'",
                "billing_status='past_due'",
            ):
                with pytest.raises(psycopg.errors.CheckViolation):
                    conn.execute(f"UPDATE organization_code SET {change} WHERE code='NEW'")
            conn.execute("DELETE FROM organization_code WHERE code='NEW'")
            migration.downgrade(conn)
            assert conn.execute("SELECT code FROM organization_code").fetchall() == [("OLD",)]
            with pytest.raises(psycopg.errors.UndefinedColumn):
                conn.execute("SELECT billing_status FROM organization_code")


def test_each_status_sets_the_columns_and_writes_one_audit_row(cli):
    for count, (args, expected) in enumerate(
        (
            (("active", *PERIOD), ("active", START, END)),
            (("past_due",), ("past_due", START, END)),
            (("cancelled",), ("cancelled", START, END)),
            (("none",), ("none", None, None)),
            (("cancelled",), ("cancelled", None, None)),
        ),
        start=1,
    ):
        assert run(*args, code="first") == 0
        assert state(cli) == expected
        assert one(cli, AUDITS) == (count,)
    assert one(
        cli,
        "SELECT actor_kind, before, after FROM audit_log "
        "WHERE action='org.billing_changed' ORDER BY occurred_at LIMIT 1",
    ) == (
        "system",
        {"status": "none", "period_start": None, "period_end": None},
        {"status": "active", "period_start": "2020-01-01", "period_end": "2020-01-31"},
    )


@pytest.mark.parametrize(
    ("code", "args"),
    (
        ("NOPE", ("cancelled",)),
        ("FIRST", ("active",)),
        ("FIRST", ("active", "--period-start", "2020-01-01")),
        ("FIRST", ("past_due",)),
        ("FIRST", ("none", *PERIOD)),
        ("FIRST", ("cancelled", "--period-start", "2020-01-01")),
        ("FIRST", ("active", "--period-start", "2020-02-01", "--period-end", "2020-01-01")),
    ),
)
def test_refused_commands_exit_2_and_write_nothing(cli, code, args):
    assert run(*args, code=code) == 2
    assert state(cli) == ("none", None, None)
    assert one(cli, AUDITS) == (0,)


def test_an_active_command_needs_both_dates_even_when_stored(cli):
    assert run("active", *PERIOD) == 0
    assert run("active", "--period-end", "2021-01-31") == 2
    assert state(cli) == ("active", START, END)
    assert one(cli, AUDITS) == (1,)


def test_a_demo_tenant_is_refused(cli):
    cli.execute("UPDATE organization_code SET is_demo = true WHERE code='FIRST'")
    assert run("active", *PERIOD) == 2
    assert state(cli) == ("none", None, None)
    assert one(cli, AUDITS) == (0,)


def test_a_withdrawn_tenant_is_unknown_and_not_a_customer(cli):
    assert run("active", *PERIOD) == 0
    assert dashboard(cli, mau_total=0).customers.current == 1
    withdraw(cli, org_code="FIRST")
    assert run("active", *PERIOD) == 2
    assert dashboard(cli, mau_total=0).customers.current == 0


def test_graduation_counts_active_non_demo_tenants_only(cli):
    for code in ("SECOND", "DEMO", "LATE"):
        create(cli, code, f"{code.lower()}@example.test")
    for code in ("FIRST", "SECOND", "DEMO", "LATE"):
        assert run("active", *PERIOD, code=code) == 0
    cli.execute("UPDATE organization_code SET is_demo = true WHERE code='DEMO'")
    assert run("past_due", code="LATE") == 0
    customers = dashboard(cli, mau_total=0).customers
    assert (customers.current, customers.reason) == (2, None)


def test_every_status_signs_in_reads_writes_and_is_limited_the_same(header_db):
    conn = header_db[0]
    bu = str(unit(header_db).id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            for count, status in enumerate(billing.STATUSES, start=1):
                dated = (None, None) if status == "none" else (START, END)
                assert billing.set_billing(conn, "FIRST", status, *dated)
                assert plans.set_limit(conn, "FIRST", "projects", count)
                async with client(app) as other:
                    await login(other, enroll=False)

                async def post(key):
                    return await browser.post(
                        "/api/v1/projects",
                        headers=headers(browser, key),
                        json={
                            "bu_id": bu,
                            "name": key,
                            "currency": "USD",
                            "department_code": "D",
                            "ledger_account_code": "L",
                        },
                    )

                written = await post(f"{status}-in")
                assert written.status_code == 201, (status, written.text)
                refused = await post(f"{status}-over")
                assert refused.status_code == 409, (status, refused.text)
                assert refused.json()["checks"]["problem"] == "plan_limit_reached"
                assert (await browser.get("/api/v1/projects")).status_code == 200

    asyncio.run(scenario())
