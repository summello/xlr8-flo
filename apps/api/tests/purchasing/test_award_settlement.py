"""award_settlement: what an approved award took from each line (E30-S11 P5)."""

from decimal import Decimal

import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.guards import unprotected_tenant_tables
from flo.modules.approvals.schemas import DecisionWrite
from flo.modules.approvals.service import decide, get_instance
from flo.modules.requisitions.schemas import SubmissionInvalid
from tests.authz.conftest import ROOT, load_migration
from tests.purchasing.test_requisition_money import (
    amend,
    bought,
    drift,
    in_turn,
    main_holds,
    submit_amendment,
    supersede,
)
from tests.purchasing.test_requisition_money import reservation as held
from tests.requisitions.test_approval_effects import approve, reviewer, state
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db
from tests.sourcing.test_award import (
    decide_award,
    pick,
    prepare,
    publish_workflow,
    rfq_for,
    submit,
)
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


def test_an_award_from_before_the_table_follows_an_amendment_when_superseded(lifecycle_db):
    """100 awarded at 80, 20 given back; the line then asks for 150. Nothing moves until the award
    is undone, and then the line needs 150 again, not 100. Plant: drop `_record_used`."""
    db, _ = lifecycle_db
    row, main, (first, second) = bought(db, ("100", "1"), ("40", "1"), funds="300")
    rfq, [a, _] = rfq_for(db, state(db, row.id), first, "1", prices=("80", "90"))
    approved_award(db, rfq, a, "1")
    migration = load_migration(PATH, "award-settlement-amended")
    migration.downgrade(db[0])
    migration.upgrade(db[0])
    assert held(db) == 120
    amend(db, row, (first, "150", "1"), (second, "40", "1"))
    assert held(db) == 120
    supersede(db, rfq)
    assert held(db) == 190 and main_holds(db, main) == 110 and drift(db) == []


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


# -- E30-S19: an amendment stays at or above what awards settled --------------------------------


def partly_settled(db):
    """Line 1 is 4 at 30: 1 awarded at 30 and 2 nobody priced. Line 2 is awarded at 20, line 3 (50)
    is still open. 130 is held: 30 and 30, 20, 50."""
    row, main, (first, second, third) = bought(db, ("30", "4"), ("20", "1"), ("50", "1"))
    rfq, [a, _] = rfq_for(db, state(db, row.id), first, "1", prices=("30", "35"))
    approved_award(db, rfq, a, "1")
    now = state(db, row.id)
    entries = [entry(now, second, "1"), entry(now, first, "2")]
    rfq, [b, _] = rfq_over(db, entries, prices=("20", "25"))
    approved_award(db, rfq, b, "1")
    assert held(db) == 130
    return row, main, (first, second, third)


@pytest.mark.parametrize("quantity", ["2", None])
def test_an_amendment_below_what_awards_settled_is_refused(lifecycle_db, quantity):
    """`None` removes the line. Plants: drop the check at submission; compare with awarded_qty."""
    db, _ = lifecycle_db
    row, main, (first, second, third) = partly_settled(db)
    lines = [(first, "30", quantity)] if quantity else []
    with pytest.raises(SubmissionInvalid) as refused:
        amend(db, row, *lines, (second, "20", "1"), (third, "50", "1"))
    [problem] = refused.value.problems
    field, advice = (
        ("lines/1/quantity", "Enter 3 or more.")
        if quantity
        else ("lines/lines", "It cannot be removed. Discard this amendment and start again.")
    )
    assert (problem.category, problem.field) == ("lines", field)
    assert problem.message == f"Awards already cover 3 of line 1. {advice}"
    assert held(db) == 130 and main_holds(db, main) == 70 and drift(db) == []


def test_an_amendment_down_to_what_awards_settled_gives_back_only_the_open_part(lifecycle_db):
    db, _ = lifecycle_db
    row, main, (first, second, third) = partly_settled(db)
    amend(db, row, (first, "30", "3"), (second, "20", "1"), (third, "50", "1"))
    assert held(db) == 100 and main_holds(db, main) == 100 and drift(db) == []


def test_a_line_no_award_touched_can_still_be_removed(lifecycle_db):
    db, _ = lifecycle_db
    row, main, (first, second, _) = partly_settled(db)
    amend(db, row, (first, "30", "4"), (second, "20", "1"))
    assert held(db) == 80 and main_holds(db, main) == 120 and drift(db) == []


