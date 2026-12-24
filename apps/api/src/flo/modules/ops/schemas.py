"""The operator graduation dashboard's read model (E20-S06). Totals only: no tenant in it."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

Step = Literal[0, 60, 80, 90, 100]
TriggerStatus = Literal[
    "within_limit", "watch", "warning", "act_now", "trigger_met", "not_measured"
]


class _Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class MonitorReport(_Frozen):
    organizations: int
    alerts: int
    failures: int


class BusinessFigure(_Frozen):
    current: int | None
    target: int
    reason: str | None  # non-null exactly when current is null


class MauFigure(BusinessFigure):
    window_days: int


class GraduationSummary(_Frozen):
    worst_step: Step
    needing_action: int
    measured: int
    not_measured: int


class TriggerRow(_Frozen):
    id: str
    label: str
    current: Decimal | None
    trigger_text: str
    unit: str | None
    share_percent: Decimal | None
    step: Step | None
    status: TriggerStatus
    reason: str | None
    owner: str
    action: str
    cost: str
    measured_at: datetime | None
    stale: bool


class GraduationRead(_Frozen):
    generated_at: datetime
    customers: BusinessFigure
    mau: MauFigure
    summary: GraduationSummary
    triggers: list[TriggerRow]
