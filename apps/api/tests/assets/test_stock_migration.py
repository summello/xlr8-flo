"""Stock migration: append-only triggers, CHECKs, composite tenant keys, RLS text, down then up."""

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

TABLES = ["stock_movement", "stock_balance"]
COLUMNS = (
    "id,org_id,warehouse_id,item_id,location_id,kind,quantity,unit_cost,currency,reason,"
    "source_type,source_id,transfer_id,actor_id"
)


def test_up_down_up_append_only_checks_and_composite_keys(empty_database):  # noqa: F811
    revisions = migrate.discover_migrations(MIGRATIONS)
    migrate.apply_migrations(
        [r for r in revisions if r.revision <= "20261108_0093"], empty_database
    )
    mig = next(r for r in revisions if r.revision == "20261202_0094")
    assert mig.down_revision == "20261108_0093"
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("stock-migration"),
    ):
        a = create(conn)
        b = create(conn, "SECOND", "second@example.test")
        actor = admin_id(conn)
        mig.upgrade(conn)
        bu = OrgService(conn, Scope(a.org_id), actor).create_unit(
            OrgUnitCreate(code="BU", name="BU", kind="bu")
        )
        w1, w2, location, bolt = uuid4(), uuid4(), uuid4(), uuid4()
        with tenant_transaction(conn, Scope(a.org_id)):
            for w, code in ((w1, "W1"), (w2, "W2")):
                conn.execute(
                    "INSERT INTO warehouse(id,org_id,unit_id,code,name,created_by)"
                    " VALUES(%s,%s,%s,%s,%s,%s)",
                    (w, a.org_id, bu.id, code, code, actor),
                )
            conn.execute(
                "INSERT INTO warehouse_location(id,org_id,warehouse_id,code,name)"
                " VALUES(%s,%s,%s,'A','A')",
                (location, a.org_id, w1),
            )
            conn.execute(
                "INSERT INTO catalogue_item(id,org_id,bu_id,line_type,description,normalized,"
                "uom_code,last_unit_price,currency,last_event,last_event_at)"
                " VALUES(%s,%s,%s,'item','Bolt','bolt','EA',1,'USD','requested',now())",
                (bolt, a.org_id, bu.id),
            )

        def insert(org=a.org_id, **over):
            row = {
                "id": uuid4(),
                "org_id": org,
                "warehouse_id": w1,
                "item_id": bolt,
                "location_id": None,
                "kind": "receipt",
                "quantity": 5,
                "unit_cost": 2,
                "currency": "USD",
                "reason": "In",
                "source_type": "manual",
                "source_id": None,
                "transfer_id": None,
                "actor_id": actor,
            } | over
            conn.execute(
                f"INSERT INTO stock_movement({COLUMNS}) VALUES({','.join(['%s'] * 14)})",  # noqa: S608
                tuple(row[c] for c in COLUMNS.split(",")),
            )

        def fixture() -> None:
            tid = uuid4()
            with tenant_transaction(conn, Scope(a.org_id)):
                insert(location_id=location)
                insert(
                    kind="transfer_out",
                    quantity=-2,
                    unit_cost=None,
                    currency=None,
                    transfer_id=tid,
                    source_type="movement",
                    source_id=uuid4(),
                )
                insert(
                    kind="transfer_in",
                    warehouse_id=w2,
                    quantity=2,
                    unit_cost=None,
                    currency=None,
                    transfer_id=tid,
                    source_type="movement",
                    source_id=uuid4(),
                )
                insert(kind="disposal", quantity=-1, unit_cost=None, currency=None)

        def count() -> int:
            with tenant_transaction(conn, Scope(a.org_id)):
                return conn.execute("SELECT count(*) FROM stock_movement").fetchone()[0]

        fixture()
        assert count() == 4
        for statement in (
            "UPDATE stock_movement SET reason='x'",
            "DELETE FROM stock_movement",
            "TRUNCATE stock_movement",
        ):
            with (
                pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
                tenant_transaction(conn, Scope(a.org_id)),
            ):
                conn.execute(statement)
        refused = {
            "negative receipt": {"quantity": -1},
            "positive disposal": {
                "kind": "disposal",
                "quantity": 1,
                "unit_cost": None,
                "currency": None,
            },
            "receipt without cost": {"unit_cost": None, "currency": None},
            "cost without currency": {"currency": None},
            "transfer leg without id": {"kind": "transfer_in", "unit_cost": None, "currency": None},
            "non-manual without source": {"source_type": "po"},
            "zero quantity": {"quantity": 0},
        }
        for name, over in refused.items():
            with (
                pytest.raises(psycopg.errors.CheckViolation),
                tenant_transaction(conn, Scope(a.org_id)),
            ):
                insert(**over)
            assert count() == 4, name
        with (
            pytest.raises(psycopg.errors.CheckViolation),
            tenant_transaction(conn, Scope(a.org_id)),
        ):
            conn.execute(
                "INSERT INTO stock_balance(org_id,warehouse_id,item_id,quantity)"
                " VALUES(%s,%s,%s,-1)",
                (a.org_id, w1, bolt),
            )
        # another tenant's warehouse, item or location is refused by the composite keys
        for over in ({}, {"warehouse_id": w2, "item_id": uuid4()}, {"location_id": location}):
            with (
                pytest.raises(psycopg.errors.ForeignKeyViolation),
                tenant_transaction(conn, Scope(b.org_id)),
            ):
                insert(org=b.org_id, **over)
        mig.downgrade(conn)
        mig.upgrade(conn)
        assert count() == 0
        fixture()  # the re-insert from the fixture
        assert count() == 4


def test_each_table_carries_its_literal_rls_block():
    sql = load_migration(MIGRATIONS / "20261202_0094_stock_movements.py", "stock-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(sql) == []
    for table in TABLES:  # plant: drop one table's policy and the gate names it
        planted = sql.replace(f"CREATE POLICY tenant_isolation ON {table}\n", "-- \n")
        assert table in unprotected_tenant_tables(planted)
