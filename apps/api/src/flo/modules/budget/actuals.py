"""Manual actuals with mandatory evidence (D-36): posted at once, or from the approval decision."""

from collections.abc import Callable, Mapping, Sequence
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.errors import ErrorCode, ProblemError, conflict
from flo.kernel.money import Money, quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.schemas import (
    DocumentSnapshot,
    DocumentSummary,
    FieldType,
    Outcome,
    OutcomeContext,
)
from flo.modules.approvals.service import require_workflow, start
from flo.modules.budget.ledger import LedgerRepository, invalid
from flo.modules.budget.models import LedgerEntry, LedgerType
from flo.modules.budget.postings import record_actual, reverse_entry
from flo.modules.budget.schemas import ManualActualCreate, ManualActualRead, ManualActualReverse
from flo.modules.collaboration.schemas import AttachmentRead
from flo.modules.collaboration.service import CollaborationService
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    AuthorizationTarget,
    ScopeType,
)
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService

DOCUMENT_TYPE = "manual_actual"
APPROVAL_SETTING = "budget.actual_approval_required"
FIELDS = tuple(ManualActualRead.model_fields)
Conn = psycopg.Connection[tuple[object, ...]]


def get_manual_actual(
    conn: Conn, scope: Scope, id: UUID, *, lock: bool = False
) -> ManualActualRead:
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = (
            LedgerRepository(conn, scope)
            .execute(
                f"SELECT {','.join(FIELDS)} FROM manual_actual "
                "WHERE org_id=%(org_id)s AND id=%(id)s" + (" FOR UPDATE" if lock else ""),
                {"id": id},
            )
            .fetchone()
        )
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return ManualActualRead.model_validate(dict(zip(FIELDS, row, strict=True)))


def manual_actual_target(conn: Conn, scope: Scope, id: UUID) -> TargetProtocol:
    row = get_manual_actual(conn, scope, id)
    return cast(
        TargetProtocol,
        AuthorizationTarget(ScopeType.PROJECT, row.project_id, DOCUMENT_TYPE, row.id),
    )


def sealed(conn: Conn, scope: Scope, id: UUID) -> None:
    """Attachment write guard: the creating upload is the only one a manual actual ever accepts."""
    files = CollaborationService(conn, scope).attachments_unchecked(DOCUMENT_TYPE, id)
    if any(file.deleted_at is None for file in files):
        raise conflict("evidence_sealed", "Evidence on a manual actual cannot change.")


def _post(conn: Conn, scope: Scope, row: ManualActualRead) -> LedgerEntry:
    """The one posting, for the direct path, the dry run and approval. The ledger primitive
    locks the balance before it reads availability or the commitment's remainder (FIN-006)."""
    if row.commitment_entry_id is None:
        project = ProjectService(conn, scope).get(row.project_id)
        codes = (project.department_code, project.ledger_account_code)
    else:
        commitment = _commitment(conn, scope, row.project_id, row.commitment_entry_id)
        codes = (commitment.department_code, commitment.ledger_account_code)
    return record_actual(
        conn,
        scope,
        project_id=row.project_id,
        amount=row.amount,
        currency=row.currency,
        source_type="manual",
        source_id=row.id,
        effective_date=row.effective_date,
        actor_id=row.requested_by,
        department_code=codes[0],
        ledger_account_code=codes[1],
        idempotency_key=f"ma:{row.id}",
        from_commitment_entry_id=row.commitment_entry_id,
        reason=row.reason,
        # D-36: never past available, whatever the org's negative-budget setting says. A
        # conversion moves committed to actual, so it never lowers available.
        allow_negative=row.commitment_entry_id is not None,
    )


def _commitment(conn: Conn, scope: Scope, project_id: UUID, entry_id: int) -> LedgerEntry:
    entry = LedgerRepository(conn, scope).entry("id = %(id)s", {"id": entry_id})
    if entry is None or entry.project_id != project_id:
        raise ProblemError(ErrorCode.NOT_FOUND)
    if entry.entry_type != LedgerType.COMMITMENT:
        raise invalid("Select a commitment entry for this conversion.")
    return entry


def _audit(
    conn: Conn,
    scope: Scope,
    actor_id: UUID,
    action: str,
    id: UUID,
    after: dict[str, object],
    before: dict[str, object] | None = None,
) -> None:
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=AuditActor(ActorKind.USER, actor_id),
        action=action,
        target_type=DOCUMENT_TYPE,
        target_id=id,
        before=before,
        after=after,
    )


def _decide(conn: Conn, scope: Scope, row: ManualActualRead, status: str, actor_id: UUID) -> None:
    entry_id = _post(conn, scope, row).id if status == "posted" else None
    LedgerRepository(conn, scope).execute(
        "UPDATE manual_actual SET status=%(status)s,ledger_entry_id=%(entry)s,decided_at=now() "
        "WHERE org_id=%(org_id)s AND id=%(id)s",
        {"id": row.id, "status": status, "entry": entry_id},
    )
    _audit(
        conn,
        scope,
        actor_id,
        "manual_actual.status",
        row.id,
        {"status": status} | ({"ledger_entry_id": entry_id} if entry_id else {}),
        {"status": row.status},
    )


