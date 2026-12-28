"""An approver decides on the vendor evidence as it is now, with real open business (E30-S12)."""

import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.approvals.engine import active_instance, adapter_for, get_instance
from flo.modules.identity.service import AuthorizationTarget, IdentityAuthorizationService
from flo.modules.vendors import changes
from flo.modules.vendors.schemas import (
    ChangeCreate,
    ContactPatch,
    DocumentReject,
    SubmitCreate,
)
from flo.modules.vendors.service import VendorService
from tests.approvals.test_engine import graph
from tests.approvals.test_workflow_definitions import definition, draft
from tests.approvals.test_workflow_definitions import svc as workflows
from tests.authz.conftest import ROOT, load_migration
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import settings
from tests.purchasing.test_purchase_orders import create
from tests.purchasing.test_purchase_orders import ready as ordered
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.vendors.test_changes import (
    decide_change,
    make_actor,
    ready,
    service,
    set_status,
    shown_version,
    sql,
    status_of,
)
from tests.vendors.test_changes import vdb as vdb  # noqa: F401
from tests.vendors.test_documents import add, types

MIGRATION = ROOT / "migrations/20261225_0153_vendor_change_revision.py"


def evidence(db, change_id):
    snapshot = adapter_for("vendor").snapshot(db[0], Scope(db[1]), change_id)
    return json.loads(snapshot.material["evidence"])


def submitted(db):
    """A vendor awaiting approval with one unverified tax document."""
    types(db, TAX=True)
    vendor = ready(db)
    document = add(db, vendor.id, "TAX")
    return vendor, document, service(db).submit(vendor.id, SubmitCreate())


def refused_as_stale(db, reviewer, change_id, version):
    with pytest.raises(ProblemError) as stale:
        decide_change(db, reviewer, change_id, version=version)
    assert stale.value.code == ErrorCode.CONFLICT
    assert stale.value.checks["problem"] == "stale_version"


def test_a_document_rejected_after_the_page_opened_makes_the_decision_stale(vdb):
    db, reviewer = vdb
    vendor, document, change = submitted(db)
    opened = shown_version(db, change.id)
    assert opened == 1
    service(db).reject_document(vendor.id, document, DocumentReject(reason="Expired form"))
    refused_as_stale(db, reviewer, change.id, opened)  # plant: snapshot answers 1 always
    assert status_of(db, vendor.id) == "pending_approval"
    [shown] = evidence(db, change.id)["document_state"]
    assert shown["state"] == "rejected"
    # what the approver's page loads names the version its evidence was read from
    active = active_instance(db[0], Scope(db[1]), "vendor", change.id)
    page = get_instance(db[0], Scope(db[1]), active.id)
    assert page.evidence["document_state"][0]["state"] == "rejected"
    assert (page.document_version, page.current_version) == (1, 2)
    decide_change(db, reviewer, change.id)  # after a reload
    assert status_of(db, vendor.id) == "active"


def test_an_edit_while_a_status_change_waits_makes_the_decision_stale(vdb):
    db, reviewer = vdb
    vendor = ready(db)
    set_status(db, vendor.id, "active")
    change = service(db).request_change(vendor.id, ChangeCreate(kind="suspend", reason="Audit"))
    [contact, _] = service(db).list_contacts(vendor.id)
    service(db).update_contact(vendor.id, contact.id, ContactPatch(name="New name"), '"1"')
    refused_as_stale(db, reviewer, change.id, 1)
    decide_change(db, reviewer, change.id)
    assert status_of(db, vendor.id) == "suspended"
    # a decided request keeps the version that was decided
    decided = shown_version(db, change.id)
    service(db).update_contact(vendor.id, contact.id, ContactPatch(name="Later"), '"2"')
    assert shown_version(db, change.id) == decided


def blocked(db):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        waiting = db[0].execute(
            "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock'"
        )
        if waiting.fetchone()[0]:
            return
        time.sleep(0.02)
    raise AssertionError("nothing waited for the vendor lock")


def test_a_decision_waits_for_a_document_review_and_is_then_stale(vdb):
    """Real Postgres, two connections: the review holds the vendor, the decision holds the
    instance. The decision must not read the old version and approve."""
    db, reviewer = vdb
    vendor, document, change = submitted(db)
    url = settings(db[0]).database_url.get_secret_value()

    def decide_now():
        with psycopg.connect(url, autocommit=True) as conn, correlation_context("evidence-race"):
            try:
                decide_change((conn, *db[1:]), reviewer, change.id, version=1)
            except ProblemError as error:
                return error.checks["problem"]
            return "approved"

    with ThreadPoolExecutor(max_workers=1) as pool:
        with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
            VendorService(conn, Scope(db[1]), db[3]).reject_document(
                vendor.id, document, DocumentReject(reason="Expired form")
            )
            decision = pool.submit(decide_now)
            blocked(db)
        assert decision.result(timeout=20) == "stale_version"  # plant: drop lock_document
    assert status_of(db, vendor.id) == "pending_approval"


