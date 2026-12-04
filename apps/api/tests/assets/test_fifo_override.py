"""The administrator-only FIFO exception override (E14-S09, AST-004, D-30)."""

from decimal import Decimal

import pytest

from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.assets.schemas import AssignmentCreate
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS
from flo.modules.identity.service import IdentityAuthorizationService
from tests.assets.test_stock import audits, call, item, on_hand, rows, run
from tests.assets.test_stock_concurrency import race
from tests.assets.test_stock_fifo import assign, give_back, layers, origins, receive, service
from tests.assets.test_warehouses import bu, seed
from tests.isolation.test_real_sessions import client, login
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_vendors import regrant, unit

WHY = "Customer asked for the newer batch"


def body(item_id, quantity, wanted, reason=WHY):
    data = {"item_id": str(item_id), "quantity": quantity, "reason": "Issue"}
    data["location_note"] = "Site"
    data["origins"] = [{"origin_receipt_id": str(o), "quantity": q} for o, q in wanted]
    if reason is not None:
        data["override_reason"] = reason
    return data


def two_receipts(db):
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    return plant, w1, bolt, receive(db, w1.id, bolt, "5"), receive(db, w1.id, bolt, "5")


def written(db):
    return rows(
        db,
        "SELECT (SELECT count(*) FROM stock_movement), (SELECT count(*) FROM stock_assignment), "
        "(SELECT sum(quantity_remaining) FROM stock_layer)",
    )[0]


def hold(db, code, target):
    """Replace the admin user's roles with one seeded system role."""
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    role = identity.create_role(code, code, is_system=True)
    for permission in sorted(BASELINE_ROLE_PERMISSIONS[code]):
        identity.grant_permission(role.id, permission)
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], db[3]))
    identity.grant_role(db[3], role.id, target)


