"""Project values on a new purchase order, and carried across a change order (E16-S04)."""

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import FieldFilter
from flo.modules.customfields.service import find_documents
from flo.modules.purchasing.schemas import PoChangeAdd, PoChangeLineEdit, PoCreate, PoLineIn
from flo.modules.requisitions.lines import LineService
from flo.modules.requisitions.schemas import LineCreate
from flo.modules.sourcing.awards import AwardLineIn
from flo.modules.sourcing.schemas import BidLineIn, RfqContentPatch
from tests.purchasing.test_changes import (
    changes,
    decide_change,
    open_change,
    publish_change,
    submit,
)
from tests.purchasing.test_issue import approve, run
from tests.purchasing.test_purchase_orders import address, create, pos, ready
from tests.requisitions.test_approval_effects import approve as approve_requisition
from tests.requisitions.test_approval_effects import fund, state
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import project, unit
from tests.requisitions.test_lifecycle import command
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import BODY
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.requisitions.test_propagation import audits, define, fields, pair, put, retire, stored
from tests.requisitions.test_submission_check import change, complete
from tests.sourcing.test_award import decide_award, prepare, publish_workflow
from tests.sourcing.test_award import submit as award_submit
from tests.sourcing.test_bids import evidence, key
from tests.sourcing.test_comparison import deadline_ago
from tests.sourcing.test_rfq import draft_rfq, entry, sql
from tests.sourcing.test_rfq_content import invite, vendor
from tests.sourcing.test_rfq_lifecycle import life


def source_project(db, po):
    return sql(db, "SELECT project_id FROM requisition WHERE id=%s", (po.requisition_id,))[0][0]


def test_a_new_order_takes_the_requisitions_project_never_the_sub_project(lifecycle_db):
    db, _ = lifecycle_db
    rfq, _, a, _, award_id, _ = ready(db)
    requisition_id, parent = sql(
        db, "SELECT r.id, r.project_id FROM requisition r JOIN rfq_line l ON l.requisition_id=r.id"
    )[0]
    sub = sql(db, "SELECT id FROM project WHERE generated_by_requisition_id=%s", (requisition_id,))[
        0
    ][0]
    pair(db, "code", "purchase_order")
    money = define(db, "cap", field_type="money", validation={"currency": "EUR"})
    # the target has no fixed currency, so it takes the order's (USD): never converted
    free = define(db, "free", field_type="money", validation={"currency": "EUR"})
    define(db, "cap", "purchase_order", "money", propagate_from=money.id)
    define(db, "free", "purchase_order", "money", propagate_from=free.id)
    put(db, parent, {"code": "PARENT", "cap": {"amount": "1.00", "currency": "EUR"}})
    put(db, sub, {"code": "SUB"})
    po = create(db, rfq, a, award_id, "4")
    assert stored(db, po.id, "purchase_order") == {"code": "PARENT"}
    [after] = audits(db, "custom_field.propagated", po.id)
    assert after["applied"] == ["code"]
    assert after["skipped"] == [{"key": "cap", "problem": "currency_mismatch"}]
    assert after["project_id"] == str(parent)


