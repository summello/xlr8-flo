"""KPI values from one governed read of the budget service (E15-S01)."""

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.schemas import BalanceQueryRead
from flo.modules.budget.service import Period, balance_query, budget_summary, consumption_ratio
from flo.modules.org.service import OrgService, rate_on_or_before
from flo.modules.reporting.drill import documents as documents
from flo.modules.reporting.drill import organization as organization
from flo.modules.reporting.drill import project as project
from flo.modules.reporting.drill import unit as unit
from flo.modules.reporting.kpis import REGISTRY
from flo.modules.reporting.schemas import KpiFx, KpiRange, KpiScope, KpiValueRead
from flo.modules.reporting.summaries import JOB_KIND as JOB_KIND
from flo.modules.reporting.summaries import enqueue_due as enqueue_due
from flo.modules.reporting.summaries import job_handler as job_handler
from flo.modules.reporting.summaries import ledger_day_totals as ledger_day_totals
from flo.modules.reporting.summaries import refresh_org as refresh_org
from flo.modules.reporting.summaries import summary_status as summary_status

BUCKETS = ("allocated", "reserved", "committed", "actual")


def _derive(code: str, b: dict[str, Decimal]) -> str | None:
    """Every KPI comes from the four bucket sums; available and utilization never convert."""
    consumed = b["reserved"] + b["committed"] + b["actual"]
    if code == "budget.available":
        return format(b["allocated"] - consumed, ".4f")
    if code == "budget.utilization":
        return consumption_ratio(b["allocated"], consumed)
    return format(b[code.removeprefix("budget.")], ".4f")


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
    sums = dict.fromkeys(BUCKETS, Decimal(0))
    fx: list[KpiFx] = []
    for row in totals:
        assert base is not None
        rate: Decimal | None = None
        if row.currency != base:
            found = rate_on_or_before(conn, row.currency, base, today)
            rate = Decimal(found.rate)
            fx.append(
                KpiFx(
                    from_currency=row.currency,
                    rate=found.rate,
                    effective_date=found.effective_date,
                    source=found.source,
                )
            )
        for bucket in BUCKETS:
            amount = Decimal(getattr(row, bucket))
            sums[bucket] += amount if rate is None else quantize(amount * rate, base)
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
        supported = REGISTRY[code].time_basis[target.kind]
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
