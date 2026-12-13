"""GET /documents/{type}/{id}/tags/options through the real stack (E24-S08 P1)."""

import asyncio
from uuid import UUID, uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.service import LabelService
from flo.modules.vendors.schemas import SubmitCreate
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
from tests.collaboration.test_subscriptions import regrant
from tests.customfields.test_document_tag_routes import group, hold, put, tags_url
from tests.customfields.test_required_tags_submit import po_one, submittable_project
from tests.isolation.test_real_sessions import client, login
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_required_tags import required, tag
from tests.vendors.test_changes import ready as vendor_ready
from tests.vendors.test_changes import service as vendor_service
from tests.vendors.test_changes import vdb as vdb


def options_url(row, kind="project"):
    return f"{tags_url(row, kind)}/options"


async def options(browser, row, kind="project"):
    answer = await browser.get(options_url(row, kind))
    assert answer.status_code == 200, answer.text
    return answer.json()


def names(body):
    return {g["name"] for g in body["groups"]}


def test_readable_groups_only_and_outcomes(collaboration_db):
    db, _, _, _, project = collaboration_db
    group(db, "Open", "a", required_on=["project"])
    group(db, "Secret", "s", read_permission="project.approve")
    group(db, "Elsewhere", "e", document_types=["requisition"])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            hold(db, "project.read", "project.update")
            body = await options(browser, project)
            assert names(body) == {"Open"} and "Secret" not in str(body)
            only = body["groups"][0]
            assert only["required"] and only["editable"] and only["chosen"] == []
            assert body["can_edit"] and not body["final"] and not body["can_manage_groups"]
            hold(db, "project.read", "project.approve", "master.manage")
            body = await options(browser, project)
            assert names(body) == {"Open", "Secret"} and body["can_manage_groups"]
            assert not body["can_edit"] and not any(g["editable"] for g in body["groups"])
            regrant(db, db[3], "record-only")
            assert (await browser.get(options_url(project))).status_code == 403
            db[0].execute("DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db[1], db[3]))
            assert (await browser.get(options_url(project))).status_code == 404

    asyncio.run(scenario())


def test_unit_scope_retired_and_final(collaboration_db):
    db, _, _, _, project = collaboration_db
    from tests.requisitions.test_header import unit

    group(db, "Here", "h", unit_id=project.bu_id)
    group(db, "Away", "w", unit_id=unit(db, "AWAY").id)
    open_, (x, y, z) = group(db, "Open", "x", "y", "z", selection="multi")
    gone, (g,) = group(db, "Gone", "g")
    unused, _ = group(db, "Gone unused", "u")
    labels = LabelService(db[0], Scope(db[1]), db[3])

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await put(browser, project, {open_: [x], gone: [g]})).status_code == 200
            labels.retire_tag(UUID(open_), UUID(x), '"1"')
            labels.retire_tag(UUID(open_), UUID(y), '"1"')
            labels.retire_group(UUID(gone), '"1"')
            labels.retire_group(UUID(unused), '"1"')
            body = await options(browser, project)
            assert names(body) == {"Here", "Open", "Gone"}
            by_name = {row["name"]: row for row in body["groups"]}
            assert {(t["id"], t["retired"]) for t in by_name["Open"]["tags"]} == {
                (x, True),
                (z, False),
            }
            assert by_name["Gone"]["retired"] and not by_name["Gone"]["editable"]
            assert by_name["Gone"]["chosen"] == [g]
            assert body["final"] is False
            db[0].execute(
                "UPDATE project SET status='approval_pending' WHERE org_id=%s AND id=%s",
                (db[1], project.id),
            )
            assert (await options(browser, project))["final"] is True

    asyncio.run(scenario())


def test_a_unit_group_reaches_a_descendant_units_project(header_db):
    db = header_db
    row = submittable_project(db)
    from tests.requisitions.test_header import unit

    parent = unit(db, "PARENT")
    db[0].execute("UPDATE org_unit SET parent_id=%s WHERE id=%s", (parent.id, row.bu_id))
    group(db, "Above", "a", unit_id=parent.id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert names(await options(browser, row)) == {"Above"}

    asyncio.run(scenario())


def test_po_can_edit_follows_the_status(lifecycle_db):
    db, _ = lifecycle_db
    po = po_one(db)
    required(db, kind="purchase_order")

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def can_edit():
                return (await options(browser, po, "purchase_order"))["can_edit"]

            hold(db, "purchase_order.view", "purchase_order.create")
            assert await can_edit() is True
            db[0].execute("UPDATE purchase_order SET status='issued' WHERE id=%s", (po.id,))
            assert await can_edit() is False
            hold(db, "purchase_order.view", "purchase_order.amend")
            assert await can_edit() is True
            hold(db, "purchase_order.view")
            assert await can_edit() is False

    asyncio.run(scenario())


def test_vendor_editor_can_edit_while_pending(vdb):
    db, _ = vdb
    vendor = vendor_ready(db)
    name, tag_id = required(db, kind="vendor")
    tag(db, "vendor", vendor.id, name, tag_id)
    vendor_service(db).submit(vendor.id, SubmitCreate())

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            body = await options(browser, vendor, "vendor")
            assert body["can_edit"] and body["final"]
            hold(db, "vendor.view")
            assert (await options(browser, vendor, "vendor"))["can_edit"] is False

    asyncio.run(scenario())


def test_tag_options_foreign_tenant_is_404(collaboration_db):
    db, _, req, foreign, project = collaboration_db

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await browser.get(options_url(foreign, "requisition"))).status_code == 404
            assert (await browser.get(options_url(project, "invoice"))).status_code == 404
            assert (await browser.get(options_url(project, "bid"))).status_code == 404
            missing = f"/api/v1/documents/project/{uuid4()}/tags/options"
            assert (await browser.get(missing)).status_code == 404
            async with client(app) as other:
                await login(other, email="second@example.test")
                for row, kind in ((req, "requisition"), (project, "project")):
                    assert (await other.get(options_url(row, kind))).status_code == 404

    asyncio.run(scenario())
