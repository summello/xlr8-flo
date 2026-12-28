"""Nobody approves changes they made themselves (E30-S17, APR-019, USR-007)."""

import ast
import importlib.util
import re
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

import flo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals import engine
from flo.modules.approvals.schemas import (
    CodeSubstitutions,
    DecisionWrite,
    DelegationCreate,
    ReassignWrite,
)
from flo.modules.approvals.service import (
    contributors,
    create_delegation,
    decide,
    instances_for,
    lock_instance,
    preview_route,
    reassign_task,
    record_contributor,
    start,
)
from flo.modules.identity.service import (
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationService,
)
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import (
    BudgetRequest,
    MilestoneCreate,
    PhaseCreate,
    ProjectCreate,
    ProjectPatch,
    TransitionCreate,
)
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing.changes import ChangeService
from flo.modules.purchasing.schemas import PoChangeCreate, PoChangePatch, PoPatch
from flo.modules.requisitions import amendments
from flo.modules.requisitions.lifecycle import routing_check
from flo.modules.requisitions.lines import LineService
from flo.modules.requisitions.schemas import (
    AmendmentHeaderPut,
    AmendmentPut,
    AmendmentSubmit,
    LineCreate,
    ReplacementLine,
    RequisitionPatch,
    RequisitionTransitionCreate,
)
from flo.modules.requisitions.service import RequisitionService, transition
from flo.modules.requisitions.validation import check_submission
from flo.modules.sourcing.awards import AwardLinesPut, AwardPatch
from tests.approvals.test_engine import graph
from tests.approvals.test_workflow_definitions import definition, draft, svc
from tests.purchasing.test_changes import issued, line, publish_change
from tests.purchasing.test_po_approval import one
from tests.purchasing.test_purchase_orders import pos
from tests.requisitions.test_approval_effects import fund
from tests.requisitions.test_expired_codes import add_code, expire
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import connection_url, project, unit
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import BODY
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.requisitions.test_submission_check import complete
from tests.sourcing.test_award import awards, pick, prepare, publish_workflow, rfq_for
from tests.sourcing.test_award import requisition as sourced
from tests.vendors.test_documents import attach

MIGRATIONS = Path(__file__).parents[4] / "migrations"


def scope(db):
    return Scope(db[1])


def approver(db, name):
    """A person who may approve every document type."""
    user = IdentityId(uuid4())
    db[0].execute(
        "INSERT INTO identity(id,email,password_hash) VALUES(%s,%s,'$argon2id$test-placeholder')",
        (user, f"{name}@example.test"),
    )
    db[0].execute(
        "INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (user, db[1])
    )
    may_approve(db, user)
    return user


def may_approve(db, user):
    auth = IdentityAuthorizationService(db[0], scope(db), db[3])
    role = auth.seed_baseline_roles()["approver"]
    extra = auth.create_role(f"r-{uuid4().hex[:8]}", "Approves everything")
    for permission in ("rfq.approve", "purchase_order.approve", "project.approve"):
        auth.grant_permission(extra.id, permission)
    for granted in (role, extra):
        auth.grant_role(user, granted.id, AuthorizationTarget.organization(db[1]))


@pytest.fixture
def people(lifecycle_db):
    """A creates every document (the fixture's admin); B and C may approve them all."""
    db, _ = lifecycle_db
    may_approve(db, db[3])  # so only separation of duty keeps A out
    with correlation_context("contributors"):
        yield db, db[3], approver(db, "b"), approver(db, "c")


def attempt(db, kind, id, user, outcome="approve", conn=None, **extra):
    """Decide the document's open step as `user`; a refusal is returned, not raised."""
    conn = conn or db[0]
    instance = instances_for(conn, scope(db), kind, id)[-1]
    with tenant_transaction(conn, scope(db)):
        version = engine.adapter_for(kind).snapshot(conn, scope(db), id).version
    try:
        decide(
            conn,
            scope(db),
            task_id=instance.tasks[-1].id,
            actor_id=user,
            body=DecisionWrite(
                outcome=outcome, document_version=version, comment="Looked at it", **extra
            ),
        )
    except ProblemError as problem:
        return problem.code
    return "decided"


def recorded(db, kind, id):
    return contributors(db[0], scope(db), kind, id)


