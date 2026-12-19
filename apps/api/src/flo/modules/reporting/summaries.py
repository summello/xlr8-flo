"""Daily ledger summary: a read model rebuilt from the ledger, never a source of a balance.

E15-S02, ARCH-004, RPT-014. Stored in original currencies (D-22 converts at read time).
Life-to-date balances and `available` stay live from `project_balance` (D-11).
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import astuple
from datetime import date, datetime
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID

import psycopg

from flo.kernel.authz import GrantedScopes, granted_params, granted_rows
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.jobs import Job, JobQueue
from flo.kernel.jobs.queue import JobConnection
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import LEDGER_WATERMARK_SQL, daily_movements, ledger_watermark
from flo.modules.org.service import OrgService
from flo.modules.reporting.schemas import LedgerDayCurrency, LedgerDayTotals, SummaryStatus

logger = logging.getLogger(__name__)
JOB_KIND = "reporting-ledger-day"
Conn = psycopg.Connection[tuple[object, ...]]

_STATE = "org_id = %(org_id)s AND summary = 'ledger_day'"
# The live watermark and the stored state, read by one statement so status is true at its snapshot.
_STATUS_COLUMNS = (
    "w.ledger_entries, w.project_key, s.ledger_entries, s.project_key, "
    "s.as_of, s.refreshed_at, s.last_attempt_at, s.last_attempt"
)
_STATUS_FROM = (
    f"FROM ({LEDGER_WATERMARK_SQL}) w LEFT JOIN reporting_summary_state s "
    "ON s.org_id = %(org_id)s AND s.summary = 'ledger_day'"
)
_TOTALS = (
    "SELECT currency, "
    "COALESCE(SUM(amount) FILTER (WHERE bucket = 'allocated'), 0) AS allocated, "
    "COALESCE(SUM(amount) FILTER (WHERE bucket = 'reserved'), 0) AS reserved, "
    "COALESCE(SUM(amount) FILTER (WHERE bucket = 'committed'), 0) AS committed, "
    "COALESCE(SUM(amount) FILTER (WHERE bucket = 'actual'), 0) AS actual "
    "FROM reporting_ledger_day WHERE org_id = %(org_id)s AND NOT abandoned "
    "AND (%(unit)s::uuid IS NULL OR unit_id = %(unit)s) "
    "AND (%(start)s::date IS NULL OR effective_date >= %(start)s) "
    "AND (%(end)s::date IS NULL OR effective_date <= %(end)s) "
    f"AND {granted_rows('project_id')} "
    "GROUP BY currency"
)


class _SummaryRepository(ScopedRepo[object]):
    def __init__(self, conn: Conn, scope: Scope) -> None:
        super().__init__(conn, scope)
        self.conn = conn

    def execute(
        self, query: str, params: dict[str, object] | None = None
    ) -> psycopg.Cursor[tuple[object, ...]]:
        return self.conn.execute(query, self.scoped_params(params))


def _status(row: tuple[object, ...]) -> SummaryStatus:
    live_count, live_key, count, key, as_of, refreshed_at, attempted_at, attempt = row[:8]
    state: Literal["never", "current", "stale"] = "never"
    if as_of is not None:
        state = "current" if (live_count, live_key) == (count, key) else "stale"
    return SummaryStatus(
        summary="ledger_day",
        status=state,
        as_of=cast(datetime | None, as_of),
        refreshed_at=cast(datetime | None, refreshed_at),
        last_attempt_at=cast(datetime | None, attempted_at),
        last_attempt=cast(Literal["ok", "failed"] | None, attempt),
    )


def summary_status(conn: Conn, scope: Scope) -> SummaryStatus:
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = (
            _SummaryRepository(conn, scope)
            .execute(f"SELECT {_STATUS_COLUMNS} {_STATUS_FROM}")
            .fetchone()
        )
        assert row is not None
        return _status(row)


def ledger_day_totals(
    conn: Conn,
    scope: Scope,
    unit_id: UUID | None,
    start: date | None,
    end: date | None,
    *,
    granted: GrantedScopes,
) -> LedgerDayTotals:
    """Movement per currency in [start, end] (inclusive, open when null), with its as-of status."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        if unit_id is not None:
            OrgService(conn, scope).get_unit(unit_id)
        # One statement: a refresh committing mid-read cannot pair new rows with an old as-of.
        rows = (
            _SummaryRepository(conn, scope)
            .execute(
                f"SELECT {_STATUS_COLUMNS}, t.currency, t.allocated, t.reserved, t.committed, "
                f"t.actual {_STATUS_FROM} LEFT JOIN ({_TOTALS}) t ON true ORDER BY t.currency",
                {"unit": unit_id, "start": start, "end": end, **granted_params(granted)},
            )
            .fetchall()
        )
        status = _status(rows[0])
        totals = [
            LedgerDayCurrency(
                currency=cast(str, currency),
                allocated=format(cast(Decimal, allocated), ".4f"),
                reserved=format(cast(Decimal, reserved), ".4f"),
                committed=format(cast(Decimal, committed), ".4f"),
                actual=format(cast(Decimal, actual), ".4f"),
            )
            for *_, currency, allocated, reserved, committed, actual in rows
            if currency is not None and status.status != "never"
        ]
        return LedgerDayTotals(totals=totals, status=status)


