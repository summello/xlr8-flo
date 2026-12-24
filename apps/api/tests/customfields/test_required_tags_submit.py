"""Required label groups at the project, PO, vendor and RFQ entries, and their race (E24-S07)."""

import asyncio
import threading
import time
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.service import lock_tags, require_tags, set_tags
from flo.modules.projects.schemas import BudgetRequest, ProjectCreate, TransitionCreate
from flo.modules.projects.service import ProjectService
from flo.modules.vendors.schemas import SubmitCreate
from tests.approvals.test_engine import graph
from tests.approvals.test_workflow_definitions import definition, draft, svc
from tests.customfields.test_document_tag_routes import hold, put
from tests.isolation.test_real_sessions import client, connection_url, login
from tests.org.test_bootstrap import settings
from tests.purchasing.test_po_approval import one as po_one
from tests.purchasing.test_po_approval import status as po_status
from tests.purchasing.test_po_approval import submit as po_submit
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_required_tags import missing_problem, required, tag
from tests.sourcing.test_rfq_lifecycle import life
from tests.sourcing.test_rfq_lifecycle import ready as rfq_ready
from tests.vendors.test_changes import ready as vendor_ready
from tests.vendors.test_changes import service as vendor_service
from tests.vendors.test_changes import vdb as vdb


def project_service(db):
    return ProjectService(db[0], Scope(db[1]), db[3], settings(db[0]))


def submittable_project(db):
    workflow = definition(db, document_type="project")
    draft(db, workflow, graph())
    svc(db).publish(workflow.id, 1, True)
    return project_service(db).create(
        ProjectCreate(
            bu_id=unit(db, uuid4().hex).id,
            name="Project",
            currency="USD",
            department_code="D",
            ledger_account_code="L",
            budget=BudgetRequest(amount="100", currency="USD"),
            sponsor_ids=[db[3]],
        )
    )


def test_project_submit_needs_the_required_group(lifecycle_db):
    db, _ = lifecycle_db
    row = submittable_project(db)
    group, tag_id = required(db, kind="project")

    def submit():
        return project_service(db).transition(
            row.id, TransitionCreate(to="approval_pending"), "1", lambda p: True
        )

    assert missing_problem(submit, group) == [(f"tags.{group}", "Choose a Risk.")]
    assert project_service(db).get(row.id).status == "draft"
    tag(db, "project", row.id, group, tag_id, row.bu_id)
    assert submit().status == "approval_pending"


def test_po_submit_needs_the_required_group(lifecycle_db):
    db, _ = lifecycle_db
    po = po_one(db)
    group, tag_id = required(db, kind="purchase_order")
    with pytest.raises(ProblemError) as caught:
        po_submit(db, po)
    assert caught.value.checks == {"problem": "required_tags_missing"}
    assert po_status(db, po) == ("draft", 1)
    tag(db, "purchase_order", po.id, group, tag_id)
    po_submit(db, po)
    assert po_status(db, po)[0] == "approval_pending"


def test_vendor_submit_reads_the_vendors_tags_not_the_changes(vdb):
    db, _ = vdb
    vendor = vendor_ready(db)
    group, tag_id = required(db, kind="vendor")
    assert missing_problem(lambda: vendor_service(db).submit(vendor.id, SubmitCreate()), group) == [
        (f"tags.{group}", "Choose a Risk.")
    ]
    tag(db, "vendor", vendor.id, group, tag_id)
    vendor_service(db).submit(vendor.id, SubmitCreate())
    assert db[0].execute("SELECT status FROM vendor WHERE id=%s", (vendor.id,)).fetchone() == (
        "pending_approval",
    )


def test_a_vendor_editor_may_tag_while_the_change_is_pending(vdb):
    db, _ = vdb
    vendor = vendor_ready(db)
    group, tag_id = required(db, kind="vendor")
    tag(db, "vendor", vendor.id, group, tag_id)
    vendor_service(db).submit(vendor.id, SubmitCreate())

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            url = f"/api/v1/documents/vendor/{vendor.id}/tags"
            assert (await browser.get(url)).status_code == 200
            ok = await put(browser, vendor, {str(group): [str(tag_id)]}, "vendor")
            assert ok.status_code == 200, ok.text
            emptied = await put(browser, vendor, {str(group): []}, "vendor")  # final: required
            assert emptied.status_code == 422
            hold(db, "vendor.view")
            assert (
                await put(browser, vendor, {str(group): [str(tag_id)]}, "vendor")
            ).status_code == 403

    asyncio.run(scenario())


