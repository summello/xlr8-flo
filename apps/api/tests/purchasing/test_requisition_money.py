"""What a requisition holds across amendments, awards, orders and actuals (E30-S11 P1 to P6)."""

import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
from datetime import date
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.kernel.errors import ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.actuals import reverse_manual_actual
from flo.modules.budget.schemas import ManualActualReverse
from flo.modules.budget.service import lock_balance
from flo.modules.purchasing.cancel import cancel
from flo.modules.purchasing.schemas import PoCancelCreate
from flo.modules.purchasing.service import order_cancelled
from flo.modules.requisitions import amendments, sourcing
from flo.modules.requisitions.schemas import (
    AmendmentPut,
    AmendmentSubmit,
    LineCreate,
    ReplacementLine,
    RequisitionTransitionCreate,
)
from flo.modules.requisitions.service import transition
from flo.modules.sourcing.schemas import ReasonBody
from tests.budget.test_manual_actuals import direct
from tests.budget.test_manual_actuals import no_request as no_request  # noqa: F401
from tests.purchasing.test_cancel import cancel_po, clean, remaining, reservation
from tests.purchasing.test_changes import (
    decide_change,
    issued,
    line,
    open_change,
    publish_change,
)
from tests.purchasing.test_changes import submit as submit_change
from tests.purchasing.test_issue import approve as approve_po
from tests.purchasing.test_issue import run as issue_po
from tests.purchasing.test_issue import totals
from tests.purchasing.test_purchase_orders import address, create, pos
from tests.requisitions.test_amendments import approved, opened, propose
from tests.requisitions.test_approval_effects import approve, drift, fund, state
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import connection_url, project, unit
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import command, sql
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import BODY
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.requisitions.test_lines import service as lines
from tests.requisitions.test_submission_check import complete
from tests.sourcing.test_award import (
    awards,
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


def other(db):
    """The fixture tuple on a second connection."""
    return (psycopg.connect(connection_url(db[0]), autocommit=True), *db[1:])


def wait_blocked(db, count):
    """Until `count` backends of this database wait for a lock."""
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        [(blocked,)] = sql(
            db,
            "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
            "AND wait_event_type='Lock'",
        )
        if blocked >= count:
            return
        time.sleep(0.02)
    raise AssertionError(f"{count} blocked backends never appeared")


@contextmanager
def held_balance(db, project_id):
    """The project's balance row locked by a third party until the block ends."""
    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
        tenant_transaction(conn, Scope(db[1])),
    ):
        lock_balance(conn, Scope(db[1]), project_id)
        yield


def in_turn(db, project_id, *jobs):
    """Start each job on its own connection while the balance is held, so they queue in order."""

    def run(job):
        mine = other(db)
        with mine[0], correlation_context("race"):
            try:
                job(mine)
                return "done"
            except ProblemError as exc:
                return exc.checks["problem"]

    with ThreadPoolExecutor(len(jobs)) as pool:
        with held_balance(db, project_id):
            futures = []
            for n, job in enumerate(jobs, 1):
                futures.append(pool.submit(run, job))
                wait_blocked(db, n)
        return [f.result(timeout=30) for f in futures]


def row_entry(db, id):
    return sql(db, "SELECT reservation_entry_id FROM requisition WHERE id=%s", (id,))[0][0]


def sub_of(db):
    return sql(db, "SELECT id FROM project WHERE generated_by_requisition_id IS NOT NULL")[0][0]


# -- P1: one lock order --------------------------------------------------------------------


def test_an_amendment_increase_and_a_stop_take_the_balances_in_one_order(lifecycle_db):
    """Plant: the sub-project's balance first. The stop then holds the main project's and waits
    for the sub-project's, the amendment the reverse."""
    db, _ = lifecycle_db
    for _ in range(20):
        main, row = approved(db)
        [(sub,)] = sql(db, "SELECT id FROM project WHERE generated_by_requisition_id=%s", (row.id,))
        if main.id < sub:
            break
    assert main.id < sub
    draft = opened(db, row)
    draft = propose(db, row, draft.revision_no, draft.version, price="100")
    version = str(state(db, row.id).version)

    def stop(mine):
        transition(
            mine[0],
            Scope(db[1]),
            row.id,
            RequisitionTransitionCreate(to="cancelled", reason="Project was cancelled today"),
            version,
            db[3],
            lambda permission: True,
        )

    def increase(mine):
        amendments.submit(
            mine[0],
            Scope(db[1]),
            row.id,
            draft.revision_no,
            AmendmentSubmit(),
            str(draft.version),
            db[3],
        )

    stopped, amended = in_turn(db, main.id, stop, increase)
    assert stopped == "done" and amended != "done"  # refused, not deadlocked
    assert state(db, row.id).status == "cancelled"
    assert drift(db) == []