def create_manual_actual(
    conn: Conn,
    scope: Scope,
    project_id: UUID,
    body: ManualActualCreate,
    actor_id: UUID,
    idempotency_key: str,
    evidence_sha256: str,
    attach_evidence: Callable[[UUID], AttachmentRead],
) -> ManualActualRead:
    with tenant_transaction(cast(RlsSession, conn), scope):
        project = ProjectService(conn, scope).get(project_id)
        repo = LedgerRepository(conn, scope)
        prior = repo.execute(
            "SELECT id FROM manual_actual WHERE org_id=%(org_id)s AND idempotency_key=%(key)s",
            {"key": idempotency_key},
        ).fetchone()
        if prior is not None:
            row = get_manual_actual(conn, scope, cast(UUID, prior[0]))
            files = CollaborationService(conn, scope).attachments_unchecked(DOCUMENT_TYPE, row.id)
            if not (
                (row.project_id, row.currency, row.effective_date, row.reason)
                == (project_id, body.currency, body.effective_date, body.reason)
                and row.amount == quantize(body.amount, row.currency)
                and (row.commitment_entry_id, row.requested_by)
                == (body.commitment_entry_id, actor_id)
                and [f.sha256 for f in files if f.id == row.evidence_attachment_id]
                == [evidence_sha256]
            ):
                raise ProblemError(
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    detail="Use a new key for changed manual actual content.",
                    checks={"problem": "idempotency_conflict"},
                )
            return row
        if body.currency != project.currency:
            raise invalid(
                "Currency differs from the project. Use its currency.",
                "currency_mismatch",
                field="currency",
            )
        amount = quantize(body.amount, body.currency)
        if amount <= 0:
            raise invalid("Amount must be positive. Supply a positive amount.", field="amount")
        approval = (
            OrgService(conn, scope).effective_setting(project.bu_id, APPROVAL_SETTING).value is True
        )
        if approval:
            require_workflow(conn, scope, DOCUMENT_TYPE, project.bu_id, "Manual Actuals")
        if body.commitment_entry_id is not None:
            _commitment(conn, scope, project_id, body.commitment_entry_id)
        id = uuid4()
        repo.execute(
            "INSERT INTO manual_actual(id,org_id,project_id,amount,currency,effective_date,reason,"
            "commitment_entry_id,status,requested_by,idempotency_key) VALUES(%(id)s,%(org_id)s,"
            "%(project)s,%(amount)s,%(currency)s,%(date)s,%(reason)s,%(commitment)s,"
            "'pending_approval',%(actor)s,%(key)s)",
            {
                "id": id,
                "project": project_id,
                "amount": amount,
                "currency": body.currency,
                "date": body.effective_date,
                "reason": body.reason,
                "commitment": body.commitment_entry_id,
                "actor": actor_id,
                "key": idempotency_key,
            },
        )
        evidence_id = attach_evidence(id).id
        repo.execute(
            "UPDATE manual_actual SET evidence_attachment_id=%(evidence)s "
            "WHERE org_id=%(org_id)s AND id=%(id)s",
            {"id": id, "evidence": evidence_id},
        )
        _audit(
            conn,
            scope,
            actor_id,
            "manual_actual.create",
            id,
            {
                "project_id": str(project_id),
                "amount": str(amount),
                "currency": body.currency,
                "effective_date": body.effective_date.isoformat(),
                "commitment_entry_id": body.commitment_entry_id,
                "evidence_attachment_id": str(evidence_id),
                "route": "approval" if approval else "direct",
            },
        )
        row = get_manual_actual(conn, scope, id)
        if not approval:
            _decide(conn, scope, row, "posted", actor_id)
        else:
            # Refuse now what would be refused at approval; nothing tentative is kept.
            with conn.transaction(force_rollback=True):
                _post(conn, scope, row)
            start(
                conn,
                scope,
                document_type=DOCUMENT_TYPE,
                document_id=id,
                actor_id=actor_id,
                resolver=AuthorizationResolver(cast(AuthorizationConnection, conn), scope),
            )
        return get_manual_actual(conn, scope, id)


