"""The open-quantity guard: the only writer of `requisition_line.sourced_qty` (SRC-003, REQ-014)."""

from collections import defaultdict
from collections.abc import Callable, Sequence
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError, conflict
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import (
    entry_by_idempotency_key,
    lock_balance,
    reservation_remaining,
)
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    AuthorizationTarget,
    ScopeType,
)
from flo.modules.notifications.service import notify
from flo.modules.requisitions.funding import move_funds, reduce_to
from flo.modules.requisitions.lifecycle import read_row, rereserve, write_status
from flo.modules.requisitions.links import assert_current_upstream
from flo.modules.requisitions.models import RequisitionRepository
from flo.modules.requisitions.schemas import LineSourcing, SourcingBasis

type Conn = psycopg.Connection[tuple[object, ...]]

BASIS_SQL = """SELECT l.id, l.requisition_id, r.number, r.version, r.status,
 r.pending_amendment_id IS NOT NULL, r.bu_id, r.currency, r.needed_by, l.line_no, l.description,
 l.uom_code, l.quantity::text, l.sourced_qty::text, l.awarded_qty::text, l.ordered_qty::text,
 l.cancelled_qty::text, (l.quantity - l.cancelled_qty - l.sourced_qty)::text
 FROM requisition_line l JOIN requisition r ON r.org_id = l.org_id AND r.id = l.requisition_id
 WHERE l.org_id = %(org_id)s"""
BASIS_FIELDS = tuple(SourcingBasis.model_fields)


def _basis(rows: Sequence[tuple[object, ...]]) -> list[SourcingBasis]:
    return [SourcingBasis.model_validate(dict(zip(BASIS_FIELDS, r, strict=True))) for r in rows]


