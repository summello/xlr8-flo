"""RPT-008, D-57..D-59, D-63 (E15-S16): governed shared dashboard views."""

import asyncio
import json
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS, AuthorizationTarget
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.reporting.schemas import SharedViewWrite
from flo.modules.reporting.service import SharedViewService
from tests.isolation.test_real_sessions import client, headers, login
from tests.reporting.test_dimensions import make_group
from tests.reporting.test_row_authorization import bootstrap_db as bootstrap_db
from tests.reporting.test_row_authorization import bu, granted, on_project
from tests.reporting.test_row_authorization import empty_database as empty_database
from tests.reporting.test_row_authorization import header_db as header_db
from tests.reporting.test_row_authorization import world as world
from tests.requisitions.test_header import org_svc
from tests.requisitions.test_lifecycle import sql

URL = "/api/v1/reporting/shared-views"
READERS = {
    "organization-administrator",
    "project-administrator",
    "project-manager",
    "budget-finance-user",
    "executive-viewer",
    "auditor",
}
ROLES = sorted(str(role) for role in BASELINE_ROLE_PERMISSIONS)


def organization(w):
    return AuthorizationTarget.organization(w.db[1])


def ou(w):
    return org_svc(w.db).create_unit(
        OrgUnitCreate(code="A1", name="A1", kind="ou", parent_id=w.bu_a.id)
    )


def definition(name="Board pack", **changes):
    return {"name": name, "grain": "month", "period": "ytd", **changes}


def seed(w, name, org=None, **target):
    """Publish through the service, as the tenant's administrator."""
    service = SharedViewService(w.db[0], Scope(org or w.db[1]), w.db[3])
    return service.publish(SharedViewWrite(**definition(name, **target)), granted(w, w.db[3]))


def custom_role(w, code, *permissions):
    role = w.identity.create_role(code, code)
    for permission in permissions:
        w.identity.grant_permission(role.id, permission)
    return role


def only(w, *grants):
    """The signed-in administrator holds exactly these (role, target) grants."""
    db = w.db
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1]))
    for role, target in grants:
        w.identity.grant_role(db[3], w.roles[role].id if isinstance(role, str) else role.id, target)


@asynccontextmanager
async def signed_in(email="admin@example.test"):
    async with client(app) as browser:
        await login(browser, email)
        yield browser


async def send(browser, method, path="", body=None, if_match=None, key=None):
    sent = headers(browser, key or uuid4().hex)
    if if_match is not None:
        sent["If-Match"] = if_match
    return await browser.request(method, URL + path, json=body, headers=sent)


async def names(browser):
    response = await browser.get(URL)
    assert response.status_code == 200, response.text
    return {view["name"] for view in response.json()["views"]}


def views(w):
    return sql(w.db, "SELECT name, status, version FROM shared_view ORDER BY name")


def audits(w, action=None):
    rows = sql(
        w.db,
        "SELECT action, before, after FROM audit_log WHERE target_type='shared_view' "
        "ORDER BY occurred_at",
    )
    parsed = [
        (a, *(json.loads(x) if isinstance(x, str) else x for x in (b, c))) for a, b, c in rows
    ]
    return [row for row in parsed if action is None or row[0] == action]


def problem(response, status, code=None):
    assert response.status_code == status, response.text
    if code is not None:
        assert response.json()["checks"] == {"problem": code}, response.text


@pytest.mark.parametrize("role", ROLES)
def test_each_baseline_role_publishes_and_lists_as_decided(world, role):
    w = world
    seed(w, "Seeded")

    async def scenario():
        async with signed_in() as browser:
            only(w, (role, organization(w)))
            listed = (await browser.get(URL)).json()
            published = await send(browser, "POST", body=definition())
            return listed, published

    listed, published = asyncio.run(scenario())
    assert len(ROLES) == 12
    admin = role == "organization-administrator"
    assert published.status_code == (201 if admin else 403), published.text
    assert [v["name"] for v in listed["views"]] == (["Seeded"] if role in READERS else [])
    assert listed["can_publish"] is admin


def test_readers_list_only_views_whose_target_they_can_read(world):
    w = world
    child = ou(w)
    for name, target in {
        "org": {},
        "bu-a": {"unit_id": w.bu_a.id},
        "ou-a1": {"unit_id": child.id},
        "bu-b": {"unit_id": w.bu_b.id},
        "pa": {"project_id": w.PA.id},
        "sa": {"project_id": w.SA.id},
    }.items():
        seed(w, name, **target)

    async def scenario():
        async with signed_in() as browser:
            seen = []
            for grant in (
                ("executive-viewer", organization(w)),
                ("project-manager", bu(w.bu_a)),
                ("project-manager", bu(child)),
                ("project-administrator", on_project(w.PA)),
                ("requestor", organization(w)),
            ):
                only(w, grant)
                seen.append(await names(browser))
            only(w, ("project-administrator", on_project(w.PA)))
            return seen, granted(w, w.db[3])

    seen, at_project = asyncio.run(scenario())
    everything, unit_a, unit_a1, project_a, nothing = seen
    assert everything == {"org", "bu-a", "ou-a1", "bu-b", "pa", "sa"}
    assert unit_a == {"bu-a", "ou-a1", "pa", "sa"}
    assert unit_a1 == {"ou-a1"}  # grants never flow up
    assert project_a == {
        name for name, row in (("pa", w.PA), ("sa", w.SA)) if row.id in at_project.project_ids
    }
    assert "pa" in project_a
    assert nothing == set()