def forget(db):
    """Start a command's check from nothing."""
    sql(db, "DELETE FROM approval_contributor RETURNING 1")


# -- requisitions ----------------------------------------------------------------------------


def request(db):
    p = project(db, unit(db, uuid4().hex))
    row, _ = complete(db, p, price="60")
    sql(db, "UPDATE project_balance SET allocated=0 WHERE project_id=%s RETURNING 1", (p.id,))
    fund(db, p, "500")
    return row


def edit_lines(db, id, user, price, conn=None):
    lines = LineService(conn or db[0], scope(db), user)
    version = RequisitionService(conn or db[0], scope(db)).get(id).version
    [row] = lines.list_lines(id).rows
    body = LineCreate(**(BODY | {"quantity": "1", "unit_price": price}))
    return lines.write(id, str(version), body=body, line_id=row.id)


def submit_request(db, id, user, conn=None):
    version = RequisitionService(conn or db[0], scope(db)).get(id).version
    body = RequisitionTransitionCreate(to="approval_pending")
    transition(conn or db[0], scope(db), id, body, str(version), user, lambda _: True)


def amend(db, id, user, submitter, price="70"):
    """An amendment opened by A, written by `user` and sent by `submitter`."""
    version = RequisitionService(db[0], scope(db)).get(id).version
    opened = amendments.create(db[0], scope(db), id, str(version), db[3])
    [row] = LineService(db[0], scope(db), user).list_lines(id).rows
    edited = ReplacementLine(line_id=row.id, **(BODY | {"quantity": "1", "unit_price": price}))
    body = AmendmentPut(header=AmendmentHeaderPut(), lines=[edited])
    written = amendments.put(
        db[0], scope(db), id, opened.revision_no, body, str(opened.version), user
    )
    amendments.submit(
        db[0],
        scope(db),
        id,
        opened.revision_no,
        AmendmentSubmit(),
        str(written.version),
        submitter,
    )


def test_an_editor_and_the_creator_may_not_approve_a_requisition(people):
    db, a, b, c = people
    row = request(db)
    edit_lines(db, row.id, b, "50")
    submit_request(db, row.id, a)
    [step] = instances_for(db[0], scope(db), "requisition", row.id)[-1].route
    assert {e.email for e in step.excluded} >= {"b@example.test"}  # and the route says so
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"
    assert recorded(db, "requisition", row.id) == set()  # an approval starts afresh


def test_an_editor_stays_out_after_a_return_until_a_full_approval(people):
    db, a, b, c = people
    row = request(db)
    edit_lines(db, row.id, b, "50")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, c, "return") == "decided"
    edit_lines(db, row.id, a, "55")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"
    amend(db, row.id, a, a)
    assert attempt(db, "requisition", row.id, b) == "decided"


def corrected(people, mode, two=False):
    """A's request before B and C alone, its ledger code expired and L2 there to replace it."""
    db, _, b, c = people
    flow = graph(mode, two=two)
    flow["nodes"][1]["approvers"] = {"type": "users", "user_ids": [str(b), str(c)]}
    find = "SELECT id FROM workflow_definition WHERE document_type='requisition'"
    [(workflow,)] = sql(db, find)
    draft(db, svc(db).get(workflow), flow)
    svc(db).publish(workflow, 2, True)
    row = request(db)
    submit_request(db, row.id, db[3])
    expire(db, "ledger_account", "L")
    add_code(db, "ledger_account", "L2")
    return row, {"substitutions": CodeSubstitutions(ledger_account_code="L2")}


def test_a_code_corrected_while_approving_counts_from_the_next_approval(people):
    db, a, b, c = people
    row, fix = corrected(people, "any", two=True)
    assert attempt(db, "requisition", row.id, b, **fix) == "decided"
    assert attempt(db, "requisition", row.id, c, "return") == "decided"
    assert recorded(db, "requisition", row.id) >= {b}
    edit_lines(db, row.id, a, "55")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"


