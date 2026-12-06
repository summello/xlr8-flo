"""Time analysis: movement per bucket of a grain, read from the daily summary (E15-S05)."""

from calendar import monthrange
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import cast

import psycopg

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import Period, bounds
from flo.modules.org.service import (
    FiscalService,
    OrgService,
    fiscal_year_of,
    rate_on_or_before,
    year_periods,
)
from flo.modules.projects.service import ProjectService
from flo.modules.reporting.schemas import (
    KpiFx,
    KpiRange,
    KpiScope,
    TimeBucket,
    TimeGrain,
    TimeSeriesRead,
)
from flo.modules.reporting.summaries import ledger_day_series

BUCKETS = ("allocated", "reserved", "committed", "actual")


@dataclass(frozen=True)
class Window:
    starts_on: date | None
    ends_on: date
    fiscal_year: int | None
    number: int | None


def to_base(
    conn: psycopg.Connection[tuple[object, ...]],
    rows: Iterable[tuple[str, dict[str, Decimal]]],
    base: str | None,
    today: date,
    rates: dict[str, KpiFx],
) -> dict[str, Decimal]:
    """Sum rows in the base currency: each non-base amount at today's rate, minor-unit rounded."""
    sums = dict.fromkeys(BUCKETS, Decimal(0))
    for currency, amounts in rows:
        assert base is not None
        rate: Decimal | None = None
        if currency != base:
            if currency not in rates:
                found = rate_on_or_before(conn, currency, base, today)
                rates[currency] = KpiFx(
                    from_currency=currency,
                    rate=found.rate,
                    effective_date=found.effective_date,
                    source=found.source,
                )
            rate = Decimal(rates[currency].rate)
        for bucket in BUCKETS:
            amount = amounts[bucket]
            sums[bucket] += amount if rate is None else quantize(amount * rate, base)
    return sums


def _raw(grain: TimeGrain, lower: date, upper: date, start_month: int) -> list[Window]:
    """Unclipped buckets that may overlap [lower, upper], in date order."""
    out: list[Window] = []
    if grain == "month":
        year, month = lower.year, lower.month
        while date(year, month, 1) <= upper:
            last = monthrange(year, month)[1]
            out.append(Window(date(year, month, 1), date(year, month, last), None, month))
            year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    elif grain == "week":
        monday = lower - timedelta(days=lower.weekday())  # ISO 8601 weeks (D-51)
        while monday <= upper:
            out.append(Window(monday, monday + timedelta(days=6), None, monday.isocalendar().week))
            monday += timedelta(days=7)
    else:
        for fy in range(fiscal_year_of(lower, start_month), fiscal_year_of(upper, start_month) + 1):
            periods = year_periods(fy, start_month)
            if grain == "year":
                out.append(Window(periods[0][0], periods[-1][1], fy, None))
            elif grain == "quarter":
                out += [
                    Window(periods[q * 3][0], periods[q * 3 + 2][1], fy, q + 1) for q in range(4)
                ]
            else:
                out += [Window(a, b, fy, n + 1) for n, (a, b) in enumerate(periods)]
    return out


def windows(grain: TimeGrain, lower: date | None, upper: date, start_month: int) -> list[Window]:
    """The buckets of [lower, upper], clipped to it, consecutive buckets touching (T4, T5)."""
    if grain == "range":
        return [Window(lower, upper, None, None)]
    assert lower is not None
    return [
        Window(max(w.starts_on or lower, lower), min(w.ends_on, upper), w.fiscal_year, w.number)
        for w in _raw(grain, lower, upper, start_month)
        if w.ends_on >= lower and cast(date, w.starts_on) <= upper
    ]


def time_series(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    target: KpiScope,
    grain: TimeGrain,
    period: Period,
    as_of: date | None,
    start: date | None,
    end: date | None,
    *,
    granted: GrantedScopes,
) -> TimeSeriesRead:
    """Movement per bucket over the granted rows only (RPT-004, BUD-009, RPT-012)."""
    if grain != "range" and period == "life":
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            detail="Life-to-date has no start date. Use grain range, or choose another period.",
            checks={"problem": "unsupported_period"},
            errors=(ProblemFieldError(field="period", message="Life-to-date has no start date."),),
        )
    with tenant_transaction(cast(RlsSession, conn), scope):
        clock = conn.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()
        assert clock is not None
        today = cast(date, clock[0])
        unit_id = target.id if target.kind == "unit" else None
        project_id = target.id if target.kind == "project" else None
        project_currency: str | None = None
        if unit_id is not None:
            OrgService(conn, scope).get_unit(unit_id)
        if project_id is not None:
            project_currency = ProjectService(conn, scope).get(project_id).currency
            if not (granted.org_wide or project_id in granted.project_ids):
                raise ProblemError(ErrorCode.NOT_FOUND)
        resolved_as_of = as_of or today
        lower, upper = bounds(conn, scope, period, resolved_as_of, start, end)
        assert upper is not None
        ws = windows(grain, lower, upper, FiscalService(conn, scope).start_month())
        status, rows = ledger_day_series(
            conn,
            scope,
            [(w.starts_on, w.ends_on) for w in ws],
            unit_id=unit_id,
            project_id=project_id,
            granted=granted,
        )
        base = project_currency or OrgService(conn, scope).base_currency()
        if base is None and rows:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="The organization has no base currency. Ask an organization "
                "administrator to set it before reading organization time series.",
                checks={"problem": "base_currency_unset"},
            )
        by_window: dict[int, list[tuple[str, dict[str, Decimal]]]] = {}
        for index, currency, *amounts in rows:
            by_window.setdefault(index, []).append((currency, dict(zip(BUCKETS, amounts))))
        rates: dict[str, KpiFx] = {}
        buckets: list[TimeBucket] = []
        for index, w in enumerate(ws if status.status != "never" else []):
            # A project is never converted: its rows are all in its own currency.
            s = to_base(conn, by_window.get(index, []), base, today, rates)
            available = s["allocated"] - (s["reserved"] + s["committed"] + s["actual"])
            buckets.append(
                TimeBucket(
                    starts_on=w.starts_on,
                    ends_on=w.ends_on,
                    fiscal_year=w.fiscal_year,
                    number=w.number,
                    **{b: format(s[b], ".4f") for b in BUCKETS},
                    available=format(available, ".4f"),
                )
            )
        return TimeSeriesRead(
            scope=target,
            grain=grain,
            period=period,
            range=KpiRange.model_validate({"from": lower, "to": upper}),
            as_of=resolved_as_of,
            currency=base,
            buckets=buckets,
            fx=list(rates.values()),
            summary=status,
        )
