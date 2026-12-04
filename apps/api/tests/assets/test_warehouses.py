"""Warehouses through the production middleware stack (flo.api.health.app)."""

import asyncio
from datetime import date
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets import models
from flo.modules.assets.schemas import LocationCreate, WarehouseCreate
from flo.modules.assets.service import WarehouseService
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.org.schemas import MasterCreate
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import admin_id
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import org_svc
from tests.vendors.test_vendors import regrant, unit

ALL = ["asset.view", "asset.create", "asset.edit"]


def bu(unit_id):
    return AuthorizationTarget(ScopeType.BU, unit_id)


def category(db, code="TOOLS", active=True, org=None):
    svc = org_svc(db, org)
    ref = svc.create_master(
        "item_category", MasterCreate(code=code, name=code, effective_from=date(2000, 1, 1))
    )
    if not active:
        svc.deactivate_master("item_category", ref.id)


def seed(db, unit_id, code, org=None, **extra):
    return WarehouseService(db[0], Scope(org or db[1]), db[3]).create(
        WarehouseCreate(unit_id=unit_id, code=code, name=code, **extra)
    )


def actions(db):
    with tenant_transaction(db[0], Scope(db[1])):
        rows = (
            db[0]
            .execute("SELECT action FROM audit_log WHERE action LIKE 'warehouse.%' ORDER BY id")
            .fetchall()
        )
    return [r[0] for r in rows]


async def call(browser, method, path, data=None, match=None):
    extra = {} if match is None else {"If-Match": str(match)}
    return await browser.request(
        method,
        "/api/v1/warehouses" + path,
        json=data,
        headers=headers(browser, uuid4().hex) | extra,
    )


def run(scenario):
    asyncio.run(scenario())


def test_create_returns_members_and_audits_once(header_db):
    db = header_db
    category(db)
    plant = unit(db, "BU")
    body = {
        "unit_id": str(plant.id),
        "code": "main",
        "name": " Main ",
        "custodian_ids": [str(db[3])],
        "category_codes": ["tools"],
        "locations": [{"code": "b2", "name": "Bin 2"}, {"code": "b1", "name": "Bin 1"}],
    }

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            made = await call(browser, "POST", "", body)
            assert made.status_code == 201, made.text
            got = made.json()
            assert (got["code"], got["name"], got["active"], got["row_version"]) == (
                "MAIN",
                "Main",
                True,
                1,
            )
            assert got["unit_code"] == "BU" and got["category_codes"] == ["TOOLS"]
            assert [loc["code"] for loc in got["locations"]] == ["B1", "B2"]
            assert got["custodians"][0]["user_id"] == str(db[3])
            assert got["custodians"][0]["name"] is None  # no display name set yet
            assert made.headers["etag"] == '"1"'
            assert actions(db) == ["warehouse.create"]
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute("UPDATE identity SET display_name='Ada' WHERE id=%s", (db[3],))
            read = await call(browser, "GET", "/" + got["id"])
            assert read.json()["custodians"][0]["name"] == "Ada"
            assert read.headers["etag"] == '"1"'

    run(scenario)


def test_create_refusals(header_db):
    db = header_db
    category(db)
    category(db, "OLD", active=False)
    plant = unit(db, "BU")
    dead = unit(db, "DEAD")
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("UPDATE org_unit SET active=false WHERE id=%s", (dead.id,))
    foreign = admin_id(db[0], "second@example.test")  # a member of the other tenant only
    base = {"unit_id": str(plant.id), "code": "W1", "name": "W"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await call(browser, "POST", "", base)).status_code == 201
            dup = await call(browser, "POST", "", base | {"code": "w1"})
            assert (dup.status_code, dup.json()["checks"]["problem"]) == (409, "duplicate_code")
            gone = await call(browser, "POST", "", base | {"code": "W2", "unit_id": str(dead.id)})
            assert (gone.status_code, gone.json()["checks"]["problem"]) == (409, "unit_inactive")
            for code in ("OLD", "NOPE"):
                bad = await call(
                    browser, "POST", "", base | {"code": "W3", "category_codes": ["TOOLS", code]}
                )
                assert bad.status_code == 422, bad.text
                assert bad.json()["errors"][0]["field"] == "category_codes[1]"
            stranger = await call(
                browser, "POST", "", base | {"code": "W4", "custodian_ids": [str(foreign)]}
            )
            assert stranger.json()["errors"][0]["field"] == "custodian_ids[0]"
            twice = [{"code": "a", "name": "A"}, {"code": "A", "name": "B"}]
            loc = await call(browser, "POST", "", base | {"code": "W5", "locations": twice})
            assert (
                loc.status_code == 422 and loc.json()["errors"][0]["field"] == "locations[1].code"
            )
            missing = await call(
                browser, "POST", "", base | {"code": "W6", "unit_id": str(uuid4())}
            )
            assert missing.status_code == 404
            assert actions(db) == ["warehouse.create"]  # refusals wrote nothing

    run(scenario)


