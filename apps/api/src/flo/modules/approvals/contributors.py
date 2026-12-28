"""Who changed a document since its last approval (E30-S17, APR-019).

The creator needs no row: the document names them. Everyone else who changed what the approver is
asked to approve gets one, in the same transaction as the change; `start` adds the submitter. An
approval clears the document's rows; a return, rejection or withdrawal keeps them.

A code corrected while approving (D-M2-25) is part of that person's decision, so it counts from the
next approval on: excluding them at once would drop the approval they just gave, and a quorum could
then never be met. `corrected_in` names the approval it was part of.

Lock order everywhere: the document's latest approval instance, then balances, then the document.
"""

from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.models import WorkflowRepository
from flo.modules.approvals.preview import conflict

Connection = psycopg.Connection[tuple[object, ...]]

# A Project Request and a requisition are one row with one history.
_SAME_DOCUMENT = {"project_request": "requisition"}

_LATEST = (
    "SELECT id FROM approval_instance WHERE org_id=%(org_id)s AND document_id=%(doc)s "
    "AND document_type=ANY(%(types)s) ORDER BY started_at DESC,id DESC LIMIT 1 FOR UPDATE"
)


def document_kind(document_type: str) -> str:
    return _SAME_DOCUMENT.get(document_type, document_type)


def _params(document_type: str, document_id: UUID) -> dict[str, object]:
    kind = document_kind(document_type)
    types = [kind, *(t for t, same in _SAME_DOCUMENT.items() if same == kind)]
    return {"doc": document_id, "kind": kind, "types": types}


def lock_instance(conn: Connection, scope: Scope, document_type: str, document_id: UUID) -> None:
    """Take the document's latest approval instance. Call it before any balance or document lock."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        WorkflowRepository(conn, scope).execute(_LATEST, _params(document_type, document_id))


def record_contributor(
    conn: Connection,
    scope: Scope,
    document_type: str,
    document_id: UUID,
    user_id: UUID,
    *,
    while_approving: bool = False,
) -> None:
    """Remember who changed the document. Call it after the document is locked.

    `lock_instance` found the latest instance before the document lock; a submission that
    committed in between has started a newer one. Taking that one could only wait against the lock
    order, so it is taken without waiting, and a decision already under way refuses the change.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = WorkflowRepository(conn, scope)
        params = _params(document_type, document_id) | {"user": user_id}
        try:
            latest = repo.execute(_LATEST + " NOWAIT", params).fetchone()
        except psycopg.errors.LockNotAvailable as exc:
            raise conflict(
                "stale_version", "This document is being decided right now. Reload it and retry."
            ) from exc
        repo.execute(
            "INSERT INTO approval_contributor AS c(org_id,document_kind,document_id,user_id,"
            "corrected_in) VALUES(%(org_id)s,%(kind)s,%(doc)s,%(user)s,%(corrected_in)s) "
            # An edit always counts at once; a correction never softens an earlier entry.
            "ON CONFLICT (org_id,document_kind,document_id,user_id) DO UPDATE "
            "SET corrected_in=NULL WHERE EXCLUDED.corrected_in IS NULL",
            params | {"corrected_in": latest[0] if while_approving and latest else None},
        )


def carry_contributors(
    conn: Connection, scope: Scope, document_type: str, source_id: UUID, target_id: UUID
) -> None:
    """Count everyone recorded on a draft as a contributor to the request made from it."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        WorkflowRepository(conn, scope).execute(
            "INSERT INTO approval_contributor(org_id,document_kind,document_id,user_id) "
            "SELECT org_id,document_kind,%(target)s,user_id FROM approval_contributor "
            "WHERE org_id=%(org_id)s AND document_kind=%(kind)s AND document_id=%(source)s "
            "ON CONFLICT DO NOTHING",
            {"kind": document_kind(document_type), "source": source_id, "target": target_id},
        )


def contributors(
    conn: Connection, scope: Scope, document_type: str, document_id: UUID
) -> frozenset[UUID]:
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            WorkflowRepository(conn, scope)
            .execute(
                "SELECT c.user_id FROM approval_contributor c WHERE c.org_id=%(org_id)s "
                "AND c.document_kind=%(kind)s AND c.document_id=%(doc)s "
                "AND NOT EXISTS (SELECT 1 FROM approval_instance i WHERE i.org_id=%(org_id)s "
                "AND i.id=c.corrected_in AND i.status='running')",
                _params(document_type, document_id),
            )
            .fetchall()
        )
        return frozenset(cast(UUID, row[0]) for row in rows)


def clear_contributors(repo: WorkflowRepository, document_type: str, document_id: UUID) -> None:
    repo.execute(
        "DELETE FROM approval_contributor WHERE org_id=%(org_id)s "
        "AND document_kind=%(kind)s AND document_id=%(doc)s",
        _params(document_type, document_id),
    )
