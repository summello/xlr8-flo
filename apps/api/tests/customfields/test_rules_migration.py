"""The rules migration: reversible on seeded data, append-only, tenant-isolated (E16-S05)."""

from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import (
    CheckViolation,
    ForeignKeyViolation,
    InsufficientPrivilege,
    ObjectNotInPrerequisiteState,
)

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create

from .conftest import cf_db as cf_db
from .conftest import make
from .test_migration import counts

DEFINITION = (
    "INSERT INTO custom_field_definition (id, org_id, document_type, key, field_type, label,"
    " help_text, effective_from, created_by) VALUES (%s, %s, 'requisition', %s, 'number', 'x',"
    " 'x', '2026-01-01', %s)"
)
RULE = (
    "INSERT INTO custom_field_rule (id, org_id, target_id, version, expression, operand_ids,"
    " created_by) VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s)"
)


def test_up_down_up_on_seeded_data_and_database_rules(empty_database):
    story = load_migration(ROOT / "migrations/20261203_0125_custom_field_rules.py", "rules_story")
    earlier = [r for r in migrate.discover_migrations(MIGRATIONS) if r.revision < story.revision]
    migrate.apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("rules-migration"),
    ):
        mine = create(connection)
        theirs = create(connection, "SECOND", "second@example.test")
        actor, other_actor = admin_id(connection), admin_id(connection, "second@example.test")
        target, operand, foreign = uuid4(), uuid4(), uuid4()

        def run(org, sql, *params):
            with tenant_transaction(connection, Scope(org)):
                return (
                    connection.execute(sql, params).fetchall()
                    if sql[:6] == "SELECT"
                    else (connection.execute(sql, params) and None)
                )

        for org, id, key, by in (
            (mine.org_id, target, "t", actor),
            (mine.org_id, operand, "x", actor),
            (theirs.org_id, foreign, "f", other_actor),
        ):
            run(org, DEFINITION, id, org, key, by)
        run(
            mine.org_id,
            "INSERT INTO custom_field_value (org_id, document_type, document_id, line_no, fields)"
            " VALUES (%s, 'requisition', gen_random_uuid(), 0, '{\"x\": \"1\"}')",
            mine.org_id,
        )
        before = counts(connection)
        story.upgrade(connection)
        after = counts(connection)
        assert {n: c for n, c in after.items() if n != "custom_field_rule"} == before
        assert run(mine.org_id, "SELECT computed FROM custom_field_value") == [({},)]

        rule = uuid4()
        run(
            mine.org_id,
            RULE,
            rule,
            mine.org_id,
            target,
            1,
            '{"calc": {"field": "x"}}',
            [operand],
            actor,
        )
        for error, statement, params in (
            (ObjectNotInPrerequisiteState, "UPDATE custom_field_rule SET version = 2", ()),
            (ObjectNotInPrerequisiteState, "DELETE FROM custom_field_rule", ()),
        ):
            with pytest.raises(error):
                run(mine.org_id, statement, *params)
        with pytest.raises(ForeignKeyViolation):  # another tenant's definition as the target
            run(mine.org_id, RULE, uuid4(), mine.org_id, foreign, 1, None, [], actor)
        with pytest.raises(CheckViolation):  # a retire carries no operands
            run(mine.org_id, RULE, uuid4(), mine.org_id, target, 2, None, [operand], actor)
        assert run(mine.org_id, "SELECT id FROM custom_field_rule") == [(rule,)]

        story.downgrade(connection)
        assert counts(connection) == before
        assert connection.execute(
            "SELECT count(*) FROM information_schema.columns WHERE table_name ="
            " 'custom_field_value' AND column_name = 'computed'"
        ).fetchone() == (0,)
        assert connection.execute(
            "SELECT count(*) FROM pg_proc WHERE proname = 'raise_append_only'"
        ).fetchone() == (1,)
        story.upgrade(connection)
        assert run(mine.org_id, "SELECT id FROM custom_field_rule") == []


def test_row_level_security_hides_and_refuses_another_tenant(cf_db):
    target = make(cf_db, key="t", document_type="requisition", field_type="number")
    connection = cf_db.connection
    with tenant_transaction(connection, Scope(cf_db.org_a)):
        connection.execute(RULE, (uuid4(), cf_db.org_a, target.id, 1, None, [], cf_db.actor_id))
    role = "cf_rule_rls_" + uuid4().hex
    connection.execute(
        sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(role))
    )
    try:
        connection.execute(
            sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role))
        )
        connection.execute(
            sql.SQL("GRANT SELECT, INSERT ON custom_field_rule TO {}").format(sql.Identifier(role))
        )
        connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        count = "SELECT count(*) FROM custom_field_rule"
        with tenant_transaction(connection, Scope(cf_db.org_b)):
            assert connection.execute(count).fetchone() == (0,)
        with tenant_transaction(connection, Scope(cf_db.org_a)):
            assert connection.execute(count).fetchone() == (1,)
        with (
            pytest.raises(InsufficientPrivilege),
            tenant_transaction(connection, Scope(cf_db.org_b)),
        ):
            connection.execute(RULE, (uuid4(), cf_db.org_a, target.id, 2, None, [], cf_db.actor_id))
    finally:
        connection.execute("RESET ROLE")
        connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
