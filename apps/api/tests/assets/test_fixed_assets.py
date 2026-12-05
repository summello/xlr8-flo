"""Fixed-asset register through the production middleware stack (flo.api.health.app)."""

import asyncio
from datetime import date, timedelta
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets import models
from flo.modules.assets.schemas import AssetCreate, LocationCreate
from flo.modules.assets.service import AssetService
from flo.modules.org.numbering import NumberingService
from flo.modules.org.schemas import MasterCreate
from tests.assets.test_warehouses import ALL, bu, category, seed
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import admin_id
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import org_svc, project, settings
from tests.vendors.test_vendors import regrant, unit


def status(db, code="ACTIVE", org=None, effective=date(2000, 1, 1), active=True):
    svc = org_svc(db, org)
    ref = svc.create_master(
        "asset_status", MasterCreate(code=code, name=code, effective_from=effective)
    )
    if not active:
        svc.deactivate_master("asset_status", ref.id)


def make(db, unit_id, org=None, **extra):
    return AssetService(db[0], Scope(org or db[1]), db[3], settings(db[0])).create(
        AssetCreate(unit_id=unit_id, description="Pump", **extra)
    )


def actions(db):
    with tenant_transaction(db[0], Scope(db[1])):
        rows = (
            db[0]
            .execute(
                "SELECT action, before, after FROM audit_log "
                "WHERE action LIKE 'asset.%' ORDER BY id"
            )
            .fetchall()
        )
    return rows


async def call(browser, method, path, data=None, match=None):
    extra = {} if match is None else {"If-Match": str(match)}
    return await browser.request(
        method, "/api/v1/assets" + path, json=data, headers=headers(browser, uuid4().hex) | extra
    )


def run(scenario):
    asyncio.run(scenario())


def field_of(response):
    return response.json()["errors"][0]["field"]


def test_create_numbers_per_unit_and_returns_every_attribute(header_db):
    db = header_db
    category(db)
    status(db)
    plant, other = unit(db, "BU"), unit(db, "BU2")
    wh = seed(db, plant.id, "W1", locations=[LocationCreate(code="A1", name="Aisle")])
    prj = project(db, plant)
    body = {
        "unit_id": str(plant.id),
        "description": " Pump ",
        "category_code": "tools",
        "status_code": "active",
        "project_id": str(prj.id),
        "purchase_cost": "10.5",
        "acquisition_date": "2026-01-02",
        "location_id": str(wh.locations[0].id),
        "custodian_id": str(db[3]),
        "serial_number": "SN-1",
    }

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            made = await call(browser, "POST", "", body)
            assert made.status_code == 201, made.text
            got = made.json()
            assert got["asset_number"] == "AST00001"  # plant: allocate "project" -> fails here
            assert (got["description"], got["category_code"], got["status_code"]) == (
                "Pump",
                "TOOLS",
                "ACTIVE",
            )
            assert (got["purchase_cost"], got["currency"], got["unit_code"]) == (
                "10.5000",
                "USD",
                "BU",
            )
            assert got["location"] == {
                "id": str(wh.locations[0].id),
                "code": "A1",
                "warehouse_id": str(wh.id),
                "warehouse_code": "W1",
            }
            assert got["custodian"]["user_id"] == str(db[3]) and got["po_id"] is None
            assert (got["project_id"], got["serial_number"], got["row_version"]) == (
                str(prj.id),
                "SN-1",
                1,
            )
            assert made.headers["etag"] == '"1"'
            second = await call(browser, "POST", "", {"unit_id": str(plant.id), "description": "B"})
            assert second.json()["asset_number"] == "AST00002"
            assert second.json()["currency"] is None  # partial records are valid
            elsewhere = await call(
                browser, "POST", "", {"unit_id": str(other.id), "description": "C"}
            )
            assert elsewhere.json()["asset_number"] == "AST00001"  # per unit
            NumberingService(settings(db[0]), Scope(db[1])).add_format(
                db[0],
                plant.id,
                "asset",
                prefix="FA-",
                include_year=False,
                width=3,
                effective_from=date(2000, 1, 1),
            )
            fmt = await call(browser, "POST", "", {"unit_id": str(plant.id), "description": "D"})
            assert fmt.json()["asset_number"].startswith("FA-")
            audit = actions(db)
            assert [a[0] for a in audit] == ["asset.create"] * 4
            assert (
                audit[0][2]["purchase_cost"] == "10.5" and audit[0][2]["asset_number"] == "AST00001"
            )

    run(scenario)