def sourcing_basis(conn: Conn, scope: Scope, line_ids: Sequence[UUID]) -> list[SourcingBasis]:
    """The lines asked for that exist in this tenant; a foreign or unknown id is simply absent."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = RequisitionRepository(conn, scope).execute(
            BASIS_SQL + " AND l.id = ANY(%(ids)s) ORDER BY l.id", {"ids": list(line_ids)}
        )
        return _basis(rows.fetchall())


def sourceable_lines(
    conn: Conn,
    scope: Scope,
    *,
    unit_id: UUID | None,
    currency: str | None,
    q: str,
    after: tuple[str, int, UUID] | None,
    limit: int,
) -> list[SourcingBasis]:
    """Approved lines with open quantity, keyset-paged by (requisition number, line number)."""
    where = [
        "r.status = 'sourcing_in_progress'",
        "l.quantity - l.cancelled_qty - l.sourced_qty > 0",
    ]
    params: dict[str, object] = {"limit": limit}
    if unit_id is not None:
        where.append("r.bu_id = %(unit_id)s")
        params["unit_id"] = unit_id
    if currency is not None:
        where.append("r.currency = %(currency)s")
        params["currency"] = currency
    needle = q.strip().casefold()
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where.append("(lower(l.description) LIKE %(like)s OR lower(r.number) LIKE %(like)s)")
        params["like"] = "%" + escaped + "%"
    if after is not None:
        where.append("(r.number, l.line_no, l.id) > (%(c_number)s, %(c_line)s, %(c_id)s)")
        params.update(c_number=after[0], c_line=after[1], c_id=after[2])
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = RequisitionRepository(conn, scope).execute(
            BASIS_SQL
            + " AND "
            + " AND ".join(where)
            + " ORDER BY r.number, l.line_no, l.id LIMIT %(limit)s",
            params,
        )
        return _basis(rows.fetchall())


def source_lines(
    conn: Conn, scope: Scope, changes: Sequence[LineSourcing], actor_id: UUID | None
) -> None:
    """Move `sourced_qty` by each delta, all or nothing, in the caller's transaction.

    Lock order is requisitions then their lines, each by id. Only then is anything validated.
    A positive delta needs a current, approved requisition and must fit the open quantity;
    handing quantity back is always allowed, so a pending amendment cannot trap it in a draft.
    """
    if not changes:
        return
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        requisition_ids = sorted({c.requisition_id for c in changes})
        for requisition_id in requisition_ids:
            read_row(repo, requisition_id, lock=True)  # 404 for a foreign or unknown id
        deltas: dict[UUID, Decimal] = defaultdict(Decimal)
        for c in changes:
            deltas[c.requisition_line_id] += c.delta
        lines = {
            cast(UUID, r[0]): r
            for r in repo.execute(
                "SELECT id, requisition_id, quantity, cancelled_qty, sourced_qty "
                "FROM requisition_line WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) "
                "ORDER BY id FOR UPDATE",
                {"ids": sorted(deltas)},
            ).fetchall()
        }
        for c in changes:
            line = lines.get(c.requisition_line_id)
            if line is None or line[1] != c.requisition_id:
                raise ProblemError(ErrorCode.NOT_FOUND)
        for requisition_id, version in sorted(
            {(c.requisition_id, c.requisition_version) for c in changes if c.delta > 0}
        ):
            assert_current_upstream(conn, scope, requisition_id, version)
        over = []
        for line_id, delta in deltas.items():
            _, _, quantity, cancelled, sourced = lines[line_id]
            open_qty = cast(Decimal, quantity) - cast(Decimal, cancelled) - cast(Decimal, sourced)
            if delta > open_qty:
                over.append((line_id, open_qty, delta))
        if over:
            checks = {"problem": "over_open_quantity"}
            for line_id, open_qty, requested in over:
                checks[f"open.{line_id}"] = format(open_qty, "f")
                checks[f"requested.{line_id}"] = format(requested, "f")
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="The quantity asked for is more than the open quantity on a requisition "
                "line. Lower it to the open quantity, or amend the requisition first.",
                errors=tuple(
                    ProblemFieldError(
                        field=f"lines/{line_id}",
                        message=f"Open {open_qty:f}, requested {requested:f}.",
                    )
                    for line_id, open_qty, requested in over
                ),
                checks=checks,
            )
        for line_id, delta in deltas.items():
            # The CHECK constraint stays as the backstop; this is the readable failure.
            if cast(Decimal, lines[line_id][4]) + delta < 0:
                raise conflict(
                    "over_return",
                    f"More quantity was returned than the line has sourced ({line_id}). "
                    "Reload the RFQ and retry.",
                )
        audit: dict[UUID, tuple[dict[str, object], dict[str, object]]] = {}
        for line_id, delta in deltas.items():
            _, owner, _, _, sourced = lines[line_id]
            requisition_id = cast(UUID, owner)
            updated = cast(Decimal, sourced) + delta
            repo.execute(
                "UPDATE requisition_line SET sourced_qty = %(sourced)s, updated_at = now() "
                "WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "sourced": updated},
            )
            before, after = audit.setdefault(requisition_id, ({}, {}))
            before[str(line_id)] = format(cast(Decimal, sourced), "f")
            after[str(line_id)] = format(updated, "f")
        for requisition_id, (before, after) in audit.items():
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action="requisition.sourcing.update",
                target_type="requisition",
                target_id=requisition_id,
                outcome=Outcome.SUCCESS,
                before=before,
                after=after,
            )


def order_lines(
    conn: Conn, scope: Scope, changes: Sequence[LineSourcing], actor_id: UUID | None
) -> None:
    """Move `ordered_qty` by each delta, all or nothing, in the caller's transaction (PO-009).

    Lock order is requisitions then their lines, each by id; only then `assert_current_upstream`
    (its own read is unlocked, so the header lock is what stops a racing amendment). A positive
    delta must fit `awarded_qty - ordered_qty`; handing quantity back is always allowed.
    """
    if not changes:
        return
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        for requisition_id in sorted({c.requisition_id for c in changes}):
            read_row(repo, requisition_id, lock=True)  # 404 for a foreign or unknown id
        deltas: dict[UUID, Decimal] = defaultdict(Decimal)
        for c in changes:
            deltas[c.requisition_line_id] += c.delta
        lines = {
            cast(UUID, r[0]): r
            for r in repo.execute(
                "SELECT id, requisition_id, awarded_qty, ordered_qty, quantity, cancelled_qty "
                "FROM requisition_line "
                "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) ORDER BY id FOR UPDATE",
                {"ids": sorted(deltas)},
            ).fetchall()
        }
        for c in changes:
            line = lines.get(c.requisition_line_id)
            if line is None or line[1] != c.requisition_id:
                raise ProblemError(ErrorCode.NOT_FOUND)
        for requisition_id, version in sorted(
            {(c.requisition_id, c.requisition_version) for c in changes if c.delta > 0}
        ):
            assert_current_upstream(conn, scope, requisition_id, version)
        over = [
            (line_id, cast(Decimal, lines[line_id][2]) - cast(Decimal, lines[line_id][3]), delta)
            for line_id, delta in deltas.items()
            if delta > cast(Decimal, lines[line_id][2]) - cast(Decimal, lines[line_id][3])
        ]
        if over:
            checks = {"problem": "over_open_quantity"}
            for line_id, open_qty, requested in over:
                checks[f"open.{line_id}"] = format(open_qty, "f")
                checks[f"requested.{line_id}"] = format(requested, "f")
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="The quantity asked for is more than the open quantity on a requisition "
                "line. Lower it to the open quantity, or amend the requisition first.",
                errors=tuple(
                    ProblemFieldError(
                        field=f"lines/{line_id}",
                        message=f"Open {open_qty:f}, requested {requested:f}.",
                    )
                    for line_id, open_qty, requested in over
                ),
                checks=checks,
            )
        # a line the requisition cancelled is not orderable (E13-S07); the CHECK stays the backstop
        gone = [
            line_id
            for line_id, delta in deltas.items()
            if delta > 0
            and delta
            > cast(Decimal, lines[line_id][4])
            - cast(Decimal, lines[line_id][5])
            - cast(Decimal, lines[line_id][3])
        ]
        if gone:
            raise conflict(
                "quantity_cancelled",
                "The quantity asked for was cancelled on the requisition. Lower it to the "
                "quantity still orderable.",
            )
        for line_id, delta in deltas.items():
            ordered = cast(Decimal, lines[line_id][3])
            if ordered + delta < 0:  # the CHECK constraint stays as the backstop
                raise conflict("over_return", "More quantity was returned than was ordered.")
            repo.execute(
                "UPDATE requisition_line SET ordered_qty = ordered_qty + %(delta)s, "
                "updated_at = now() WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "delta": delta},
            )
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action="requisition.order.update",
                target_type="requisition",
                target_id=cast(UUID, lines[line_id][1]),
                outcome=Outcome.SUCCESS,
                before={str(line_id): format(ordered, "f")},
                after={str(line_id): format(ordered + delta, "f")},
            )


def reservation_entry(
    conn: Conn, scope: Scope, requisition_id: UUID, *, lock: bool = False
) -> int | None:
    """The live reservation entry id of a requisition (None when it holds none); `lock` takes the
    requisition row."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = read_row(RequisitionRepository(conn, scope), requisition_id, lock=lock)
        return cast(int | None, row["reservation_entry_id"])


