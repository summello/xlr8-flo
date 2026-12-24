"""GET/PUT /documents/{type}/{id}/tags through the real stack (E24-S07)."""

import asyncio
from uuid import UUID, uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import LabelGroupCreate, LabelTagCreate
from flo.modules.customfields.service import LabelService
from flo.modules.identity.service import AuthorizationTarget, IdentityAuthorizationService
from tests.collaboration.conftest import (
    bootstrap_db as bootstrap_db,
)
from tests.collaboration.conftest import (
    collaboration_db as collaboration_db,
)
from tests.collaboration.conftest import (
    empty_database as empty_database,
)
from tests.collaboration.conftest import (
    header_db as header_db,
)
from tests.collaboration.test_attachments import audits
from tests.collaboration.test_subscriptions import regrant
from tests.isolation.test_real_sessions import client, headers, login


def tags_url(row, kind="project"):
    return f"/api/v1/documents/{kind}/{row.id}/tags"


def group(db, name, *tags, scope=None, **changes):
    """A group on projects and its tag ids (created by the administrator)."""
    svc = LabelService(db[0], scope or Scope(db[1]), db[3])
    made = svc.create_group(
        LabelGroupCreate.model_validate(
            {"name": name, "selection": "single", "document_types": ["project"]} | changes
        )
    )
    return str(made.id), [str(svc.create_tag(made.id, LabelTagCreate(name=t)).id) for t in tags]


def hold(db, *permissions):
    """The signed-in user holds only these permissions, at the organization."""
    db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], db[3]))
    auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    role = auth.create_role(f"r{uuid4().hex[:8]}", "Test role")
    for permission in ("record.read", *permissions):
        auth.grant_permission(role.id, permission)
    auth.grant_role(db[3], role.id, AuthorizationTarget.organization(db[1]))


def put(browser, row, groups, kind="project"):
    return browser.put(
        tags_url(row, kind), json={"groups": groups}, headers=headers(browser, uuid4().hex)
    )


def test_get_put_replace_and_the_e16_rules_surface_unchanged(collaboration_db):
    db, _, _, _, project = collaboration_db
    one, (a, b) = group(db, "One", "a", "b")
    many, (c, d) = group(db, "Many", "c", "d", selection="multi")
    other, (o,) = group(db, "Other", "o", document_types=["requisition"])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await browser.get(tags_url(project))).json() == []
            done = await put(browser, project, {one: [a], many: [c, d]})
            assert done.status_code == 200, done.text
            assert {(t["group_name"], t["tag_name"]) for t in done.json()} == {
                ("One", "a"),
                ("Many", "c"),
                ("Many", "d"),
            }
            assert audits(db, "document_tags.set") == 1
            # replaces only the named group; an unchanged PUT writes nothing
            again = await put(browser, project, {one: [b]})
            assert {t["tag_name"] for t in again.json()} == {"b", "c", "d"}
            await put(browser, project, {one: [b]})
            assert audits(db, "document_tags.set") == 2
            assert (await browser.get(tags_url(project))).json() == again.json()
            two = await put(browser, project, {one: [a, b]})
            assert two.status_code == 422 and two.json()["checks"]["problem"] == "single_select"
            closed = await put(browser, project, {other: [o]})
            assert closed.json()["checks"]["problem"] == "group_not_applicable"
            assert (await put(browser, project, {one: [a], "x": []})).status_code == 422
            assert (await put(browser, project, {})).status_code == 200
            bad = await browser.put(
                tags_url(project),
                json={"groups": {}, "org_id": str(uuid4())},
                headers=headers(browser, uuid4().hex),
            )
            assert bad.status_code == 422
            assert (await browser.get(tags_url(project, "invoice"))).status_code == 404
            assert (await put(browser, project, {}, "invoice")).status_code == 404
            # a type that is not taggable (registered for attachments only) is a 404 too
            assert (await browser.get(tags_url(project, "bid"))).status_code == 404

    asyncio.run(scenario())