def test_patch_replaces_sets_and_refuses_immutable_fields_and_stale_versions(header_db):
    db = header_db
    category(db)
    category(db, "PARTS")
    plant = unit(db, "BU")
    made = seed(db, plant.id, "W1", category_codes=["TOOLS"], custodian_ids=[db[3]])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            patched = await call(
                browser, "PATCH", path, {"custodian_ids": [], "category_codes": ["PARTS"]}, match=1
            )
            assert patched.status_code == 200, patched.text
            got = patched.json()
            assert (got["custodians"], got["category_codes"], got["row_version"]) == (
                [],
                ["PARTS"],
                2,
            )
            assert patched.headers["etag"] == '"2"'
            stale = await call(browser, "PATCH", path, {"name": "X"}, match=1)
            assert (stale.status_code, stale.json()["checks"]["problem"]) == (409, "stale_version")
            none = await call(browser, "PATCH", path, {"name": "X"})
            assert none.status_code == 400
            for field, value in (("code", "W9"), ("unit_id", str(uuid4()))):
                bad = await call(browser, "PATCH", path, {field: value}, match=2)
                assert bad.status_code == 422, bad.text
                assert bad.json()["errors"][0]["field"] == field
            off = await call(browser, "PATCH", path, {"active": False, "name": "Z"}, match=2)
            assert off.json()["active"] is False
            on = await call(browser, "PATCH", path, {"active": True}, match=3)
            assert on.json()["row_version"] == 4
            await call(browser, "PATCH", path, {"name": "Y"}, match=4)
            assert actions(db) == [
                "warehouse.create",
                "warehouse.update",
                "warehouse.deactivate",
                "warehouse.reactivate",
                "warehouse.update",
            ]

    run(scenario)


def test_location_writes_bump_the_warehouse_version_and_check_it(header_db):
    db = header_db
    plant = unit(db, "BU")
    made = seed(db, plant.id, "W1")
    other = seed(db, plant.id, "W2", locations=[LocationCreate(code="X", name="X")])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = f"/{made.id}/locations"
            added = await call(browser, "POST", path, {"code": "a1", "name": "Aisle"}, match=1)
            assert added.status_code == 201, added.text
            assert added.json()["row_version"] == 2
            location = added.json()["locations"][0]["id"]
            stale = await call(browser, "POST", path, {"code": "a2", "name": "Aisle 2"}, match=1)
            assert (stale.status_code, stale.json()["checks"]["problem"]) == (409, "stale_version")
            dup = await call(browser, "POST", path, {"code": "A1", "name": "Again"}, match=2)
            assert (dup.status_code, dup.json()["checks"]["problem"]) == (409, "duplicate_code")
            one = f"{path}/{location}"
            renamed = await call(browser, "PATCH", one, {"name": "Aisle One"}, match=2)
            assert renamed.json()["row_version"] == 3
            off = await call(browser, "PATCH", one, {"active": False}, match=3)
            assert off.json()["locations"][0]["active"] is False and off.json()["row_version"] == 4
            assert (await call(browser, "PATCH", one, {"name": "Q"}, match=3)).status_code == 409
            assert (await call(browser, "PATCH", one, {"code": "ZZ"}, match=4)).status_code == 422
            assert (await call(browser, "PATCH", one, {"name": "Q"})).status_code == 400
            foreign = f"/{other.id}/locations/{location}"  # a location of another warehouse
            assert (
                await call(browser, "PATCH", foreign, {"name": "Q"}, match=1)
            ).status_code == 404
            assert actions(db)[2:] == [
                "warehouse.location.create",
                "warehouse.location.update",
                "warehouse.location.update",
            ]

    run(scenario)