def issue_lines(
    conn: Conn, scope: Scope, changes: Sequence[tuple[UUID, Decimal]], actor_id: UUID
) -> None:
    """`issued_qty += qty` for each (requisition line, quantity), all or nothing (E13-S05).

    Issued quantity never exceeds the ordered quantity; the CHECK constraint stays as backstop.
    The caller already holds the requisition lock."""
    wanted: dict[UUID, Decimal] = defaultdict(Decimal)
    for line_id, qty in changes:
        wanted[line_id] += qty
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        lines = {
            cast(UUID, r[0]): r
            for r in repo.execute(
                "SELECT id, requisition_id, ordered_qty, issued_qty FROM requisition_line "
                "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) ORDER BY id FOR UPDATE",
                {"ids": sorted(wanted)},
            ).fetchall()
        }
        if lines.keys() != wanted.keys():
            raise ProblemError(ErrorCode.NOT_FOUND)
        for line_id, qty in wanted.items():
            ordered, issued = cast(Decimal, lines[line_id][2]), cast(Decimal, lines[line_id][3])
            if issued + qty > ordered:
                raise conflict(
                    "over_issue", "More quantity was issued than was ordered on a requisition line."
                )
            repo.execute(
                "UPDATE requisition_line SET issued_qty = issued_qty + %(qty)s, updated_at = now() "
                "WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "qty": qty},
            )
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action="requisition.issue.update",
                target_type="requisition",
                target_id=cast(UUID, lines[line_id][1]),
                outcome=Outcome.SUCCESS,
                before={str(line_id): format(issued, "f")},
                after={str(line_id): format(issued + qty, "f")},
            )


