"""A PO's base-currency conversion: recorded at draft, submit and issue, frozen at issue.

E15-S11, D-22 amendment (operator, 2 Dec 2026). The rate belongs to the stage; line and header
amounts follow the lines while the PO is a draft. Everything runs in the caller's transaction.
"""

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError, conflict
from flo.kernel.logging import correlation_context
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.org.schemas import FxRateRead
from flo.modules.org.service import FxRateMissing, OrgService, rate_on_or_before, today
from flo.modules.purchasing.models import PurchaseOrderRepository

Conn = psycopg.Connection[tuple[object, ...]]
Stage = Literal["draft", "submit", "issue"]
_VERB = {"draft": "drafted", "submit": "submitted", "issue": "issued"}
_logger = logging.getLogger(__name__)


def _rate(
    conn: Conn, scope: Scope, currency: str, stage: Stage, on: date
) -> tuple[str, FxRateRead]:
    base = OrgService(conn, scope).base_currency()
    if base is None:
        raise conflict(
            "base_currency_unset",
            "The organization has no base currency. Ask an organization administrator to set "
            "it before working with purchase orders.",
        )
    try:
        return base, rate_on_or_before(conn, currency, base, on)
    except FxRateMissing:
        raise conflict(
            "fx_rate_unavailable",
            f"No ECB rate exists for {currency} to {base} on or before {on}. The purchase order "
            f"cannot be {_VERB[stage]} until a rate is available.",
        ) from None


def _amounts(
    repo: PurchaseOrderRepository, po_id: UUID, base: str, rate: Decimal
) -> tuple[Decimal, Decimal]:
    """Write each line's base amount; return (document total, base total: sum of rounded lines)."""
    lines = repo.execute(
        "SELECT line_no, line_total FROM po_line WHERE org_id = %(org_id)s AND po_id = %(id)s "
        "ORDER BY line_no",
        {"id": po_id},
    ).fetchall()
    total, base_total = Decimal(0), Decimal(0)
    for line_no, line_total in lines:
        converted = quantize(cast(Decimal, line_total) * rate, base)
        repo.execute(
            "UPDATE po_line SET line_total_base = %(b)s "
            "WHERE org_id = %(org_id)s AND po_id = %(id)s AND line_no = %(no)s",
            {"id": po_id, "no": line_no, "b": converted},
        )
        total += cast(Decimal, line_total)
        base_total += converted
    return total, base_total


def _convert(
    conn: Conn,
    scope: Scope,
    po_id: UUID,
    currency: str,
    base: str,
    found: FxRateRead,
    stage: Stage,
    actor_id: UUID | None,
    frozen_at: datetime | None,
) -> None:
    repo = PurchaseOrderRepository(conn, scope)
    rate = Decimal(found.rate)
    total, base_total = _amounts(repo, po_id, base, rate)
    repo.execute(
        "UPDATE purchase_order SET base_currency = %(base)s, base_rate = %(rate)s, "
        "base_rate_date = %(date)s, base_rate_source = %(source)s, base_stage = %(stage)s, "
        "base_total = %(total)s, base_frozen_at = %(frozen)s "
        "WHERE org_id = %(org_id)s AND id = %(id)s",
        {
            "id": po_id, "base": base, "rate": rate, "date": found.effective_date,
            "source": found.source, "stage": stage, "total": base_total, "frozen": frozen_at,
        },
    )  # fmt: skip
    repo.execute(
        "INSERT INTO po_base_conversion (id, org_id, po_id, stage, currency, base_currency, rate, "
        "rate_date, rate_source, total, base_total, actor_id) VALUES (%(new)s, %(org_id)s, "
        "%(id)s, %(stage)s, %(currency)s, %(base)s, %(rate)s, %(date)s, %(source)s, %(doc)s, "
        "%(total)s, %(actor)s)",
        {
            "new": uuid4(), "id": po_id, "stage": stage, "currency": currency, "base": base,
            "rate": rate, "date": found.effective_date, "source": found.source, "doc": total,
            "total": base_total, "actor": actor_id,
        },
    )  # fmt: skip
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=AuditActor(ActorKind.USER if actor_id else ActorKind.SYSTEM, actor_id),
        action="po.base_conversion",
        target_type="purchase_order",
        target_id=po_id,
        outcome=Outcome.SUCCESS,
        after={
            "stage": stage, "currency": currency, "base_currency": base, "rate": str(rate),
            "rate_date": str(found.effective_date), "base_total": format(base_total, "f"),
        },
    )  # fmt: skip


