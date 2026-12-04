"""Stock movements through the production middleware stack (flo.api.health.app)."""

import asyncio
import base64
import json
from decimal import Decimal
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import LocationCreate
from flo.modules.requisitions.catalogue import record_event
from tests.assets.test_warehouses import ALL, bu, category, seed
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_vendors import regrant, unit


def item(db, unit_id, description="Bolt", category_code=None, line_type="item", org=None):
    return record_event(
        db[0],
        Scope(org or db[1]),
        bu_id=unit_id,
        line_type=line_type,
        description=description,
        uom_code="EA",
        category_code=category_code,
        event="requested",
        source_type="requisition_line",
        source_id=uuid4(),
        quantity="1",
        unit_price="1.0000",
        currency="USD",
    )


async def call(browser, method, wid, suffix="", data=None, params=None):
    return await browser.request(
        method,
        f"/api/v1/warehouses/{wid}/stock{suffix}",
        json=data,
        params=params,
        headers=headers(browser, uuid4().hex),
    )


def run(scenario):
    asyncio.run(scenario())


def rows(db, sql, *args):
    with tenant_transaction(db[0], Scope(db[1])):
        return db[0].execute(sql, args).fetchall()


def on_hand(db, wid, item_id):
    got = rows(
        db, "SELECT quantity FROM stock_balance WHERE warehouse_id=%s AND item_id=%s", wid, item_id
    )
    return got[0][0] if got else Decimal(0)


def moved(db, wid, item_id):
    return rows(
        db,
        "SELECT coalesce(sum(quantity),0) FROM stock_movement WHERE warehouse_id=%s AND item_id=%s",
        wid,
        item_id,
    )[0][0]


def audits(db):
    return [
        r[0]
        for r in rows(db, "SELECT action FROM audit_log WHERE action LIKE 'stock.%%' ORDER BY id")
    ]