def cancel_lines(
    conn: Conn, scope: Scope, changes: Sequence[tuple[UUID, Decimal]], actor_id: UUID
) -> None:
    """`cancelled_qty += qty` for each (requisition line, quantity), all or nothing (E13-S07).

    A PO cancel returns quantity here so it cannot be ordered again. The requisition must be
    `open_for_purchase` or `completed`; the caller's raise rolls the whole cancel back.
    """
    wanted: dict[UUID, Decimal] = defaultdict(Decimal)
    for line_id, qty in changes:
        wanted[line_id] += qty
    if not wanted:
        return
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        lines = {
            cast(UUID, r[0]): r
            for r in repo.execute(
                "SELECT id, requisition_id FROM requisition_line "
                "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s)",
                {"ids": sorted(wanted)},
            ).fetchall()
        }
        if lines.keys() != wanted.keys():
            raise ProblemError(ErrorCode.NOT_FOUND)
        for requisition_id in sorted({cast(UUID, r[1]) for r in lines.values()}):
            row = read_row(repo, requisition_id, lock=True)
            if row["status"] not in ("open_for_purchase", "completed"):
                raise conflict(
                    "requisition_not_cancellable",
                    "Lines can be cancelled only on a requisition open for purchase or completed.",
                )
        rows = repo.execute(
            "SELECT id, requisition_id, quantity, cancelled_qty, ordered_qty FROM requisition_line "
            "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) ORDER BY id FOR UPDATE",
            {"ids": sorted(wanted)},
        ).fetchall()
        for row_id, owner, quantity_, cancelled_, ordered_ in rows:
            line_id = cast(UUID, row_id)
            quantity, cancelled, ordered = (
                cast(Decimal, quantity_),
                cast(Decimal, cancelled_),
                cast(Decimal, ordered_),
            )
            if ordered + cancelled + wanted[line_id] > quantity:
                raise conflict(
                    "over_cancel",
                    f"Line {line_id} has {quantity - cancelled - ordered:f} left to cancel, "
                    f"{wanted[line_id]:f} was asked for.",
                )
            repo.execute(
                "UPDATE requisition_line SET cancelled_qty = cancelled_qty + %(qty)s, "
                "updated_at = now() WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "qty": wanted[line_id]},
            )
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action="requisition.cancel_lines.update",
                target_type="requisition",
                target_id=cast(UUID, owner),
                outcome=Outcome.SUCCESS,
                before={str(line_id): format(cancelled, "f")},
                after={str(line_id): format(cancelled + wanted[line_id], "f")},
            )


type UnpricedSource = Callable[[Conn, Scope, list[UUID]], list[tuple[UUID, UUID, str, Decimal]]]
_unpriced_sources: list[UnpricedSource] = []


def register_unpriced_cancellations(fn: UnpricedSource) -> None:
    """Sourcing registers (requisition line ids) -> (line id, rfq id, rfq number, quantity) for
    approved awards: the "no priced quote" rule lives there once (E12-S24)."""
    if fn not in _unpriced_sources:
        _unpriced_sources.append(fn)


def unpriced_cancellations(
    conn: Conn, scope: Scope, line_ids: list[UUID]
) -> list[tuple[UUID, UUID, str, Decimal]]:
    if not line_ids:  # a slice was cancelled only where cancelled quantity exists
        return []
    return [row for fn in _unpriced_sources for row in fn(conn, scope, line_ids)]


def lock_lines(conn: Conn, scope: Scope, line_ids: Sequence[UUID]) -> None:
    """Lock the owning requisitions in id order, then the lines in id order (E12-S24).

    One pass for an award's whole footprint, so approval and supersede cannot deadlock on a
    requisition they reach by different lines. `award_lines` and the cancels re-lock held rows.
    """
    if not line_ids:
        return
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        owners = {
            cast(UUID, r[1])
            for r in repo.execute(
                "SELECT id, requisition_id FROM requisition_line "
                "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s)",
                {"ids": sorted(set(line_ids))},
            ).fetchall()
        }
        for requisition_id in sorted(owners):
            read_row(repo, requisition_id, lock=True)
        repo.execute(
            "SELECT id FROM requisition_line WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) "
            "ORDER BY id FOR UPDATE",
            {"ids": sorted(set(line_ids))},
        ).fetchall()


def notify_requester_lines_cancelled(
    conn: Conn, scope: Scope, requisition_id: UUID, line_ids: Sequence[UUID], award_id: UUID
) -> None:
    """Tell the requester, in the award approval transaction (one call per requisition)."""
    row = (
        RequisitionRepository(conn, scope)
        .execute(
            "SELECT number, requester_id, standalone, bu_id, project_id FROM requisition "
            "WHERE org_id = %(org_id)s AND id = %(id)s",
            {"id": requisition_id},
        )
        .fetchone()
    )
    if row is None:
        return
    number, requester_id, standalone, bu_id, project_id = row
    # what the requisition page's guard checks
    target = AuthorizationTarget(
        ScopeType.BU if standalone else ScopeType.PROJECT,
        cast(UUID, bu_id if standalone else project_id),
        "requisition",
        requisition_id,
    )
    resolver = AuthorizationResolver(cast(AuthorizationConnection, conn), scope)
    notify(
        conn,
        scope,
        event="requisition.lines_cancelled",
        recipients=[cast(UUID, requester_id)],
        link=f"/requisitions/{requisition_id}",
        link_allowed=lambda user: (
            resolver.check(IdentityId(user), "requisition.view", cast(Any, target)).allowed
        ),
        reference=cast(str, number),
        context={},
        idempotency_key=f"award:{award_id}:lines-cancelled:{requisition_id}",
    )