def test_an_approval_given_before_the_approvers_own_small_edit_still_counts(people):
    """The approval came before the edit, and somebody else decides the edited document."""
    db, a, b, c = people
    flow = graph(two=True)
    find = "SELECT id FROM workflow_definition WHERE document_type='requisition'"
    [(workflow,)] = sql(db, find)
    draft(db, svc(db).get(workflow), flow)
    svc(db).publish(workflow, 2, True)
    row = request(db)
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == "decided"
    assert attempt(db, "requisition", row.id, c, "return") == "decided"
    service = RequisitionService(db[0], scope(db), b)
    service.update(
        row.id, RequisitionPatch(title="Reworded"), str(service.get(row.id).version), lambda _: True
    )
    submit_request(db, row.id, a)
    first, *_ = instances_for(db[0], scope(db), "requisition", row.id)[-1].route
    assert first.state == "carried"
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"


@pytest.mark.parametrize("mode", ["all", {"quorum": 2}])
def test_the_approval_given_with_a_corrected_code_still_counts(people, mode):
    """Only B and C may approve: dropping B's own approval would leave a quorum nobody can meet."""
    db, _, b, c = people
    row, fix = corrected(people, mode)
    assert attempt(db, "requisition", row.id, b, **fix) == "decided"
    assert attempt(db, "requisition", row.id, c) == "decided"
    assert RequisitionService(db[0], scope(db)).get(row.id).status == "sourcing_in_progress"
    assert recorded(db, "requisition", row.id) == set()


def test_an_edit_after_a_correction_counts_at_once(people):
    db, _, b, _ = people
    row, fix = corrected(people, {"quorum": 2})
    assert attempt(db, "requisition", row.id, b, **fix) == "decided"
    assert b not in recorded(db, "requisition", row.id)
    record_contributor(db[0], scope(db), "requisition", row.id, b)
    record_contributor(db[0], scope(db), "requisition", row.id, b, while_approving=True)
    assert b in recorded(db, "requisition", row.id)


def test_the_creator_stays_out_of_an_amendment_someone_else_wrote_and_sent(people):
    db, a, b, c = people
    row = request(db)
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, c) == "decided"
    amend(db, row.id, b, b)
    assert attempt(db, "requisition", row.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"


def test_a_note_and_an_attachment_do_not_count(people):
    db, a, b, _ = people
    row = request(db)
    with tenant_transaction(db[0], scope(db)):
        db[0].execute(
            "INSERT INTO note(id,org_id,document_type,document_id,author_id,visibility,body) "
            "VALUES(%s,%s,'requisition',%s,%s,'internal','Looks fine')",
            (uuid4(), db[1], row.id, b),
        )
    attach((*db[:3], b), row.id, kind="requisition")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == "decided"


def test_no_delegation_and_no_reassignment_lets_an_editor_decide(people):
    db, a, b, c = people
    resolver = AuthorizationResolver(db[0], scope(db))
    now = datetime.now(UTC)
    create_delegation(
        db[0],
        scope(db),
        actor_id=c,
        body=DelegationCreate(
            delegate_id=b,
            starts_at=now,
            ends_at=now + timedelta(days=5),
            document_types=["requisition"],
            reason="Out of office",
        ),
        resolver=resolver,
        now=now,
    )
    row = request(db)
    edit_lines(db, row.id, b, "50")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    task = instances_for(db[0], scope(db), "requisition", row.id)[-1].tasks[-1]
    with pytest.raises(ProblemError) as refused:
        reassign_task(
            db[0],
            scope(db),
            actor_id=a,
            task_id=task.id,
            body=ReassignWrite(user_ids=[b], reason="Cover"),
            resolver=resolver,
        )
    assert refused.value.code == ErrorCode.VALIDATION_FAILED
    # and only C left, handed to B: B is still not C's stand-in
    reassign_task(
        db[0],
        scope(db),
        actor_id=a,
        task_id=task.id,
        body=ReassignWrite(user_ids=[c], reason="Only C"),
        resolver=resolver,
    )
    assert attempt(db, "requisition", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "requisition", row.id, c) == "decided"


def test_the_check_before_submitting_leaves_out_whoever_is_about_to_submit(people):
    db, a, b, c = people
    row = request(db)
    ready = check_submission(db[0], scope(db), row.id, lock=False)

    def approvers(submitter):
        check = routing_check(db[0], scope(db), row.id, ready, submitter)
        return set(check.route.steps[0].approver_emails)

    assert approvers(None) >= {"b@example.test", "c@example.test"}
    assert "b@example.test" not in approvers(b)
    assert "c@example.test" in approvers(b)
    assert b not in recorded(db, "requisition", row.id)  # looking records nobody


def test_with_separation_of_duty_off_an_editor_may_approve(people):
    db, a, b, _ = people
    OrgService(db[0], scope(db), a).set_setting(
        "approval.separation_of_duty", SettingPut(value=False)
    )
    row = request(db)
    edit_lines(db, row.id, b, "50")
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, b) == "decided"


