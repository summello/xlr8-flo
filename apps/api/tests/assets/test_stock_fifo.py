"""FIFO assignment, returns and lineage."""

import itertools
import random
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets import stock as stock_module
from flo.modules.assets.schemas import (
    AssignmentCreate,
    DisposalCreate,
    ReceiptCreate,
    ReturnCreate,
    TransferCreate,
)
from flo.modules.assets.service import StockService
from tests.assets.test_stock import call, item, moved, on_hand, rows, run
from tests.assets.test_warehouses import ALL, bu, seed
from tests.isolation.test_real_sessions import client, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import project
from tests.vendors.test_vendors import regrant, unit


@pytest.fixture(autouse=True)
def descending_ids(monkeypatch):
    """New ids sort newest-first, so anything that orders by id instead of age is caught."""
    counter = itertools.count(1)
    monkeypatch.setattr(stock_module, "uuid4", lambda: UUID(int=(1 << 127) - next(counter)))


def service(db):
    return StockService(db[0], Scope(db[1]), db[3])


def receive(db, wid, item_id, quantity, reference=None):
    return service(db).receive(
        wid,
        ReceiptCreate(
            item_id=item_id,
            quantity=Decimal(quantity),
            unit_cost=Decimal("2.5"),
            reason="In",
            reference=reference,
        ),
    )


def assign(db, wid, item_id, quantity, **target):
    return service(db).assign(
        wid,
        AssignmentCreate(
            item_id=item_id,
            quantity=Decimal(quantity),
            reason="Issue",
            **(target or {"location_note": "Site"}),
        ),
    )


def dispose(db, wid, item_id, quantity):
    return service(db).dispose(
        wid, DisposalCreate(item_id=item_id, quantity=Decimal(quantity), reason="Scrap")
    )


def move(db, wid, to, item_id, quantity):
    return service(db).transfer(
        wid,
        TransferCreate(
            item_id=item_id, quantity=Decimal(quantity), to_warehouse_id=to, reason="Move"
        ),
    )


def give_back(db, wid, assignment_id, quantity):
    return service(db).give_back(
        wid,
        ReturnCreate(assignment_id=assignment_id, quantity=Decimal(quantity), reason="Back"),
    )


def origins(read):
    return [(o.origin_receipt_id, o.quantity) for o in read]


def layers(db, wid, item_id):
    """Open quantity per origin, oldest receipt first."""
    return [
        (r[0], r[2])
        for r in rows(
            db,
            "SELECT origin_receipt_id, received_at, sum(quantity_remaining) FROM stock_layer "
            "WHERE warehouse_id=%s AND item_id=%s GROUP BY 1, 2 "
            "HAVING sum(quantity_remaining) > 0 ORDER BY 2",
            wid,
            item_id,
        )
    ]


def received_dates(db, wid):
    return sorted(
        r[0]
        for r in rows(db, "SELECT DISTINCT received_at FROM stock_layer WHERE warehouse_id=%s", wid)
    )