def _move_unpriced(
    conn: Conn,
    scope: Scope,
    award_id: UUID,
    changes: Sequence[tuple[UUID, UUID, Decimal]],
    actor_id: UUID,
    *,
    cancel: bool,
) -> None:
    """Move each (requisition line, RFQ line, qty) between `sourced_qty` and `cancelled_qty`.

    `cancel` is sourced -> cancelled (award approval); otherwise the exact inverse (supersede).
    Changes no status. The caller holds `lock_lines`; every move is validated before any write.
    """
    if not changes:
        return
    wanted: dict[UUID, Decimal] = defaultdict(Decimal)
    for line_id, _, qty in changes:
        wanted[line_id] += qty
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        lines = {
            cast(UUID, r[0]): r
            for r in repo.execute(
                "SELECT l.id, l.requisition_id, l.quantity, l.cancelled_qty, l.sourced_qty, "
                "l.ordered_qty, r.status FROM requisition_line l JOIN requisition r "
                "ON r.org_id = l.org_id AND r.id = l.requisition_id "
                "WHERE l.org_id = %(org_id)s AND l.id = ANY(%(ids)s) "
                "ORDER BY l.id FOR UPDATE OF l",
                {"ids": sorted(wanted)},
            ).fetchall()
        }
        if lines.keys() != wanted.keys():
            raise ProblemError(ErrorCode.NOT_FOUND)
        allowed = (
            ("sourcing_in_progress", "sourced")
            if cancel
            else ("sourcing_in_progress", "sourced", "open_for_purchase", "completed")
        )
        for line_id, qty in wanted.items():
            quantity, cancelled, sourced, ordered = (cast(Decimal, v) for v in lines[line_id][2:6])
            status = cast(str, lines[line_id][6])
            if status not in allowed:
                raise conflict(
                    "requisition_not_cancellable",
                    "The requisition is not in a state where unpriced lines can move.",
                )
            if cancel:
                bad = sourced - qty < 0 or ordered + cancelled + qty > quantity
            else:
                bad = cancelled < qty
            if bad:
                raise conflict(
                    "over_cancel", f"Line {line_id} cannot move {qty:f} for an unpriced quote."
                )
        by_requisition: dict[UUID, list[UUID]] = defaultdict(list)
        for line_id, rfq_line_id, qty in changes:
            owner = cast(UUID, lines[line_id][1])
            sign = qty if cancel else -qty
            before_c, before_s = cast(Decimal, lines[line_id][3]), cast(Decimal, lines[line_id][4])
            repo.execute(
                "UPDATE requisition_line SET cancelled_qty = cancelled_qty + %(d)s, "
                "sourced_qty = sourced_qty - %(d)s, updated_at = now() "
                "WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "d": sign},
            )
            lines[line_id] = (
                *lines[line_id][:3],
                before_c + sign,
                before_s - sign,
                *lines[line_id][5:],
            )
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action=f"requisition.{'cancel' if cancel else 'restore'}_unpriced.update",
                target_type="requisition",
                target_id=owner,
                outcome=Outcome.SUCCESS,
                before={
                    str(line_id): {
                        "sourced_qty": format(before_s, "f"),
                        "cancelled_qty": format(before_c, "f"),
                    }
                },
                after={
                    str(line_id): {
                        "sourced_qty": format(before_s - sign, "f"),
                        "cancelled_qty": format(before_c + sign, "f"),
                        "award_id": str(award_id),
                        "rfq_line_id": str(rfq_line_id),
                        "reason": "no_priced_quote",
                    }
                },
            )
            by_requisition[owner].append(line_id)
        if cancel:
            for requisition_id, ids in sorted(by_requisition.items()):
                notify_requester_lines_cancelled(conn, scope, requisition_id, ids, award_id)


def cancel_unpriced(
    conn: Conn,
    scope: Scope,
    award_id: UUID,
    changes: Sequence[tuple[UUID, UUID, Decimal]],
    actor_id: UUID,
) -> None:
    """Approval of an award cancels the RFQ slices no vendor priced (E12-S24).

    `changes` is (requisition line, RFQ line, RFQ line quantity). `sourced_qty -= qty`,
    `cancelled_qty += qty`: open quantity is unchanged and the rest of the line is untouched.
    The requisition must be `sourcing_in_progress` or `sourced`; no status changes. A cancel is
    final (it cannot be ordered again), as with `cancel_lines`.
    """
    _move_unpriced(conn, scope, award_id, changes, actor_id, cancel=True)