# -- P2: the award reads the reservation it locked -------------------------------------------


def test_an_award_waiting_on_a_re_reservation_uses_the_new_one(lifecycle_db):
    """Plant: drop the second read. The award then sees the replaced reservation: nothing left."""
    db, _ = lifecycle_db
    publish_workflow(db)
    row, line_id = requisition_in(db, unit(db, "SRC"), "1000", "10")
    first, [a, _] = rfq_for(db, row, line_id, "5", prices=("90", "99"))
    second, [c, _] = rfq_for(db, state(db, row.id), line_id, "5", prices=("90", "99"))
    award = approved_award(db, first, a, "5")
    address(db, sql(db, "SELECT unit_id FROM rfq WHERE id=%s", (first.id,))[0][0])
    po = create(db, first, a, award.id, "5")
    approve_po(db, po)
    issue_po(db, po)
    publish_change(db)
    change = submit_change(db, open_change(db, pos(db).get(po.id), lines=[line(unit_price="80")]))
    prepare(db, second, pick(db, second, c, "5"))
    waiting = submit(db, second)
    before = reservation(db)

    mine = other(db)
    with mine[0], ThreadPoolExecutor(1) as pool:
        with tenant_transaction(db[0], Scope(db[1])):
            decide_change(db, change)  # 450 to 400: 50 is reserved again, not yet committed
            future = pool.submit(decide_award, mine, waiting.id)
            with psycopg.connect(connection_url(db[0]), autocommit=True) as watch:
                wait_blocked((watch, *db[1:]), 1)
        future.result(timeout=30)
    assert sql(db, "SELECT status FROM award WHERE id=%s", (waiting.id,)) == [("approved",)]
    assert reservation(db) == before + 50 - 50  # 50 back from the order, 50 saved by the award
    assert drift(db) == []