def test_the_route_preview_leaves_an_editor_out(people):
    db, _, b, _ = people
    row = request(db)
    edit_lines(db, row.id, b, "50")
    preview = preview_route(
        db[0],
        scope(db),
        document_type="requisition",
        document_id=row.id,
        resolver=AuthorizationResolver(db[0], scope(db)),
    )
    assert "b@example.test" not in preview.steps[0].approver_emails
    assert "c@example.test" in preview.steps[0].approver_emails


# -- projects --------------------------------------------------------------------------------


def publish(db, kind, flow=None):
    workflow = definition(db, document_type=kind)
    draft(db, workflow, flow or graph())
    svc(db).publish(workflow.id, 1, True)


def projects(db, user, conn=None):
    return ProjectService(conn or db[0], scope(db), user)


def draft_project(db):
    return projects(db, db[3]).create(
        ProjectCreate(
            bu_id=unit(db, uuid4().hex).id,
            name="Line 4",
            currency="USD",
            department_code="D",
            ledger_account_code="L",
            budget=BudgetRequest(amount="100", currency="USD"),
            sponsor_ids=[db[3]],
        )
    )


def submit_project(db, id, user, conn=None):
    """As the route does it: the service moves the status, then the approval starts."""
    conn = conn or db[0]
    with tenant_transaction(conn, scope(db)):
        service = projects(db, user, conn)
        body = TransitionCreate(to="approval_pending")
        service.transition(id, body, str(service.get(id).version), lambda _: True)
        resolver = AuthorizationResolver(conn, scope(db))
        start(
            conn, scope(db), document_type="project", document_id=id, actor_id=user,
            resolver=resolver,
        )  # fmt: skip


def rename(db, id, user, name, conn=None):
    service = projects(db, user, conn)
    return service.update(id, ProjectPatch(name=name), str(service.get(id).version))


def test_the_creator_of_a_project_someone_else_submits_may_not_approve_it(people):
    db, a, b, c = people
    publish(db, "project")
    row = draft_project(db)
    submit_project(db, row.id, b)
    assert attempt(db, "project", row.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "project", row.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "project", row.id, c) == "decided"


# -- awards, orders and order changes ----------------------------------------------------------


def draft_award(db):
    row, requisition_line = sourced(db)
    rfq, [a, _] = rfq_for(db, row, requisition_line, "10")
    return rfq, prepare(db, rfq, pick(db, rfq, a, "10"))


def test_an_editor_and_the_creator_may_not_approve_an_award(people):
    db, a, b, c = people
    publish_workflow(db)
    rfq, award = draft_award(db)
    awards(db, actor=b).patch(rfq.id, AwardPatch(rationale="Better value"), str(award.version))
    awards(db, actor=b).submit(rfq.id)
    assert attempt(db, "award", award.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "award", award.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "award", award.id, c) == "decided"


def test_an_editor_may_not_approve_an_order(people):
    db, a, b, c = people
    po = one(db)
    pos(db, actor=b).update(po.id, PoPatch(terms="Net 60"), str(po.version))
    pos(db).submit(po.id)
    assert attempt(db, "po", po.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "po", po.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "po", po.id, c) == "decided"


def changed(db, po, user):
    """A's draft change order, edited by `user`."""
    service = ChangeService(db[0], scope(db), db[3])
    change = service.create(po.id, PoChangeCreate(reason="Vendor asked"))
    edit = PoChangePatch(lines=[line(quantity="5")])
    return ChangeService(db[0], scope(db), user).update(po.id, change.number, edit, '"1"')


def test_an_editor_may_not_approve_an_order_change(people):
    db, a, b, c = people
    po, _ = issued(db)
    publish_change(db)
    change = changed(db, po, b)
    ChangeService(db[0], scope(db), a).submit(po.id, change.number, f'"{change.version}"')
    assert attempt(db, "po_change", change.id, b) == ErrorCode.FORBIDDEN
    assert attempt(db, "po_change", change.id, a) == ErrorCode.FORBIDDEN
    assert attempt(db, "po_change", change.id, c) == "decided"


