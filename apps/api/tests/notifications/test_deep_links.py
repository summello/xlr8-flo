"""A notification link is authorized by the target page's own guard at click time (COL-009)."""

import asyncio
from datetime import timedelta
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals import engine
from flo.modules.approvals.models import WorkflowRepository
from flo.modules.approvals.reminders import run_org as remind
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
    role_code,
)
from flo.modules.notifications.catalogue import LINK_TARGETS
from flo.modules.projects.schemas import RiskCreate
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing import issue
from flo.modules.requisitions.sourcing import notify_requester_lines_cancelled
from flo.modules.vendors import expiry
from flo.modules.vendors.schemas import VendorCreate
from flo.modules.vendors.service import VendorService
from tests.approvals.test_delegation import begin, publish, users_graph
from tests.approvals.test_engine import setup as setup  # noqa: F401  (fixture)
from tests.approvals.test_workflow_definitions import workflow_db as workflow_db  # noqa: F401
from tests.isolation.test_real_sessions import client, login
from tests.notifications.conftest import member, rows
from tests.org.test_bootstrap import admin_id, settings
from tests.purchasing.test_transmission import new_po
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.vendors.test_documents import ON, add, digests, types

ORIGIN = "https://xlr8flo.summello.com"


def identity(db, org=None):
    org = org or db[1]
    actor = admin_id(db[0], "second@example.test") if org == db[2] else db[3]
    return IdentityAuthorizationService(db[0], Scope(org), actor)


def grant(db, user, permissions, target, org=None, role=None):
    with tenant_transaction(db[0], Scope(org or db[1])):
        service = identity(db, org)
        if role is None:
            role = service.create_role(f"r{uuid4().hex[:8]}", "Test role").id
        for permission in permissions:
            service.grant_permission(role, permission)
        service.grant_role(user, role, target)


def actor(db, email, permissions=(), target=None, org=None):
    """A member holding exactly `permissions` at `target` (default: the organization)."""
    org = org or db[1]
    user = member(db, email, org=org)
    db[0].execute("DELETE FROM user_role WHERE user_id=%s", (user,))
    grant(db, user, permissions, target or AuthorizationTarget.organization(org), org=org)
    return user


def bu(unit_id):
    return AuthorizationTarget(ScopeType.BU, unit_id)


def get(email, path):
    async def scenario():
        async with client(app) as browser:
            await login(browser, email=email, enroll=False)
            return await browser.get(path)

    return asyncio.run(scenario())


def inbox_links(email):
    return [i["link"] for i in get(email, "/api/v1/notifications").json()["items"]]


def api_path(link):
    for pattern, api in LINK_TARGETS:
        if pattern.fullmatch(link):
            return api.format(id=link.rsplit("/", 1)[1])
    raise AssertionError(link)


def check_record(db, link, unit_id, permission):
    """reader 200, same scope without the read 403, unrelated unit 404."""
    other = unit(db, f"X{uuid4().hex[:6]}")
    prefix = uuid4().hex[:6]
    actor(db, f"{prefix}-noread@example.test", ("budget.read",), bu(unit_id))
    actor(db, f"{prefix}-away@example.test", (permission,), bu(other.id))
    path = api_path(link)
    assert get("reader@example.test", path).status_code == 200
    assert get(f"{prefix}-noread@example.test", path).status_code == 403
    assert get(f"{prefix}-away@example.test", path).status_code == 404


def outcome(db, document_type, document_id, recipient):
    with tenant_transaction(db[0], Scope(db[1])):
        engine.notify_outcome(
            WorkflowRepository(db[0], Scope(db[1])),
            {
                "id": uuid4(),
                "status": "approved",
                "document_type": document_type,
                "document_id": document_id,
                "requester_id": recipient,
            },
        )


def record_scene(db):
    """An approved PO, its requisition and project, and a reader of all three on that unit."""
    po = new_po(db)  # not yet issued, so its requester can still be swapped
    [(requisition, unit_id, project)] = rows(
        db,
        "SELECT id, bu_id, project_id FROM requisition WHERE id=%s",
        (po.requisition_id,),
    )
    reads = ("requisition.view", "project.read", "purchase_order.view")
    reader = actor(db, "reader@example.test", reads, bu(unit_id))
    nobody = actor(db, "nobody@example.test", ("budget.read",), bu(unit_id))
    return po, requisition, project, unit_id, reader, nobody


def test_requisition_project_and_po_links_follow_the_page_guard(lifecycle_db):
    db, _ = lifecycle_db
    po, requisition, project, unit_id, reader, nobody = record_scene(db)
    for recipient in (reader, nobody):
        outcome(db, "requisition", requisition, recipient)
    [link] = inbox_links("reader@example.test")
    assert link == f"/requisitions/{requisition}"
    assert inbox_links("nobody@example.test") == ["/"]
    check_record(db, link, unit_id, "requisition.view")

    outcome(db, "po", po.id, reader)
    assert inbox_links("reader@example.test")[0] == f"/purchase-orders/{po.id}"
    outcome(db, "po", po.id, nobody)
    assert inbox_links("nobody@example.test") == ["/", "/"]
    # an approval type whose id is not a page id always links home
    outcome(db, "award", po.award_id, reader)
    assert inbox_links("reader@example.test")[0] == "/"


def test_po_emitters_link_the_order_only_for_its_readers(lifecycle_db):
    db, _ = lifecycle_db
    po, _, _, unit_id, reader, nobody = record_scene(db)
    for recipient, email, expected in [
        (reader, "reader@example.test", f"/purchase-orders/{po.id}"),
        (nobody, "nobody@example.test", "/"),
    ]:
        rows(db, "UPDATE purchase_order SET requester_id=%s RETURNING 1", (recipient,))
        with tenant_transaction(db[0], Scope(db[1])):
            issue.notify_requester_issued(db[0], Scope(db[1]), po.id)
        assert inbox_links(email) == [expected]
    check_record(db, f"/purchase-orders/{po.id}", unit_id, "purchase_order.view")