def test_assignment_takes_the_oldest_receipts_first(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    r1 = receive(db, w1.id, bolt, "5", "DN-1")
    r2 = receive(db, w1.id, bolt, "5")
    got = assign(db, w1.id, bolt, "7", custodian_id=db[3])
    assert origins(got.origins) == [(r1.id, 5), (r2.id, 2)]
    assert layers(db, w1.id, bolt) == [(r2.id, 3)]
    assert (got.kind, got.quantity, got.returnable_quantity, got.returned_quantity) == (
        "assignment",
        -7,
        7,
        0,
    )
    assert got.custodian is not None and got.custodian.user_id == db[3]
    trail = service(db).lineage(w1.id, got.id)
    assert [(t.receipt.reference, t.receipt.unit_cost, t.receipt.currency) for t in trail] == [
        ("DN-1", Decimal("2.5"), "USD"),
        (None, Decimal("2.5"), "USD"),
    ]
    assert trail[0].received_at == r1.occurred_at and trail[0].receipt.source_type == "manual"
    with pytest.raises(ProblemError) as missing:
        service(db).lineage(w1.id, uuid4())
    assert missing.value.code == ErrorCode.NOT_FOUND


def test_transfer_keeps_receipt_dates_so_fifo_holds(header_db):
    db = header_db
    plant = unit(db, "BU")
    a, b = seed(db, plant.id, "A"), seed(db, plant.id, "B")
    bolt = item(db, plant.id)
    r1, r2 = receive(db, a.id, bolt, "4"), receive(db, a.id, bolt, "4")
    pair = move(db, a.id, b.id, bolt, "6")
    assert layers(db, b.id, bolt) == [(r1.id, 4), (r2.id, 2)]
    assert layers(db, a.id, bolt) == [(r2.id, 2)]
    for leg, wid in ((pair.out, a.id), (pair.in_, b.id)):
        assert origins(service(db).lineage(wid, leg.id)) == [(r1.id, 4), (r2.id, 2)]
    assert received_dates(db, b.id) == [r1.occurred_at, r2.occurred_at]
    r3 = receive(db, b.id, bolt, "5")
    got = assign(db, b.id, bolt, "5")
    assert origins(got.origins) == [(r1.id, 4), (r2.id, 1)]
    assert layers(db, b.id, bolt) == [(r2.id, 1), (r3.id, 5)]


def test_disposal_consumes_fifo_and_records_lineage(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    r1, r2 = receive(db, w1.id, bolt, "2"), receive(db, w1.id, bolt, "2")
    gone = dispose(db, w1.id, bolt, "3")
    assert origins(service(db).lineage(w1.id, gone.id)) == [(r1.id, 2), (r2.id, 1)]
    assert layers(db, w1.id, bolt) == [(r2.id, 1)]


def test_returns_recreate_newest_origin_first_and_never_exceed(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1, w2 = seed(db, plant.id, "W1"), seed(db, plant.id, "W2")
    bolt = item(db, plant.id)
    r1, r2 = receive(db, w1.id, bolt, "5"), receive(db, w1.id, bolt, "5")
    out = assign(db, w1.id, bolt, "7")

    first = give_back(db, w1.id, out.id, "3")
    assert (first.kind, first.quantity, first.source_type, first.source_id) == (
        "return",
        3,
        "movement",
        out.id,
    )
    assert origins(service(db).lineage(w1.id, first.id)) == [(r1.id, 1), (r2.id, 2)]
    assert layers(db, w1.id, bolt) == [(r1.id, 1), (r2.id, 5)]
    second = give_back(db, w1.id, out.id, "2")
    assert origins(service(db).lineage(w1.id, second.id)) == [(r1.id, 2)]
    with pytest.raises(ProblemError) as over:
        give_back(db, w1.id, out.id, "3")
    assert over.value.checks == {"problem": "return_exceeds_assignment"}
    assert over.value.detail == "Only 2 EA of that assignment are still out."
    assert layers(db, w1.id, bolt) == [(r1.id, 3), (r2.id, 5)]
    assert received_dates(db, w1.id) == [r1.occurred_at, r2.occurred_at]
    listed = service(db).assignments(w1.id, still_open=True).rows
    assert [(a.id, a.returned_quantity, a.returnable_quantity) for a in listed] == [(out.id, 5, 2)]
    for wid, target in ((w2.id, out.id), (w1.id, r1.id)):  # other warehouse; not an assignment
        with pytest.raises(ProblemError) as missing:
            give_back(db, wid, target, "1")
        assert missing.value.code == ErrorCode.NOT_FOUND


def test_assignment_list_filters_and_pages(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt, rope = item(db, plant.id), item(db, plant.id, "Rope")
    receive(db, w1.id, bolt, "9")
    receive(db, w1.id, rope, "9")
    job = project(db, plant)
    one = assign(db, w1.id, bolt, "1", project_id=job.id)
    two = assign(db, w1.id, rope, "2", custodian_id=db[3])
    three = assign(db, w1.id, bolt, "3")
    give_back(db, w1.id, three.id, "3")

    def ids(**filters):
        return [a.id for a in service(db).assignments(w1.id, **filters).rows]

    assert ids() == [three.id, two.id, one.id]
    assert ids(item_id=rope) == [two.id]
    assert ids(project_id=job.id) == [one.id]
    assert ids(custodian_id=db[3]) == [two.id]
    assert ids(still_open=True) == [two.id, one.id]
    assert ids(still_open=False) == [three.id]
    page = service(db).assignments(w1.id, page_size=2)
    rest = service(db).assignments(w1.id, page_size=2, cursor=page.next_cursor)
    assert [a.id for a in page.rows + rest.rows] == [three.id, two.id, one.id]
    assert rest.next_cursor is None


def test_layers_and_movements_equal_the_balance_through_a_random_history(header_db):
    db = header_db
    plant = unit(db, "BU")
    houses = [seed(db, plant.id, "W1").id, seed(db, plant.id, "W2").id]
    items = [item(db, plant.id), item(db, plant.id, "Rope")]
    pick = random.Random(1403)  # noqa: S311 - a reproducible sequence, not a secret
    done: set[str] = set()
    for step in range(30):
        wid, bolt = pick.choice(houses), pick.choice(items)
        have = int(on_hand(db, wid, bolt))
        still_out = service(db).assignments(wid, still_open=True).rows
        op = pick.choice(["receive", "dispose", "transfer", "assign", "return"])
        if op == "return" and still_out:
            target = pick.choice(still_out)
            give_back(db, wid, target.id, pick.randint(1, int(target.returnable_quantity)))
        elif op == "dispose" and have:
            dispose(db, wid, bolt, pick.randint(1, have))
        elif op == "transfer" and have:
            move(db, wid, next(h for h in houses if h != wid), bolt, pick.randint(1, have))
        elif op == "assign" and have:
            assign(db, wid, bolt, pick.randint(1, have))
        else:
            op = "receive"
            receive(db, wid, bolt, pick.randint(1, 9))
        done.add(op)
        for w in houses:
            for i in items:
                total = sum((q for _, q in layers(db, w, i)), Decimal(0))
                assert total == on_hand(db, w, i) == moved(db, w, i), (step, op)
    assert done == {"receive", "dispose", "transfer", "assign", "return"}


def test_validation_over_http_writes_one_audit_row_per_command(header_db):
    db = header_db
    plant = unit(db, "BU")
    child = unit(db, "CHILD", parent=plant.id)
    sibling = unit(db, "SIB")
    w1, dead = seed(db, plant.id, "W1"), seed(db, plant.id, "DEAD")
    bolt = item(db, plant.id)
    mine, beneath, beside = project(db, plant), project(db, child), project(db, sibling)
    receive(db, w1.id, bolt, "10")
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE warehouse SET active=false WHERE id=%s", (dead.id,))
    base = {"item_id": str(bolt), "quantity": "1", "reason": "Issue"}

    def audited(action):
        return rows(db, "SELECT count(*) FROM audit_log WHERE action=%s", action)[0][0]

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def post(data, wid=w1.id, suffix="/assignments"):
                return await call(browser, "POST", wid, suffix, data)

            got = await post(base)
            assert (got.status_code, got.json()["checks"]["problem"]) == (422, "target_required")
            for bad in (beside.id, uuid4()):
                got = await post(base | {"project_id": str(bad)})
                assert got.status_code == 422, got.text
                assert got.json()["errors"][0] == {
                    "field": "project_id",
                    "message": "Choose a project of this warehouse's unit.",
                }
            got = await post(base | {"custodian_id": str(uuid4())})
            assert got.status_code == 422 and got.json()["errors"][0]["field"] == "custodian_id"
            note = base | {"location_note": "Roof"}
            got = await post(note, dead.id)
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "warehouse_inactive")
            got = await post(note | {"quantity": "11"})
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "insufficient_stock")
            assert audited("stock.assignment") == 0
            for target in (mine.id, beneath.id):  # a child unit's project is covered (D-24)
                got = await post(base | {"project_id": str(target)})
                assert got.status_code == 201, got.text
            assert audited("stock.assignment") == 2
            made = got.json()["id"]
            back = {"assignment_id": made, "quantity": "1", "reason": "Unused"}
            returned = await post(back, suffix="/returns")
            assert returned.status_code == 201, returned.text
            assert audited("stock.return") == 1
            lineage = await call(browser, "GET", w1.id, f"/movements/{made}/lineage")
            assert lineage.status_code == 200 and lineage.json()[0]["quantity"] == "1.0000"
            assert lineage.json()[0]["receipt"]["unit_cost"] == "2.5000"
            listed = await call(browser, "GET", w1.id, "/assignments", params={"open": "true"})
            assert [a["project_id"] for a in listed.json()["rows"]] == [str(mine.id)]

    run(scenario)


def test_fifo_routes_follow_the_authorization_convention(header_db):
    db = header_db
    plant = unit(db, "BU")
    elsewhere = unit(db, "ELSE")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    receive(db, w1.id, bolt, "10")
    body = {"item_id": str(bolt), "quantity": "1", "reason": "x", "location_note": "Roof"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def attempt(made):
                back = {"assignment_id": made, "quantity": "1", "reason": "x"}
                return [
                    (await call(browser, "POST", w1.id, "/assignments", body)).status_code,
                    (await call(browser, "POST", w1.id, "/returns", back)).status_code,
                    (await call(browser, "GET", w1.id, "/assignments")).status_code,
                    (await call(browser, "GET", w1.id, f"/movements/{made}/lineage")).status_code,
                ]

            regrant(db, ALL, bu(plant.id))  # warehouse asset user at the unit
            first = await call(browser, "POST", w1.id, "/assignments", body)
            assert first.status_code == 201, first.text
            made = first.json()["id"]
            assert await attempt(made) == [201, 201, 200, 200]
            regrant(db, ["asset.view"], bu(plant.id))  # auditor
            assert await attempt(made) == [403, 403, 200, 200]
            regrant(db, ["requisition.create"], bu(plant.id))  # requestor with a grant
            assert await attempt(made) == [403, 403, 403, 403]
            regrant(db, ALL, bu(elsewhere.id))  # no grant covering the unit
            assert await attempt(made) == [404, 404, 404, 404]

    run(scenario)


def test_fifo_routes_conceal_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    made = seed(db, theirs.id, "TW", org=db[2])
    their_item = item(db, theirs.id, org=db[2])
    mine = unit(db, "BU")
    w1 = seed(db, mine.id, "W1")
    bolt = item(db, mine.id)
    receive(db, w1.id, bolt, "2")
    foreign_project = project(db, theirs, org=db[2])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            note = {
                "item_id": str(their_item),
                "quantity": "1",
                "reason": "x",
                "location_note": "Roof",
            }
            back = {"assignment_id": str(uuid4()), "quantity": "1", "reason": "x"}
            assert (await call(browser, "POST", made.id, "/assignments", note)).status_code == 404
            assert (await call(browser, "POST", made.id, "/returns", back)).status_code == 404
            assert (await call(browser, "GET", made.id, "/assignments")).status_code == 404
            path = f"/movements/{uuid4()}/lineage"
            assert (await call(browser, "GET", made.id, path)).status_code == 404
            # my warehouse, their item or their project: refused, never revealed
            got = await call(browser, "POST", w1.id, "/assignments", note)
            assert got.status_code == 422 and got.json()["errors"][0]["field"] == "item_id"
            theirs_project = note | {"item_id": str(bolt), "project_id": str(foreign_project.id)}
            got = await call(browser, "POST", w1.id, "/assignments", theirs_project)
            assert got.status_code == 422 and got.json()["errors"][0]["field"] == "project_id"

    run(scenario)