def restore_unpriced(
    conn: Conn,
    scope: Scope,
    award_id: UUID,
    changes: Sequence[tuple[UUID, UUID, Decimal]],
    actor_id: UUID,
) -> None:
    """The exact inverse of `cancel_unpriced`, for a superseded award (decision 213)."""
    _move_unpriced(conn, scope, award_id, changes, actor_id, cancel=False)


def mark_completed(conn: Conn, scope: Scope, requisition_id: UUID, actor_id: UUID) -> bool:
    """`open_for_purchase` -> `completed` once every non-cancelled line is issued (decision 206).

    Releases nothing: the award already returned the surplus reservation (E13-S05). Returns
    whether the requisition moved. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        row = read_row(repo, requisition_id, lock=True)
        if row["status"] != "open_for_purchase":
            return False
        open_lines = repo.execute(
            "SELECT 1 FROM requisition_line WHERE org_id = %(org_id)s AND requisition_id = %(id)s "
            "AND issued_qty <> quantity - cancelled_qty LIMIT 1",
            {"id": requisition_id},
        ).fetchone()
        if open_lines:
            return False
        write_status(conn, scope, row, "completed", actor_id, None, None)
        return True


def reopen_for_purchase(
    conn: Conn,
    scope: Scope,
    requisition_id: UUID,
    actor_id: UUID,
    reason: str = "Issued quantity reduced",
) -> bool:
    """`completed` -> `open_for_purchase` when a change order left a line short of issued (E13-S06).

    Returns whether the requisition moved; `mark_completed` closes it again once the quantity is
    re-issued. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        row = read_row(repo, requisition_id, lock=True)
        if row["status"] != "completed":
            return False
        short = repo.execute(
            "SELECT 1 FROM requisition_line WHERE org_id = %(org_id)s AND requisition_id = %(id)s "
            "AND issued_qty < quantity - cancelled_qty LIMIT 1",
            {"id": requisition_id},
        ).fetchone()
        if not short:
            return False
        write_status(
            conn,
            scope,
            row,
            "open_for_purchase",
            actor_id,
            reason,
            None,
            audit_action="requisition.reopen_for_purchase",
        )
        return True


