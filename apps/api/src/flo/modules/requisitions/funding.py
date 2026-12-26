"""Funding effects shared by requisition lifecycle commands."""

from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.schemas import AllocationCreate, LedgerEntry
from flo.modules.budget.service import (
    lock_balance,
    post_legs,
    release_reservation,
    reservation_remaining,
    reserve,
)
from flo.modules.org.service import today
from flo.modules.projects.service import ProjectService
from flo.modules.requisitions.models import RequisitionRepository


def lock_funding(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, requisition_row: dict[str, object]
) -> None:
    """Lock the main project and the project holding the live reservation, in id order."""
    ids = {cast(UUID, requisition_row["project_id"])} if requisition_row["project_id"] else set()
    if requisition_row["reservation_entry_id"] is not None:
        entry = cast(int, requisition_row["reservation_entry_id"])
        ids.add(reservation_remaining(conn, scope, entry).project_id)
    for project_id in sorted(ids):
        lock_balance(conn, scope, project_id)


def move_funds(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    requisition_row: dict[str, object],
    *,
    source_id: UUID,
    target_id: UUID,
    amount: Decimal,
    key: str,
    reason: str,
    actor_id: UUID,
    allow_negative: bool | None = None,
) -> None:
    """Transfer `amount` source to target in one balanced group (D-M2-19); caller holds the locks.

    Legs carry the requisition's codes, so both entries read as the requisition's money.
    """
    projects = ProjectService(conn, scope)
    codes = {
        "department_code": str(requisition_row["department_code"]),
        "ledger_account_code": str(requisition_row["ledger_account_code"]),
    }
    post_legs(
        conn,
        scope,
        AllocationCreate.model_validate(
            {
                "amount": format(amount, "f"),
                "currency": str(requisition_row["currency"]),
                "effective_date": today(),
                "reason": reason,
                "evidence_ref": f"requisition:{requisition_row['number']}",
            }
        ),
        actor_id,
        key,
        [
            (projects.get(source_id).model_copy(update=codes), -amount, ":out"),
            (projects.get(target_id).model_copy(update=codes), amount, ":in"),
        ],
        source_type="requisition",
        source_id=cast(UUID, requisition_row["id"]),
        allow_negative=allow_negative,
    )


def release_live(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    requisition_row: dict[str, object],
    reason: str,
    *,
    actor_id: UUID,
) -> int | None:
    entry_id = cast(int | None, requisition_row["reservation_entry_id"])
    if entry_id is None or reservation_remaining(conn, scope, entry_id).remaining == 0:
        return None
    entry = release_reservation(
        conn,
        scope,
        reservation_entry_id=entry_id,
        amount=None,
        actor_id=actor_id,
        reason=reason.replace("_", " "),
        idempotency_key=f"req:{requisition_row['id']}:release:{requisition_row['funding_round']}:{reason}",
    )
    return entry.id if entry else None


def recode(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    row: dict[str, object],
    *,
    department_code: str,
    ledger_account_code: str,
    actor_id: UUID,
) -> int | None:
    """Move what is still reserved onto new codes: release it, reserve the same amount again on the
    same project as the next round (E30-S02). The caller holds the balance and requisition locks.

    Compares against the codes the live entry was posted with; returns the new entry id, or None
    when there is nothing to move. A refused `reserve` fails the caller's transaction.
    """
    entry_id = cast(int | None, row["reservation_entry_id"])
    if entry_id is None:
        return None
    held = reservation_remaining(conn, scope, entry_id)
    codes = (department_code, ledger_account_code)
    if held.remaining == 0 or (held.department_code, held.ledger_account_code) == codes:
        return None
    release_live(conn, scope, row, "recode", actor_id=actor_id)
    round_ = cast(int, row["funding_round"]) + 1
    entry = reserve(
        conn,
        scope,
        project_id=held.project_id,
        amount=held.remaining,
        currency=held.currency,
        source_type="requisition",
        source_id=cast(UUID, row["id"]),
        effective_date=today(),
        actor_id=actor_id,
        department_code=department_code,
        ledger_account_code=ledger_account_code,
        idempotency_key=f"req:{row['id']}:reserve:{round_}",
    )
    RequisitionRepository(conn, scope).execute(
        "UPDATE requisition SET funding_round=%(round)s,reservation_entry_id=%(entry)s"
        " WHERE org_id=%(org_id)s AND id=%(id)s",
        {"id": row["id"], "round": round_, "entry": entry.id},
    )
    row.update(funding_round=round_, reservation_entry_id=entry.id)
    return entry.id


def reduce_to(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    requisition_id: UUID,
    *,
    new_amount: Decimal,
    version: int,
    actor_id: UUID,
    source: str | None = None,
) -> LedgerEntry | None:
    """Release `remaining - new_amount` from the live reservation, once per version.

    Returns the release entry (None when nothing was released).

    One transaction holds project_balance, then the requisition, through the remaining read and
    the release; the same order as every other stop. `source` (an award) joins the key so two
    documents on one requisition at the same version never share a release.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        fields = "reservation_entry_id,funding_round"
        sql = f"SELECT {fields} FROM requisition WHERE org_id=%(org_id)s AND id=%(id)s"
        before = repo.execute(sql, {"id": requisition_id}).fetchone()
        if before is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        if before[0] is not None:
            lock_balance(
                conn, scope, reservation_remaining(conn, scope, cast(int, before[0])).project_id
            )
        row = repo.execute(sql + " FOR UPDATE", {"id": requisition_id}).fetchone()
        assert row is not None
        if row[0] is None:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="There is no live reservation to reduce.",
                checks={"problem": "release_exceeds_reservation"},
            )
        remaining = reservation_remaining(conn, scope, cast(int, row[0])).remaining
        if new_amount < 0 or new_amount > remaining:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="The reduced amount exceeds the remaining reservation.",
                checks={"problem": "release_exceeds_reservation"},
            )
        if new_amount == remaining:
            return None
        entry = release_reservation(
            conn,
            scope,
            reservation_entry_id=cast(int, row[0]),
            amount=remaining - new_amount,
            actor_id=actor_id,
            reason="reduced",
            idempotency_key=f"req:{requisition_id}:release:{row[1]}:reduce:"
            + (f"{source}:" if source else "")
            + str(version),
        )
        return entry
