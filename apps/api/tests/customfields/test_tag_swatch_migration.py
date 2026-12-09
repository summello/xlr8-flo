"""The swatch migration: per-organization backfill, reversible, loaded by path (E16-S08)."""

from uuid import uuid4

import psycopg

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create


def test_backfill_reaches_every_organization_and_down_up_is_lossless(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0123_tag_swatch.py", "swatch_story")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("swatch-migration"),
    ):
        first = create(connection)
        second = create(connection, code="SECOND", email="second@example.test")
        assert first.org_id != second.org_id
        seeded = {}
        for tenant, email in ((first, "admin@example.test"), (second, "second@example.test")):
            actor, group = admin_id(connection, email), uuid4()
            with tenant_transaction(connection, Scope(tenant.org_id)):
                connection.execute(
                    "INSERT INTO label_group (id, org_id, name, selection, document_types,"
                    " created_by) VALUES (%s, %s, 'Risk', 'single', '{project}', %s)",
                    (group, tenant.org_id, actor),
                )
                for name in ("Strategic", "High"):
                    connection.execute(
                        "INSERT INTO label_tag (id, org_id, group_id, name, created_by)"
                        " VALUES (%s, %s, %s, %s, %s)",
                        (uuid4(), tenant.org_id, group, name, actor),
                    )
            seeded[tenant.org_id] = 2

        def read(tenant):
            with tenant_transaction(connection, Scope(tenant.org_id)):
                return connection.execute(
                    "SELECT name, swatch FROM label_tag WHERE org_id = %s ORDER BY name",
                    (tenant.org_id,),
                ).fetchall()

        story.upgrade(connection)
        for tenant in (first, second):
            assert read(tenant) == [("High", "teal"), ("Strategic", "lime")]
        story.downgrade(connection)
        for tenant in (first, second):
            with tenant_transaction(connection, Scope(tenant.org_id)):
                assert (
                    connection.execute(
                        "SELECT count(*) FROM label_tag WHERE org_id = %s", (tenant.org_id,)
                    ).fetchone()[0]
                    == 2
                )
        assert (
            connection.execute(
                "SELECT count(*) FROM pg_proc WHERE proname LIKE '%tag%swatch'"
            ).fetchone()[0]
            == 0
        )
        story.upgrade(connection)
        assert read(first) == [("High", "teal"), ("Strategic", "lime")]