def mark_sourced(conn: Conn, scope: Scope, requisition_id: UUID, actor_id: UUID) -> bool:
    """`sourcing_in_progress` -> `sourced` once nothing is left to source (decision 206).

    Every non-cancelled line is fully sourced and no RFQ holding its lines is still a draft.
    Returns whether the requisition moved; a no-op for any other state. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        row = read_row(repo, requisition_id, lock=True)
        if row["status"] != "sourcing_in_progress":
            return False
        params = {"id": requisition_id}
        open_lines = repo.execute(
            "SELECT 1 FROM requisition_line WHERE org_id = %(org_id)s AND requisition_id = %(id)s "
            "AND sourced_qty <> quantity - cancelled_qty LIMIT 1",
            params,
        ).fetchone()
        # ponytail: reads the rfq tables directly; route through a sourcing probe if a second
        # document type ever holds requisition lines.
        on_draft = repo.execute(
            "SELECT 1 FROM rfq_line l JOIN rfq r ON r.org_id = l.org_id AND r.id = l.rfq_id "
            "WHERE l.org_id = %(org_id)s AND l.requisition_id = %(id)s AND r.status = 'draft' "
            "LIMIT 1",
            params,
        ).fetchone()
        if open_lines or on_draft:
            return False
        write_status(conn, scope, row, "sourced", actor_id, None, None)
        return True


def award_lines(
    conn: Conn, scope: Scope, changes: Sequence[tuple[UUID, Decimal]], actor_id: UUID
) -> None:
    """`awarded_qty += qty` for each (requisition line, quantity), all or nothing (SRC-012).

    Requisitions are locked in id order, then their lines, before anything is validated; two
    awards racing for one line serialize here and the loser fails the quantity check.
    """
    wanted: dict[UUID, Decimal] = defaultdict(Decimal)
    for line_id, qty in changes:
        wanted[line_id] += qty
    if not wanted:
        return
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        owners = {
            cast(UUID, r[0]): cast(UUID, r[1])
            for r in repo.execute(
                "SELECT id, requisition_id FROM requisition_line "
                "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s)",
                {"ids": sorted(wanted)},
            ).fetchall()
        }
        if owners.keys() != wanted.keys():
            raise ProblemError(ErrorCode.NOT_FOUND)
        for requisition_id in sorted(set(owners.values())):
            read_row(repo, requisition_id, lock=True)
        lines = repo.execute(
            "SELECT id, requisition_id, quantity, cancelled_qty, awarded_qty FROM requisition_line "
            "WHERE org_id = %(org_id)s AND id = ANY(%(ids)s) ORDER BY id FOR UPDATE",
            {"ids": sorted(wanted)},
        ).fetchall()
        for row_id, owner, quantity_, cancelled_, awarded_ in lines:
            line_id = cast(UUID, row_id)
            quantity, cancelled, awarded = (
                cast(Decimal, quantity_),
                cast(Decimal, cancelled_),
                cast(Decimal, awarded_),
            )
            if awarded + wanted[line_id] > quantity - cancelled:
                raise conflict(
                    "over_awarded_quantity",
                    f"Line {line_id} has {quantity - cancelled - awarded:f} left to award, "
                    f"{wanted[line_id]:f} was asked for. Reload the award and retry.",
                )
            repo.execute(
                "UPDATE requisition_line SET awarded_qty = awarded_qty + %(qty)s, "
                "updated_at = now() WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": line_id, "qty": wanted[line_id]},
            )
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.USER, actor_id),
                action="requisition.award.update",
                target_type="requisition",
                target_id=cast(UUID, owner),
                outcome=Outcome.SUCCESS,
                before={str(line_id): format(awarded, "f")},
                after={str(line_id): format(awarded + wanted[line_id], "f")},
            )


def release_unawarded(
    conn: Conn,
    scope: Scope,
    requisition_id: UUID,
    unused: Decimal,
    award_id: UUID | None,
    actor_id: UUID,
    *,
    version: int,
    source: str | None = None,
    key: str | None = None,
    reason: str | None = None,
) -> None:
    """Release `unused` from the live reservation and return it sub-project -> main (decision 205).

    The caller holds the project_balance locks. Both postings carry their source in the key, so a
    retry posts nothing new (FIN-011). `version` is the award's, bumped on every submit; a caller
    without an award (a PO cancel, E13-S07) names `source` and `key` itself.
    """
    if award_id is None and (source is None or key is None):
        raise ValueError("release_unawarded needs source and key when there is no award")
    source = source or f"award:{award_id}"
    key = key or f"award:{award_id}:return:{requisition_id}"
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = read_row(RequisitionRepository(conn, scope), requisition_id)
        if row["reservation_entry_id"] is None:
            raise conflict("release_exceeds_reservation", "There is no live reservation to reduce.")
        held = reservation_remaining(conn, scope, cast(int, row["reservation_entry_id"]))
        reduce_to(
            conn,
            scope,
            requisition_id,
            new_amount=held.remaining - unused,
            version=version,
            actor_id=actor_id,
            source=source,
        )
        main_id = cast(UUID, row["project_id"])
        if held.project_id != main_id:
            move_funds(
                conn,
                scope,
                row,
                source_id=held.project_id,
                target_id=main_id,
                amount=unused,
                key=key,
                reason=reason or f"Award released unused funds of requisition {row['number']}",
                actor_id=actor_id,
            )


def mark_awarded(conn: Conn, scope: Scope, requisition_id: UUID, actor_id: UUID) -> bool:
    """`sourced` -> `awarded` -> `open_for_purchase` once every line is fully awarded (206).

    Returns whether the requisition moved; a no-op for any other state. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        row = read_row(repo, requisition_id, lock=True)
        if row["status"] != "sourced":
            return False
        open_lines = repo.execute(
            "SELECT 1 FROM requisition_line WHERE org_id = %(org_id)s AND requisition_id = %(id)s "
            "AND awarded_qty <> quantity - cancelled_qty LIMIT 1",
            {"id": requisition_id},
        ).fetchone()
        if open_lines:
            return False
        write_status(conn, scope, row, "awarded", actor_id, None, None)
        write_status(
            conn, scope, row | {"status": "awarded"}, "open_for_purchase", actor_id, None, None
        )
        return True


