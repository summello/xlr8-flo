"""E19-S12: tenant isolation holds in the database, not only in the queries (TEN-001, TEN-010)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import psycopg
import pytest
from pydantic import SecretStr

from flo.api import health, internal, operator
from flo.kernel.audit.partition import ensure_monthly_partition
from tests.isolation.sweep_world import ORIGIN_SECRET, browser
from tests.isolation.test_real_sessions import login
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url, create, settings

# Real application code runs this on its own async connection and returns the integer.
RESTRICTED = (
    "SELECT (current_user = 'flo_test_api' AND NOT rolsuper AND NOT rolbypassrls)::int "
    "FROM pg_roles WHERE rolname = current_user"
)
IDENTITY = "SELECT current_user, rolsuper, rolbypassrls FROM pg_roles WHERE rolname = current_user"
AUDIT_ORGS = "SELECT DISTINCT org_id FROM audit_log"


def two_tenants(conn):
    return create(conn).org_id, create(conn, "SECOND", "second@example.test").org_id


def test_application_sync_and_async_connections_are_restricted(bootstrap_db):
    configured = settings(bootstrap_db)

    with operator._connect(configured) as connection:
        assert connection.execute(IDENTITY).fetchone() == ("flo_test_api", False, False)
    assert asyncio.run(internal._count_emails(configured, RESTRICTED, ())) == 1


def test_options_the_caller_passed_survive(bootstrap_db):
    url = connection_url(bootstrap_db) + " options='-c statement_timeout=1234'"
    configured = settings(bootstrap_db).model_copy(update={"database_url": SecretStr(url)})

    with operator._connect(configured) as connection:
        row = connection.execute(
            "SELECT current_user, current_setting('statement_timeout')"
        ).fetchone()

    assert row == ("flo_test_api", "1234ms")


def test_a_query_without_a_tenant_filter_returns_only_the_scoped_tenant(bootstrap_db):
    org_a, org_b = two_tenants(bootstrap_db)

    with operator._connect(settings(bootstrap_db)) as connection:
        connection.execute("SELECT set_config('app.org_id', %s, true)", (str(org_a),))
        seen = {row[0] for row in connection.execute(AUDIT_ORGS).fetchall()}

    assert seen == {org_a}
    with bootstrap_db.transaction():  # the same query on the test's login: the data was there
        assert {row[0] for row in bootstrap_db.execute(AUDIT_ORGS).fetchall()} >= {org_a, org_b}


def test_no_tenant_set_is_an_error_not_rows(bootstrap_db):
    two_tenants(bootstrap_db)

    with operator._connect(settings(bootstrap_db)) as connection:
        with pytest.raises(psycopg.errors.UndefinedObject):
            connection.execute(AUDIT_ORGS).fetchall()


def test_a_real_request_is_served_on_restricted_connections(bootstrap_db, monkeypatch):
    create(bootstrap_db)
    monkeypatch.setenv("DATABASE_URL", connection_url(bootstrap_db))
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    monkeypatch.setenv("ORIGIN_SHARED_SECRET", ORIGIN_SECRET)
    users: list[str] = []
    close = psycopg.Connection.close

    def recording_close(connection):
        if not connection.closed:
            connection.rollback()
            users.append(connection.execute("SELECT current_user").fetchone()[0])
            connection.rollback()
        close(connection)

    async def scenario():
        async with browser(health.app) as client:
            await login(client)
            monkeypatch.setattr(psycopg.Connection, "close", recording_close)
            response = await client.get("/api/v1/org/units")
            monkeypatch.setattr(psycopg.Connection, "close", close)
        assert response.status_code == 200, response.text

    asyncio.run(scenario())
    assert users and set(users) == {"flo_test_api"}


def test_the_application_creates_next_months_audit_partition(bootstrap_db):
    now = datetime.now(UTC)
    later = datetime(now.year + 2, now.month, 1, tzinfo=UTC)

    with operator._connect(settings(bootstrap_db)) as connection:
        partition = ensure_monthly_partition(connection, later)

    row = bootstrap_db.execute(
        "SELECT relrowsecurity, relforcerowsecurity, pg_get_userbyid(relowner), "
        "(SELECT polname FROM pg_policy WHERE polrelid = c.oid) "
        "FROM pg_class c WHERE oid = to_regclass(%s)",
        (partition.name,),
    ).fetchone()
    assert row == (True, True, "flo_test_api", "tenant_isolation")