def test_admin_override_takes_the_named_receipt_and_audits_what_fifo_would_take(header_db):
    db = header_db
    _, w1, bolt, r1, r2 = two_receipts(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            got = await call(
                browser, "POST", w1.id, "/assignments", body(bolt, "3", [(r2.id, "3")])
            )
            assert got.status_code == 201, got.text
            made = got.json()
            assert (made["fifo_override"], made["override_reason"]) == (True, WHY)
            assert [(o["origin_receipt_id"], o["quantity"]) for o in made["origins"]] == [
                (str(r2.id), "3.0000")
            ]
            plain = {"item_id": str(bolt), "quantity": "1", "reason": "x", "location_note": "Roof"}
            ordinary = await call(browser, "POST", w1.id, "/assignments", plain)
            assert ordinary.json()["fifo_override"] is False
            assert ordinary.json()["override_reason"] is None
            for flag, expected in (("true", made["id"]), ("false", ordinary.json()["id"])):
                listed = await call(
                    browser, "GET", w1.id, "/assignments", params={"override": flag}
                )
                assert [a["id"] for a in listed.json()["rows"]] == [expected]

    run(scenario)
    assert audits(db)[-2:] == ["stock.assignment.fifo_override", "stock.assignment"]
    after = rows(db, "SELECT after FROM audit_log WHERE action='stock.assignment.fifo_override'")[
        0
    ][0]
    for key, origin in (("fifo_origins", r1.id), ("origins", r2.id)):
        assert [(o["origin_receipt_id"], Decimal(o["quantity"])) for o in after[key]] == [
            (str(origin), 3)
        ]
    assert after["override_reason"] == WHY
    assert layers(db, w1.id, bolt) == [(r1.id, 4), (r2.id, 2)]
    assert sum(q for _, q in layers(db, w1.id, bolt)) == on_hand(db, w1.id, bolt) == 6


def test_override_spans_two_layers_of_one_receipt(header_db):
    db = header_db
    plant = unit(db, "BU")
    w1 = seed(db, plant.id, "W1")
    bolt = item(db, plant.id)
    r1 = receive(db, w1.id, bolt, "4")
    out = assign(db, w1.id, bolt, "4")
    give_back(db, w1.id, out.id, "2")
    give_back(db, w1.id, out.id, "2")
    in_order = (
        "SELECT id, quantity_remaining FROM stock_layer WHERE warehouse_id=%s "
        "ORDER BY received_at, id"
    )
    two = [key for key, remaining in rows(db, in_order, w1.id) if remaining]
    assert len(two) == 2
    wanted = AssignmentCreate.model_validate(body(bolt, "3", [(r1.id, "3")]))
    got = service(db).assign(w1.id, wanted)
    assert origins(got.origins) == [(r1.id, 3)]
    left = dict(rows(db, in_order, w1.id))
    assert [left[key] for key in two] == [0, 1]  # the first layer in FIFO order gave 2, the next 1
    assert on_hand(db, w1.id, bolt) == sum(left.values()) == 1


def test_refused_overrides_write_nothing(header_db):
    db = header_db
    plant, w1, bolt, r1, r2 = two_receipts(db)
    w2 = seed(db, plant.id, "W2")
    rope = item(db, plant.id, "Rope")
    elsewhere = receive(db, w2.id, bolt, "5")
    other_item = receive(db, w1.id, rope, "5")
    before = written(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def post(data):
                got = await call(browser, "POST", w1.id, "/assignments", data)
                problem = got.json().get("checks", {}).get("problem")
                fields = [e["field"] for e in got.json().get("errors", [])]
                return got.status_code, problem, fields

            for reason in (None, "123456789", "   123456789   "):
                status, _, fields = await post(body(bolt, "1", [(r2.id, "1")], reason))
                assert status == 422 and "override_reason" in fields[0], (reason, fields)
            lone = body(bolt, "1", [(r2.id, "1")])
            del lone["origins"]
            assert (await post(lone))[0] == 422
            assert (await post(body(bolt, "2", [(r2.id, "1"), (r2.id, "1")])))[0] == 422
            assert (await post(body(bolt, "2", [])))[0] == 422
            got = await post(body(bolt, "3", [(r2.id, "2")]))
            assert got[:2] == (422, "origins_mismatch")
            got = await post(body(bolt, "6", [(r2.id, "6")]))
            assert got[:2] == (409, "origin_unavailable")
            for wrong in (elsewhere.id, other_item.id):
                got = await post(body(bolt, "1", [(wrong, "1")]))
                assert got[:2] == (409, "origin_unavailable")

    run(scenario)
    assert written(db) == before


def test_override_needs_the_administrator_only_permission_per_role(header_db):
    db = header_db
    plant, w1, bolt, _, r2 = two_receipts(db)
    sibling = unit(db, "ELSE")
    override = body(bolt, "1", [(r2.id, "1")])
    plain = {"item_id": str(bolt), "quantity": "1", "reason": "x", "location_note": "Roof"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def post(data):
                return (await call(browser, "POST", w1.id, "/assignments", data)).status_code

            hold(db, "warehouse-asset-user", bu(plant.id))
            before = written(db)
            assert await post(override) == 403
            assert written(db) == before
            assert await post(plain) == 201
            regrant(db, ["asset.view"], bu(plant.id))
            assert [await post(override), await post(plain)] == [403, 403]
            regrant(db, ["asset.view", "asset.edit"], bu(sibling.id))  # nothing at this unit
            assert [await post(override), await post(plain)] == [404, 404]

    run(scenario)


def test_only_organization_administrators_may_hold_the_override(header_db):
    db = header_db
    holders = {
        code
        for code, granted in BASELINE_ROLE_PERMISSIONS.items()
        if "asset.fifo_override" in granted
    }
    assert holders == {"organization-administrator"}
    assert rows(
        db,
        "SELECT r.code FROM role r JOIN role_permission p ON p.org_id=r.org_id AND p.role_id=r.id "
        "WHERE p.permission_code='asset.fifo_override' AND r.org_id=%s",
        db[1],
    ) == [("organization-administrator",)]
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    custom = identity.create_role("stock-chief", "Stock chief")
    before = rows(db, "SELECT count(*) FROM audit_log")
    with pytest.raises(ProblemError) as refused:
        identity.grant_permission(custom.id, "asset.fifo_override")
    assert refused.value.code == ErrorCode.CONFLICT
    assert refused.value.checks == {"problem": "permission_reserved"}
    assert rows(db, "SELECT count(*) FROM role_permission WHERE role_id=%s", custom.id) == [(0,)]
    assert rows(db, "SELECT count(*) FROM audit_log") == before
    admin = identity.create_role("organization-administrator", "x", is_system=True)
    identity.revoke_permission(admin.id, "asset.fifo_override")
    assert identity.grant_permission(admin.id, "asset.fifo_override") is True


def test_two_overrides_of_one_receipt_exactly_one_wins(header_db):
    db = header_db
    _, w1, bolt, _, r2 = two_receipts(db)  # 10 on hand, 5 of them from r2

    def take(svc):
        return svc.assign(w1.id, AssignmentCreate.model_validate(body(bolt, "3", [(r2.id, "3")])))

    results = race(db, [take, take])
    refused = [r for r in results if isinstance(r, ProblemError)]
    assert len(refused) == 1 and refused[0].checks == {"problem": "origin_unavailable"}, results
    assert sum(q for _, q in layers(db, w1.id, bolt)) == on_hand(db, w1.id, bolt) == 7


def test_override_conceals_foreign_tenants(header_db):
    db = header_db
    theirs = unit(db, "T1", org=db[2])
    made = seed(db, theirs.id, "TW", org=db[2])
    their_item = item(db, theirs.id, org=db[2])
    _, w1, bolt, _, r2 = two_receipts(db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)  # organization administrator of the other tenant
            data = body(their_item, "1", [(r2.id, "1")])
            assert (await call(browser, "POST", made.id, "/assignments", data)).status_code == 404

    run(scenario)