def test_report_publish_counts_only_at_the_organisation(world):
    w = world
    role = custom_role(w, "publisher", "report.publish", "report.view")
    body = definition(unit_id=str(w.bu_a.id))

    async def scenario():
        async with signed_in() as browser:
            only(w, (role, bu(w.bu_a)))
            below = await send(browser, "POST", body=body)
            listed = (await browser.get(URL)).json()
            only(w, (role, organization(w)))
            return below, listed, await send(browser, "POST", body=body)

    below, listed, above = asyncio.run(scenario())
    assert below.status_code == 403, below.text
    assert listed["can_publish"] is False
    assert above.status_code == 201, above.text


def test_a_publisher_cannot_reach_unreadable_targets(world):
    w = world
    role = custom_role(w, "publisher", "report.publish")
    hidden = seed(w, "Hidden", unit_id=w.bu_b.id)

    async def scenario():
        async with signed_in() as browser:
            only(w, (role, organization(w)), ("project-manager", bu(w.bu_a)))
            post = lambda **target: send(browser, "POST", body=definition(**target))  # noqa: E731
            assert (await post(unit_id=str(w.bu_b.id))).status_code == 404
            assert (await post(project_id=str(w.PB.id))).status_code == 404
            assert (await post()).status_code == 403
            own = await post(name="Mine", unit_id=str(w.bu_a.id))
            assert own.status_code == 201, own.text
            path = f"/{hidden.id}"
            readable = definition(unit_id=str(w.bu_a.id))
            assert (await send(browser, "PUT", path, readable, "1")).status_code == 404
            assert (await send(browser, "POST", path + "/retire", None, "1")).status_code == 404
            moved = definition("Mine", unit_id=str(w.bu_b.id))
            path = f"/{own.json()['id']}"
            assert (await send(browser, "PUT", path, moved, "1")).status_code == 404

    asyncio.run(scenario())
    assert views(w) == [("Hidden", "published", 1), ("Mine", "published", 1)]
    assert [action for action, *_ in audits(w)] == ["shared_view.publish"] * 2
    [(unit_id,)] = sql(w.db, "SELECT unit_id FROM shared_view WHERE name='Mine'")
    assert unit_id == w.bu_a.id


def test_invalid_definitions_write_nothing(world):
    w = world
    invalid = [
        definition(""),
        definition("   "),
        definition("n" * 61),
        definition(unit_id=str(w.bu_a.id), project_id=str(w.PA.id)),
        definition(grain="range"),
        definition(period="life"),
        definition(period="range", from_date="2026-04-01"),
        definition(from_date="2026-04-01"),
        definition(period="range", from_date="2026-05-01", to_date="2026-04-01"),
        definition(org_id=str(w.db[1])),
    ]

    async def scenario():
        async with signed_in() as browser:
            refused = [await send(browser, "POST", body=body) for body in invalid]
            unknown = await send(browser, "POST", body=definition(unit_id=str(uuid4())))
            return refused, unknown

    refused, unknown = asyncio.run(scenario())
    for body, response in zip(invalid, refused, strict=True):
        assert response.status_code == 422, (body, response.text)
    assert unknown.status_code == 404, unknown.text
    assert views(w) == []
    assert audits(w) == []


def test_publish_audits_once_and_replays(world):
    w = world
    body = definition(period="range", from_date="2026-04-01", to_date="2026-06-30")

    async def scenario():
        async with signed_in() as browser:
            return [await send(browser, "POST", body=body, key="publish-1") for _ in range(2)]

    first, replay = asyncio.run(scenario())
    assert first.status_code == 201, first.text
    assert first.headers["ETag"] == '"1"'
    assert replay.json() == first.json()
    assert views(w) == [("Board pack", "published", 1)]
    assert sql(w.db, "SELECT created_by FROM shared_view") == [(w.db[3],)]
    [(action, before, after)] = audits(w)
    assert (action, before) == ("shared_view.publish", None)
    assert after == {
        **body,
        "unit_id": None,
        "project_id": None,
        "tag_ids": [],
        "no_value_ids": [],
        "status": "published",
    }


def test_update_needs_the_current_version_and_audits_only_changes(world):
    w = world
    view = seed(w, "Board pack")
    path, renamed = f"/{view.id}", definition("Quarterly")

    async def scenario():
        async with signed_in() as browser:
            return [
                await send(browser, "PUT", path, renamed, if_match)
                for if_match in (None, '"9"', '"1"')
            ]

    missing, old, ok = asyncio.run(scenario())
    problem(missing, 400, "if_match_required")
    problem(old, 409, "stale_version")
    assert ok.status_code == 200, ok.text
    assert (ok.json()["version"], ok.headers["ETag"]) == (2, '"2"')
    assert audits(w, "shared_view.update") == [
        ("shared_view.update", {"name": "Board pack"}, {"name": "Quarterly"})
    ]


