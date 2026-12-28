"""What approved awards took from each requisition line (E30-S11 P3, P5).

A requisition holds, for every line, the line's amount less what awards took of it, plus what
those awards actually used. `share` is what an award took: the part of the approved amount its
quantity stood for. `used` is what it costs; the rest went back to the main project. Every figure
is computed from these rows, never from today's prices or quantities.

The caller holds the requisition's project_balance locks, which serialize every reader and writer.
"""

from collections import defaultdict
from collections.abc import Collection, Iterable
from decimal import Decimal
from typing import NamedTuple, cast
from uuid import UUID

import psycopg

from flo.kernel.errors import conflict
from flo.kernel.money import Money, quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import entry_by_idempotency_key
from flo.modules.requisitions.models import RequisitionRepository
from flo.modules.requisitions.revisions import Snapshot

type Conn = psycopg.Connection[tuple[object, ...]]


class Settlement(NamedTuple):
    award_id: UUID
    line_id: UUID
    quantity: Decimal
    share: Decimal
    used: Decimal | None  # None: approved before these rows were kept


def settlements(
    conn: Conn, scope: Scope, line_ids: Collection[UUID]
) -> dict[UUID, list[Settlement]]:
    """Per requisition line, what each approved award took of it."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            RequisitionRepository(conn, scope)
            .execute(
                "SELECT award_id, requisition_line_id, quantity, share, used "
                "FROM award_settlement WHERE org_id = %(org_id)s "
                "AND requisition_line_id = ANY(%(ids)s) ORDER BY requisition_line_id, award_id",
                {"ids": list(line_ids)},
            )
            .fetchall()
        )
    found: dict[UUID, list[Settlement]] = defaultdict(list)
    for row in rows:
        settlement = Settlement(*cast("tuple[UUID, UUID, Decimal, Decimal, Decimal]", row))
        found[settlement.line_id].append(settlement)
    return found


def settle(conn: Conn, scope: Scope, rows: Iterable[Settlement], currency: str) -> None:
    """Record what an award took, as it is approved. Refused when the awards together would cover
    more than a line: an amendment may have lowered it since the award was drawn up (E30-S19)."""
    rows = list(rows)
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        for row in rows:
            repo.execute(
                "INSERT INTO award_settlement (org_id, award_id, requisition_line_id, quantity, "
                "share, used, currency) VALUES (%(org_id)s, %(award_id)s, %(line_id)s, "
                "%(quantity)s, %(share)s, %(used)s, %(currency)s)",
                row._asdict() | {"currency": currency},
            )
        over = repo.execute(
            "SELECT r.number, l.line_no FROM requisition_line l "
            "JOIN requisition r ON r.org_id = l.org_id AND r.id = l.requisition_id "
            "JOIN award_settlement s ON s.org_id = l.org_id AND s.requisition_line_id = l.id "
            "WHERE l.org_id = %(org_id)s AND l.id = ANY(%(ids)s) "
            "GROUP BY r.number, l.line_no, l.quantity HAVING sum(s.quantity) > l.quantity "
            "ORDER BY r.number, l.line_no LIMIT 1",
            {"ids": [row.line_id for row in rows]},
        ).fetchone()
        if over is not None:
            raise conflict(
                "over_awarded_quantity",
                f"Line {over[1]} of {over[0]} was lowered, and this award covers more than it now "
                "asks for. Return the award, then amend the requisition or source the line again.",
            )


def unsettle(conn: Conn, scope: Scope, award_id: UUID) -> dict[UUID, Decimal | None]:
    """Forget a superseded award. Per requisition, what the lines need again beyond what the award
    already holds: its shares less what it used. None when that was not recorded."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            RequisitionRepository(conn, scope)
            .execute(
                "DELETE FROM award_settlement s USING requisition_line l "
                "WHERE s.org_id = %(org_id)s AND s.award_id = %(id)s "
                "AND l.id = s.requisition_line_id RETURNING l.requisition_id, s.share - s.used",
                {"id": award_id},
            )
            .fetchall()
        )
    back: dict[UUID, Decimal | None] = {}
    for requisition, amount in rows:
        id, total = cast(UUID, requisition), back.get(cast(UUID, requisition), Decimal(0))
        back[id] = None if amount is None or total is None else total + cast(Decimal, amount)
    return back


