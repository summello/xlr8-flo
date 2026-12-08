"""E16-S13: the shared-view filter columns, reversible on seeded views."""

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

COLUMNS = (
    "id, org_id, name, unit_id, project_id, grain, period, from_date, to_date, status, version"
)


def test_up_down_up_keeps_views_and_the_database_refuses_bad_filters(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0133_shared_view_filters.py", "filters")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("shared-view-filters-migration"),
    ):
        tenant = create(connection)
        scope = Scope(tenant.org_id)
        actor = admin_id(connection)

        def run(sql, *params):
            with tenant_transaction(connection, scope):
                cursor = connection.execute(sql, params)
                return cursor.fetchall() if cursor.description else []

        run(
            "INSERT INTO shared_view (id, org_id, name, grain, period, created_by)"
            " VALUES (%s, %s, 'v', 'month', 'ytd', %s)",
            uuid4(),
            tenant.org_id,
            actor,
        )
        before = run(f"SELECT {COLUMNS} FROM shared_view")
        for _ in range(2):
            story.upgrade(connection)
            assert run(f"SELECT {COLUMNS} FROM shared_view") == before
            assert run("SELECT tag_ids, no_value_ids FROM shared_view") == [([], [])]
            story.downgrade(connection)
            assert run(f"SELECT {COLUMNS} FROM shared_view") == before
        story.upgrade(connection)

        for column, ids in (("tag_ids", 11), ("no_value_ids", 6)):
            with pytest.raises(CheckViolation, match="shared_view_filter_limits"):
                run(f"UPDATE shared_view SET {column} = %s", [uuid4() for _ in range(ids)])
        # A project target with a filter; the target check fires before the missing project's key.
        with pytest.raises(CheckViolation, match="shared_view_filter_target"):
            run("UPDATE shared_view SET project_id = %s, tag_ids = %s", uuid4(), [uuid4()])