def test_a_change_that_needs_no_approver_names_the_person_who_submitted_it(people):
    db, a, b, _ = people
    po, _ = issued(db)
    publish(
        db,
        "po_change",
        {
            "nodes": [{"id": "start", "kind": "start"}, {"id": "end", "kind": "end"}],
            "edges": [{"from": "start", "to": "end"}],
        },
    )
    change = changed(db, po, a)
    ChangeService(db[0], scope(db), b).submit(po.id, change.number, f'"{change.version}"')
    assert sql(db, "SELECT issued_by FROM purchase_order WHERE revision=1") == [(b,)]
    actors = sql(
        db,
        "SELECT actor_id FROM audit_log "
        "WHERE target_id=%s AND action='purchase_order.change_apply'",
        (po.id,),
    )
    assert actors == [(b,)]


# -- every command, one by one ---------------------------------------------------------------


def test_every_content_command_records_the_person_who_ran_it(people):
    """Each command of the six types is run by B on A's document; B alone must be recorded."""
    db, a, b, c = people
    seen = {}

    def ran(name, kind, id, work):
        forget(db)
        work()
        seen[name] = recorded(db, kind, id)

    row = request(db)
    requisitions = RequisitionService(db[0], scope(db), b)
    patch = RequisitionPatch(title="New title")
    ran(
        "requisition header",
        "requisition",
        row.id,
        lambda: requisitions.update(
            row.id, patch, str(requisitions.get(row.id).version), lambda _: True
        ),
    )
    ran("requisition line", "requisition", row.id, lambda: edit_lines(db, row.id, b, "50"))
    ran("requisition submit", "requisition", row.id, lambda: submit_request(db, row.id, b))
    assert attempt(db, "requisition", row.id, c) == "decided"
    ran("amendment", "requisition", row.id, lambda: amend(db, row.id, b, b))

    asked, _ = complete(db, price="60")
    ran(
        "project request header",
        "project_request",
        asked.id,
        lambda: requisitions.update(
            asked.id, patch, str(requisitions.get(asked.id).version), lambda _: True
        ),
    )

    publish(db, "project")
    plan = draft_project(db)
    ran("project", "project", plan.id, lambda: rename(db, plan.id, b, "Line 5"))
    phase = PhaseCreate(name="Build")
    ran("phase", "project", plan.id, lambda: projects(db, b).write_phase(plan.id, phase))
    due = MilestoneCreate(name="Done", due_date=date(2027, 1, 1))
    ran("milestone", "project", plan.id, lambda: projects(db, b).write_milestone(plan.id, due))
    ran("project submit", "project", plan.id, lambda: submit_project(db, plan.id, b))

    publish_workflow(db)
    rfq, award = draft_award(db)
    kept = [pick(db, rfq, award.lines[0].vendor_id, "9")]
    ran(
        "award lines",
        "award",
        award.id,
        lambda: awards(db, actor=b).put_lines(
            rfq.id, AwardLinesPut(lines=kept), str(award.version)
        ),
    )
    ran(
        "award rationale",
        "award",
        award.id,
        lambda: awards(db, actor=b).patch(
            rfq.id, AwardPatch(rationale="Nearer"), str(award.version + 1)
        ),
    )
    ran("award submit", "award", award.id, lambda: awards(db, actor=b).submit(rfq.id))

    assert seen == dict.fromkeys(seen, {b})
    assert len(seen) == 12


def test_order_commands_record_the_person_who_ran_them(people):
    db, a, b, _ = people
    po, _ = issued(db)
    publish_change(db)
    forget(db)
    change = changed(db, po, b)
    assert recorded(db, "po_change", change.id) == {b}
    forget(db)
    ChangeService(db[0], scope(db), b).submit(po.id, change.number, f'"{change.version}"')
    assert recorded(db, "po_change", change.id) == {b}


# Tags sort and filter; nobody is asked to approve them, so `set_tags` is not here.
CONTENT = (
    r"requisition|requisition_line|requisition_revision|requisition_sponsor|project"
    r"|project_sponsor|project_\{\}|award|award_line|purchase_order|po_line|po_change"
    r"|vendor|vendor_unit|vendor_contact|vendor_identifier|vendor_document|vendor_sensitive"
    r"|vendor_onboarding"
)
WRITE = re.compile(rf"(?:INSERT INTO|UPDATE|DELETE FROM)\s+(?:{CONTENT})(?![a-z_])")

