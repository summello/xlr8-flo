"""KPI values from one governed read of the budget service (E15-S01)."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.schemas import BalanceQueryRead
from flo.modules.budget.service import Period, balance_query, budget_summary, consumption_ratio
from flo.modules.org.service import OrgService
from flo.modules.reporting.background import EXPORT_JOB_KIND as EXPORT_JOB_KIND
from flo.modules.reporting.background import PURGE_JOB_KIND as PURGE_JOB_KIND
from flo.modules.reporting.background import cancel_export as cancel_export
from flo.modules.reporting.background import enqueue_purge_due as enqueue_purge_due
from flo.modules.reporting.background import export_job_handler as export_job_handler
from flo.modules.reporting.background import get_export as get_export
from flo.modules.reporting.background import list_exports as list_exports
from flo.modules.reporting.background import open_export as open_export
from flo.modules.reporting.background import purge_job_handler as purge_job_handler
from flo.modules.reporting.background import request_export as request_export
from flo.modules.reporting.breakdown import breakdown as breakdown
from flo.modules.reporting.drill import documents as documents
from flo.modules.reporting.drill import organization as organization
from flo.modules.reporting.drill import project as project
from flo.modules.reporting.drill import unit as unit
from flo.modules.reporting.export import MAX_EXPORT_ROWS as MAX_EXPORT_ROWS
from flo.modules.reporting.export import ChartPeriod as ChartPeriod
from flo.modules.reporting.export import ExportFile as ExportFile
from flo.modules.reporting.export import ExportView as ExportView
from flo.modules.reporting.export import Format as Format
from flo.modules.reporting.export import Grain as Grain
from flo.modules.reporting.export import Marks as Marks
from flo.modules.reporting.export import export_report as export_report
from flo.modules.reporting.filters import filter_labels as filter_labels
from flo.modules.reporting.filters import narrow as narrow
from flo.modules.reporting.kpis import REGISTRY
from flo.modules.reporting.schemas import KpiFx, KpiRange, KpiScope, KpiValueRead, ScopeKind
from flo.modules.reporting.shared_views import SharedViewService as SharedViewService
from flo.modules.reporting.summaries import JOB_KIND as JOB_KIND
from flo.modules.reporting.summaries import enqueue_due as enqueue_due
from flo.modules.reporting.summaries import job_handler as job_handler
from flo.modules.reporting.summaries import ledger_day_totals as ledger_day_totals
from flo.modules.reporting.summaries import refresh_org as refresh_org
from flo.modules.reporting.summaries import summary_status as summary_status
from flo.modules.reporting.timeseries import BUCKETS as BUCKETS
from flo.modules.reporting.timeseries import time_series as time_series
from flo.modules.reporting.timeseries import to_base as _to_base


def _derive(code: str, b: dict[str, Decimal]) -> str | None:
    """Every KPI comes from the four bucket sums; available and utilization never convert."""
    consumed = b["reserved"] + b["committed"] + b["actual"]
    if code == "budget.available":
        return format(b["allocated"] - consumed, ".4f")
    if code == "budget.utilization":
        return consumption_ratio(b["allocated"], consumed)
    return format(b[code.removeprefix("budget.")], ".4f")


def _basis(kind: ScopeKind) -> ScopeKind:
    # "Your projects" reads on the organization's time basis; TIME_BASIS is version-locked.
    return "organization" if kind == "mine" else kind


def _organization_buckets(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    unit_id: UUID | None,
    today: date,
    granted: GrantedScopes,
) -> tuple[dict[str, Decimal], str | None, list[KpiFx]]:
    totals = budget_summary(conn, scope, unit_id, granted=granted).totals
    base = OrgService(conn, scope).base_currency()
    if base is None and totals:
        raise ProblemError(
            ErrorCode.CONFLICT,
            detail="The organization has no base currency. Ask an organization administrator "
            "to set it before reading organization KPIs.",
            checks={"problem": "base_currency_unset"},
        )
    rates: dict[str, KpiFx] = {}
    sums = _to_base(
        conn,
        [(r.currency, {b: Decimal(getattr(r, b)) for b in BUCKETS}) for r in totals],
        base,
        today,
        rates,
    )
    fx = list(rates.values())
    return sums, base, fx


def values(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    codes: Sequence[str],
    target: KpiScope,
    period: Period = "life",
    as_of: date | None = None,
    start: date | None = None,
    end: date | None = None,
    *,
    granted: GrantedScopes,
) -> list[KpiValueRead]:
    """Evaluate many KPIs from one source read, over the granted rows only (RPT-012)."""
    unknown = [c for c in codes if c not in REGISTRY]
    if unknown:
        raise ProblemError(ErrorCode.NOT_FOUND)
    for code in codes:
        supported = REGISTRY[code].time_basis[_basis(target.kind)]
        if period not in supported:
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=f"Period {period} is not supported for a {target.kind} KPI. "
                f"Supported: {', '.join(supported)}.",
                checks={"problem": "unsupported_period"},
            )
    with tenant_transaction(cast(RlsSession, conn), scope):
        clock = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date, now()").fetchone()
        assert clock is not None
        today, refreshed_at = cast(date, clock[0]), cast(datetime, clock[1])
        fx: list[KpiFx] = []
        read_range: KpiRange | None = None
        if target.kind == "project":
            assert target.id is not None
            if not (granted.org_wide or target.id in granted.project_ids):
                raise ProblemError(ErrorCode.NOT_FOUND)
            balance = cast(
                BalanceQueryRead, balance_query(conn, scope, target.id, period, as_of, start, end)
            )
            sums = {b: Decimal(getattr(balance, b)) for b in BUCKETS}
            currency: str | None = balance.currency
            read_as_of = balance.as_of
            if period != "life":
                read_range = KpiRange.model_validate(balance.range.model_dump(by_alias=True))
        else:
            sums, currency, fx = _organization_buckets(
                conn, scope, target.id if target.kind == "unit" else None, today, granted
            )
            read_as_of = today
        ready = {c: _derive(c, sums) for c in codes}
        return [
            KpiValueRead(
                code=code,
                version=REGISTRY[code].version,
                scope=target,
                period=period,
                range=read_range,
                as_of=read_as_of,
                currency=currency,
                value=ready[code],
                fx=fx,
                refresh="live",
                refreshed_at=refreshed_at,
            )
            for code in codes
        ]
