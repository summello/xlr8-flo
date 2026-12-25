"""award_settlement: what an approved award took from each line (E30-S11 P5)."""

from decimal import Decimal

from flo.kernel.tenancy.guards import unprotected_tenant_tables
from tests.authz.conftest import ROOT, load_migration
from tests.purchasing.test_requisition_money import bought, drift, main_holds, supersede
from tests.purchasing.test_requisition_money import reservation as held
from tests.requisitions.test_approval_effects import state
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db
from tests.sourcing.test_award import publish_workflow, rfq_for
from tests.sourcing.test_cancel_supersede import approved_award
from tests.sourcing.test_rfq import entry
from tests.sourcing.test_unpriced import requisition_in, rfq_over

PATH = ROOT / "migrations/20261225_0150_award_settlement.py"
ROWS = (
    "SELECT award_id, requisition_line_id, quantity, share, used, currency "
    "FROM award_settlement ORDER BY share"
)


def test_down_then_up_keeps_awards_and_fills_the_table_again(lifecycle_db):
    """An award from before the table keeps its share, and undoing it reverses what it posted."""
    db, _ = lifecycle_db
    row, main, (first, second) = bought(db, ("50", "2"), ("40", "1"))
    rfq, [a, _] = rfq_for(db, state(db, row.id), first, "1", prices=("45", "49"))
    award = approved_award(db, rfq, a, "1")
    draft, _ = rfq_for(db, state(db, row.id), second, "1", prices=("30", "35"))
    assert sql(db, ROWS) == [(award.id, first, 1, 50, 45, "USD")]  # a draft takes nothing
    awards = sql(db, "SELECT * FROM award_line")

    migration = load_migration(PATH, "award-settlement")
    migration.downgrade(db[0])
    assert db[0].execute("SELECT to_regclass('award_settlement')").fetchone() == (None,)
    assert sql(db, "SELECT * FROM award_line") == awards
    migration.upgrade(db[0])
    assert sql(db, ROWS) == [(award.id, first, 1, 50, None, "USD")]

    assert held(db) == 135  # 45 and 50 and 40
    supersede(db, rfq)
    assert held(db) == 140 and main_holds(db, main) == Decimal(60) and drift(db) == []
    assert sql(db, ROWS) == []


def test_the_fill_rounds_each_share_as_its_award_was_approved(lifecycle_db):
    """Before the table, half of 1.01 was 0.51 when awarded and 0.50 when nobody priced it.
    Plant: round both half up."""
    db, _ = lifecycle_db
    publish_workflow(db)
    bu = unit(db, "SRC")
    priced, priced_line = requisition_in(db, bu, "1000", "10")
    row, half = requisition_in(db, bu, "1.01", "2")
    rfq, [a, _] = rfq_over(
        db, [entry(priced, priced_line, "10"), entry(state(db, row.id), half, "1")]
    )
    unpriced = approved_award(db, rfq, a)
    other, [b, _] = rfq_for(db, state(db, row.id), half, "1", prices=("0.20", "0.25"))
    awarded = approved_award(db, other, b, "1")

    migration = load_migration(PATH, "award-settlement-rounding")
    migration.downgrade(db[0])
    migration.upgrade(db[0])
    shares = sql(
        db, "SELECT award_id, share FROM award_settlement WHERE requisition_line_id=%s", (half,)
    )
    assert dict(shares) == {unpriced.id: Decimal("0.50"), awarded.id: Decimal("0.51")}


def test_rls_gate_fails_when_the_policy_is_removed():
    source = load_migration(PATH, "award-settlement-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(source) == []
    planted = source.replace("CREATE POLICY tenant_isolation ON award_settlement", "-- gone ")
    assert unprotected_tenant_tables(planted) == ["award_settlement"]
