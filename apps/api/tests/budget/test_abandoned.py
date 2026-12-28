"""An abandoned project, and everything under it, leaves every total (E30-S11 P7, D-75)."""

from decimal import Decimal

import pytest

from flo.kernel.tenancy.context import Scope
from flo.modules.budget.aggregate import aggregate_balance
from flo.modules.budget.service import budget_summary, ledger_watermark
from flo.modules.reporting import drill
from tests.reporting.test_summaries import ALL, active, amounts, live, post, refresh, totals
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import sql


def allocated(found):
    return {t.currency: Decimal(t.allocated) for t in found}


@pytest.mark.parametrize("gone", ["root", "sub", "above"])
def test_an_abandoned_project_and_all_under_it_move_to_the_abandoned_line(header_db, gone):
    """root: a project of its own; sub: under an active one; above: active, its parent abandoned.
    Plants: the Project Request condition back, or only the project's own status."""
    db, scope = header_db, Scope(header_db[1])
    bu = unit(db)
    keep = active(db, bu)
    parent = active(db, bu)
    child = active(db, bu, parent=parent)
    post(db, keep, amount="1000")
    post(db, child if gone != "root" else parent, amount="100")
    post(db, child if gone != "root" else parent, "reservation", "30")
    assert refresh(db) == "refreshed"
    key = ledger_watermark(db[0], scope)

    ended = child if gone == "sub" else parent
    sql(db, "UPDATE project SET status='abandoned' WHERE id=%s RETURNING 1", (ended.id,))

    found = budget_summary(db[0], scope, granted=ALL)
    assert allocated(found.totals) == {"USD": 1000}
    [line] = found.abandoned
    assert (Decimal(line.allocated), Decimal(line.reserved)) == (100, 30)
    assert ledger_watermark(db[0], scope) != key  # so the summaries rebuild
    assert refresh(db) == "refreshed"
    assert amounts(totals(db)) == live(db)
    top = drill.organization(db[0], scope, None, 50, granted=ALL)
    assert allocated(top.totals) == {"USD": 1000}
    # opened itself, an abandoned project still shows its own figures
    [own] = aggregate_balance(db[0], scope, ended.id, granted=ALL).totals
    assert Decimal(own.own.allocated) == (100 if gone != "above" else 0)
    if gone == "sub":
        [above] = aggregate_balance(db[0], scope, parent.id, granted=ALL).totals
        assert Decimal(above.descendants.allocated) == 0


def test_an_abandoned_project_with_no_money_is_not_a_line(header_db):
    """A cancelled requisition leaves such a sub-project behind every time (planner decision 29)."""
    db, scope = header_db, Scope(header_db[1])
    empty = active(db, unit(db))
    sql(db, "UPDATE project SET status='abandoned' WHERE id=%s RETURNING 1", (empty.id,))
    assert budget_summary(db[0], scope, granted=ALL).abandoned == []
