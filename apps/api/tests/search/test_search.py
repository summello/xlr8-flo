"""XFN-001, SEC-008: global search shows exactly what each record's own route shows."""

import asyncio
import json

import pytest

from flo.api.health import app
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS, ScopeType, role_code
from tests.isolation.test_real_sessions import client
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.search.world import (
    LEGAL,
    TRADING,
    TYPES,
    bu,
    find,
    ids,
    on_project,
    organization,
    regrant,
    search_world,  # noqa: F401
    signed_in,
)
from tests.vendors.test_sensitive import ACCOUNT, PAYLOAD, TAX, call

ROLES = sorted(str(code) for code in BASELINE_ROLE_PERMISSIONS)
DETAIL = {
    "project": "/api/v1/projects/",
    "requisition": "/api/v1/requisitions/",
    "rfq": "/api/v1/sourcing/rfqs/",
    "purchase_order": "/api/v1/purchase-orders/",
    "vendor": "/api/v1/vendors/",
}


def records(w):
    """name -> (type, id, number)"""
    out = {
        n: ("project", getattr(w, n).id, getattr(w, n).number) for n in ("PA", "SA", "PA1", "PB")
    }
    for name in ("RA", "SRA", "RA1", "RB"):
        out[name] = ("requisition", getattr(w, name).id, getattr(w, name).number)
    out["QA"] = ("rfq", w.QA.id, w.QA.number)
    out["POA"] = ("purchase_order", w.POA.id, w.POA.number)
    out["V"] = ("vendor", w.V[0], w.V[1])
    return out


async def found(browser, w, *names):
    """The named records that a search for their own number returns, and every hit seen."""
    seen, hits = set(), set()
    for name in names:
        type_, id, number = records(w)[name]
        groups = await find(browser, number, limit=10)
        hits |= {(t, h["id"]) for t, g in groups.items() for h in g["hits"]}
        if str(id) in ids(groups, type_):
            seen.add(name)
    return seen, hits


def run(scenario):
    async def go():
        async with client(app) as browser:
            await scenario(browser)

    asyncio.run(go())


@pytest.mark.parametrize("role", ROLES)
def test_each_baseline_role_at_a_unit(world, role):
    w = world
    held = {str(p) for p in BASELINE_ROLE_PERMISSIONS[role_code(role)]}
    expected = set()
    for permission, names in (
        ("project.read", ("PA", "SA", "PA1")),
        ("requisition.view", ("RA", "SRA", "RA1")),
        ("rfq.view", ("QA",)),
        ("purchase_order.view", ("POA",)),
    ):
        if permission in held:
            expected |= set(names)

    async def scenario(browser):
        user = await signed_in(w, browser)
        regrant(w, user, role, bu(w.bu_a))
        seen, hits = await found(browser, w, *records(w))
        assert seen == expected
        for type_, id in hits:  # R4: every hit is readable at its own route by the same user
            detail = await browser.get(DETAIL[type_] + id)
            assert detail.status_code == 200, (type_, detail.text)

    run(scenario)


def test_vendors_need_an_organization_grant(world):
    w = world
    holders = [
        r for r in ROLES if "vendor.view" in map(str, BASELINE_ROLE_PERMISSIONS[role_code(r)])
    ]
    assert holders

    async def scenario(browser):
        user = await signed_in(w, browser)
        for role in holders:
            for q in (w.V[1], TRADING):
                regrant(w, user, role, organization(w))
                groups = await find(browser, q)
                assert ids(groups, "vendor") == [str(w.V[0])], (role, q)
                detail = await browser.get(DETAIL["vendor"] + str(w.V[0]))
                assert detail.status_code == 200
                regrant(w, user, role, bu(w.bu_a))
                assert (await find(browser, q))["vendor"] == {
                    "type": "vendor",
                    "hits": [],
                    "more": False,
                }

    run(scenario)


def test_organization_and_other_unit_administrator(world):
    w = world

    async def scenario(browser):
        user = await signed_in(w, browser)
        assert (await found(browser, w, "PB", "RB"))[0] == {"PB", "RB"}
        regrant(w, user, "organization-administrator", bu(w.bu_b))
        seen, _ = await found(browser, w, "PB", "RB", "PA", "RA", "QA", "POA")
        assert seen == {"PB", "RB"}

    run(scenario)


def test_unit_grants_reach_the_units_beneath(world):
    w = world

    async def scenario(browser):
        user = await signed_in(w, browser)
        regrant(w, user, "project-manager", bu(w.bu_a))
        assert (await found(browser, w, "PA1", "RA1"))[0] == {"PA1", "RA1"}
        regrant(w, user, "project-manager", bu(w.ou))
        seen, _ = await found(browser, w, "PA1", "RA1", "PA", "SA", "RA")
        assert seen == {"PA1", "RA1"}

    run(scenario)