# Every function that writes one of these documents, and why it may write without recording.
CREATES = "the creator is read from the document"
STATUS = "moves the status, a counter or money, never what is asked for"
HELPER = "called only by functions that record"
REMOVES = "removes the document or an unsent draft"
APPLIES = "writes what was approved"
GATED = "records through can_write_draft, which it must call"
WRITERS = {
    "projects/lifecycle.py": {"write": STATUS},
    "projects/schedule.py": {"write": None},
    "projects/service.py": {
        "apply_sponsors": HELPER,
        "substitute_codes": HELPER,
        "delete": REMOVES,
        "restore": STATUS,
        "_insert_project": CREATES,
        "update": None,
    },
    "purchasing/changes.py": {
        "_store": HELPER,
        "create": CREATES,
        "update": None,
        "submit": STATUS,
        "settle": STATUS,
        "_apply": APPLIES,
        "_write_revision": APPLIES,
    },
    "purchasing/fx.py": {"_amounts": HELPER, "_convert": HELPER, "follow_lines": HELPER},
    "purchasing/issue.py": {"issue": STATUS},
    "purchasing/lifecycle.py": {"transition": STATUS},
    "purchasing/service.py": {
        "create": CREATES,
        "_move": HELPER,
        "_reprice": HELPER,
        "update": None,
    },
    "requisitions/amendments.py": {"put": None, "delete": REMOVES, "submit": None},
    "requisitions/approval.py": {
        "_amendment_outcome": APPLIES,
        "_fund_sub_project": STATUS,
        "_approved": APPLIES,
    },
    "requisitions/codes.py": {"_write": HELPER, "prepare_approval": None},
    "requisitions/funding.py": {"recode": STATUS},
    "requisitions/lifecycle.py": {"write_status": STATUS, "transition": None, "rereserve": STATUS},
    "requisitions/lines.py": {"write": None},
    "requisitions/revisions.py": {
        "insert_revision": "copies the document as it stands",
        "set_status": STATUS,
        "apply_snapshot": APPLIES,
    },
    "requisitions/service.py": {
        "delete": REMOVES,
        "restore": STATUS,
        "_set_sponsors": HELPER,
        "create": CREATES,
        "update": None,
    },
    "requisitions/sourcing.py": {
        name: STATUS
        for name in (
            "source_lines",
            "order_lines",
            "issue_lines",
            "cancel_lines",
            "_move_unpriced",
            "award_lines",
        )
    },
    "sourcing/awards.py": {
        "draft": CREATES,
        "_store": HELPER,
        "patch": HELPER,  # `_bump` records for it and for put_lines
        "_bump": None,
        "submit": STATUS,
        "cancel": REMOVES,
        "supersede": STATUS,
        "settle": STATUS,
        "_approved": APPLIES,
    },
    "sourcing/service.py": {"order_award_lines": STATUS},
    "vendors/changes.py": {
        "can_write_draft": None,
        "_set_status": STATUS,
        "inactivate": STATUS,
        "apply_outcome": APPLIES,
    },
    "vendors/documents.py": {
        "add_document": GATED,
        "replace_document": GATED,
        "_review": "a reviewer's verdict on a file, not a change to it",
    },
    "vendors/duplicates.py": {"store": HELPER},
    "vendors/expiry.py": {"run_org": "the daily job; nobody acts"},
    "vendors/onboarding.py": {
        "create_onboarding": CREATES,
        "put_answers": "only the vendor's creator answers",
        "score": "computed from the answers",
    },
    "vendors/repo.py": {"put": HELPER},
    "vendors/service.py": {
        "create": CREATES,
        "_set_units": HELPER,
        "update": GATED,
        "create_contact": GATED,
        "update_contact": GATED,
        "delete_contact": GATED,
    },
}