def reverse_manual_actual(
    conn: Conn,
    scope: Scope,
    id: UUID,
    body: ManualActualReverse,
    actor_id: UUID,
    order_cancelled: Callable[[str, UUID], bool],
) -> ManualActualRead:
    """D-42: reverse a posted actual and restore the commitment it consumed, in one transaction.
    No approval and no availability check: a reversal never consumes budget.

    D-74: when `order_cancelled` (the commitment's source type and id) says its order is gone, the
    commitment stays released and the amount is available again."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        # Row lock first, then the balance lock inside reverse_entry: the order `on_outcome` takes.
        row = get_manual_actual(conn, scope, id, lock=True)
        if row.status == "reversed":
            raise conflict("manual_actual_reversed", "This manual actual was already reversed.")
        if row.status != "posted" or row.ledger_entry_id is None:
            raise conflict(
                "manual_actual_not_posted", "Only a posted manual actual can be reversed."
            )
        entry = reverse_entry(
            conn,
            scope,
            entry_id=row.ledger_entry_id,
            actor_id=actor_id,
            effective_date=body.effective_date,
            reason=body.reason,
            idempotency_key=f"ma:{row.id}:reverse",
        )
        restored: int | None = None
        cancelled = False
        if row.commitment_entry_id is not None:
            # Asked under the balance lock the reversal took: a cancellation takes the same one
            # before it changes the order.
            commitment = LedgerRepository(conn, scope).entry(
                "id = %(id)s", {"id": row.commitment_entry_id}
            )
            assert commitment is not None
            cancelled = commitment.source_id is not None and order_cancelled(
                commitment.source_type, commitment.source_id
            )
        if row.commitment_entry_id is not None and not cancelled:
            release = LedgerRepository(conn, scope).entry(
                "idempotency_key = %(key)s", {"key": f"ma:{row.id}:release"}
            )
            if (
                release is None
                or release.entry_type != LedgerType.RELEASE
                or release.releases_entry_id != row.commitment_entry_id
            ):
                raise RuntimeError("Manual actual conversion has no matching commitment release.")
            # Net zero with the actual's reversal, so it may not be refused for negative available.
            restored = reverse_entry(
                conn,
                scope,
                entry_id=release.id,
                actor_id=actor_id,
                effective_date=body.effective_date,
                reason=body.reason,
                idempotency_key=f"ma:{row.id}:restore",
                allow_negative=True,
            ).id
        LedgerRepository(conn, scope).execute(
            "UPDATE manual_actual SET status='reversed',reversal_entry_id=%(entry)s,"
            "reversed_by=%(actor)s,reversed_at=now(),reversal_reason=%(reason)s "
            "WHERE org_id=%(org_id)s AND id=%(id)s",
            {"id": row.id, "entry": entry.id, "actor": actor_id, "reason": body.reason},
        )
        _audit(
            conn,
            scope,
            actor_id,
            "manual_actual.reverse",
            row.id,
            {
                "status": "reversed",
                "reversal_entry_id": entry.id,
                "restored_release_entry_id": restored,
                "order_cancelled": cancelled,
                "effective_date": body.effective_date.isoformat(),
            },
            {"status": "posted"},
        )
        return get_manual_actual(conn, scope, id)


class ManualActualAdapter:
    document_type = DOCUMENT_TYPE
    approve_permission = "budget.approve"
    read_permission = "ledger.read"
    accepts_project_assignment = False

    def fields(self) -> Mapping[str, FieldType]:
        return {"amount": "money"}

    def snapshot(self, conn: Conn, scope: Scope, document_id: UUID) -> DocumentSnapshot:
        row = get_manual_actual(conn, scope, document_id)
        return DocumentSnapshot(
            1,
            row.requested_by,
            manual_actual_target(conn, scope, document_id),
            {"amount": Money(row.amount, row.currency)},
            {
                "amount": str(row.amount),
                "currency": row.currency,
                "project_id": str(row.project_id),
                "effective_date": row.effective_date.isoformat(),
                "commitment_entry_id": str(row.commitment_entry_id or ""),
                "evidence_attachment_id": str(row.evidence_attachment_id),
            },
        )

    def summaries(
        self, conn: Conn, scope: Scope, document_ids: Sequence[UUID]
    ) -> Mapping[UUID, DocumentSummary]:
        result = {}
        for id in document_ids:
            row = get_manual_actual(conn, scope, id)
            result[id] = DocumentSummary(
                ProjectService(conn, scope).get(row.project_id).number,
                "Manual actual",
                Money(row.amount, row.currency),
                row.requested_by,
                f"/projects/{row.project_id}",
                row.reason,
            )
        return result

    def on_outcome(
        self,
        conn: Conn,
        scope: Scope,
        document_id: UUID,
        outcome: Outcome,
        context: OutcomeContext,
    ) -> None:
        with tenant_transaction(cast(RlsSession, conn), scope):
            row = get_manual_actual(conn, scope, document_id, lock=True)
            status = (
                "posted"
                if outcome == Outcome.APPROVED
                else "withdrawn"
                if outcome == Outcome.WITHDRAWN
                else "rejected"
            )
            # One outcome per actual: an identical replay is a no-op, a different one is refused.
            if row.status != "pending_approval":
                if row.status == status:
                    return
                raise ProblemError(ErrorCode.CONFLICT, detail="Manual actual already decided.")
            # A refused posting (budget spent, commitment gone, period closed) fails the decision.
            _decide(conn, scope, row, status, context.actor_id or row.requested_by)
