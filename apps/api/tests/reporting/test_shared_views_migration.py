"""The shared-view migration: reversible on seeded data, and what the database itself refuses."""

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation, ObjectNotInPrerequisiteState

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.customfields.test_migration import counts
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create


def test_up_down_up_on_seeded_data_and_database_rules(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0132_shared_views.py", "views_story")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("shared-views-migration"),
    ):
        tenant = create(connection)
        scope = Scope(tenant.org_id)
        before = counts(connection)
        story.upgrade(connection)
        actor = admin_id(connection)

        def run(sql, *params):
            with tenant_transaction(connection, scope):
                connection.execute(sql, params)

        def insert(period="ytd", unit=None, project=None, retired_at=None):
            id = uuid4()
            run(
                "INSERT INTO shared_view (id, org_id, name, grain, period, created_by,"
                " unit_id, project_id, retired_at, retired_by)"
                " VALUES (%s, %s, 'v', 'month', %s, %s, %s, %s, %s, %s)",
                id,
                tenant.org_id,
                period,
                actor,
                unit,
                project,
                retired_at,
                actor if retired_at else None,
            )
            return id

        live, gone = insert(), insert()
        run(
            "UPDATE shared_view SET status='retired', retired_at=now(), retired_by=%s WHERE id=%s",
            actor,
            gone,
        )
        for sql in (
            "UPDATE shared_view SET status='published', retired_at=NULL, retired_by=NULL"
            " WHERE id=%s",
            "UPDATE shared_view SET status='published' WHERE id=%s",
            "UPDATE shared_view SET name='x' WHERE id=%s",
        ):
            with pytest.raises(CheckViolation, match="retired and cannot change"):
                run(sql, gone)
        for id in (live, gone):
            with pytest.raises(ObjectNotInPrerequisiteState):
                run("DELETE FROM shared_view WHERE id=%s", id)
        for refused in (
            {"unit": uuid4(), "project": uuid4()},
            {"period": "range"},
            {"retired_at": "2026-12-07"},
        ):
            with pytest.raises(CheckViolation):
                insert(**refused)

        story.downgrade(connection)
        assert counts(connection) == before
        story.upgrade(connection)
        after = counts(connection)
        assert {name: n for name, n in after.items() if name != "shared_view"} == before