def test_list_without_any_grant_is_empty_and_runs_no_query(header_db, monkeypatch):
    db = header_db
    plant = unit(db, "BU")
    seed(db, plant.id, "W1")
    regrant(db, ["asset.create"])  # holds a permission, but not asset.view anywhere
    calls = []
    real = models.WarehouseRepository.execute

    def spy(self, query, params=None):
        calls.append(query)
        return real(self, query, params)

    monkeypatch.setattr(models.WarehouseRepository, "execute", spy)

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


def test_list_grants_roll_down_and_filters_apply(header_db):
    db = header_db
    a = unit(db, "BUA")
    child = unit(db, "OUA", parent=a.id, kind="ou")
    b = unit(db, "BUB")
    for plant, code in ((a, "WA"), (child, "WC"), (b, "WB")):
        seed(db, plant.id, code)

    async def codes(browser, query=""):
        got = await call(browser, "GET", query)
        assert got.status_code == 200, got.text
        return [w["code"] for w in got.json()["rows"]]

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert await codes(browser) == ["WA", "WB", "WC"]  # organization-wide grant
            assert await codes(browser, f"?unit_id={b.id}") == ["WB"]
            assert await codes(browser, "?q=wc") == ["WC"]
            assert await codes(browser, "?active=false") == []
            regrant(db, ["asset.view"], bu(a.id))
            assert await codes(browser) == ["WA", "WC"]  # A's child OU, never B
            assert await codes(browser, f"?unit_id={b.id}") == []

    run(scenario)


def test_keyset_paging_never_repeats_or_skips(header_db):
    db = header_db
    plant = unit(db, "BU")
    for i in range(120):
        seed(db, plant.id, f"W{i:03d}")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            seen, cursor, pages = [], None, 0
            while True:
                got = (
                    await call(
                        browser, "GET", "?page_size=50" + (f"&cursor={cursor}" if cursor else "")
                    )
                ).json()
                assert got["total"] == 120
                seen += [w["code"] for w in got["rows"]]
                pages += 1
                cursor = got["next_cursor"]
                if cursor is None:
                    break
            assert pages == 3 and seen == [f"W{i:03d}" for i in range(120)]
            assert (await call(browser, "GET", "?cursor=nonsense")).status_code == 422

    run(scenario)


def test_roles_follow_the_authorization_convention(header_db):
    db = header_db
    plant = unit(db, "BU")
    elsewhere = unit(db, "ELSE")
    made = seed(db, plant.id, "W1")
    new = {"unit_id": str(plant.id), "code": "W2", "name": "W"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            regrant(db, ALL, bu(plant.id))  # warehouse-asset-user at the unit
            assert (await call(browser, "POST", "", new)).status_code == 201
            assert (await call(browser, "GET", path)).status_code == 200
            regrant(db, ["asset.view"], bu(plant.id))  # requestor / auditor: read only
            assert (await call(browser, "GET", path)).status_code == 200
            assert (await call(browser, "POST", "", new | {"code": "W3"})).status_code == 403
            assert (await call(browser, "PATCH", path, {"name": "X"}, match=1)).status_code == 403
            assert (
                await call(
                    browser, "POST", path + "/locations", {"code": "L", "name": "L"}, match=1
                )
            ).status_code == 403
            regrant(db, ALL, bu(elsewhere.id))  # no grant covering this unit
            assert (await call(browser, "GET", path)).status_code == 404
            assert (await call(browser, "PATCH", path, {"name": "X"}, match=1)).status_code == 404

    run(scenario)


def test_warehouse_routes_conceal_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    category(db, org=db[2])
    made = seed(db, theirs.id, "TW", org=db[2], locations=[LocationCreate(code="L", name="L")])
    location = made.locations[0].id

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            path = "/" + str(made.id)
            assert (await call(browser, "GET", path)).status_code == 404
            assert (await call(browser, "PATCH", path, {"name": "X"}, match=1)).status_code == 404
            assert (
                await call(
                    browser, "POST", path + "/locations", {"code": "N", "name": "N"}, match=1
                )
            ).status_code == 404
            assert (
                await call(browser, "PATCH", f"{path}/locations/{location}", {"name": "X"}, match=1)
            ).status_code == 404
            assert (
                await call(
                    browser, "POST", "", {"unit_id": str(theirs.id), "code": "X", "name": "X"}
                )
            ).status_code == 404
            assert (await call(browser, "GET", "")).json()["rows"] == []

    run(scenario)