def three_lines(db):
    """An approved award of a three-line requisition to one vendor: ids in line order."""
    publish_workflow(db)
    p = project(db, unit(db, uuid4().hex))
    row, _ = complete(db, p, price="100")
    for _ in range(2):
        version = sql(db, "SELECT version FROM requisition WHERE id=%s", (row.id,))[0][0]
        LineService(db[0], Scope(db[1]), db[3]).write(
            row.id, str(version), body=LineCreate(**(BODY | {"quantity": "1", "unit_price": "100"}))
        )
    change(db, "project", p.id, "status='active'")
    sql(db, "UPDATE project_balance SET allocated=0 WHERE project_id=%s RETURNING 1", (p.id,))
    fund(db, p, "3000")
    command(db, row)
    approve_requisition(db, row)
    lines = [
        r[0]
        for r in sql(
            db,
            "SELECT id FROM requisition_line WHERE requisition_id=%s ORDER BY line_no",
            (row.id,),
        )
    ]
    current = state(db, row.id)
    rfq = draft_rfq(db, *[entry(current, line, "1") for line in lines])
    life(db).update_content(
        rfq.id,
        RfqContentPatch(
            specifications="Spec",
            delivery_location="Dock",
            delivery_terms="DAP",
            terms="Net 30",
            deadline_at=datetime.now(UTC) + timedelta(days=3),
        ),
        str(rfq.edit_revision),
    )
    invite(db, rfq, vendor(db, "A"))
    with correlation_context("publish"):
        rfq = life(db).publish(rfq.id)
    vendor_id = rfq.invitees[0].vendor_id
    rfq_lines = [
        r[0] for r in sql(db, "SELECT id FROM rfq_line WHERE rfq_id=%s ORDER BY line_no", (rfq.id,))
    ]
    bid = key(db, rfq, vendor_id, "USD")
    from tests.sourcing.test_bids import edit
    from tests.sourcing.test_bids import submit as bid_submit

    bid = edit(
        db,
        rfq,
        bid,
        lines=[BidLineIn(rfq_line_id=x, quoted=True, unit_price="80", tax="0") for x in rfq_lines],
        freight="0",
        evidence_attachment_id=evidence(db, bid.id),
    )
    bid_submit(db, rfq, bid)
    deadline_ago(db, rfq, 1)
    sql(db, "UPDATE rfq SET status='under_evaluation' WHERE id=%s RETURNING 1", (rfq.id,))
    prepare(
        db, rfq, *[AwardLineIn(rfq_line_id=x, vendor_id=vendor_id, quantity="1") for x in rfq_lines]
    )
    award = award_submit(db, rfq)
    decide_award(db, award.id)
    unit_id = sql(db, "SELECT unit_id FROM rfq WHERE id=%s", (rfq.id,))[0][0]
    address(db, unit_id)
    award_id = sql(db, "SELECT id FROM award WHERE rfq_id=%s", (rfq.id,))[0][0]
    return award_id, vendor_id, rfq_lines


def test_a_change_order_carries_the_header_and_kept_line_maps(lifecycle_db):
    db, _ = lifecycle_db
    award_id, vendor_id, rfq_lines = three_lines(db)
    with correlation_context("po"):
        po = pos(db).create(
            PoCreate(
                award_id=award_id,
                vendor_id=vendor_id,
                lines=[PoLineIn(rfq_line_id=x, quantity="1") for x in rfq_lines[:2]],
            ),
            True,
        )
    head = define(db, "head", "purchase_order", searchable=True)
    closed = define(db, "closed", "purchase_order")
    note = define(db, "note", "purchase_order_line")
    put(db, po.id, {"head": "H-1", "closed": "old"}, "purchase_order")
    put(db, po.id, {"note": "one"}, "purchase_order_line", 1)
    put(db, po.id, {"note": "two"}, "purchase_order_line", 2)
    retire(db, closed)
    approve(db, po)
    run(db, po)
    po = pos(db).get(po.id)

    def counts():
        return [fields(db).get(d.id).values_count for d in (head, closed, note)]

    def check(new_id, lines):
        assert stored(db, new_id, "purchase_order") == {"head": "H-1", "closed": "old"}
        for line_no in (1, 2, 3):
            assert stored(db, new_id, "purchase_order_line", line_no) == lines.get(line_no, {})

    assert counts() == [1, 1, 2]
    dated = open_change(db, po, needed_by=date(2030, 1, 5))
    first = changes(db).apply(po.id, 1, f'"{dated.version}"').result_po_id
    check(first, {1: {"note": "one"}, 2: {"note": "two"}})
    assert counts() == [2, 2, 4]
    publish_change(db)
    material = submit(
        db,
        open_change(
            db,
            pos(db).get(first),
            lines=[PoChangeLineEdit(line_no=2, remove=True)],
            add=[PoChangeAdd(rfq_line_id=rfq_lines[2], quantity="1")],
        ),
    )
    assert material.material
    decide_change(db, material)
    second = sql(db, "SELECT id FROM purchase_order WHERE supersedes_id=%s", (first,))[0][0]
    check(second, {1: {"note": "one"}})
    assert stored(db, first, "purchase_order_line", 2) == {"note": "two"}
    assert counts() == [3, 3, 5]
    found = find_documents(
        db[0], Scope(db[1]), "purchase_order", [FieldFilter(key="head", eq="H-1")]
    )
    assert {k.document_id for k in found} == {po.id, first, second}
    assert len(audits(db, "custom_field.values_copied", first)) == 3  # header and two lines
    assert len(audits(db, "custom_field.values_copied", second)) == 2
    assert stored(db, po.id, "purchase_order") == {"head": "H-1", "closed": "old"}
