"""A change order may not take a PO line below the assets made from it (E14-S06)."""

from decimal import Decimal

from tests.assets.test_assets_from_po import change, issued, make
from tests.purchasing.test_changes import (
    decide_change,
    line,
    open_change,
    publish_change,
    revisions,
    submit,
)
from tests.purchasing.test_purchase_orders import pos
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.sourcing.test_rfq import refused


def test_a_quantity_below_the_asset_count_is_refused_and_leaves_the_order_alone(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 2)
    drafted = submit(db, open_change(db, po, lines=[line(quantity="1")]))
    # plant: dropping the floor call in `_apply` applies the change
    error = refused(lambda: decide_change(db, drafted))
    assert error.checks["problem"] == "line_below_assets"
    assert "Line 1" in error.detail and "2 asset(s)" in error.detail
    assert [r[:2] for r in revisions(db)] == [(0, "issued")]
    assert pos(db).get(po.id).lines[0].quantity == po.lines[0].quantity
    assert Decimal(po.lines[0].quantity) == 3


def test_a_quantity_equal_to_the_asset_count_applies(lifecycle_db):
    db, _ = lifecycle_db
    po = issued(db)
    publish_change(db)
    make(db, po.id, 2)
    new = change(db, po.id, quantity="2")
    assert Decimal(pos(db).get(new).lines[0].quantity) == 2
