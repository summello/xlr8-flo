"""The propagation migration: reversible on seeded definitions, its CHECK and FK (E16-S04)."""

import psycopg
import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create

from .test_migration import counts

INSERT = (
    "INSERT INTO custom_field_definition (id, org_id, document_type, key, field_type, label,"
    " help_text, effective_from, created_by) VALUES (gen_random_uuid(), %s, %s, %s, 'text',"
    " 'x', 'x', '2026-01-01', %s) RETURNING id"
)


def test_up_down_up_on_seeded_definitions(empty_database):
    story = load_migration(
        ROOT / "migrations/20261203_0115_custom_field_propagation.py", "cf_propagation_story"
    )
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("cf-propagation-migration"),
    ):
        mine = create(connection)
        theirs = create(connection, "SECOND", "second@example.test")
        scope = Scope(mine.org_id)

        def insert(org, email, document_type, key):
            with tenant_transaction(connection, Scope(org)):
                return connection.execute(
                    INSERT, (org, document_type, key, admin_id(connection, email))
                ).fetchone()[0]

        project = insert(mine.org_id, "admin@example.test", "project", "a")
        target = insert(mine.org_id, "admin@example.test", "requisition", "b")
        foreign = insert(theirs.org_id, "second@example.test", "project", "a")

        def shape():
            return connection.execute(
                "SELECT (SELECT count(*) FROM information_schema.columns WHERE table_name ="
                " 'custom_field_definition' AND column_name = 'propagate_from'),"
                " (SELECT count(*) FROM pg_constraint WHERE conname IN"
                " ('custom_field_definition_propagate_from_fk',"
                " 'custom_field_definition_propagation_target'))"
            ).fetchone()

        def rows():
            with tenant_transaction(connection, scope):
                return connection.execute(
                    "SELECT id, key, document_type FROM custom_field_definition ORDER BY key"
                ).fetchall()

        def point(row, source):
            with tenant_transaction(connection, scope):
                connection.execute(
                    "UPDATE custom_field_definition SET propagate_from = %s WHERE id = %s",
                    (source, row),
                )

        before, seeded = counts(connection), rows()
        story.upgrade(connection)
        assert counts(connection) == before and shape() == (1, 2)
        with tenant_transaction(connection, scope):
            assert connection.execute(
                "SELECT propagate_from FROM custom_field_definition"
            ).fetchall() == [(None,), (None,), (None,)]
        with pytest.raises(CheckViolation):
            point(project, project)
        with pytest.raises(ForeignKeyViolation):
            point(target, foreign)
        point(target, project)
        story.downgrade(connection)
        assert shape() == (0, 0) and counts(connection) == before and rows() == seeded
        story.upgrade(connection)
        assert shape() == (1, 2)