def ledger_day_series(
    conn: Conn,
    scope: Scope,
    windows: Sequence[tuple[date | None, date]],
    *,
    unit_id: UUID | None,
    project_id: UUID | None,
    granted: GrantedScopes,
) -> tuple[SummaryStatus, list[tuple[int, str, Decimal, Decimal, Decimal, Decimal]]]:
    """(window index, currency, allocated, reserved, committed, actual) per window with rows."""
    sums = ", ".join(
        f"COALESCE(SUM(d.amount) FILTER (WHERE d.bucket = '{b}'), 0) AS {b}"
        for b in ("allocated", "reserved", "committed", "actual")
    )
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            _SummaryRepository(conn, scope)
            .execute(
                f"SELECT {_STATUS_COLUMNS}, t.* {_STATUS_FROM} LEFT JOIN ("
                f"SELECT w.n - 1 AS idx, d.currency, {sums} "
                "FROM unnest(%(starts)s::date[], %(ends)s::date[]) "
                "WITH ORDINALITY AS w(starts_on, ends_on, n) "
                "JOIN reporting_ledger_day d ON d.org_id = %(org_id)s "
                "AND (w.starts_on IS NULL OR d.effective_date >= w.starts_on) "
                "AND d.effective_date <= w.ends_on "
                "AND (%(unit)s::uuid IS NULL OR d.unit_id = %(unit)s) "
                "AND (%(project)s::uuid IS NULL OR d.project_id = %(project)s) "
                "AND (%(project)s::uuid IS NOT NULL OR NOT d.abandoned) "
                f"AND {granted_rows('d.project_id')} "
                "GROUP BY w.n, d.currency) t ON true",
                {
                    "starts": [w[0] for w in windows],
                    "ends": [w[1] for w in windows],
                    "unit": unit_id,
                    "project": project_id,
                    **granted_params(granted),
                },
            )
            .fetchall()
        )
    status = _status(rows[0])
    return status, [
        cast(tuple[int, str, Decimal, Decimal, Decimal, Decimal], tuple(row[8:]))
        for row in rows
        if row[8] is not None and status.status != "never"
    ]


def refresh_org(
    conn: Conn, scope: Scope, *, after_write: Callable[[], None] | None = None
) -> Literal["refreshed", "skipped", "failed"]:
    """Replace one organization's rows from the ledger. Owns top-level transactions on `conn`."""
    repo = _SummaryRepository(conn, scope)
    try:
        with tenant_transaction(cast(RlsSession, conn), scope):
            repo.execute(
                "INSERT INTO reporting_summary_state (org_id, summary) "
                "VALUES (%(org_id)s, 'ledger_day') ON CONFLICT DO NOTHING"
            )
        with conn.transaction():
            # Rows, count and key come from one snapshot, fixed by the locking read below.
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            with tenant_transaction(cast(RlsSession, conn), scope):
                state = repo.execute(
                    "SELECT as_of, ledger_entries, project_key FROM reporting_summary_state "
                    f"WHERE {_STATE} FOR UPDATE"
                ).fetchone()
                assert state is not None
                if state[0] is not None and ledger_watermark(conn, scope) == (state[1], state[2]):
                    return "skipped"
                # Transaction start: never later than the snapshot (clock_timestamp() could be).
                started = conn.execute("SELECT now()").fetchone()
                assert started is not None
                repo.execute("DELETE FROM reporting_ledger_day WHERE org_id = %(org_id)s")
                rows = daily_movements(conn, scope)
                # ponytail: full rebuild per organization; rebuild only days from the earliest
                # new effective_date if one refresh exceeds 10 s.
                with conn.cursor() as cursor:  # not COPY: Postgres refuses COPY FROM under RLS
                    cursor.executemany(
                        "INSERT INTO reporting_ledger_day (org_id, project_id, unit_id, "
                        "abandoned, currency, bucket, effective_date, amount, entries) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        [(scope.org_id, *astuple(row)) for row in rows],
                    )
                repo.execute(
                    "UPDATE reporting_summary_state SET as_of = %(as_of)s, "
                    "ledger_entries = %(entries)s, project_key = %(key)s, "
                    "refreshed_at = clock_timestamp(), last_attempt_at = clock_timestamp(), "
                    f"last_attempt = 'ok', last_error_class = NULL WHERE {_STATE}",
                    {
                        "as_of": started[0],
                        "entries": sum(row.entries for row in rows),
                        "key": ledger_watermark(conn, scope)[1],
                    },
                )
                if after_write is not None:
                    after_write()
        return "refreshed"
    except psycopg.errors.SerializationFailure:
        # Another refresher committed a newer state while this one waited on the lock.
        return "skipped"
    except Exception as exc:
        error = type(exc).__name__
        with tenant_transaction(cast(RlsSession, conn), scope):
            repo.execute(
                "UPDATE reporting_summary_state SET last_attempt_at = now(), "
                f"last_attempt = 'failed', last_error_class = %(error)s WHERE {_STATE}",
                {"error": error},
            )
        logger.error(
            "business_monitor=reporting_refresh_failed org_id=%s error=%s "
            "runbook=docs/ops/reporting-summaries.md",
            scope.org_id,
            error,
            extra={
                "business_monitor": "reporting_refresh_failed",
                "org_id": str(scope.org_id),
                "error": error,
            },
        )
        return "failed"


def enqueue_due(conn: Conn) -> int:
    """Queue one refresh for each organization whose summary is missing or behind the ledger."""
    # ponytail: organizations without members are not enumerated (as reconcile_all).
    with conn.transaction():
        orgs = conn.execute(
            "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
        ).fetchall()
    queued = 0
    for row in orgs:
        scope = Scope(cast(UUID, row[0]))
        with correlation_context(JOB_KIND), tenant_transaction(cast(RlsSession, conn), scope):
            if summary_status(conn, scope).status != "current":
                JobQueue(cast(JobConnection, conn), scope).enqueue(JOB_KIND, {})
                queued += 1
    return queued


def job_handler(connect: Callable[[], Conn]) -> Callable[[Job], None]:
    """Run on an independent connection while the runner owns its queue transaction."""

    def handle(job: Job) -> None:
        with connect() as conn:
            refresh_org(conn, Scope(job.org_id))

    return handle