def below_awards(
    conn: Conn, scope: Scope, requisition_id: UUID, snap: Snapshot
) -> list[tuple[int, Decimal, bool]]:
    """The lines an amendment lowers below what approved awards already settled of them, as
    (line number, settled quantity, whether the line is still there). A line it removes counts as
    lowered to nothing.

    `amendment_change` assumes there are none: a share larger than its line would give back money
    another line still needs (E30-S19).
    """
    after = {UUID(line["line_id"]): Decimal(line["quantity"]) for line in snap["lines"]}
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            RequisitionRepository(conn, scope)
            .execute(
                "SELECT l.id, l.line_no, sum(s.quantity) FROM requisition_line l "
                "JOIN award_settlement s ON s.org_id = l.org_id AND s.requisition_line_id = l.id "
                "WHERE l.org_id = %(org_id)s AND l.requisition_id = %(id)s "
                "GROUP BY l.id, l.line_no ORDER BY l.line_no",
                {"id": requisition_id},
            )
            .fetchall()
        )
    return [
        (cast(int, line_no), cast(Decimal, settled), cast(UUID, id) in after)
        for id, line_no, settled in rows
        if after.get(cast(UUID, id), Decimal(0)) < cast(Decimal, settled)
    ]


def _record_used(conn: Conn, scope: Scope, requisition_id: UUID, award_id: UUID) -> None:
    """Fill `used` for an award approved before it was kept, while its shares are still the ones it
    was approved with: together they are what it used and what it gave back (E30-S11).

    Which line gave how much back is not known and does not matter: only the sum is ever read.
    """
    repo = RequisitionRepository(conn, scope)
    entry = entry_by_idempotency_key(conn, scope, f"award:{award_id}:return:{requisition_id}")
    back = entry.amount if entry else Decimal(0)
    rows = repo.execute(
        "SELECT s.requisition_line_id, s.share FROM award_settlement s "
        "JOIN requisition_line l ON l.org_id = s.org_id AND l.id = s.requisition_line_id "
        "WHERE s.org_id = %(org_id)s AND s.award_id = %(award)s AND l.requisition_id = %(id)s "
        "ORDER BY s.requisition_line_id",
        {"award": award_id, "id": requisition_id},
    ).fetchall()
    if back > sum((cast(Decimal, r[1]) for r in rows), Decimal(0)):
        return  # amended down before the table existed: superseding reverses the posted entry
    for line_id, share in rows:
        returned = min(back, cast(Decimal, share))
        back -= returned
        repo.execute(
            "UPDATE award_settlement SET used = share - %(returned)s WHERE org_id = %(org_id)s "
            "AND award_id = %(award)s AND requisition_line_id = %(line)s",
            {"returned": returned, "award": award_id, "line": line_id},
        )


def amendment_change(
    conn: Conn, scope: Scope, requisition_id: UUID, snap: Snapshot, *, apply: bool = False
) -> Decimal:
    """What an amendment changes of what the requisition must hold.

    Only the part of a line no award took is still to buy, so only that part follows the new
    figures: lowering a line an award covers in full gives nothing back a second time. `apply`
    re-bases the awards' shares on the new line; call it before the lines are written.
    """
    currency = str(snap["header"]["currency"])
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = RequisitionRepository(conn, scope)
        before = {
            cast(UUID, r[0]): (cast(Decimal, r[1]), cast(Decimal, r[2]))
            for r in repo.execute(
                "SELECT id, amount, quantity FROM requisition_line "
                "WHERE org_id = %(org_id)s AND requisition_id = %(id)s",
                {"id": requisition_id},
            ).fetchall()
        }
        after = {
            UUID(line["line_id"]): (Decimal(line["amount"]), Decimal(line["quantity"]))
            for line in snap["lines"]
        }
        taken = settlements(conn, scope, before.keys())
        if apply:
            for award_id in {r.award_id for rows in taken.values() for r in rows if r.used is None}:
                _record_used(conn, scope, requisition_id, award_id)
        change = Decimal(0)
        for id in before.keys() | after.keys():
            if before.get(id) == after.get(id):
                continue
            rows = taken.get(id, [])
            if id in before:
                change -= before[id][0] - sum((r.share for r in rows), Decimal(0))
            if id not in after:
                continue
            amount, quantity = after[id]
            settled = sum((r.quantity for r in rows), Decimal(0))
            total = quantize(amount * settled / quantity, currency)
            change += amount - total
            if apply and rows:
                shares = Money(total, currency).allocate([int(r.quantity.scaleb(4)) for r in rows])
                for row, share in zip(rows, shares, strict=True):
                    repo.execute(
                        "UPDATE award_settlement SET share = %(share)s WHERE org_id = %(org_id)s "
                        "AND award_id = %(award)s AND requisition_line_id = %(line)s",
                        {"share": share.amount, "award": row.award_id, "line": id},
                    )
        return change
