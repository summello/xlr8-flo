"""Business monitors (OBS-003, OBS-004): read each tenant's figures, log what needs the operator."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID

import psycopg

from flo.kernel.outbox.store import OutboxConnection, OutboxStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import stuck_approval_count
from flo.modules.budget.service import unreconciled_count
from flo.modules.ops.schemas import MonitorReport
from flo.modules.purchasing.service import failed_po_send_count
from flo.modules.vendors.service import expired_required_count

Connection = psycopg.Connection[tuple[object, ...]]
Severity = Literal["warning", "error"]
RUNBOOK = "docs/ops/business-monitors.md"
_logger = logging.getLogger(__name__)


def _failed_transmissions(conn: Connection, scope: Scope, now: datetime) -> int:
    since = now - timedelta(days=7)
    dead = OutboxStore(cast(OutboxConnection, conn), scope).count_dead(since)
    return dead + failed_po_send_count(conn, scope, since)


MONITORS: tuple[tuple[str, Severity, Callable[[Connection, Scope, datetime], int]], ...] = (
    ("stuck_approvals", "warning", stuck_approval_count),
    ("unreconciled_balance", "error", unreconciled_count),
    (
        "expired_vendor_documents",
        "warning",
        lambda conn, scope, now: expired_required_count(conn, scope, now.date()),
    ),
    ("failed_transmissions", "error", _failed_transmissions),
)


def run(conn: Connection, *, now: datetime) -> MonitorReport:
    """Read-only. Each figure has its own tenant transaction, so one failure stops nothing else."""
    # ponytail: organizations without members are not enumerated, as in reconcile_all.
    with conn.transaction():
        orgs = conn.execute(
            "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
        ).fetchall()
    alerts = failures = 0
    for row in orgs:
        scope = Scope(cast(UUID, row[0]))
        for name, severity, count_of in MONITORS:
            try:
                with tenant_transaction(cast(RlsSession, conn), scope):
                    count = count_of(conn, scope, now)
            except Exception as exc:
                failures += 1
                _logger.error(
                    "business_monitor=%s org_id=%s error=%s "
                    "runbook=docs/ops/business-monitors.md#%s",
                    name,
                    scope.org_id,
                    type(exc).__name__,
                    name,
                    extra={
                        "business_monitor": name,
                        "org_id": str(scope.org_id),
                        "error": type(exc).__name__,
                    },
                )
                continue
            if not count:
                continue
            alerts += 1
            fields = {
                "business_monitor": name,
                "org_id": str(scope.org_id),
                "count": count,
                "severity": severity,
                "owner": "operator",
                "runbook": f"{RUNBOOK}#{name}",
            }
            # Always ERROR: no production log level may hide an alert; `severity` carries the class.
            _logger.error(" ".join(f"{key}={value}" for key, value in fields.items()), extra=fields)
    return MonitorReport(organizations=len(orgs), alerts=alerts, failures=failures)
