"""The non-business rows of the graduation plan, `docs/claude-plan.md` section 7, as data.

`action` and `cost` are copied verbatim from the plan; a test fails when they drift.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import psycopg

from flo.modules.ops.quota import STALE_AFTER, step_for
from flo.modules.ops.schemas import (
    BusinessFigure,
    GraduationRead,
    GraduationSummary,
    MauFigure,
    Step,
    TriggerRow,
    TriggerStatus,
)

# E19-S06 Blocked B2 (operator, 12 Dec 2026): the free plan's real quota is about 100 compute
# hours and production was suspended at about 110 (19 Nov 2026). These supersede section 7's
# "> 150 h/mo" until the operator amends it.
NEON_COMPUTE_LIMIT_SECONDS = 100 * 3600
NEON_COMPUTE_TRIGGER_SECONDS = 80 * 3600


@dataclass(frozen=True, slots=True)
class Trigger:
    id: str
    label: str
    metric: str | None  # the platform_quota_state row it reads; None when nothing measures it
    threshold_text: str
    action: str
    cost: str
    owner: str = "Operator"


GRADUATION_TRIGGERS: tuple[Trigger, ...] = (
    Trigger(
        "neon_storage",
        "Neon storage",
        "neon_storage",
        "> 400 MB (78 % of cap)",
        "Archive audit partitions to R2 first; then Neon Launch",
        "$19/mo",
    ),
    Trigger(
        "neon_compute",
        "Neon compute",
        "neon_compute",
        "> 80 h/mo",  # B2, not the plan's 150 h
        "Neon Launch",
        "included",
    ),
    Trigger(
        "cloud_run_requests",
        "Cloud Run requests",
        "cloud_run_requests",
        "> 1.6M/mo",
        "Still free; set `min-instances=1` for latency",
        "~$8–15/mo",
    ),
    Trigger(
        "cold_start_complaints",
        "Cold start complaints",
        None,
        "Any customer-reported",
        "`min-instances=1` immediately",
        "~$8–15/mo",
    ),
    Trigger(
        "r2_storage",
        "R2 storage",
        "r2_storage",
        "> 8 GB without backups, which the nightly backup checks",
        "Pay-as-you-go",
        "~$0.15/mo per 10 GB",
    ),
    Trigger(
        "email_sends",
        "Email",
        "email_sends",
        "At 80 or more in the last 24 hours",
        "Resend Pro",
        "$20/mo",
    ),
    Trigger("ci_minutes", "CI minutes", None, "> 1,600/mo", "Trim matrix, then pay", "~$10/mo"),
    Trigger(
        "artifact_registry",
        "Artifact Registry",
        "artifact_registry",
        "> 0.4 GB",
        "Prune to 3 images (automate first)",
        "~$0",
    ),
    Trigger(
        "security_requirements",
        "Security",
        None,
        "First customer requiring SOC 2 / full AV / SSO",
        "Keycloak or a managed IdP; full AV scanning",
        "~$25–50/mo",
    ),
)


CUSTOMER_TARGET = 10
MAU_TARGET = 200
MAU_WINDOW_DAYS = 30

UNMEASURED_REASONS = {
    "ci_minutes": "GitHub Actions is unmetered for this public repository.",
    "cold_start_complaints": (
        "Recorded when a customer reports it. Nothing in the app measures it."
    ),
    "security_requirements": (
        "Recorded when a customer asks for it. Nothing in the app measures it."
    ),
}
NO_READING = "No reading has been taken yet."
NOT_CONFIGURED = "This figure is not configured on the server."
FAILED_WITH_VALUE = "Last reading failed. The figure shown is the last good one."
FAILED_WITHOUT_VALUE = "Last reading failed. No earlier figure is available."

_STATUS: dict[int, TriggerStatus] = {
    0: "within_limit",
    60: "watch",
    80: "warning",
    90: "act_now",
    100: "trigger_met",
}


def _row(trigger: Trigger, state: tuple[Any, ...] | None) -> TriggerRow:
    current = unit = share = measured_at = None
    step: int | None = None
    reason: str | None = None
    stale = False
    if trigger.metric is None:
        reason = UNMEASURED_REASONS[trigger.id]
    elif state is None:
        reason = NO_READING
    else:
        _, current, unit, share, step, error, measured_at, old = state
        if error == "not_configured":
            current, reason = None, NOT_CONFIGURED
        elif error is not None:
            reason = FAILED_WITHOUT_VALUE if current is None else FAILED_WITH_VALUE
            stale = current is not None
        elif current is None:
            reason = NO_READING
        else:
            stale = old
    if current is None:
        share = step = measured_at = None
    return TriggerRow(
        id=trigger.id,
        label=trigger.label,
        current=cast("Decimal | None", current),
        trigger_text=trigger.threshold_text,
        unit=unit,
        share_percent=share,
        step=cast("Step | None", step),
        status="not_measured" if step is None else _STATUS[step],
        reason=reason,
        owner=trigger.owner,
        action=trigger.action,
        cost=trigger.cost,
        measured_at=measured_at,
        stale=stale,
    )


def paying_customers(connection: psycopg.Connection[Any]) -> int:
    row = connection.execute(
        "SELECT count(*) FROM organization_code WHERE billing_status = 'active' AND NOT is_demo"
    ).fetchone()
    assert row is not None
    return int(row[0])


def dashboard(connection: psycopg.Connection[Any], *, mau_total: int) -> GraduationRead:
    """The nine plan rows joined to their latest reading. Read only; the step is the stored one."""

    states = {
        row[0]: row
        for row in connection.execute(
            "SELECT metric, current, unit, share_percent, step, error, measured_at, "
            "coalesce(measured_at < now() - %s, true) FROM platform_quota_state",
            (STALE_AFTER,),
        ).fetchall()
    }
    rows = [_row(t, states.get(t.metric)) for t in GRADUATION_TRIGGERS]
    steps = [row.step for row in rows if row.step is not None]
    customers = paying_customers(connection)
    # The two business triggers have their own figures, not rows, and need action like the others.
    due = [*steps, step_for(customers, CUSTOMER_TARGET), step_for(mau_total, MAU_TARGET)]
    return GraduationRead(
        generated_at=datetime.now(UTC),
        customers=BusinessFigure(current=customers, target=CUSTOMER_TARGET, reason=None),
        mau=MauFigure(
            current=mau_total, target=MAU_TARGET, reason=None, window_days=MAU_WINDOW_DAYS
        ),
        summary=GraduationSummary(
            worst_step=cast("Step", max(due)),
            needing_action=sum(step >= 80 for step in due),
            measured=len(steps),
            not_measured=len(rows) - len(steps),
        ),
        triggers=rows,
    )