def test_receipt_transfer_disposal_keep_balances_equal_to_movement_sums(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1, w2 = seed(db, plant.id, "W1"), seed(db, plant.id, "W2")
    bolt = item(db, plant.id)
    receipt = {"item_id": str(bolt), "quantity": "10", "unit_cost": "2.5", "reason": "Delivery"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            got = await call(browser, "POST", w1.id, "/receipts", receipt | {"reference": "DN-1"})
            assert got.status_code == 201, got.text
            body = got.json()
            assert (body["kind"], body["quantity"], body["currency"], body["unit_cost"]) == (
                "receipt",
                "10.0000",
                "USD",
                "2.5000",
            )
            assert body["source_type"] == "manual" and body["actor"]["user_id"] == str(db[3])
            moved_out = await call(
                browser,
                "POST",
                w1.id,
                "/transfers",
                {
                    "item_id": str(bolt),
                    "quantity": "4",
                    "to_warehouse_id": str(w2.id),
                    "reason": "Rebalance",
                },
            )
            assert moved_out.status_code == 201, moved_out.text
            pair = moved_out.json()
            assert pair["out"]["transfer_id"] == pair["in"]["transfer_id"] == pair["transfer_id"]
            assert (pair["out"]["quantity"], pair["in"]["quantity"]) == ("-4.0000", "4.0000")
            assert pair["out"]["source_id"] == pair["in"]["id"]
            gone = await call(
                browser,
                "POST",
                w1.id,
                "/disposals",
                {"item_id": str(bolt), "quantity": "3", "reason": "Damaged"},
            )
            assert gone.status_code == 201 and gone.json()["quantity"] == "-3.0000"
            assert (on_hand(db, w1.id, bolt), on_hand(db, w2.id, bolt)) == (3, 4)
            assert moved(db, w1.id, bolt) == 3 and moved(db, w2.id, bolt) == 4
            assert audits(db) == ["stock.receipt", "stock.transfer", "stock.disposal"]

            stock = (await call(browser, "GET", w1.id)).json()
            assert stock["total"] == 1 and stock["rows"][0]["quantity"] == "3.0000"
            assert stock["rows"][0]["description"] == "Bolt"
            history = (await call(browser, "GET", w1.id, "/movements")).json()["rows"]
            assert [m["kind"] for m in history] == ["disposal", "transfer_out", "receipt"]
            page = (await call(browser, "GET", w1.id, "/movements", params={"page_size": 2})).json()
            rest = (
                await call(
                    browser,
                    "GET",
                    w1.id,
                    "/movements",
                    params={"page_size": 2, "cursor": page["next_cursor"]},
                )
            ).json()
            assert [m["kind"] for m in page["rows"] + rest["rows"]] == [
                "disposal",
                "transfer_out",
                "receipt",
            ]
            assert rest["next_cursor"] is None
            only = await call(browser, "GET", w1.id, "/movements", params={"kind": "receipt"})
            assert len(only.json()["rows"]) == 1
            bad = await call(browser, "GET", w1.id, "/movements", params={"kind": "nope"})
            assert bad.status_code == 422
            # an emptied item drops out of the stock list
            await call(
                browser,
                "POST",
                w1.id,
                "/disposals",
                {"item_id": str(bolt), "quantity": "3", "reason": "Scrap"},
            )
            assert (await call(browser, "GET", w1.id)).json()["rows"] == []

    run(scenario)


def test_insufficient_stock_writes_nothing(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            await call(
                browser,
                "POST",
                w1.id,
                "/receipts",
                {"item_id": str(bolt), "quantity": "3", "unit_cost": "1", "reason": "In"},
            )
            before = (len(audits(db)), moved(db, w1.id, bolt))
            for suffix, extra in (("/disposals", {}), ("/transfers", {"to_warehouse_id": None})):
                data = {"item_id": str(bolt), "quantity": "4", "reason": "Too many"}
                if suffix == "/transfers":
                    data["to_warehouse_id"] = str(seed(db, plant.id, "W2").id)
                got = await call(
                    browser, "POST", w1.id, suffix, data | extra if extra == {} else data
                )
                assert got.status_code == 409, got.text
                assert got.json()["checks"]["problem"] == "insufficient_stock"
                assert "Only 3 EA on hand." in got.json()["detail"]
            assert (len(audits(db)), moved(db, w1.id, bolt)) == before
            assert on_hand(db, w1.id, bolt) == 3

    run(scenario)


def test_receipt_currency_rules(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    base = {"item_id": str(bolt), "quantity": "1", "unit_cost": "2", "reason": "In"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            other = await call(browser, "POST", w1.id, "/receipts", base | {"currency": "EUR"})
            assert other.status_code == 422 and other.json()["errors"][0]["field"] == "currency"
            same = await call(browser, "POST", w1.id, "/receipts", base | {"currency": "USD"})
            assert same.status_code == 201 and same.json()["currency"] == "USD"
            fine = await call(browser, "POST", w1.id, "/receipts", base | {"unit_cost": "2.505"})
            assert fine.status_code == 422 and fine.json()["errors"][0]["field"] == "unit_cost"
            four = await call(browser, "POST", w1.id, "/receipts", base | {"quantity": "1.00001"})
            assert four.status_code == 422 and four.json()["errors"][0]["field"] == "quantity"
            zero = await call(browser, "POST", w1.id, "/receipts", base | {"quantity": "0"})
            assert zero.status_code == 422
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "UPDATE organization SET base_currency=NULL WHERE org_id=%s", (db[1],)
                )
            unset = await call(browser, "POST", w1.id, "/receipts", base)
            assert (unset.status_code, unset.json()["checks"]["problem"]) == (
                409,
                "base_currency_unset",
            )

    run(scenario)


def test_item_category_location_and_warehouse_refusals(header_db):
    db = header_db
    category(db, "TOOLS")
    category(db, "FOOD")
    plant = unit(db, "BU")
    sibling = unit(db, "SIB")
    w1 = seed(
        db,
        plant.id,
        "W1",
        category_codes=["TOOLS"],
        locations=[LocationCreate(code="A", name="A"), LocationCreate(code="OFF", name="Off")],
    )
    w2 = seed(db, plant.id, "W2", locations=[LocationCreate(code="B", name="B")])
    w3 = seed(db, plant.id, "W3")
    tool = item(db, plant.id, "Hammer", "TOOLS")
    food = item(db, plant.id, "Rice", "FOOD")
    plain = item(db, plant.id, "Rope")
    service = item(db, plant.id, "Cleaning", line_type="service")
    foreign = item(db, sibling.id, "Elsewhere", "TOOLS")
    off = next(loc.id for loc in w1.locations if loc.code == "OFF")
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE warehouse_location SET active=false WHERE id=%s", (off,))
        db[0].execute("UPDATE warehouse SET active=false WHERE id=%s", (w3.id,))
    other_loc = w2.locations[0].id

    def receipt(item_id, **extra):
        return {"item_id": str(item_id), "quantity": "1", "unit_cost": "1", "reason": "In"} | extra

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def post(wid, data, suffix="/receipts"):
                return await call(browser, "POST", wid, suffix, data)

            for bad in (food, plain, service, foreign, uuid4()):
                got = await post(w1.id, receipt(bad))
                assert got.status_code == 422, (bad, got.text)
                assert got.json()["errors"][0]["field"] == "item_id"
            assert "FOOD" in (await post(w1.id, receipt(food))).json()["detail"]
            for loc in (off, other_loc, uuid4()):
                got = await post(w1.id, receipt(tool, location_id=str(loc)))
                assert got.status_code == 422 and got.json()["errors"][0]["field"] == "location_id"
            assert (await post(w1.id, receipt(tool))).status_code == 201
            # a warehouse with no categories takes every item, including an uncategorised one
            assert (await post(w2.id, receipt(plain))).status_code == 201
            assert (await post(w2.id, receipt(food, location_id=str(other_loc)))).status_code == 201
            dead = await post(w3.id, receipt(plain))
            assert (dead.status_code, dead.json()["checks"]["problem"]) == (
                409,
                "warehouse_inactive",
            )

            def move(to, item_id=tool):
                return {
                    "item_id": str(item_id),
                    "quantity": "1",
                    "to_warehouse_id": str(to),
                    "reason": "Move",
                }

            elsewhere = seed(db, sibling.id, "WX")
            for to in (elsewhere.id, w3.id, w1.id, uuid4()):
                got = await post(w1.id, move(to), "/transfers")
                assert got.status_code == 422, (to, got.text)
                assert got.json()["errors"][0]["field"] == "to_warehouse_id"
            # destination category: w1 only takes TOOLS, so food cannot move in
            await post(w2.id, receipt(food), "/receipts")
            got = await post(w2.id, move(w1.id, food), "/transfers")
            assert got.status_code == 422 and got.json()["errors"][0]["field"] == "item_id"
            assert (await post(w2.id, move(w1.id, tool), "/transfers")).status_code == 409

    run(scenario)


def test_deactivation_and_category_guards(header_db):
    db = header_db
    category(db, "TOOLS")
    category(db, "FOOD")
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1", category_codes=["TOOLS", "FOOD"])
    tool = item(db, plant.id, "Hammer", "TOOLS")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            await call(
                browser,
                "POST",
                w1.id,
                "/receipts",
                {"item_id": str(tool), "quantity": "2", "unit_cost": "1", "reason": "In"},
            )

            async def patch(data, version):
                return await browser.request(
                    "PATCH",
                    f"/api/v1/warehouses/{w1.id}",
                    json=data,
                    headers=headers(browser, uuid4().hex) | {"If-Match": str(version)},
                )

            got = await patch({"active": False}, 1)
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "stock_on_hand")
            got = await patch({"category_codes": ["FOOD"]}, 1)
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "category_in_use")
            assert "TOOLS" in got.json()["detail"]
            assert (await patch({"category_codes": ["TOOLS"]}, 1)).status_code == 200
            await call(
                browser,
                "POST",
                w1.id,
                "/disposals",
                {"item_id": str(tool), "quantity": "2", "reason": "Scrap"},
            )
            assert (await patch({"active": False}, 2)).status_code == 200

    run(scenario)


def test_roles_follow_the_authorization_convention(header_db):
    db = header_db
    plant = unit(db, "BU")
    elsewhere = unit(db, "ELSE")
    w1, w2 = seed(db, plant.id, "W1"), seed(db, plant.id, "W2")
    bolt = item(db, plant.id)
    data = {"item_id": str(bolt), "quantity": "1", "unit_cost": "1", "reason": "In"}
    post_bodies = {
        "/receipts": data,
        "/disposals": {"item_id": str(bolt), "quantity": "1", "reason": "x"},
        "/transfers": {
            "item_id": str(bolt),
            "quantity": "1",
            "to_warehouse_id": str(w2.id),
            "reason": "x",
        },
    }

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            regrant(db, ALL, bu(plant.id))
            assert (await call(browser, "POST", w1.id, "/receipts", data)).status_code == 201
            regrant(db, ["asset.view"], bu(plant.id))  # auditor: reads only
            assert (await call(browser, "GET", w1.id)).status_code == 200
            assert (await call(browser, "GET", w1.id, "/movements")).status_code == 200
            assert (await call(browser, "GET", w1.id, "/valuation")).status_code == 200
            for suffix, body in post_bodies.items():
                assert (await call(browser, "POST", w1.id, suffix, body)).status_code == 403
            regrant(db, ALL, bu(elsewhere.id))  # no grant covering the unit
            assert (await call(browser, "GET", w1.id)).status_code == 404
            assert (await call(browser, "GET", w1.id, "/valuation")).status_code == 404
            for suffix, body in post_bodies.items():
                assert (await call(browser, "POST", w1.id, suffix, body)).status_code == 404

    run(scenario)


def test_stock_routes_conceal_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    made = seed(db, theirs.id, "TW", org=db[2])
    bolt = item(db, theirs.id, org=db[2])
    mine = unit(db, "BU")
    w1 = seed(db, mine.id, "W1")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            body = {"item_id": str(bolt), "quantity": "1", "reason": "x"}
            assert (await call(browser, "GET", made.id)).status_code == 404
            assert (await call(browser, "GET", made.id, "/movements")).status_code == 404
            assert (await call(browser, "GET", made.id, "/valuation")).status_code == 404
            assert (
                await call(browser, "POST", made.id, "/receipts", body | {"unit_cost": "1"})
            ).status_code == 404
            assert (await call(browser, "POST", made.id, "/disposals", body)).status_code == 404
            assert (
                await call(
                    browser,
                    "POST",
                    made.id,
                    "/transfers",
                    body | {"to_warehouse_id": str(w1.id)},
                )
            ).status_code == 404
            # my warehouse, their item and their destination warehouse: refused, never revealed
            got = await call(browser, "POST", w1.id, "/receipts", body | {"unit_cost": "1"})
            assert got.status_code == 422
            got = await call(
                browser, "POST", w1.id, "/transfers", body | {"to_warehouse_id": str(made.id)}
            )
            assert got.status_code == 422 and got.json()["errors"][0]["field"] == "to_warehouse_id"

    run(scenario)


def test_category_changes_never_strand_stock(header_db):
    db = header_db
    category(db, "TOOLS")
    category(db, "FOOD")
    plant = unit(db, "BU")
    accept_all = seed(db, plant.id, "ALL")
    narrow = seed(db, plant.id, "NARROW", category_codes=["TOOLS", "FOOD"])
    food = item(db, plant.id, "Rice", "FOOD")
    plain = item(db, plant.id, "Rope")

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            def receipt(item_id):
                return {"item_id": str(item_id), "quantity": "2", "unit_cost": "1", "reason": "In"}

            async def patch(wid, data, version=1):
                return await browser.request(
                    "PATCH",
                    f"/api/v1/warehouses/{wid}",
                    json=data,
                    headers=headers(browser, uuid4().hex) | {"If-Match": str(version)},
                )

            await call(browser, "POST", accept_all.id, "/receipts", receipt(food))
            got = await patch(accept_all.id, {"category_codes": ["TOOLS"]})
            assert (got.status_code, got.json()["checks"]["problem"]) == (409, "category_in_use")
            assert "FOOD" in got.json()["detail"]
            await call(
                browser,
                "POST",
                accept_all.id,
                "/disposals",
                {"item_id": str(food), "quantity": "2", "reason": "Scrap"},
            )
            await call(browser, "POST", accept_all.id, "/receipts", receipt(plain))
            got = await patch(accept_all.id, {"category_codes": ["TOOLS"]})
            assert got.status_code == 409 and "uncategorised" in got.json()["detail"]
            # clearing the set only widens it, so stock never blocks it
            await call(browser, "POST", narrow.id, "/receipts", receipt(food))
            assert (await patch(narrow.id, {"category_codes": []})).status_code == 200

    run(scenario)


def test_decimal_range_and_cursor_boundaries(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    big = {
        "item_id": str(bolt),
        "quantity": "99999999999999.9999",
        "unit_cost": "0.01",
        "reason": "In",
    }

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            # quantity x cost must fit NUMERIC(18,4) too (E14-S04)
            dear = await call(
                browser, "POST", w1.id, "/receipts", big | {"unit_cost": "99999999999999.99"}
            )
            assert dear.status_code == 422 and dear.json()["errors"][0]["field"] == "quantity"
            got = await call(browser, "POST", w1.id, "/receipts", big)
            assert got.status_code == 201, got.text
            assert got.json()["quantity"] == "99999999999999.9999"
            full = await call(browser, "POST", w1.id, "/receipts", big | {"quantity": "1"})
            assert full.status_code == 422 and full.json()["errors"][0]["field"] == "quantity"
            over = await call(
                browser, "POST", w1.id, "/receipts", big | {"quantity": "1" + "0" * 14}
            )
            assert over.status_code == 422
            for path, bad in (
                ("", {"description": "x", "id": "not-a-uuid"}),
                ("/movements", {"at": "not-a-time", "id": str(uuid4())}),
                ("/movements", {"at": "2026-01-01T00:00:00+00:00", "id": "nope"}),
            ):
                cursor = base64.urlsafe_b64encode(json.dumps(bad).encode()).decode()
                got = await call(browser, "GET", w1.id, path, params={"cursor": cursor})
                assert got.status_code == 422, (path, got.text)
                assert got.json()["errors"][0]["field"] == "cursor"

    run(scenario)
