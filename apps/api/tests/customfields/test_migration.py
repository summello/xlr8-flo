"""Migration 0093: reversible, no delete path, tenant isolation (E16-S01)."""

from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import InsufficientPrivilege

from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import ROOT, load_migration

from .conftest import cf_db as cf_db
from .conftest import make

TABLES = "SELECT table_name, 0 FROM information_schema.tables WHERE table_schema = 'public'"


def counts(connection):
    names = [row[0] for row in connection.execute(TABLES).fetchall()]
    return {n: connection.execute(f'SELECT count(*) FROM "{n}"').fetchone()[0] for n in names}


def test_up_down_up_keeps_every_other_table_and_the_append_only_function(cf_db):
    connection = cf_db.connection
    migration = load_migration(
        ROOT / "migrations/20261108_0093_custom_field_definitions.py", "cf_again"
    )
    later = load_migration(ROOT / "migrations/20261202_0098_custom_field_search.py", "cf_later")
    newest = load_migration(
        ROOT / "migrations/20261203_0114_custom_field_sensitive.py", "cf_newest"
    )
    propagation = load_migration(
        ROOT / "migrations/20261203_0115_custom_field_propagation.py", "cf_latest"
    )
    rules = load_migration(ROOT / "migrations/20261203_0125_custom_field_rules.py", "cf_rules_up")
    rules.downgrade(connection)  # its FK and column depend on the migrations below it
    propagation.downgrade(connection)
    newest.downgrade(connection)
    later.downgrade(connection)  # 0098 depends on the table
    before = counts(connection)
    before.pop("custom_field_definition")
    migration.downgrade(connection)
    assert counts(connection) == before  # the downgrade touched no other table's rows
    function = "SELECT count(*) FROM pg_proc WHERE proname = 'raise_append_only'"
    assert connection.execute(function).fetchone() == (1,)
    with pytest.raises(psycopg.Error), tenant_transaction(connection, Scope(cf_db.org_a)):
        connection.execute("DELETE FROM audit_log")  # still append-only after the downgrade
    migration.upgrade(connection)
    later.upgrade(connection)  # the fixture downgrades both again
    newest.upgrade(connection)
    propagation.upgrade(connection)
    rules.upgrade(connection)
    with tenant_transaction(connection, Scope(cf_db.org_a)):
        assert connection.execute("SELECT count(*) FROM custom_field_definition").fetchone() == (0,)


def test_a_raw_delete_raises_55000(cf_db):
    created = make(cf_db)
    with pytest.raises(psycopg.Error) as caught:
        with tenant_transaction(cf_db.connection, Scope(cf_db.org_a)):
            cf_db.connection.execute(
                "DELETE FROM custom_field_definition WHERE id = %s", (created.id,)
            )
    assert caught.value.sqlstate == "55000"


def test_row_level_security_hides_and_refuses_another_tenant(cf_db):
    make(cf_db)
    connection = cf_db.connection
    role = "cf_rls_" + uuid4().hex
    connection.execute(
        sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(sql.Identifier(role))
    )
    try:
        connection.execute(
            sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role))
        )
        connection.execute(
            sql.SQL("GRANT SELECT, INSERT ON custom_field_definition TO {}").format(
                sql.Identifier(role)
            )
        )
        connection.execute(sql.SQL("SET ROLE {}").format(sql.Identifier(role)))
        count = "SELECT count(*) FROM custom_field_definition"
        with tenant_transaction(connection, Scope(cf_db.org_b)):
            assert connection.execute(count).fetchone() == (0,)
        with tenant_transaction(connection, Scope(cf_db.org_a)):
            assert connection.execute(count).fetchone() == (1,)
        with (
            pytest.raises(InsufficientPrivilege),
            tenant_transaction(connection, Scope(cf_db.org_b)),
        ):
            connection.execute(
                "INSERT INTO custom_field_definition (id, org_id, document_type, key, field_type,"
                " label, help_text, effective_from, created_by) VALUES (%s, %s,"
                " 'project', 'x', 'text', 'x', 'x', '2026-01-01', %s)",
                (uuid4(), cf_db.org_a, cf_db.actor_id),
            )
    finally:
        connection.execute("RESET ROLE")
        connection.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
        connection.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))