@pytest.mark.parametrize("quantity", ["3", "4"])
def test_an_award_drawn_up_before_an_amendment_cannot_cover_more_than_the_line(
    lifecycle_db, quantity
):
    """The other order: line 1 is 4 at 30, 2 are awarded and nobody prices the other 2. Lowered to
    3 it has 1 left, so an award that returns 2 is refused; at 4 it is accepted.
    Plant: drop the check in `settle`."""
    db, _ = lifecycle_db
    row, main, (first, second, third) = bought(db, ("30", "4"), ("20", "1"), ("50", "1"))
    rfq, [a, _] = rfq_for(db, state(db, row.id), first, "2", prices=("30", "35"))
    approved_award(db, rfq, a, "2")
    now = state(db, row.id)
    rfq, [b, _] = rfq_over(
        db, [entry(now, second, "1"), entry(now, first, "2")], prices=("20", "25")
    )
    if quantity != "4":  # 4 is what it already asks for
        amend(db, row, (first, "30", quantity), (second, "20", "1"), (third, "50", "1"))
    before = held(db)
    assert before == Decimal(quantity) * 30 + 70
    prepare(db, rfq, pick(db, rfq, b, "1"))
    award = submit(db, rfq)
    if quantity == "4":
        decide_award(db, award.id)
        assert held(db) == 130  # 60 and 20 and 50: the unpriced 60 went back
    else:
        with pytest.raises(ProblemError) as refused:
            decide_award(db, award.id)
        assert refused.value.checks["problem"] == "over_awarded_quantity"
        assert held(db) == before
    assert held(db) + main_holds(db, main) == 200 and drift(db) == []


def test_an_award_approved_while_the_amendment_waits_stops_its_approval(lifecycle_db):
    """Plant: drop the check at approval."""
    db, _ = lifecycle_db
    row, main, (first, second) = bought(db, ("30", "4"), ("50", "1"))
    rfq, [a, _] = rfq_for(db, state(db, row.id), first, "3", prices=("30", "35"))
    prepare(db, rfq, pick(db, rfq, a, "3"))
    award = submit(db, rfq)  # an award cannot be submitted once the amendment waits
    pending = submit_amendment(db, row, (first, "30", "2"), (second, "50", "1"))
    # both are approved at once, the award first in the queue for the balance
    assert in_turn(
        db, main.id, lambda mine: decide_award(mine, award.id), lambda mine: approve(mine, row)
    ) == ["done", "awards_exceed_line"]
    before = sql(db, "SELECT count(*) FROM ledger_entry")
    with pytest.raises(ProblemError) as refused:
        approve(db, row)
    assert refused.value.code is ErrorCode.CONFLICT
    assert sql(db, "SELECT count(*) FROM ledger_entry") == before
    assert held(db) == 170 and drift(db) == []

    current = state(db, row.id)
    instance = get_instance(db[0], Scope(db[1]), current.approval.instance_id)
    decide(
        db[0],
        Scope(db[1]),
        task_id=instance.tasks[-1].id,
        actor_id=reviewer(db),
        body=DecisionWrite(
            outcome="return", comment="Awarded since", document_version=current.version
        ),
    )
    query = "SELECT status FROM requisition_revision WHERE id=%s"
    assert sql(db, query, (pending,)) == [("returned",)]
    assert held(db) == 170 and main_holds(db, main) == 30 and drift(db) == []


def test_a_line_nobody_priced_that_changes_while_the_award_waits_is_released_in_full(lifecycle_db):
    """The amendment to 150 is first in the queue for the balance; the award then cancels the line
    and must release 150, not the 100 it read before. Plant: drop the second `_slices` read."""
    db, _ = lifecycle_db
    row, main, (first, second, third) = bought(
        db, ("50", "1"), ("100", "1"), ("10", "1"), funds="300"
    )  # line 3 stays open, so the requisition can still be amended
    now = state(db, row.id)
    rfq, [a, _] = rfq_over(
        db, [entry(now, first, "1"), entry(now, second, "1")], prices=("40", "45")
    )
    prepare(db, rfq, pick(db, rfq, a, "1"))
    award = submit(db, rfq)
    submit_amendment(db, row, (first, "50", "1"), (second, "150", "1"), (third, "10", "1"))
    assert in_turn(
        db, main.id, lambda mine: approve(mine, row), lambda mine: decide_award(mine, award.id)
    ) == ["done", "done"]
    assert held(db) == 50 and main_holds(db, main) == 250 and drift(db) == []