def record_base_conversion(
    conn: Conn, scope: Scope, po_id: UUID, stage: Stage, actor_id: UUID
) -> None:
    """Record the conversion at a stage, in the caller's transaction, PO row already locked.

    `issue` freezes it. A missing base currency or rate is a 409 and nothing is written."""
    repo = PurchaseOrderRepository(conn, scope)
    row = repo.execute(
        "SELECT currency, base_frozen_at FROM purchase_order "
        "WHERE org_id = %(org_id)s AND id = %(id)s",
        {"id": po_id},
    ).fetchone()
    if row is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    if row[1] is not None:  # the lifecycle never gets here; the trigger is the second backstop
        raise RuntimeError("the base-currency conversion is frozen; it is never re-recorded")
    currency = cast(str, row[0]).strip()
    base, found = _rate(conn, scope, currency, stage, today())
    _convert(
        conn, scope, po_id, currency, base, found, stage, actor_id,
        datetime.now(UTC) if stage == "issue" else None,
    )  # fmt: skip


def follow_lines(conn: Conn, scope: Scope, po_id: UUID) -> None:
    """A draft's lines changed: amounts follow the recorded rate; no new rate, no history row."""
    repo = PurchaseOrderRepository(conn, scope)
    row = repo.execute(
        "SELECT base_currency, base_rate FROM purchase_order "
        "WHERE org_id = %(org_id)s AND id = %(id)s",
        {"id": po_id},
    ).fetchone()
    if row is None or row[0] is None:  # a draft from before E15-S11 and not yet back-filled
        return
    _, base_total = _amounts(repo, po_id, cast(str, row[0]), cast(Decimal, row[1]))
    repo.execute(
        "UPDATE purchase_order SET base_total = %(total)s "
        "WHERE org_id = %(org_id)s AND id = %(id)s",
        {"id": po_id, "total": base_total},
    )


# -- the one-time back-fill of M3's purchase orders ---------------------------------------------


# no conversion yet, and either sent or still live
_PENDING = (
    "base_stage IS NULL "
    "AND (issued_at IS NOT NULL OR status IN ('draft','approval_pending','approved'))"
)


def _skipped(scope: Scope, po_id: UUID | None) -> None:
    _logger.warning(
        "business_monitor=po_base_backfill_skipped org_id=%s po_id=%s "
        "runbook=docs/ops/purchase-orders.md",
        scope.org_id,
        po_id,
        extra={
            "business_monitor": "po_base_backfill_skipped",
            "org_id": str(scope.org_id),
            "po_id": str(po_id),
        },
    )


def _backfill_one(conn: Conn, scope: Scope, po_id: UUID) -> bool:
    """Header lock first, then lines: the order every live PO command takes."""
    repo = PurchaseOrderRepository(conn, scope)
    row = repo.execute(
        "SELECT currency, status, issued_at FROM purchase_order "
        f"WHERE org_id = %(org_id)s AND id = %(id)s AND {_PENDING} FOR UPDATE",
        {"id": po_id},
    ).fetchone()
    base = OrgService(conn, scope).base_currency()
    if row is None:  # a live command recorded it, or ended the order, while we waited
        return False
    if base is None:
        _skipped(scope, po_id)
        return False
    currency, issued_at = cast(str, row[0]).strip(), cast(datetime | None, row[2])
    stage: Stage = "issue" if issued_at else "draft" if row[1] == "draft" else "submit"
    try:
        found = rate_on_or_before(conn, currency, base, issued_at.date() if issued_at else today())
    except FxRateMissing:
        _skipped(scope, po_id)
        return False
    _convert(conn, scope, po_id, currency, base, found, stage, None, issued_at)
    return True


def backfill(conn: Conn) -> int:
    """Give every M3 PO its conversion, once; a second run finds nothing to do.

    One transaction per order, so only one order is ever locked and buyers can keep working."""
    orgs = [cast(UUID, r[0]) for r in conn.execute("SELECT org_id FROM organization_code")]
    done = 0
    with correlation_context("po_base_backfill"):
        for org_id in orgs:
            scope = Scope(org_id)
            with tenant_transaction(cast(RlsSession, conn), scope):
                pending = [
                    cast(UUID, r[0])
                    for r in PurchaseOrderRepository(conn, scope).execute(
                        "SELECT id FROM purchase_order "
                        f"WHERE org_id = %(org_id)s AND {_PENDING} ORDER BY created_at, id"
                    )
                ]
            for po_id in pending:
                with tenant_transaction(cast(RlsSession, conn), scope):
                    done += _backfill_one(conn, scope, po_id)
    return done


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["backfill"])
    parser.parse_args(argv)
    settings = Settings()
    if settings.database_url is None:
        print("Configure DATABASE_URL before running the back-fill.", file=sys.stderr)
        return 2
    with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
        print(f"back-filled {backfill(conn)} purchase orders")
    return 0


if __name__ == "__main__":
    sys.exit(main())
