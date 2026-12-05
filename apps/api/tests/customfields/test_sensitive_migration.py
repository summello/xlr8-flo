"""The sensitive-field migration: reversible on seeded data, and its CHECK (E16-S03)."""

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

from .test_migration import counts


def test_up_down_up_on_seeded_definitions(empty_database):
    story = load_migration(
        ROOT / "migrations/20261203_0114_custom_field_sensitive.py", "cf_sensitive_story"
    )
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("cf-sensitive-migration"),
    ):
        tenant = create(connection)
        scope = Scope(tenant.org_id)
        with tenant_transaction(connection, scope):
            for key, searchable in (("a", True), ("b", False)):
                connection.execute(
                    "INSERT INTO custom_field_definition (id, org_id, document_type, key,"
                    " field_type, label, help_text, effective_from, created_by, searchable)"
                    " VALUES (gen_random_uuid(), %s, 'project', %s, 'text', 'x', 'x',"
                    " '2026-01-01', %s, %s)",
                    (tenant.org_id, key, admin_id(connection), searchable),
                )

        def column():
            return connection.execute(
                "SELECT (SELECT count(*) FROM information_schema.columns WHERE table_name ="
                " 'custom_field_definition' AND column_name = 'sensitive'),"
                " (SELECT count(*) FROM pg_constraint WHERE conname ="
                " 'custom_field_definition_restricted_not_searchable')"
            ).fetchone()

        def rows():
            with tenant_transaction(connection, scope):
                return connection.execute(
                    "SELECT key, searchable FROM custom_field_definition ORDER BY key"
                ).fetchall()

        before = counts(connection)
        seeded = rows()
        story.upgrade(connection)
        assert counts(connection) == before and column() == (1, 1)
        with tenant_transaction(connection, scope):
            flags = connection.execute("SELECT sensitive FROM custom_field_definition").fetchall()
        assert flags == [(False,), (False,)]
        with pytest.raises(CheckViolation), tenant_transaction(connection, scope):
            connection.execute(
                "UPDATE custom_field_definition SET sensitive = true WHERE searchable"
            )
        story.downgrade(connection)
        assert column() == (0, 0)
        assert counts(connection) == before and rows() == seeded
        story.upgrade(connection)
        assert column() == (1, 1)
