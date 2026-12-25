"""The 60/80/90/100 ladder, the persisted reading and the one-alert-per-crossing rule.

Counts and bytes only, never money. Steps are measured against the section 7 trigger value.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import psycopg

_logger = logging.getLogger(__name__)

RUNBOOK = "docs/ops/free-tier-headroom.md"
STEPS = (60, 80, 90, 100)
# three missed 15-minute ticks
STALE_AFTER = timedelta(minutes=45)
_SHARE_CEILING = Decimal("99999.99")  # numeric(7,2)


@dataclass(frozen=True, slots=True)
class Reading:
    """One collector's outcome: a value, or an error code of `collector_failed`/`not_configured`."""

    metric: str
    current: int | None
    trigger: int
    limit: int
    unit: str
    action: str
    cost: str
    error: str | None = None


@dataclass(frozen=True, slots=True)
class State:
    current: int | None
    step: int
    share_percent: Decimal | None
    measured_at: datetime | None
    stale: bool
    error: str | None


def step_for(current: int, trigger: int) -> int:
    return max((step for step in STEPS if current * 100 >= trigger * step), default=0)


def _share(current: int, trigger: int) -> Decimal:
    # floored to two places, so the share never reads above a step that was not reached
    return min(Decimal(current * 10_000 // trigger) / 100, _SHARE_CEILING)


# ponytail: one row per metric and no history; add an append-only platform_quota_reading when a
# trend chart is wanted.
def record(connection: psycopg.Connection[tuple[object, ...]], reading: Reading) -> State:
    """Persist one reading under the metric's row lock and alert once per upward crossing.

    The connection must not already be in a transaction: the alert is logged only after the
    commit, so a rolled-back run says nothing and the next run alerts.
    """

    values: dict[str, object] = {
        "metric": reading.metric,
        "trigger": reading.trigger,
        "limit": reading.limit,
        "unit": reading.unit,
        "error": reading.error,
    }
    step = 0
    share: Decimal | None = None
    with connection.transaction():
        connection.execute(
            "INSERT INTO platform_quota_state (metric, trigger_value, limit_value, unit, "
            "updated_at) VALUES (%(metric)s, %(trigger)s, %(limit)s, %(unit)s, now()) "
            "ON CONFLICT (metric) DO NOTHING",
            values,
        )
        locked = connection.execute(
            "SELECT alerted_step FROM platform_quota_state WHERE metric = %(metric)s FOR UPDATE",
            values,
        ).fetchone()
        assert locked is not None
        alerted = locked[0]
        assert isinstance(alerted, int)
        if reading.error == "collector_failed":
            # the last measured figure and its age stay: stale is honest, zero is not
            connection.execute(
                "UPDATE platform_quota_state SET trigger_value = %(trigger)s, "
                "limit_value = %(limit)s, error = %(error)s, updated_at = now() "
                "WHERE metric = %(metric)s",
                values,
            )
        else:
            if reading.current is not None:
                step = step_for(reading.current, reading.trigger)
                share = _share(reading.current, reading.trigger)
            connection.execute(
                "UPDATE platform_quota_state SET current = %(current)s, "
                "trigger_value = %(trigger)s, limit_value = %(limit)s, unit = %(unit)s, "
                "share_percent = %(share)s, step = %(step)s, error = %(error)s, "
                "measured_at = CASE WHEN %(current)s::numeric IS NULL THEN NULL ELSE now() END, "
                "alerted_at = CASE WHEN %(step)s > alerted_step THEN now() ELSE alerted_at END, "
                "alerted_step = %(step)s, updated_at = now() WHERE metric = %(metric)s",
                values | {"current": reading.current, "share": share, "step": step},
            )
        row = connection.execute(
            "SELECT current, step, share_percent, measured_at, "
            "coalesce(measured_at < now() - %(stale)s, false), error "
            "FROM platform_quota_state WHERE metric = %(metric)s",
            values | {"stale": STALE_AFTER},
        ).fetchone()
        assert row is not None
    if step > alerted:
        fields = {
            "metric": reading.metric,
            "step": step,
            "share_percent": str(share),
            "action": reading.action,
            "cost": reading.cost,
            "runbook": RUNBOOK,
        }
        # ponytail: log-only alert; add the operator email once a platform outbox path exists
        _logger.error(
            "quota.alert metric=%s step=%d share_percent=%s action=%s cost=%s runbook=%s",
            *fields.values(),
            extra=fields,
        )
    current, stored_step, stored_share, measured_at, stale, error = row
    return State(
        current=None if current is None else int(current),  # type: ignore[call-overload]
        step=stored_step,  # type: ignore[arg-type]
        share_percent=stored_share,  # type: ignore[arg-type]
        measured_at=measured_at,  # type: ignore[arg-type]
        stale=bool(stale),
        error=error,  # type: ignore[arg-type]
    )
