"""The lineage trigger goes down and up again over data it must keep (E14-S06)."""

import psycopg
import pytest

from tests.assets.test_assets_from_po import issued, make
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.sourcing.test_rfq import sql

CHANGE = "UPDATE fixed_asset SET purchase_cost=purchase_cost+1 WHERE id=%s RETURNING purchase_cost"


def test_down_lifts_the_lock_and_up_restores_it_keeping_the_assets(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    [asset] = make(db, po.id, 1)
    [path] = MIGRATIONS.glob("*_asset_po_lineage.py")
    migration = load_migration(path, "asset-po-lineage")
    migration.downgrade(db[0])
    [(raised,)] = sql(db, CHANGE, (asset.id,))
    assert raised == asset.purchase_cost + 1
    migration.upgrade(db[0])
    with pytest.raises(psycopg.errors.CheckViolation, match="po_sourced_locked"):
        sql(db, CHANGE, (asset.id,))
    assert sql(db, "SELECT purchase_cost, po_id FROM fixed_asset") == [(raised, po.id)]
