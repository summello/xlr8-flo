"""Business monitors (OBS-003, OBS-004): read each tenant's figures, log what needs the operator."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Literal, cast
from uuid import UUID

import psycopg

from flo.kernel.outbox.store import OutboxConnection, OutboxStore, count_dead_platform
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import stuck_approval_count
from flo.modules.budget.service import unreconciled_count
from flo.modules.identity.service import IdentityAuthorizationConnection, organization_is_demo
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


def _alert(name: str, severity: Severity, count: int, org_id: UUID | None) -> None:
    fields = {
        "business_monitor": name,
        "org_id": str(org_id or "none"),
        "count": count,
        "severity": severity,
        "owner": "operator",
        "runbook": f"{RUNBOOK}#{name}",
    }
    # Always ERROR: no production log level may hide an alert; `severity` carries the class.
    _logger.error(" ".join(f"{key}={value}" for key, value in fields.items()), extra=fields)


def _failed(name: str, exc: Exception, org_id: UUID | None) -> None:
    org, error = str(org_id or "none"), type(exc).__name__
    _logger.error(
        "business_monitor=%s org_id=%s error=%s runbook=docs/ops/business-monitors.md#%s",
        name,
        org,
        error,
        name,
        extra={"business_monitor": name, "org_id": org, "error": error},
    )


def run(conn: Connection, *, now: datetime) -> MonitorReport:
    """Read-only. Each figure has its own tenant transaction, so one failure stops nothing else."""
    # ponytail: organizations without members are not enumerated, as in reconcile_all.
    with conn.transaction():
        orgs = [
            cast(UUID, row[0])
            for row in conn.execute(
                "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
            ).fetchall()
        ]
        # A demo organization's figures are seeded, not work for the operator.
        orgs = [
            org_id
            for org_id in orgs
            if not organization_is_demo(cast(IdentityAuthorizationConnection, conn), org_id)
        ]
    alerts = failures = 0
    for org_id in orgs:
        scope = Scope(org_id)
        for name, severity, count_of in MONITORS:
            try:
                with tenant_transaction(cast(RlsSession, conn), scope):
                    count = count_of(conn, scope, now)
            except Exception as exc:
                failures += 1
                _failed(name, exc, org_id)
                continue
            if count:
                alerts += 1
                _alert(name, severity, count, org_id)
    # Sign-up and password-reset mail belongs to no organization, so no loop above sees it.
    try:
        with conn.transaction():
            count = count_dead_platform(cast(OutboxConnection, conn), now - timedelta(days=7))
    except Exception as exc:
        failures += 1
        _failed("failed_transmissions", exc, None)
    else:
        if count:
            alerts += 1
            _alert("failed_transmissions", "error", count, None)
    return MonitorReport(organizations=len(orgs), alerts=alerts, failures=failures)
