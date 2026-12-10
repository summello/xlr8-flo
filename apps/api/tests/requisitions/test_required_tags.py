"""Required label groups are enforced at each submit entry of a requisition (E24-S07, P3)."""

from uuid import uuid4

import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import LabelGroupCreate, LabelTagCreate
from flo.modules.customfields.service import LabelService, set_tags
from flo.modules.requisitions.schemas import RequisitionTransitionCreate
from flo.modules.requisitions.service import RequisitionService, transition
from tests.requisitions.test_amendments import approved, opened, propose
from tests.requisitions.test_amendments import submit as submit_amendment
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import project, unit
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_submission_check import complete


def required(db, name="Risk", kind="requisition", **changes):
    """An active group required on `kind`, one tag; returns (group id, tag id)."""
    svc = LabelService(db[0], Scope(db[1]), db[3])
    made = svc.create_group(
        LabelGroupCreate.model_validate(
            {"name": name, "selection": "single", "document_types": [kind], "required_on": [kind]}
            | changes
        )
    )
    return made.id, svc.create_tag(made.id, LabelTagCreate(name="High")).id


def tag(db, kind, document, group, tag_id, unit_id=None):
    set_tags(
        db[0],
        Scope(db[1]),
        AuditActor(ActorKind.USER, db[3]),
        kind,
        document,
        unit_id=unit_id,
        groups={group: [tag_id]},
        permits=lambda _: True,
        final=False,
    )


def submit(db, row, permitted=lambda p: True):
    current = RequisitionService(db[0], Scope(db[1])).get(row.id)
    transition(
        db[0],
        Scope(db[1]),
        row.id,
        RequisitionTransitionCreate(to="approval_pending"),
        str(current.version),
        db[3],
        permitted,
    )


def missing_problem(call, group):
    with pytest.raises(ProblemError) as caught:
        call()
    assert caught.value.code == ErrorCode.VALIDATION_FAILED
    assert caught.value.checks == {"problem": "required_tags_missing"}
    return [(e.field, e.message) for e in caught.value.errors]


@pytest.mark.parametrize("standalone", [False, True])
def test_submit_needs_the_required_group_and_writes_nothing(lifecycle_db, standalone):
    db, _ = lifecycle_db
    row, _ = complete(db) if standalone else complete(db, project(db, unit(db, uuid4().hex)))
    group, tag_id = required(db)
    before = sql(db, "SELECT count(*) FROM audit_log")
    assert missing_problem(lambda: submit(db, row), group) == [(f"tags.{group}", "Choose a Risk.")]
    assert RequisitionService(db[0], Scope(db[1])).get(row.id).status == "draft"
    assert sql(db, "SELECT count(*) FROM approval_instance WHERE document_id=%s", (row.id,)) == [
        (0,)
    ]
    assert sql(db, "SELECT count(*) FROM audit_log") == before
    tag(db, "requisition", row.id, group, tag_id)
    submit(db, row)
    assert RequisitionService(db[0], Scope(db[1])).get(row.id).status == "approval_pending"


def test_a_group_required_on_project_does_not_block_a_requisition(lifecycle_db):
    db, _ = lifecycle_db
    row, _ = complete(db, project(db, unit(db, uuid4().hex)))
    required(db, kind="project")
    submit(db, row)
    assert RequisitionService(db[0], Scope(db[1])).get(row.id).status == "approval_pending"


def test_a_group_the_submitter_cannot_read_is_not_named(lifecycle_db):
    db, _ = lifecycle_db
    row, _ = complete(db)
    hidden, _ = required(db, "Secret", read_permission="requisition.approve")
    shown, _ = required(db, "Shown")
    only = lambda p: p != "requisition.approve"  # noqa: E731
    errors = missing_problem(lambda: submit(db, row, only), hidden)
    assert (f"tags.{shown}", "Choose a Shown.") in errors
    assert (
        "tags",
        "A required label you cannot see is missing. Ask an administrator.",
    ) in errors
    assert not any(str(hidden) in field or "Secret" in message for field, message in errors)
    assert len(errors) == 2


def test_amendment_submit_needs_the_required_group(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved(db)
    group, tag_id = required(db)
    draft = opened(db, row)
    draft = propose(db, row, draft.revision_no, draft.version, price="70")
    assert missing_problem(
        lambda: submit_amendment(db, row, draft.revision_no, draft.version), group
    ) == [(f"tags.{group}", "Choose a Risk.")]
    assert sql(
        db,
        "SELECT status FROM requisition_revision WHERE requisition_id=%s AND revision_no=%s",
        (row.id, draft.revision_no),
    ) == [("draft",)]
    tag(db, "requisition", row.id, group, tag_id)
    submit_amendment(db, row, draft.revision_no, draft.version)