def test_the_approver_sees_the_vendors_open_rfqs_and_issued_orders(lifecycle_db):
    db, _ = lifecycle_db
    rfq, _, vendor, other, award, _ = ordered(db)
    order = create(db, rfq, vendor, award, "4")
    waiting = create(db, rfq, vendor, award, "2")
    sql(db, "UPDATE purchase_order SET status='issued' WHERE id=%s", (order.id,))
    # two more requests that invite the vendor, one still a draft and one cancelled
    columns = [
        r[0]
        for r in sql(
            db,
            "SELECT column_name FROM information_schema.columns WHERE table_name='rfq' "
            "AND column_name NOT IN ('id','number','status') AND is_generated='NEVER'",
        )
    ]
    names = ",".join(columns)
    for status in ("published", "under_evaluation", "draft", "cancelled"):
        id = uuid4()
        sql(
            db,
            f"INSERT INTO rfq (id,number,status,{names}) SELECT %s,%s,%s,{names} "
            "FROM rfq WHERE id=%s",
            (id, f"RFQ-{status}", status, rfq.id),
        )
        sql(
            db,
            "INSERT INTO rfq_invitee (org_id,rfq_id,vendor_id,contact_ids,vendor_snapshot,"
            "invited_by) SELECT org_id,%s,vendor_id,contact_ids,vendor_snapshot,invited_by "
            "FROM rfq_invitee WHERE rfq_id=%s AND vendor_id=%s",
            (id, rfq.id, vendor),
        )
    assert waiting.status == "draft"
    workflow = definition(db, document_type="vendor")
    draft(db, workflow, graph())
    workflows(db).publish(workflow.id, 1, True)
    reviewer = make_actor(db, ["vendor.approve", "vendor.view"])
    auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    role = auth.seed_baseline_roles()["approver"]
    auth.grant_role(reviewer, role.id, AuthorizationTarget.organization(db[1]))
    asked = service(db).request_change(vendor, ChangeCreate(kind="suspend", reason="Audit"))
    seen = evidence(db, asked.id)
    assert (seen["open_rfqs"], seen["issued_purchase_orders"]) == (2, 1)  # plant: return 0
    quiet = service(db).request_change(other, ChangeCreate(kind="suspend", reason="Audit"))
    seen = evidence(db, quiet.id)
    assert (seen["open_rfqs"], seen["issued_purchase_orders"]) == (0, 0)
    # another organization's scope counts nothing
    for counter in changes._business_counters.values():
        assert counter(db[0], Scope(uuid4()), vendor) == 0


def broken(conn, scope, vendor_id):
    raise psycopg.OperationalError("connection to internal-host.example failed")


@pytest.mark.parametrize("counters", [{}, {"open_rfqs": broken, "issued_purchase_orders": broken}])
def test_a_count_that_cannot_be_read_is_unknown_and_the_request_still_goes_in(
    vdb, monkeypatch, caplog, counters
):
    db, reviewer = vdb
    monkeypatch.setattr(changes, "_business_counters", counters)
    vendor = ready(db)
    set_status(db, vendor.id, "active")
    change = service(db).request_change(vendor.id, ChangeCreate(kind="suspend", reason="Audit"))
    seen = evidence(db, change.id)
    assert (seen["open_rfqs"], seen["issued_purchase_orders"]) == (None, None)
    logged = [r for r in caplog.records if "vendor_business_count_failed" in r.getMessage()]
    assert len(logged) == len(counters) and all(r.exc_info is None for r in logged)
    assert "internal-host" not in caplog.text
    decide_change(db, reviewer, change.id)
    assert status_of(db, vendor.id) == "suspended"


def test_the_migration_keeps_waiting_changes_and_they_can_still_be_decided(vdb):
    db, reviewer = vdb
    migration = load_migration(MIGRATION, "vendor-change-revision")
    vendor = ready(db)
    set_status(db, vendor.id, "active")
    change = service(db).request_change(vendor.id, ChangeCreate(kind="suspend", reason="Audit"))
    kept = "SELECT id, vendor_id, kind, payload, reason, status, requested_by FROM vendor_change"
    before = sql(db, kept)
    migration.downgrade(db[0])
    assert sql(db, kept) == before
    migration.upgrade(db[0])
    assert sql(db, kept) == before
    assert sql(db, "SELECT revision, open_rfqs, issued_purchase_orders FROM vendor_change") == [
        (1, None, None)
    ]
    decide_change(db, reviewer, change.id, version=1)
    assert status_of(db, vendor.id) == "suspended"