def test_rfq_publish_needs_the_required_group(lifecycle_db):
    db, _ = lifecycle_db
    rfq, _, _ = rfq_ready(db)
    group, tag_id = required(db, kind="rfq")
    with correlation_context("publish"):
        assert missing_problem(lambda: life(db).publish(rfq.id), group) == [
            (f"tags.{group}", "Choose a Risk.")
        ]
        assert life(db).get(rfq.id).status == "draft"
        tag(db, "rfq", rfq.id, group, tag_id)
        assert life(db).publish(rfq.id).status == "published"


def test_a_published_rfq_stays_taggable(lifecycle_db):
    """Attachments freeze at publish (write_guard); tags do not (D-31)."""
    db, _ = lifecycle_db
    rfq, _, _ = rfq_ready(db)
    group, tag_id = required(db, kind="rfq")
    tag(db, "rfq", rfq.id, group, tag_id)
    other = required(db, "Other", kind="rfq", required_on=[])[1]
    with correlation_context("publish"):
        life(db).publish(rfq.id)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            changed = await put(browser, rfq, {str(group): [str(other)]}, "rfq")
            assert changed.status_code == 422  # a tag of another group is unknown to this one
            ok = await put(browser, rfq, {str(group): [str(tag_id)]}, "rfq")
            assert ok.status_code == 200, ok.text
            emptied = await put(browser, rfq, {str(group): []}, "rfq")
            assert emptied.status_code == 422  # final: the required group stays

    asyncio.run(scenario())


def test_po_tag_permission_follows_the_status(lifecycle_db):
    db, _ = lifecycle_db
    po = po_one(db)
    group, tag_id = required(db, kind="purchase_order")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            hold(db, "purchase_order.view", "purchase_order.create")
            ok = await put(browser, po, {str(group): [str(tag_id)]}, "purchase_order")
            assert ok.status_code == 200, ok.text
            db[0].execute("UPDATE purchase_order SET status='issued' WHERE id=%s", (po.id,))
            blocked = await put(browser, po, {str(group): [str(tag_id)]}, "purchase_order")
            assert blocked.status_code == 403  # create only: an issued PO needs amend
            hold(db, "purchase_order.view", "purchase_order.amend")
            done = await put(browser, po, {str(group): [str(tag_id)]}, "purchase_order")
            assert done.status_code == 200, done.text

    asyncio.run(scenario())


def test_a_tag_write_and_a_submit_serialize(header_db):
    """The submit holds the document's tag lock; a PUT waiting on it then judges `final` by what
    the submit committed (P3b)."""
    db = header_db
    row = submittable_project(db)
    group, tag_id = required(db, kind="project")
    tag(db, "project", row.id, group, tag_id, row.bu_id)
    scope = Scope(db[1])
    holding, release = threading.Event(), threading.Event()
    result: list[object] = []

    def submit_side():
        with psycopg.connect(connection_url(db[0]), autocommit=True) as conn, conn.transaction():
            conn.execute("SELECT set_config('app.org_id', %s, true)", (str(db[1]),))
            require_tags(conn, scope, "project", row.id, row.bu_id, lambda _: True)  # the guard
            conn.execute("UPDATE project SET status='approval_pending' WHERE id=%s", (row.id,))
            holding.set()
            release.wait(10)

    def put_side():
        holding.wait(10)
        with psycopg.connect(connection_url(db[0]), autocommit=True) as conn:
            try:
                with tenant_transaction(conn, scope):  # as CollaborationService.set_tags does
                    lock_tags(conn, scope, "project", row.id)
                    set_tags(
                        conn,
                        scope,
                        AuditActor(ActorKind.USER, db[3]),
                        "project",
                        row.id,
                        unit_id=row.bu_id,
                        groups={group: []},
                        permits=lambda _: True,
                        final=ProjectService(conn, scope).get(row.id).status != "draft",
                    )
                result.append("emptied")
            except ProblemError as exc:
                result.append((exc.code, exc.checks))

    threads = [threading.Thread(target=submit_side), threading.Thread(target=put_side)]
    for thread in threads:
        thread.start()
    holding.wait(10)
    # release only once PostgreSQL shows the PUT parked on the document's advisory lock
    for _ in range(200):
        waiting = (
            db[0]
            .execute(
                "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND NOT granted "
                "AND database=(SELECT oid FROM pg_database WHERE datname=current_database())"
            )
            .fetchone()
        )
        if waiting and waiting[0]:
            break
        time.sleep(0.05)
    else:
        pytest.fail("the PUT never waited on the tag lock")
    release.set()
    for thread in threads:
        thread.join(15)
    assert result == [(ErrorCode.VALIDATION_FAILED, {"problem": "required"})]