def test_retire_is_one_way_audited_and_concealed(world):
    w = world
    view = seed(w, "Board pack")
    path = f"/{view.id}"
    role = custom_role(w, "publisher", "report.publish")

    async def scenario():
        async with signed_in() as browser:
            retired = await send(browser, "POST", path + "/retire", None, "1")
            assert retired.status_code == 200, retired.text
            assert (retired.json()["status"], retired.headers["ETag"]) == ("retired", '"2"')
            assert await names(browser) == set()
            again = await send(browser, "POST", path + "/retire", None, "2")
            problem(again, 409, "already_retired")
            problem(await send(browser, "PUT", path, definition(), "2"), 409, "retired")
            only(w, ("executive-viewer", organization(w)))
            assert await names(browser) == set()
            only(w, (role, organization(w)), ("project-manager", bu(w.bu_a)))
            unseen = await send(browser, "POST", path + "/retire", None, "2")
            assert unseen.status_code == 404, unseen.text

    asyncio.run(scenario())
    assert audits(w, "shared_view.retire") == [
        (
            "shared_view.retire",
            {"status": "published", "version": 1},
            {"status": "retired", "version": 2},
        )
    ]


def test_shared_view_routes_conceal_foreign_tenants(world):
    w = world
    theirs = [
        seed(w, "One"),
        seed(w, "Two", unit_id=w.bu_a.id),
        seed(w, "Three", project_id=w.PA.id),
    ]
    before = views(w)

    async def scenario():
        async with signed_in("second@example.test") as browser:
            assert await names(browser) == set()
            for view in theirs:
                path = f"/{view.id}"
                assert (await send(browser, "PUT", path, definition(), "1")).status_code == 404
                retired = await send(browser, "POST", path + "/retire", None, "1")
                assert retired.status_code == 404, retired.text
            for target in ({"unit_id": str(w.bu_a.id)}, {"project_id": str(w.PA.id)}):
                response = await send(browser, "POST", body=definition(**target))
                assert response.status_code == 404, response.text

    asyncio.run(scenario())
    assert views(w) == before


def test_a_filtered_view_is_stored_sorted_unique_and_audited_by_field(world):
    w = world
    funding, tags = make_group(w, "Funding Source", ("Grant", "Loan"))
    risk, _ = make_group(w, "Risk Tier", ("High",), selection="single")
    ids = sorted(str(i) for i in tags.values())
    body = definition(tag_ids=[ids[1], ids[0], ids[1]], no_value_ids=[str(risk.id)] * 2)

    async def scenario():
        async with signed_in() as browser:
            made = await send(browser, "POST", body=body)
            assert made.status_code == 201, made.text
            empty = await send(browser, "POST", body=definition("Plain"))
            assert empty.status_code == 201, empty.text
            listed = (await browser.get(URL)).json()["views"]
            changed = definition(tag_ids=[ids[0]], no_value_ids=[str(risk.id)])
            updated = await send(browser, "PUT", f"/{made.json()['id']}", changed, "1")
            assert updated.status_code == 200, updated.text
            return listed

    listed = asyncio.run(scenario())
    filters = {v["name"]: (v["tag_ids"], v["no_value_ids"]) for v in listed}
    assert filters == {"Board pack": (ids, [str(risk.id)]), "Plain": ([], [])}
    assert audits(w, "shared_view.update") == [
        ("shared_view.update", {"tag_ids": ids}, {"tag_ids": [ids[0]]})
    ]


def test_filters_the_publisher_cannot_use_write_nothing(world):
    """SEC-008, TEN-010: unknown, foreign, non-reportable and hidden ids get one answer."""
    w = world
    _, theirs = make_group(w, "Theirs", ("X",), org=w.db[2])
    _, private = make_group(w, "Private", ("P",), reportable=False)
    _, scoped = make_group(w, "Unit B", ("B",), unit_id=w.bu_b.id)
    _, mine = make_group(w, "Mine", ("M",))
    role = custom_role(w, "publisher", "report.publish")
    refused = [uuid4(), *theirs.values(), *private.values(), *scoped.values()]
    unit = str(w.bu_a.id)

    async def scenario():
        async with signed_in() as browser:
            only(w, (role, organization(w)), ("project-manager", bu(w.bu_a)))
            post = lambda **extra: send(browser, "POST", body=definition(unit_id=unit, **extra))  # noqa: E731
            answers = [await post(tag_ids=[str(i)]) for i in refused]
            answers.append(await post(no_value_ids=[str(uuid4())]))
            for response in answers:
                problem(response, 422, "not_reportable")
            assert len({r.json()["detail"] for r in answers}) == 1
            assert (await post(tag_ids=[str(uuid4()) for _ in range(11)])).status_code == 422
            tagged = [str(i) for i in mine.values()]
            project = definition(project_id=str(w.PA.id), tag_ids=tagged)
            assert (await send(browser, "POST", body=project)).status_code == 422
            return answers

    asyncio.run(scenario())
    assert views(w) == []
    assert audits(w) == []