@pytest.mark.parametrize("moves", [1, 2])
def test_funding_that_moves_while_an_award_waits_is_read_again_once(
    lifecycle_db, monkeypatch, moves
):
    """The reservation turns up on another project after the locks are taken: they are given back
    and taken once more, on the new project; a second move refuses. Plant: take the first read."""
    db, _ = lifecycle_db
    row, _ = requisition_in(db, unit(db, "SRC"), "1000", "10")
    [(first,)] = sql(db, "SELECT project_id FROM requisition WHERE id=%s", (row.id,))
    real, reads, locked = sourcing.reservation_remaining, [], []
    homes = [real(db[0], Scope(db[1]), row_entry(db, row.id)).project_id, uuid4(), uuid4()]

    def moving(conn, scope, entry_id):
        # two reads an attempt: before the locks and under them
        reads.append(1)
        home = homes[min((len(reads)) // 2, moves)]
        return replace(real(conn, scope, entry_id), project_id=home)

    monkeypatch.setattr(sourcing, "reservation_remaining", moving)
    monkeypatch.setattr(sourcing, "lock_balance", lambda conn, scope, id: locked.append(id))
    with tenant_transaction(db[0], Scope(db[1])):
        if moves == 1:
            funds = sourcing.award_funding(db[0], Scope(db[1]), [row.id], lock=True)
            assert funds == {row.id: 1000}
        else:
            with pytest.raises(ProblemError) as error:
                sourcing.award_funding(db[0], Scope(db[1]), [row.id], lock=True)
            assert error.value.checks["problem"] == "stale_version"
    assert set(locked[:2]) == {first, homes[0]} and set(locked[2:]) == {first, homes[1]}


# -- P3: an amendment does not hold award savings again --------------------------------------


def bought(db, *prices, funds="200"):
    """An approved requisition with one line per (price, quantity); returns it, its main project
    and its line ids."""
    publish_workflow(db)
    main = project(db, unit(db, "SRC"))
    row, _ = complete(db, main, price=prices[0][0], quantity=prices[0][1])
    for price, quantity in prices[1:]:
        lines(db).write(
            row.id,
            str(state(db, row.id).version),
            body=LineCreate(**(BODY | {"quantity": quantity, "unit_price": price})),
        )
    sql(db, "UPDATE project_balance SET allocated=0 WHERE project_id=%s RETURNING 1", (main.id,))
    fund(db, main, funds)
    command(db, row)
    approve(db, row)
    return row, main, [r.id for r in lines(db).list_lines(row.id).rows]


def submit_amendment(db, row, *changed):
    """Amend the lines to (line id, price, quantity); returns the revision that waits for approval,
    or None when it applied at once."""
    draft = opened(db, state(db, row.id))
    draft = amendments.put(
        db[0],
        Scope(db[1]),
        row.id,
        draft.revision_no,
        AmendmentPut(
            lines=[
                ReplacementLine(line_id=i, **(BODY | {"quantity": q, "unit_price": p}))
                for i, p, q in changed
            ]
        ),
        str(draft.version),
        db[3],
    )
    amendments.submit(
        db[0],
        Scope(db[1]),
        row.id,
        draft.revision_no,
        AmendmentSubmit(),
        str(draft.version),
        db[3],
    )
    query = "SELECT pending_amendment_id FROM requisition WHERE id=%s"
    return sql(db, query, (row.id,))[0][0]


def amend(db, row, *changed, needs_approval=True):
    """`submit_amendment`, approved when it needs that."""
    pending = submit_amendment(db, row, *changed)
    assert (pending is not None) == needs_approval
    if needs_approval:
        approve(db, row)


def main_holds(db, main):
    """What the main project still has to give, after what it moved to the requisition."""
    query = "SELECT allocated-reserved FROM project_balance WHERE project_id=%s"
    return sql(db, query, (main.id,))[0][0]


def supersede(db, rfq):
    with correlation_context("supersede"):
        awards(db).supersede(rfq.id, ReasonBody(reason="Redo"))


@pytest.mark.parametrize(
    ("awarded_line", "other_line", "held"),
    [
        ("50", "55", 95),  # 40 awarded and 55 to buy, not 105
        ("40", "40", 80),  # the 10 the award returned is not given back twice
        ("40", "50", 90),  # the same total, and still 10 more to hold
        ("30", "40", 80),  # below its award: 40 is awarded all the same
        ("60", "40", 80),  # nothing of that line is left to buy
    ],
)
def test_an_amendment_after_an_award_moves_only_what_is_still_to_buy(
    lifecycle_db, awarded_line, other_line, held
):
    """90 reserved, the 50 line awarded at 40, 80 held. Plant: move the estimate's change."""
    db, _ = lifecycle_db
    row, main, (fifty, forty) = bought(db, ("50", "1"), ("40", "1"))
    rfq, [a, _] = rfq_for(db, state(db, row.id), fifty, "1", prices=("40", "45"))
    approved_award(db, rfq, a, "1")
    assert reservation(db) == 80  # 90 less the 10 the award saved
    amend(db, row, (fifty, awarded_line, "1"), (forty, other_line, "1"))
    assert reservation(db) == held
    assert main_holds(db, main) == 200 - held
    assert drift(db) == []

    # the award is undone: the whole requisition is to buy again, at today's figures
    supersede(db, rfq)
    whole = Decimal(awarded_line) + Decimal(other_line)
    assert reservation(db) == whole and main_holds(db, main) == 200 - whole
    assert drift(db) == []


def test_an_amendment_of_a_partly_awarded_line_follows_the_part_still_to_buy(lifecycle_db):
    db, _ = lifecycle_db
    row, main, (line_id,) = bought(db, ("50", "2"))
    first, [a, _] = rfq_for(db, state(db, row.id), line_id, "1", prices=("45", "49"))
    approved_award(db, first, a, "1")
    assert reservation(db) == 95  # 45 and 50
    amend(db, row, (line_id, "60", "2"))
    assert reservation(db) == 105  # 45 and 60
    second, [b, _] = rfq_for(db, state(db, row.id), line_id, "1", prices=("60", "70"))
    approved_award(db, second, b, "1")  # the whole new price can be spent
    assert reservation(db) == 105
    supersede(db, first)
    assert reservation(db) == 120 and main_holds(db, main) == 80
    assert drift(db) == []


# -- P4: the last order gives everything back --------------------------------------------------


def test_cancelling_the_last_order_frees_what_a_price_cut_reserved_again(lifecycle_db):
    db, _ = lifecycle_db
    po, _ = issued(db, qty="10")
    publish_change(db)
    decide_change(db, submit_change(db, open_change(db, po, lines=[line(unit_price="72")])))
    assert reservation(db) == 180  # 900 cut to 720
    [(current,)] = sql(db, "SELECT id FROM purchase_order WHERE status='issued'")
    cancel_po(db, pos(db).get(current), flag=True)
    assert reservation(db) == 0 and totals(db) == (0, 0)
    assert sql(db, "SELECT status FROM requisition") == [("completed",)]
    clean(db)


# -- P5: split RFQs round once -----------------------------------------------------------------


@pytest.mark.parametrize("order", [(0, 1), (1, 0), (0, 1, 2), (2, 0, 1)])
def test_split_rfqs_of_a_line_add_up_to_its_amount_in_any_order(lifecycle_db, order):
    """Plant: round each share alone. Two halves of 1.01 are then 0.51 each, three thirds 0.34."""
    db, _ = lifecycle_db
    publish_workflow(db)
    row, line_id = requisition_in(db, unit(db, "SRC"), "1.01", str(len(order)))
    rfqs = []
    for _ in order:
        rfqs.append(rfq_for(db, state(db, row.id), line_id, "1", prices=("0.20", "0.25")))
    scopes = Decimal(0)
    for n in order:
        rfq, [a, _] = rfqs[n]
        approved_award(db, rfq, a, "1")
    for rfq, _ in rfqs:  # an approved award keeps the figures it was approved with
        [check] = awards(db).read(rfq.id).checks
        scopes += Decimal(check.scope)
    assert scopes == Decimal("1.01")
    assert reservation(db) == Decimal("0.20") * len(order)  # exactly what was awarded
    assert drift(db) == []


def test_an_amendment_between_two_awarded_lines_moves_nothing_until_one_is_undone(lifecycle_db):
    """Nothing is left to buy on either, so it applies at once. Plant: leave the shares as they
    were; undoing the first award then holds 50 for a line of 40."""
    db, _ = lifecycle_db
    row, main, (a, b, c) = bought(db, ("50", "1"), ("40", "1"), ("10", "1"))
    first, [v, _] = rfq_for(db, state(db, row.id), a, "1", prices=("38", "45"))
    approved_award(db, first, v, "1")
    second, [w, _] = rfq_for(db, state(db, row.id), b, "1", prices=("35", "39"))
    approved_award(db, second, w, "1")
    assert reservation(db) == 83  # 38, 35 and 10
    amend(db, row, (a, "40", "1"), (b, "50", "1"), (c, "10", "1"), needs_approval=False)
    assert reservation(db) == 83
    supersede(db, first)
    assert reservation(db) == 85 and main_holds(db, main) == 115  # 40, 35 and 10
    supersede(db, second)
    assert reservation(db) == 100 and drift(db) == []


@pytest.mark.parametrize("price", ["0.20", None])
@pytest.mark.parametrize("again", [0, 1, 2])
def test_an_award_undone_and_approved_again_still_adds_up(lifecycle_db, again, price):
    """1.01 over three RFQs, awarded at 0.20 or priced by nobody. Plant: share by quantity alone;
    the redone middle award then asks for 0.34 where 0.33 is left, and is refused."""
    db, _ = lifecycle_db
    publish_workflow(db)
    bu = unit(db, "SRC")
    row, line_id = requisition_in(db, bu, "1.01", "3")
    rfqs = []
    for _ in range(3):
        mine = entry(state(db, row.id), line_id, "1")
        if price:
            rfq, vendors = rfq_for(db, state(db, row.id), line_id, "1", prices=(price, "0.25"))
            rfqs.append((rfq, vendors[0], "1"))
        else:
            other_row, other_line = requisition_in(db, bu, "1000", "10")
            rfq, vendors = rfq_over(db, [entry(other_row, other_line, "10"), mine])
            rfqs.append((rfq, vendors[0], "10"))

    def held():
        return Decimal(state(db, row.id).reservation.remaining)

    def shares():
        return sql(
            db, "SELECT sum(share) FROM award_settlement WHERE requisition_line_id=%s", (line_id,)
        )[0][0]  # noqa: E501

    for rfq, vendor, quantity in rfqs:
        approved_award(db, rfq, vendor, quantity)
    spent_on_it = Decimal(price or 0) * 3
    assert (held(), shares()) == (spent_on_it, Decimal("1.01"))
    rfq, vendor, quantity = rfqs[again]
    supersede(db, rfq)
    assert shares() in (Decimal("0.67"), Decimal("0.68"))
    assert held() == Decimal(price or 0) * 2 + Decimal("1.01") - shares()
    approved_award(db, rfq, vendor, quantity)
    assert (held(), shares()) == (spent_on_it, Decimal("1.01"))
    assert drift(db) == []


@pytest.mark.parametrize("unpriced_first", [True, False])
def test_an_unpriced_share_and_an_awarded_share_round_once_together(lifecycle_db, unpriced_first):
    db, _ = lifecycle_db
    publish_workflow(db)
    bu = unit(db, "SRC")
    priced, priced_line = requisition_in(db, bu, "1000", "10")
    row, line_id = requisition_in(db, bu, "1.01", "2")
    unpriced, [a, _] = rfq_over(
        db, [entry(priced, priced_line, "10"), entry(state(db, row.id), line_id, "1")]
    )
    awarded, [b, _] = rfq_for(db, state(db, row.id), line_id, "1", prices=("0.20", "0.25"))
    steps = [lambda: approved_award(db, unpriced, a), lambda: approved_award(db, awarded, b, "1")]
    for step in steps if unpriced_first else reversed(steps):
        step()
    checks = {c.requisition: c for c in awards(db).read(unpriced.id).checks}
    [other_check] = awards(db).read(awarded.id).checks
    assert Decimal(checks[row.number].unpriced) + Decimal(other_check.scope) == Decimal("1.01")
    assert state(db, row.id).reservation.remaining == "0.2000"
    assert drift(db) == []


# -- P6: reversing an actual whose order is cancelled --------------------------------------------


def spent(db, po, amount="40"):
    """A manual actual that consumed part of the order's commitment; returns its id."""
    [(entry_id, project_id)] = sql(
        db, "SELECT id, project_id FROM ledger_entry WHERE entry_type='commitment'"
    )
    with correlation_context("spend"):
        made = direct(
            db[0],
            db,
            type("P", (), {"id": project_id}),
            uuid4().hex,
            amount=amount,
            effective_date=date.today().isoformat(),
            commitment_entry_id=entry_id,
        )
    assert made.status == "posted"
    return made.id


def reverse(db, id: UUID, connection=None):
    conn, scope = connection or db[0], Scope(db[1])
    with correlation_context("reverse"):
        return reverse_manual_actual(
            conn,
            scope,
            id,
            ManualActualReverse(effective_date=date.today(), reason="Invoice was a duplicate"),
            db[3],
            lambda kind, source: order_cancelled(conn, scope, kind, source),
        )


def standing(db):
    return sql(db, "SELECT sum(committed), sum(actual), sum(available) FROM project_balance")[0]


@pytest.mark.parametrize("revised", [False, True])
def test_reversing_an_actual_of_a_cancelled_order_frees_the_amount(
    lifecycle_db,
    no_request,
    revised,  # noqa: F811
):
    """Plant: restore the commitment anyway. 40 is then committed to an order that is gone."""
    db, _ = lifecycle_db
    po, _ = issued(db)
    if revised:  # the commitment names the first revision; the current one is what counts
        publish_change(db)
        decide_change(db, submit_change(db, open_change(db, po, lines=[line(unit_price="89")])))
        [(current,)] = sql(db, "SELECT id FROM purchase_order WHERE status='issued'")
        po = pos(db).get(current)
    id = spent(db, po)
    cancel_po(db, po)
    committed, actual, available = standing(db)
    assert (committed, actual) == (0, 40)
    reverse(db, id)
    assert standing(db) == (0, 0, available + 40)
    [(after,)] = sql(db, "SELECT after FROM audit_log WHERE action='manual_actual.reverse'")
    assert after["order_cancelled"] is True and after["restored_release_entry_id"] is None
    assert (
        sql(db, "SELECT 1 FROM ledger_entry WHERE idempotency_key=%s", (f"ma:{id}:restore",)) == []
    )
    clean(db)


def test_reversing_an_actual_of_a_live_order_restores_its_commitment(
    lifecycle_db,
    no_request,  # noqa: F811
):
    db, _ = lifecycle_db
    po, _ = issued(db)
    before = standing(db)
    id = spent(db, po)
    reverse(db, id)
    assert standing(db) == before and before[0] == 360
    clean(db)


@pytest.mark.parametrize("cancel_first", [True, False])
def test_a_cancellation_and_a_reversal_at_once_leave_nothing_committed(
    lifecycle_db,
    no_request,
    cancel_first,  # noqa: F811
):
    db, _ = lifecycle_db
    po, _ = issued(db)
    id = spent(db, po)
    [(version,)] = sql(db, "SELECT version FROM purchase_order WHERE id=%s", (po.id,))

    def cancels(mine):
        body = PoCancelCreate(reason="vendor withdrew")
        cancel(mine[0], Scope(db[1]), po.id, db[3], f'"{version}"', body)

    def reverses(mine):
        reverse(mine, id)

    jobs = [cancels, reverses] if cancel_first else [reverses, cancels]
    assert in_turn(db, sub_of(db), *jobs) == ["done", "done"]
    assert remaining(db) == 0 and standing(db)[:2] == (0, 0)
    clean(db)