def test_project_grants_follow_roll_down(world):
    w = world

    async def scenario(browser):
        user = await signed_in(w, browser)
        regrant(w, user, "project-manager", on_project(w.PA.id))
        assert (await found(browser, w, "PA", "SA", "RA"))[0] == {"PA", "SA", "RA"}
        w.identity.register_scope(
            ScopeType.PROJECT, w.SA.id, ScopeType.PROJECT, w.PA.id, roll_down=False
        )
        assert (await found(browser, w, "PA", "SA", "RA"))[0] == {"PA", "RA"}
        regrant(w, user, "project-manager", on_project(w.SA.id))
        assert (await found(browser, w, "PA", "SA", "RA"))[0] == {"SA"}

    run(scenario)


def test_names_match_as_each_list_does(world):
    w = world

    async def scenario(browser):
        await signed_in(w, browser)
        for type_, q, id in (
            ("project", w.PA.name[:4], w.PA.id),
            ("requisition", w.RA.title[1:], w.RA.id),
            ("rfq", w.QA.title[:4], w.QA.id),
            ("purchase_order", TRADING, w.POA.id),
            ("vendor", LEGAL, w.V[0]),
        ):
            groups = await find(browser, q, limit=10)
            assert str(id) in ids(groups, type_), (type_, q)
        labels = (await find(browser, TRADING))["purchase_order"]["hits"]
        assert [h["label"] for h in labels] == [TRADING]

    run(scenario)


def test_nothing_visible_and_nothing_matching_look_the_same(world):
    w = world

    async def groups(browser, q):
        response = await browser.get("/api/v1/search", params={"q": q})
        assert response.status_code == 200
        return response.json()["groups"]

    async def scenario(browser):
        user = await signed_in(w, browser)
        nothing = await groups(browser, "zz-no-such")
        regrant(w, user, "executive-viewer", bu(w.bu_a))
        hidden = await groups(browser, w.PA.number)
        assert json.dumps(hidden) == json.dumps(nothing)
        assert [g["type"] for g in hidden] == TYPES
        assert all(g["hits"] == [] and g["more"] is False for g in hidden)

    run(scenario)


def test_more_counts_only_visible_matches(world):
    w = world

    async def scenario(browser):
        user = await signed_in(w, browser)
        everything = await find(browser, "Request", limit=1)
        assert len(everything["requisition"]["hits"]) == 1
        assert everything["requisition"]["more"] is True
        # "Project" names PA1 and PB (and others); BU-B sees only PB.
        regrant(w, user, "project-manager", bu(w.bu_b))
        mine = await find(browser, "Project", limit=1)
        assert ids(mine, "project") == [str(w.PB.id)]
        assert mine["project"]["more"] is False

    run(scenario)


def test_masked_values_never_match_or_appear(world):
    w = world

    async def scenario(browser):
        await signed_in(w, browser)
        put = await call(browser, "PUT", f"/{w.V[0]}/sensitive", PAYLOAD, 0)
        assert put.status_code == 200, put.text
        for q in (TAX, TAX[-4:], ACCOUNT):
            response = await browser.get("/api/v1/search", params={"q": q})
            assert response.status_code == 200
            assert response.json()["groups"][-1] == {"type": "vendor", "hits": [], "more": False}
            body = response.text.replace(json.dumps(q), "")  # the echoed query
            for secret in (TAX, TAX[-4:], ACCOUNT):
                assert secret not in body, (q, secret)

    run(scenario)


def test_revocation_applies_to_the_next_search(world):
    w = world

    async def scenario(browser):
        user = await signed_in(w, browser)
        grant = regrant(w, user, "project-manager", bu(w.bu_a))
        assert (await found(browser, w, "PA"))[0] == {"PA"}
        assert w.identity.revoke_role(grant.id)
        assert (await found(browser, w, "PA"))[0] == set()

    run(scenario)


def test_validation_and_literal_wildcards(world):
    w = world

    async def scenario(browser):
        await signed_in(w, browser)
        for params in (
            {"q": ""},
            {"q": "a"},
            {"q": "  a  "},
            {"q": "x" * 101},
            {"q": "PA", "limit": 0},
            {"q": "PA", "limit": 11},
        ):
            response = await browser.get("/api/v1/search", params=params)
            assert response.status_code == 422, params
        short = await browser.get("/api/v1/search", params={"q": "  a  "})
        assert short.json()["checks"]["problem"] == "invalid_search"
        assert all(g["hits"] == [] for g in (await find(browser, "%_")).values())
        echoed = await browser.get("/api/v1/search", params={"q": "  Zephyr "})
        assert echoed.json()["q"] == "Zephyr"

    run(scenario)


def test_no_session_is_401(world):
    async def scenario(browser):
        assert (await browser.get("/api/v1/search", params={"q": "PA"})).status_code == 401

    run(scenario)