def test_retired_tag_and_unit_scope(collaboration_db):
    db, _, _, _, project = collaboration_db
    from tests.requisitions.test_header import unit

    mine, (m,) = group(db, "Mine", "m", unit_id=project.bu_id)
    away, (w,) = group(db, "Away", "w", unit_id=unit(db, "AWAY").id)
    open_, (x, y) = group(db, "Open", "x", "y", selection="multi")
    LabelService(db[0], Scope(db[1]), db[3]).retire_tag(UUID(open_), UUID(y), '"1"')

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await put(browser, project, {mine: [m]})).status_code == 200
            refused = await put(browser, project, {away: [w]})
            assert refused.status_code == 422 and refused.json()["checks"]["problem"] == (
                "group_closed"
            )
            retired = await put(browser, project, {open_: [x, y]})
            assert retired.json()["checks"]["problem"] == "tag_retired"

    asyncio.run(scenario())


def test_per_role_outcomes(collaboration_db):
    db, _, _, _, project = collaboration_db
    one, (a,) = group(db, "One", "a")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            for role, read, write in (("auditor", 200, 403), ("record-only", 403, 403)):
                regrant(db, db[3], role)
                assert (await browser.get(tags_url(project))).status_code == read, role
                assert (await put(browser, project, {one: [a]})).status_code == write, role
            hold(db, "project.read", "project.update")
            assert (await put(browser, project, {one: [a]})).status_code == 200

    asyncio.run(scenario())


def test_field_level_groups_follow_the_callers_permissions(collaboration_db):
    db, _, _, _, project = collaboration_db
    r, (r1, r2) = group(
        db, "R", "r1", "r2", read_permission="project.approve", edit_permission="project.update"
    )
    p, (p1,) = group(db, "P", "p1")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await put(browser, project, {r: [r1], p: [p1]})).status_code == 200
            hold(db, "project.read", "project.update")  # lacks project.approve
            seen = await browser.get(tags_url(project))
            assert {t["group_name"] for t in seen.json()} == {"P"}
            denied = await put(browser, project, {r: [r2]})
            assert denied.status_code == 403
            assert denied.json()["checks"]["problem"] == "tag_forbidden"
            hold(db, "project.read", "project.update", "project.approve")
            assert {t["group_name"] for t in (await browser.get(tags_url(project))).json()} == {
                "R",
                "P",
            }
            assert (await put(browser, project, {r: [r2]})).status_code == 200

    asyncio.run(scenario())


def test_final_document_keeps_required_group_but_allows_a_change(collaboration_db):
    db, _, _, _, project = collaboration_db
    one, (a, b) = group(db, "One", "a", "b", required_on=["project"])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await put(browser, project, {one: [a]})).status_code == 200
            assert (await put(browser, project, {one: []})).status_code == 200  # draft: may empty
            await put(browser, project, {one: [a]})
            db[0].execute(
                "UPDATE project SET status='approval_pending' WHERE org_id=%s AND id=%s",
                (db[1], project.id),
            )
            emptied = await put(browser, project, {one: []})
            assert emptied.status_code == 422 and emptied.json()["checks"]["problem"] == "required"
            assert (await put(browser, project, {one: [b]})).status_code == 200

    asyncio.run(scenario())


def test_requisition_tags_use_its_unit_and_status(collaboration_db):
    db, _, req, _, _ = collaboration_db
    one, (a,) = group(db, "One", "a", document_types=["requisition"])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            done = await put(browser, req, {one: [a]}, "requisition")
            assert done.status_code == 200, done.text
            assert (await browser.get(tags_url(req, "requisition"))).json() == done.json()

    asyncio.run(scenario())


def test_tag_routes_foreign_tenant_is_404(collaboration_db):
    db, _, req, foreign, project = collaboration_db
    one, (a,) = group(db, "One", "a", document_types=["requisition"])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            await put(browser, req, {one: [a]}, "requisition")
            assert (await browser.get(tags_url(foreign, "requisition"))).status_code == 404
            assert (await put(browser, foreign, {one: [a]}, "requisition")).status_code == 404
            async with client(app) as other:
                await login(other, email="second@example.test")
                # org B asks about org A's documents: 404 on both verbs, and A's tags survive
                for row, kind in ((req, "requisition"), (project, "project")):
                    assert (await other.get(tags_url(row, kind))).status_code == 404
                    assert (await put(other, row, {}, kind)).status_code == 404
            assert len((await browser.get(tags_url(req, "requisition"))).json()) == 1

    asyncio.run(scenario())
