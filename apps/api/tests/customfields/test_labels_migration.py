"""The label migration: reversible on seeded data, and what the database itself refuses."""

from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation, ForeignKeyViolation, ObjectNotInPrerequisiteState

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create

from .test_migration import counts

TABLES = {"label_group", "label_tag", "document_tag"}


def test_up_down_up_on_seeded_data_and_database_rules(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0121_label_groups.py", "labels_story")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("labels-migration"),
    ):
        tenant = create(connection)
        scope = Scope(tenant.org_id)
        before = counts(connection)
        story.upgrade(connection)
        actor = admin_id(connection)
        group, spare, tag, loose = uuid4(), uuid4(), uuid4(), uuid4()

        def run(sql, *params):
            with tenant_transaction(connection, scope):
                connection.execute(sql, params)

        for id, name in ((group, "Risk"), (spare, "Spare")):
            run(
                "INSERT INTO label_group (id, org_id, name, selection, document_types,"
                " sensitive, created_by) VALUES (%s, %s, %s, 'single', '{project}', true, %s)",
                id,
                tenant.org_id,
                name,
                actor,
            )
        for id, name in ((tag, "High"), (loose, "Low")):
            run(
                "INSERT INTO label_tag (id, org_id, group_id, name, created_by)"
                " VALUES (%s, %s, %s, %s, %s)",
                id,
                tenant.org_id,
                group,
                name,
                actor,
            )
        held = (
            "INSERT INTO document_tag (org_id, document_type, document_id, group_id, tag_id)"
            " VALUES (%s, 'project', gen_random_uuid(), %s, %s)"
        )
        run(held, tenant.org_id, group, tag)

        for error, sql, params in (
            (CheckViolation, "UPDATE label_group SET reportable = true WHERE id = %s", (group,)),
            (
                CheckViolation,
                "UPDATE label_group SET required_on = '{vendor}' WHERE id = %s",
                (group,),
            ),
            (ObjectNotInPrerequisiteState, "DELETE FROM label_tag WHERE id = %s", (loose,)),
            (ObjectNotInPrerequisiteState, "DELETE FROM label_group WHERE id = %s", (spare,)),
            (ForeignKeyViolation, held, (tenant.org_id, spare, tag)),
        ):
            with pytest.raises(error):
                run(sql, *params)

        story.downgrade(connection)
        assert counts(connection) == before
        story.upgrade(connection)
        after = counts(connection)
        assert TABLES <= after.keys()
        assert {name: n for name, n in after.items() if name not in TABLES} == before
