"""Fixed-asset table: composite tenant keys, CHECKs, literal RLS block, down then up."""

from uuid import uuid4

import psycopg
import pytest

from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.guards import unprotected_tenant_tables
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import LocationCreate
from tests.assets.test_warehouses import seed
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.purchasing.test_purchase_orders import create, ready
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import project
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.vendors.test_vendors import unit

MIGRATION = MIGRATIONS / "20261203_0107_fixed_assets.py"
COLUMNS = (
    "id,org_id,unit_id,asset_number,description,project_id,po_id,po_line_no,purchase_cost,"
    "currency,location_id,created_by"
)


def insert(conn, org, unit_id, *, project_id=None, po=None, line=None, cost=None, currency=None,
           location=None, actor=None, number=None):  # fmt: skip
    with tenant_transaction(conn, Scope(org)):
        conn.execute(
            f"INSERT INTO fixed_asset({COLUMNS}) VALUES(%s,%s,%s,%s,'Pump',%s,%s,%s,%s,%s,%s,%s)",  # noqa: S608
            (uuid4(), org, unit_id, number or uuid4().hex[:8], project_id, po, line, cost,
             currency, location, actor),
        )  # fmt: skip


def test_foreign_keys_checks_and_down_then_up(lifecycle_db):  # noqa: F811
    db, _ = lifecycle_db
    conn, a, b, actor = db
    rfq, _, vendor, _, award_id, unit_id = ready(db)
    po = create(db, rfq, vendor, award_id, "4")
    wh = seed(db, unit_id, "W1", locations=[LocationCreate(code="A1", name="Aisle")])
    prj = project(db, unit(db, "BU9"))
    full = dict(project_id=prj.id, po=po.id, line=1, cost="9.5", currency="USD",
                location=wh.locations[0].id, actor=actor)  # fmt: skip
    insert(conn, a, unit_id, **full)

    def count() -> int:
        with tenant_transaction(conn, Scope(a)):
            return conn.execute("SELECT count(*) FROM fixed_asset").fetchone()[0]

    assert count() == 1
    other_unit = unit(db, "T1", org=b)
    for column, value in (
        ("project_id", prj.id),
        ("po", po.id),
        ("location", wh.locations[0].id),
    ):  # tenant B naming tenant A's row
        kwargs = {"actor": actor, column: value} | ({"line": 1} if column == "po" else {})
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            insert(conn, b, other_unit.id, **kwargs)
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(conn, a, unit_id, po=po.id, actor=actor)  # po_id without po_line_no
    with pytest.raises(psycopg.errors.CheckViolation):
        insert(conn, a, unit_id, cost="1", actor=actor)  # cost without currency
    with pytest.raises(psycopg.errors.UniqueViolation):
        insert(conn, a, unit_id, number="DUP", actor=actor)
        insert(conn, a, unit_id, number="DUP", actor=actor)
    mig = load_migration(MIGRATION, "fixed-asset-roundtrip")
    assert mig.revision == "20261203_0107"  # parent re-chains at merge (test_migrate)
    mig.downgrade(conn)
    mig.upgrade(conn)
    assert count() == 0
    insert(conn, a, unit_id, **full)  # the re-insert from the fixture, PO and all
    assert count() == 1


def test_the_table_carries_its_literal_rls_block():
    sql = load_migration(MIGRATION, "fixed-asset-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(sql) == []
    planted = sql.replace("CREATE POLICY tenant_isolation ON fixed_asset\n", "-- \n")
    assert "fixed_asset" in unprotected_tenant_tables(planted)
