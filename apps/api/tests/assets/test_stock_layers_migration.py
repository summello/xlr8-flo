"""Layers migration: the pre-release guard, append-only lineage, RLS text, down then up."""

from uuid import uuid4

import psycopg
import pytest

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.guards import unprotected_tenant_tables
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import admin_id, create

PATH = next(MIGRATIONS.glob("*_stock_layers.py"))
TABLES = ["stock_layer", "stock_movement_layer", "stock_assignment"]


def test_guard_append_only_checks_and_down_up(empty_database):  # noqa: F811
    mig = load_migration(PATH, "stock-layers")
    revisions = migrate.discover_migrations(MIGRATIONS)
    migrate.apply_migrations(
        [r for r in revisions if r.revision <= mig.down_revision], empty_database
    )
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("stock-layers-migration"),
    ):
        create(conn)
        second = create(conn, "SECOND", "second@example.test")
        actor = admin_id(conn, "second@example.test")
        scope = Scope(second.org_id)  # not the first organization: the guard visits each one
        bu = OrgService(conn, scope, actor).create_unit(
            OrgUnitCreate(code="BU", name="BU", kind="bu")
        )
        warehouse, bolt, receipt = uuid4(), uuid4(), uuid4()
        with tenant_transaction(conn, scope):
            conn.execute(
                "INSERT INTO warehouse(id,org_id,unit_id,code,name,created_by)"
                " VALUES(%s,%s,%s,'W1','W1',%s)",
                (warehouse, second.org_id, bu.id, actor),
            )
            conn.execute(
                "INSERT INTO catalogue_item(id,org_id,bu_id,line_type,description,normalized,"
                "uom_code,last_unit_price,currency,last_event,last_event_at)"
                " VALUES(%s,%s,%s,'item','Bolt','bolt','EA',1,'USD','requested',now())",
                (bolt, second.org_id, bu.id),
            )

        def seed_movement() -> None:
            with tenant_transaction(conn, scope):
                conn.execute(
                    "INSERT INTO stock_movement(id,org_id,warehouse_id,item_id,kind,quantity,"
                    "unit_cost,currency,reason,source_type,actor_id) "
                    "VALUES(%s,%s,%s,%s,'receipt',5,2,'USD','In','manual',%s)",
                    (receipt, second.org_id, warehouse, bolt, actor),
                )

        mig.upgrade(conn)  # empty history: fine
        mig.downgrade(conn)
        seed_movement()
        with (
            pytest.raises(psycopg.errors.RaiseException, match="purge pre-release test data"),
            conn.transaction(),
        ):
            mig.upgrade(conn)
        assert conn.execute("SELECT to_regclass('stock_layer')").fetchone()[0] is None
        with tenant_transaction(conn, scope):  # purge, as the message asks
            conn.execute("ALTER TABLE stock_movement DISABLE TRIGGER USER")
            conn.execute("DELETE FROM stock_movement")
            conn.execute("ALTER TABLE stock_movement ENABLE TRIGGER USER")
        mig.upgrade(conn)
        seed_movement()
        with tenant_transaction(conn, scope):
            conn.execute(
                "INSERT INTO stock_movement_layer VALUES(%s,%s,%s,5)",
                (second.org_id, receipt, receipt),
            )
            conn.execute(
                "INSERT INTO stock_assignment(org_id,movement_id,location_note)"
                " VALUES(%s,%s,'Roof')",
                (second.org_id, receipt),
            )
        for statement in (
            "UPDATE stock_movement_layer SET quantity=1",
            "DELETE FROM stock_movement_layer",
            "TRUNCATE stock_movement_layer",
            "UPDATE stock_assignment SET location_note='x'",
            "DELETE FROM stock_assignment",
            "TRUNCATE stock_assignment",
        ):
            with (
                pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
                tenant_transaction(conn, scope),
            ):
                conn.execute(statement)
        for statement, args in (
            ("INSERT INTO stock_assignment VALUES(%s,%s)", (second.org_id, uuid4())),
            (
                "INSERT INTO stock_movement_layer VALUES(%s,%s,%s,0)",
                (second.org_id, uuid4(), receipt),
            ),
        ):
            with (
                pytest.raises(psycopg.errors.CheckViolation),
                tenant_transaction(conn, scope),
            ):
                conn.execute(statement, args)


def test_each_table_carries_its_literal_rls_block():
    sql = load_migration(PATH, "stock-layers-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(sql) == []
    for table in TABLES:  # plant: drop one table's policy and the gate names it
        planted = sql.replace(f"CREATE POLICY tenant_isolation ON {table}\n", "-- \n")
        assert table in unprotected_tenant_tables(planted)