def award_funding(
    conn: Conn, scope: Scope, requisition_ids: Sequence[UUID], *, lock: bool = False
) -> dict[UUID, Decimal]:
    """The live reservation remaining per requisition, 0 when it holds none (SRC-016).

    `lock` first takes every project_balance involved (the main project and the one holding the
    reservation) in id order, before any requisition row, as every award posting does. The
    requisitions are read again under those locks: whoever held them may have replaced the
    reservation. If it moved to another project, the locks are dropped and taken once more.
    """
    repo = RequisitionRepository(conn, scope)

    def read() -> tuple[dict[UUID, Decimal], set[UUID]]:
        funds: dict[UUID, Decimal] = {}
        projects: set[UUID] = set()
        for id in sorted(set(requisition_ids)):
            row = read_row(repo, id)
            funds[id] = Decimal(0)
            if row["project_id"]:
                projects.add(cast(UUID, row["project_id"]))
            if row["reservation_entry_id"] is not None:
                held = reservation_remaining(conn, scope, cast(int, row["reservation_entry_id"]))
                funds[id] = held.remaining
                projects.add(held.project_id)
        return funds, projects

    with tenant_transaction(cast(RlsSession, conn), scope):
        if not lock:
            return read()[0]
        for _ in range(2):
            with conn.transaction() as attempt:
                _, projects = read()
                for project_id in sorted(projects):
                    lock_balance(conn, scope, project_id)
                funds, now_in = read()
                if now_in <= projects:
                    return funds
                raise psycopg.Rollback(attempt)  # a savepoint: gives the locks back
        raise conflict(
            "stale_version", "The requisition's funding is changing. Reload the award and retry."
        )


def mark_unsourced(conn: Conn, scope: Scope, requisition_id: UUID, actor_id: UUID) -> bool:
    """`sourced` -> `sourcing_in_progress` once quantity is open again (inverse of mark_sourced).

    Returns whether the requisition moved; a no-op for any other state. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        row = read_row(repo, requisition_id, lock=True)
        if row["status"] != "sourced":
            return False
        open_lines = repo.execute(
            "SELECT 1 FROM requisition_line WHERE org_id = %(org_id)s AND requisition_id = %(id)s "
            "AND cancelled_qty < quantity AND sourced_qty <> quantity - cancelled_qty LIMIT 1",
            {"id": requisition_id},
        ).fetchone()
        if not open_lines:
            return False
        write_status(conn, scope, row, "sourcing_in_progress", actor_id, None, None)
        return True


def restore_unawarded(
    conn: Conn,
    scope: Scope,
    requisition_id: UUID,
    award_id: UUID,
    actor_id: UUID,
    amount: Decimal | None,
    *,
    version: int,
) -> None:
    """Reverse what `release_unawarded` did for this award (decision 213).

    Moves `amount` main -> sub (refused when main no longer has it, whatever
    `allow_negative_budget` says) and adds it back to the live reservation. The caller holds the
    project_balance locks. No-op when the award used the whole scope. `amount` comes from
    `unsettle`: what the award returned, or, when an amendment changed the line since, what the
    line needs now, which may be less than the award holds. None reverses the posted entry.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = read_row(RequisitionRepository(conn, scope), requisition_id, lock=True)
        if amount is None:
            posted = f"award:{award_id}:return:{requisition_id}"
            back = entry_by_idempotency_key(conn, scope, posted)
            amount = back.amount if back else Decimal(0)
        if amount == 0:
            return
        if amount < 0:
            release_unawarded(
                conn, scope, requisition_id, -amount, None, actor_id, version=version,
                source=f"award:{award_id}:supersede",
                key=f"award:{award_id}:supersede:return:{requisition_id}",
                reason=f"Award superseded, unused funds of requisition {row['number']} returned",
            )  # fmt: skip
            return
        held = reservation_remaining(conn, scope, cast(int, row["reservation_entry_id"]))
        move_funds(
            conn,
            scope,
            row,
            source_id=cast(UUID, row["project_id"]),
            target_id=held.project_id,
            amount=amount,
            key=f"award:{award_id}:supersede:return:{requisition_id}",
            reason=f"Award superseded, funds of requisition {row['number']} returned",
            actor_id=actor_id,
            allow_negative=False,
        )
        rereserve(
            conn,
            scope,
            requisition_id,
            amount=amount,
            key=f"award:{award_id}:supersede",
            actor_id=actor_id,
        )


def mark_unawarded(conn: Conn, scope: Scope, requisition_id: UUID, actor_id: UUID) -> bool:
    """`awarded` / `open_for_purchase` -> `sourced` when an award is superseded.

    Returns whether the requisition moved; a no-op for any other state. Call in a transaction.
    """
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = read_row(RequisitionRepository(conn, scope), requisition_id, lock=True)
        if row["status"] not in ("awarded", "open_for_purchase"):
            return False
        write_status(conn, scope, row, "sourced", actor_id, None, None)
        return True
