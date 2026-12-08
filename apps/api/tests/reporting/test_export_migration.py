"""The report_export migration: up, down, up, and what the table itself refuses (E15-S09)."""

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create


def test_up_down_up_and_checks(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0130_report_export.py", "export_story")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("export-migration"),
    ):
        tenant = create(connection)
        scope = Scope(tenant.org_id)
        actor = admin_id(connection)
        story.upgrade(connection)
        story.downgrade(connection)
        story.upgrade(connection)

        def insert(kind="organization", target=None, status="queued", key=None):
            with tenant_transaction(connection, scope):
                connection.execute(
                    "INSERT INTO report_export (org_id,id,requester_id,target_kind,target_id,"
                    "format,request,status,storage_key) "
                    "VALUES (%s,%s,%s,%s,%s,'html','{}',%s,%s)",
                    (tenant.org_id, uuid4(), actor, kind, target, status, key),
                )

        insert()
        for refused in (
            {"status": "done"},
            {"key": "k"},
            {"target": uuid4()},
            {"kind": "unit"},
        ):
            with pytest.raises(CheckViolation):
                insert(**refused)
        with tenant_transaction(connection, scope):
            assert connection.execute("SELECT count(*) FROM report_export").fetchone() == (1,)