def test_create_currency_rule(header_db):
    db = header_db
    plant = unit(db, "BU")
    base = {"unit_id": str(plant.id), "description": "X"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            usd = await call(browser, "POST", "", base | {"purchase_cost": "1", "currency": "usd"})
            assert usd.status_code == 201 and usd.json()["currency"] == "USD"
            eur = await call(browser, "POST", "", base | {"purchase_cost": "1", "currency": "EUR"})
            assert (eur.status_code, eur.json()["checks"]["problem"], field_of(eur)) == (
                422,
                "currency_not_base",
                "currency",
            )
            only = await call(browser, "POST", "", base | {"currency": "USD"})
            assert only.status_code == 422 and field_of(only) == "purchase_cost"
            neg = await call(browser, "POST", "", base | {"purchase_cost": "-1"})
            assert neg.status_code == 422 and field_of(neg) == "purchase_cost"
            assert len(actions(db)) == 1  # refusals wrote no row and no audit
            with tenant_transaction(db[0], Scope(db[1])):
                count = db[0].execute("SELECT count(*) FROM fixed_asset").fetchone()[0]
                db[0].execute("UPDATE organization SET base_currency=NULL WHERE id=%s", (db[1],))
            assert count == 1
            unset = await call(browser, "POST", "", base | {"purchase_cost": "1"})
            assert (unset.status_code, unset.json()["checks"]["problem"]) == (
                409,
                "base_currency_unset",
            )
            free = await call(browser, "POST", "", base)
            assert free.status_code == 201 and free.json()["currency"] is None

    run(scenario)


def test_create_validation_refusals(header_db):
    db = header_db
    category(db)
    category(db, "OLD", active=False)
    status(db, "OLD", active=False)
    status(db, "SOON", effective=date.today() + timedelta(days=30))
    plant, other = unit(db, "BU"), unit(db, "BU2")
    stranger = admin_id(db[0], "second@example.test")
    theirs = unit(db, "T1", org=db[2])
    base = {"unit_id": str(plant.id), "description": "X"}
    cases = [
        ({"acquisition_date": str(date.today() + timedelta(days=1))}, "acquisition_date"),
        ({"category_code": "OLD"}, "category_code"),
        ({"category_code": "NOPE"}, "category_code"),
        ({"status_code": "OLD"}, "status_code"),
        ({"status_code": "SOON"}, "status_code"),
        ({"status_code": "NOPE"}, "status_code"),
        ({"custodian_id": str(stranger)}, "custodian_id"),
        ({"project_id": str(project(db, other).id)}, "project_id"),  # another unit
        ({"project_id": str(project(db, theirs, org=db[2]).id)}, "project_id"),  # another tenant
        ({"project_id": str(uuid4())}, "project_id"),  # absent: the same answer
        ({"location_id": str(uuid4())}, "location_id"),
        ({"asset_number": "X1"}, "asset_number"),
        ({"po_id": str(uuid4())}, "po_id"),
        ({"po_line_no": 1}, "po_line_no"),
        ({"purchase_cost": "1", "currency": "USD", "serial_number": ""}, "serial_number"),
    ]
    elsewhere = seed(db, other.id, "W2", locations=[LocationCreate(code="L", name="L")])
    shut = seed(db, plant.id, "W3", locations=[LocationCreate(code="L", name="L")])
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute(
            "UPDATE warehouse_location SET active=false WHERE warehouse_id=%s", (shut.id,)
        )
    cases += [
        ({"location_id": str(elsewhere.locations[0].id)}, "location_id"),  # another unit
        ({"location_id": str(shut.locations[0].id)}, "location_id"),  # inactive
    ]

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            for extra, field in cases:
                got = await call(browser, "POST", "", base | extra)
                assert got.status_code == 422, (extra, got.text)
                assert field_of(got) == field, (extra, got.text)
            assert actions(db) == []

    run(scenario)


def test_purchase_cost_precision_follows_the_currency_exponent(header_db):
    db = header_db
    plant = unit(db, "BU")
    base = {"unit_id": str(plant.id), "description": "X"}
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE organization SET base_currency='JPY' WHERE id=%s", (db[1],))

    async def jpy():
        async with client(app) as browser:
            await login(browser)
            got = await call(browser, "POST", "", base | {"purchase_cost": "10.123"})
            assert got.status_code == 422 and field_of(got) == "purchase_cost"
            assert (
                await call(browser, "POST", "", base | {"purchase_cost": "10"})
            ).status_code == 201

    run(jpy)


def test_patch_rules_and_audit(header_db):
    db = header_db
    category(db)
    plant = unit(db, "BU")
    wh = seed(db, plant.id, "W1", locations=[LocationCreate(code="A1", name="Aisle")])
    made = make(db, plant.id, location_id=wh.locations[0].id, purchase_cost="5", serial_number="S")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            assert (await call(browser, "PATCH", path, {"description": "N"})).status_code == 400
            noop = await call(browser, "PATCH", path, {"description": "Pump"}, match=1)
            assert noop.status_code == 200 and noop.json()["row_version"] == 1
            assert actions(db) == [("asset.create", None, actions(db)[0][2])]
            cost = await call(
                browser, "PATCH", path, {"purchase_cost": "9", "currency": "USD"}, match=1
            )
            assert cost.status_code == 200, cost.text
            assert (cost.json()["row_version"], cost.json()["purchase_cost"]) == (2, "9.0000")
            assert cost.headers["etag"] == '"2"'
            _, before, after = actions(db)[1]
            assert before == {"purchase_cost": "5.0000", "currency": "USD"}
            assert after == {"purchase_cost": "9", "currency": "USD"}  # no unchanged field
            stale = await call(browser, "PATCH", path, {"description": "Q"}, match=1)
            assert (stale.status_code, stale.json()["checks"]["problem"]) == (409, "stale_version")
            for body, field in (
                ({"purchase_cost": "9"}, "currency"),
                ({"currency": "USD"}, "purchase_cost"),
                ({"description": None}, "description"),
                ({"unit_id": str(uuid4())}, "unit_id"),
                ({"asset_number": "Z"}, "asset_number"),
                ({"po_id": str(uuid4())}, "po_id"),
                ({"location_id": str(uuid4())}, "location_id"),
            ):
                got = await call(browser, "PATCH", path, body, match=2)
                assert got.status_code == 422 and field_of(got) == field, (body, got.text)
            clear = await call(browser, "PATCH", path, {"location_id": None}, match=2)
            assert clear.json()["location"] is None and clear.json()["row_version"] == 3
            both = await call(
                browser, "PATCH", path, {"purchase_cost": None, "currency": None}, match=3
            )
            assert both.json()["purchase_cost"] is None and both.json()["currency"] is None
            assert [a[0] for a in actions(db)] == [
                "asset.create",
                "asset.update",
                "asset.update",
                "asset.update",
            ]

    run(scenario)


def test_list_without_any_grant_is_empty_and_runs_no_query(header_db, monkeypatch):
    db = header_db
    make(db, unit(db, "BU").id)
    regrant(db, ["asset.create"])
    calls = []
    real = models.WarehouseRepository.execute
    monkeypatch.setattr(
        models.WarehouseRepository,
        "execute",
        lambda self, query, params=None: calls.append(query) or real(self, query, params),
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            got = await call(browser, "GET", "")
            assert got.status_code == 200 and got.json() == {
                "total": 0,
                "rows": [],
                "next_cursor": None,
            }
            assert calls == []

    run(scenario)


def test_list_grants_filters_search_and_bounded_queries(header_db, monkeypatch):
    db = header_db
    category(db)
    status(db)
    a = unit(db, "BUA")
    child = unit(db, "OUA", parent=a.id)
    b = unit(db, "BUB")
    wh = seed(db, a.id, "W1", locations=[LocationCreate(code="A1", name="Aisle")])
    make(
        db,
        a.id,
        serial_number="ZX-900",
        category_code="TOOLS",
        status_code="ACTIVE",
        location_id=wh.locations[0].id,
        custodian_id=db[3],
    )
    make(db, child.id)
    make(db, b.id)

    async def numbers(browser, query=""):
        got = await call(browser, "GET", query)
        assert got.status_code == 200, got.text
        return [(r["unit_code"], r["asset_number"]) for r in got.json()["rows"]]

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert len(await numbers(browser)) == 3  # organization-wide
            assert await numbers(browser, "?q=zx-9") == [("BUA", "AST00001")]
            for query in (
                "?status_code=ACTIVE",
                "?category_code=TOOLS",
                f"?location_id={wh.locations[0].id}",
                f"?custodian_id={db[3]}",
                f"?unit_id={a.id}",
            ):
                assert await numbers(browser, query) == [("BUA", "AST00001")], query
            assert await numbers(browser, f"?project_id={uuid4()}") == []
            regrant(db, ["asset.view"], bu(a.id))
            # A and its child OU, never B (equal asset numbers: order is by id)
            assert sorted(await numbers(browser)) == [("BUA", "AST00001"), ("OUA", "AST00001")]
            assert await numbers(browser, f"?unit_id={b.id}") == []

    run(scenario)


def test_a_page_of_fifty_reads_in_a_bounded_number_of_statements(header_db, monkeypatch):
    db = header_db
    plant = unit(db, "BU")
    wh = seed(db, plant.id, "W1", locations=[LocationCreate(code="A1", name="Aisle")])
    for _ in range(50):
        make(db, plant.id, location_id=wh.locations[0].id, custodian_id=db[3])
    seen = []
    real = models.WarehouseRepository.execute
    monkeypatch.setattr(
        models.WarehouseRepository,
        "execute",
        lambda self, query, params=None: seen.append(query) or real(self, query, params),
    )

    async def paged():
        async with client(app) as browser:
            await login(browser)
            got = await call(browser, "GET", "?page_size=50")
            assert len(got.json()["rows"]) == 50

    run(paged)
    assert len(seen) <= 8, seen


def test_keyset_paging_never_repeats_or_skips(header_db):
    db = header_db
    plant = unit(db, "BU")
    for _ in range(120):
        make(db, plant.id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            seen, cursor = [], None
            while True:
                got = (
                    await call(
                        browser, "GET", "?page_size=50" + (f"&cursor={cursor}" if cursor else "")
                    )
                ).json()
                assert got["total"] == 120
                seen += [r["asset_number"] for r in got["rows"]]
                cursor = got["next_cursor"]
                if cursor is None:
                    break
            assert seen == [f"AST{i:05d}" for i in range(1, 121)]
            assert (await call(browser, "GET", "?cursor=nonsense")).status_code == 422

    run(scenario)


def test_roles_follow_the_authorization_convention(header_db):
    db = header_db
    plant, elsewhere = unit(db, "BU"), unit(db, "ELSE")
    made = make(db, plant.id)
    new = {"unit_id": str(plant.id), "description": "N"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            regrant(db, ALL, bu(plant.id))  # warehouse-asset-user at the unit
            assert (await call(browser, "POST", "", new)).status_code == 201
            assert (await call(browser, "GET", path)).status_code == 200
            assert (
                await call(browser, "PATCH", path, {"description": "E"}, match=1)
            ).status_code == 200
            regrant(db, ["asset.view"], bu(plant.id))  # requestor or auditor: read only
            assert (await call(browser, "GET", path)).status_code == 200
            assert (await call(browser, "POST", "", new)).status_code == 403
            assert (
                await call(browser, "PATCH", path, {"description": "X"}, match=2)
            ).status_code == 403
            regrant(db, ALL, bu(elsewhere.id))  # no grant covering this unit
            assert (await call(browser, "GET", path)).status_code == 404

    run(scenario)


def test_asset_routes_conceal_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    made = make(db, theirs.id, org=db[2])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            assert (await call(browser, "GET", path)).status_code == 404
            assert (
                await call(browser, "PATCH", path, {"description": "X"}, match=1)
            ).status_code == 404
            assert (
                await call(browser, "POST", "", {"unit_id": str(theirs.id), "description": "X"})
            ).status_code == 404
            assert (await call(browser, "GET", "")).json()["rows"] == []

    run(scenario)


def test_asset_status_is_a_master_data_kind(header_db):
    async def scenario():
        async with client(app) as browser:
            await login(browser)
            made = await browser.request(
                "POST",
                "/api/v1/master/asset_status",
                json={"code": "IN_USE", "name": "In use", "effective_from": "2000-01-01"},
                headers=headers(browser, uuid4().hex),
            )
            assert made.status_code == 201, made.text

    run(scenario)