def writers(root):
    """(file, function) -> does it record, for each function that writes a document."""
    found = {}
    for path in sorted((root / "modules").rglob("*.py")):
        source = path.read_text()
        for function in ast.walk(ast.parse(source)):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            texts = [
                "".join(v.value if isinstance(v, ast.Constant) else "{}" for v in node.values)
                for node in ast.walk(function)
                if isinstance(node, ast.JoinedStr)
            ] + [
                node.value
                for node in ast.walk(function)
                if isinstance(node, ast.Constant) and isinstance(node.value, str)
            ]
            name = str(path.relative_to(root / "modules"))
            # One that must record is read too when a helper holds its SQL.
            must = WRITERS.get(name, {}).get(function.name, "") is None
            if must or any(WRITE.search(text) for text in texts):
                body = ast.get_source_segment(source, function)
                gated = WRITERS.get(name, {}).get(function.name) == GATED
                call = "can_write_draft(" if gated else "record_contributor("
                found[name, function.name] = call in body
    return found


def unlisted(root):
    listed = {(f, name): why for f, names in WRITERS.items() for name, why in names.items()}
    found = writers(root)
    return found.keys() ^ listed.keys(), {
        key
        for key, records in found.items()
        if listed.get(key, "") in (None, GATED) and not records
    }


def test_every_function_that_writes_a_document_records_or_says_why_not(tmp_path):
    source = Path(flo.__file__).parent
    assert unlisted(source) == (set(), set())
    # Planted: a command that stops recording, and a new one nobody listed.
    for name in WRITERS:
        copy = tmp_path / "modules" / name
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_text((source / "modules" / name).read_text())
    lines = tmp_path / "modules/requisitions/lines.py"
    lines.write_text(lines.read_text().replace("record_contributor(", "ignore("))
    changes = tmp_path / "modules/purchasing/changes.py"  # its SQL is in a helper
    changes.write_text(changes.read_text().replace("record_contributor(", "ignore("))
    vendors = tmp_path / "modules/vendors/service.py"
    vendors.write_text(
        vendors.read_text().replace("can_write_draft(vendor_id)", "_lock(vendor_id)")
    )
    new = tmp_path / "modules/requisitions/new.py"
    new.write_text('def quiet(repo):\n    repo.execute("UPDATE requisition_line SET x=1")\n')
    assert unlisted(tmp_path) == (
        {("requisitions/new.py", "quiet")},
        {("requisitions/lines.py", "write"), ("purchasing/changes.py", "update")}
        | {("vendors/service.py", f"{verb}_contact") for verb in ("create", "update", "delete")},
    )


# -- identity of the document, tenancy and locks -----------------------------------------------


def test_a_document_is_its_kind_and_its_id_in_one_organization(people):
    db, _, b, _ = people
    id = uuid4()
    record_contributor(db[0], scope(db), "project", id, b)
    assert recorded(db, "project", id) == {b}
    assert recorded(db, "award", id) == set()
    assert contributors(db[0], Scope(db[2]), "project", id) == set()  # TEN-010
    record_contributor(db[0], scope(db), "project_request", id, b)
    assert recorded(db, "requisition", id) == {b}  # one row, one history


def test_the_migration_adds_and_removes_only_its_table(people):
    db, a, b, _ = people
    row = request(db)
    edit_lines(db, row.id, b, "50")
    submit_request(db, row.id, a)
    path = next(MIGRATIONS.glob("*_approval_contributor.py"))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    kept = "SELECT * FROM approval_instance ORDER BY id"
    before = sql(db, kept)
    migration.downgrade(db[0])
    assert sql(db, "SELECT to_regclass('approval_contributor')") == [(None,)]
    assert before and sql(db, kept) == before
    migration.upgrade(db[0])
    assert recorded(db, "requisition", row.id) == set() and sql(db, kept) == before
    assert attempt(db, "requisition", row.id, a) == ErrorCode.FORBIDDEN  # P6: needs no row


@contextmanager
def second(db):
    with psycopg.connect(connection_url(db[0]), autocommit=True) as conn:
        yield conn


def test_locking_a_project_does_not_lock_an_award_with_the_same_id(people):
    db, _, b, _ = people
    publish(db, "project")
    row = draft_project(db)
    submit_project(db, row.id, b)
    with second(db) as holder, second(db) as asker:
        asker.execute("SET lock_timeout='300ms'")
        with tenant_transaction(holder, scope(db)):
            lock_instance(holder, scope(db), "project", row.id)
            lock_instance(asker, scope(db), "award", row.id)
            with pytest.raises(psycopg.errors.LockNotAvailable):
                lock_instance(asker, scope(db), "project", row.id)