def test_cancelled_lines_and_high_risk_link_only_for_readers(lifecycle_db):
    db, _ = lifecycle_db
    _, requisition, project, unit_id, reader, nobody = record_scene(db)
    for recipient, email, requisition_link, project_link in [
        (reader, "reader@example.test", f"/requisitions/{requisition}", f"/projects/{project}"),
        (nobody, "nobody@example.test", "/", "/"),
    ]:
        rows(db, "UPDATE requisition SET requester_id=%s RETURNING 1", (recipient,))
        with tenant_transaction(db[0], Scope(db[1])):
            notify_requester_lines_cancelled(db[0], Scope(db[1]), requisition, [], uuid4())
        assert inbox_links(email) == [requisition_link]
        ProjectService(db[0], Scope(db[1]), db[3], settings(db[0])).risks.write(
            project,
            RiskCreate(title="Risk", likelihood=5, impact=5, owner_id=recipient),
        )
        assert inbox_links(email) == [project_link, requisition_link]
    check_record(db, f"/projects/{project}", unit_id, "project.read")


def test_notification_link_foreign_tenant_is_404(lifecycle_db):
    db, _ = lifecycle_db
    po, requisition, project, _, _, _ = record_scene(db)
    reads = ("requisition.view", "project.read", "purchase_order.view", "vendor.view")
    actor(db, "other-org@example.test", reads, org=db[2])
    vendor = VendorService(db[0], Scope(db[1]), db[3]).create(
        VendorCreate(trading_name="Z", legal_name="Z", availability="global")
    )
    for link in (
        f"/requisitions/{requisition}",
        f"/projects/{project}",
        f"/purchase-orders/{po.id}",
        f"/vendors/{vendor.id}",
    ):
        assert get("other-org@example.test", api_path(link)).status_code == 404, link


def test_vendor_expiry_links_only_who_the_vendor_page_admits(header_db):
    db = header_db
    types(db, TAX=True)
    here = unit(db, "BU")
    with tenant_transaction(db[0], Scope(db[1])):
        manager = identity(db).create_role("vendor-manager", "Vendor Manager").id

    # unit manager: vendor.view on the unit only, so the organization-level page refuses them
    unit_only = actor(db, "unit@example.test", ("vendor.view",), bu(here.id))
    grant(db, unit_only, (), bu(here.id), role=manager)
    org_manager = actor(db, "manager@example.test", ("vendor.view",))
    grant(db, org_manager, (), AuthorizationTarget.organization(db[1]), role=manager)
    creator = actor(db, "creator@example.test", ("vendor.request",))
    grant(db, creator, (), bu(here.id), role=manager)
    actor(db, "requester@example.test", ("vendor.request",))
    actor(db, "plain@example.test", ("budget.read",))
    actor(db, "other-org@example.test", ("vendor.view",), org=db[2])

    vendor = VendorService(db[0], Scope(db[1]), creator).create(
        VendorCreate(
            trading_name="V", legal_name="V", availability="restricted", unit_ids=[here.id]
        )
    )
    add(db, vendor.id, "TAX", ON)
    assert expiry.run_org(db[0], Scope(db[1]), on=ON) == 3

    sent = {d["to"]: d["context"]["items"][0] for d in digests(db)}
    link = f"{ORIGIN}/vendors/{vendor.id}"
    assert sent["manager@example.test"]["link"] == link
    assert sent["creator@example.test"]["link"] == link
    unlinked = dict(sent["manager@example.test"])
    del unlinked["link"]
    assert sent["unit@example.test"] == unlinked  # same fields, no link
    assert set(unlinked) == {
        "vendor_number",
        "vendor_name",
        "type_code",
        "threshold",
        "expiry_date",
    }

    path = api_path(sent["manager@example.test"]["link"].removeprefix(ORIGIN))
    for email, status in [
        ("manager@example.test", 200),
        ("creator@example.test", 200),
        ("requester@example.test", 404),
        ("plain@example.test", 403),
        ("other-org@example.test", 404),
    ]:
        assert get(email, path).status_code == status, email


def test_notification_list_link_foreign_tenant_hidden(setup):
    db, adapter, users, *_ = setup
    db[0].execute(
        "UPDATE identity SET password_hash="
        "(SELECT password_hash FROM identity WHERE email='admin@example.test')"
    )
    publish(setup, users_graph(users[0], due_days=1))
    begin(setup)
    [(created,)] = rows(db, "SELECT created_at FROM approval_task")
    remind(db[0], Scope(db[1]), now=created + timedelta(hours=18))
    [(payload,)] = rows(db, "SELECT payload FROM outbox WHERE payload->>'to'='a@example.test'")
    path = api_path(payload["context"]["link"].removeprefix(ORIGIN))

    # another member of the organization who approves nothing, and a member of the other one
    outsider = uuid4()
    db[0].execute(
        "INSERT INTO identity(id,email,password_hash) "
        "SELECT %s,'org-b@example.test',password_hash FROM identity WHERE email='a@example.test'",
        (outsider,),
    )
    db[0].execute(
        "INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (outsider, db[2])
    )
    with tenant_transaction(db[0], Scope(db[2])):
        service = identity(db, db[2])
        role = service.seed_baseline_roles()[role_code("approver")]
        service.grant_role(outsider, role.id, AuthorizationTarget.organization(db[2]))

    assert [r["number"] for r in get("a@example.test", path).json()["rows"]] == ["REQ-00001"]
    assert get("b@example.test", path).json()["rows"] == []
    assert get("org-b@example.test", path).json()["rows"] == []
