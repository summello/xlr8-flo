"""Warehouse migration: composite tenant keys, RLS text, down then up."""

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

TABLES = ["warehouse", "warehouse_location", "warehouse_custodian", "warehouse_category"]


def test_up_down_up_and_the_composite_foreign_key(empty_database):  # noqa: F811
    revisions = migrate.discover_migrations(MIGRATIONS)
    migrate.apply_migrations(
        [r for r in revisions if r.revision <= "20261108_0090"], empty_database
    )
    mig = next(r for r in revisions if r.revision == "20261108_0091")
    assert mig.down_revision == "20261108_0090"
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("warehouse-migration"),
    ):
        a = create(conn)
        b = create(conn, "SECOND", "second@example.test")
        actor = admin_id(conn)
        mig.upgrade(conn)
        bu = OrgService(conn, Scope(a.org_id), actor).create_unit(
            OrgUnitCreate(code="BU", name="BU", kind="bu")
        )
        warehouse = uuid4()

        def fixture(org=a.org_id) -> None:
            with tenant_transaction(conn, Scope(org)):
                conn.execute(
                    "INSERT INTO warehouse(id,org_id,unit_id,code,name,created_by)"
                    " VALUES(%s,%s,%s,'W1','Main',%s)",
                    (warehouse, org, bu.id, actor),
                )
                for code in ("A1", "A2"):
                    conn.execute(
                        "INSERT INTO warehouse_location(id,org_id,warehouse_id,code,name)"
                        " VALUES(%s,%s,%s,%s,%s)",
                        (uuid4(), org, warehouse, code, code),
                    )
                conn.execute(
                    "INSERT INTO warehouse_custodian(org_id,warehouse_id,user_id,added_by)"
                    " VALUES(%s,%s,%s,%s)",
                    (org, warehouse, actor, actor),
                )
                conn.execute(
                    "INSERT INTO warehouse_category(org_id,warehouse_id,category_code)"
                    " VALUES(%s,%s,'TOOLS')",
                    (org, warehouse),
                )

        def counts() -> list[int]:
            with tenant_transaction(conn, Scope(a.org_id)):
                return [
                    conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: S608
                    for t in TABLES
                ]

        fixture()
        assert counts() == [1, 2, 1, 1]
        # A child row naming another tenant's warehouse is refused by the composite key.
        for table, columns, values in (
            (
                "warehouse_location",
                "id,org_id,warehouse_id,code,name",
                (uuid4(), b.org_id, warehouse, "X", "X"),
            ),
            ("warehouse_category", "org_id,warehouse_id,category_code", (b.org_id, warehouse, "X")),
            (
                "warehouse_custodian",
                "org_id,warehouse_id,user_id,added_by",
                (b.org_id, warehouse, actor, actor),
            ),
        ):
            marks = ",".join(["%s"] * len(values))
            with (
                pytest.raises(psycopg.errors.ForeignKeyViolation),
                tenant_transaction(conn, Scope(b.org_id)),
            ):
                conn.execute(f"INSERT INTO {table}({columns}) VALUES({marks})", values)  # noqa: S608
        mig.downgrade(conn)
        mig.upgrade(conn)
        assert counts() == [0, 0, 0, 0]
        fixture()  # the re-insert from the fixture
        assert counts() == [1, 2, 1, 1]


def test_each_table_carries_its_literal_rls_block():
    sql = load_migration(MIGRATIONS / "20261108_0091_warehouses.py", "warehouse-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(sql) == []
    for table in TABLES:  # plant: drop one table's policy and the gate names it
        planted = sql.replace(f"CREATE POLICY tenant_isolation ON {table}\n", "-- \n")
        assert table in unprotected_tenant_tables(planted)