def test_a_change_that_missed_a_new_approval_is_refused_while_it_is_decided(people):
    """The submission committed after `lock_instance` looked, so the decision holds the lock."""
    db, _, b, _ = people
    publish(db, "project")
    row = draft_project(db)
    submit_project(db, row.id, b)
    with second(db) as deciding, tenant_transaction(deciding, scope(db)):
        lock_instance(deciding, scope(db), "project", row.id)
        with pytest.raises(ProblemError) as refused:
            record_contributor(db[0], scope(db), "project", row.id, b)
    assert refused.value.checks == {"problem": "stale_version"}


def wait_blocked(db, count):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        [(blocked,)] = sql(
            db,
            "SELECT count(*) FROM pg_stat_activity WHERE datname=current_database() "
            "AND wait_event_type='Lock'",
        )
        if blocked >= count:
            return
        time.sleep(0.02)
    raise AssertionError(f"{count} blocked backends never appeared")


def in_turn(db, kind, id, *jobs):
    """Queue the jobs in this order behind the document's approval instance, then let them go."""

    def run(job):
        with second(db) as conn, correlation_context("race"):
            try:
                return job(conn)
            except ProblemError as problem:
                return (problem.checks or {}).get("problem", problem.code)

    with ThreadPoolExecutor(len(jobs)) as pool, second(db) as holder:
        with tenant_transaction(holder, scope(db)):
            lock_instance(holder, scope(db), kind, id)
            queued = []
            for n, job in enumerate(jobs, 1):
                queued.append(pool.submit(run, job))
                wait_blocked(db, n)
        return [job.result(timeout=30) for job in queued]


@pytest.mark.parametrize("edit_first", [True, False])
def test_an_edit_and_a_decision_by_the_same_person_take_turns(people, edit_first):
    """A project may be edited while it waits for approval."""
    db, a, b, _ = people
    publish(db, "project")
    row = draft_project(db)
    submit_project(db, row.id, a)
    version = projects(db, b).get(row.id).version
    task = instances_for(db[0], scope(db), "project", row.id)[-1].tasks[-1].id

    def edit(conn):
        projects(db, b, conn).update(row.id, ProjectPatch(name="Mine"), str(version))
        return "edited"

    def approve(conn):
        body = DecisionWrite(outcome="approve", document_version=version, comment="Mine too")
        decide(conn, scope(db), task_id=task, actor_id=b, body=body)
        return "decided"

    after = lambda: projects(db, b).get(row.id)  # noqa: E731
    if edit_first:
        assert in_turn(db, "project", row.id, edit, approve) == ["edited", "stale_version"]
        assert (after().name, after().status) == ("Mine", "approval_pending")
        assert attempt(db, "project", row.id, b) == ErrorCode.FORBIDDEN  # nor on the new version
    else:
        assert in_turn(db, "project", row.id, approve, edit) == ["decided", "stale_version"]
        assert (after().name, after().status) == ("Line 4", "active")


@pytest.mark.parametrize("edit_first", [True, False])
def test_an_edit_and_a_resubmission_of_a_returned_request_take_turns(people, edit_first):
    db, a, b, c = people
    row = request(db)
    submit_request(db, row.id, a)
    assert attempt(db, "requisition", row.id, c, "return") == "decided"
    edit_lines(db, row.id, a, "55")
    version = str(RequisitionService(db[0], scope(db)).get(row.id).version)
    [current] = LineService(db[0], scope(db), b).list_lines(row.id).rows

    def edit(conn):
        body = LineCreate(**(BODY | {"quantity": "1", "unit_price": "50"}))
        LineService(conn, scope(db), b).write(row.id, version, body=body, line_id=current.id)
        return "edited"

    def resubmit(conn):
        body = RequisitionTransitionCreate(to="approval_pending")
        transition(conn, scope(db), row.id, body, version, a, lambda _: True)
        return "submitted"

    if edit_first:
        results = in_turn(db, "requisition", row.id, edit, resubmit)
        assert results == ["edited", "stale_version"]
    else:
        results = in_turn(db, "requisition", row.id, resubmit, edit)
        assert results[0] == "submitted" and results[1] in {"stale_version", ErrorCode.CONFLICT}
