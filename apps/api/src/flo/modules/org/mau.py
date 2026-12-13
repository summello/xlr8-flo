"""Monthly active users, read from the session store's daily rows (E18-S03, TEN-003)."""

from datetime import UTC, date, datetime, timedelta
from typing import cast
from uuid import UUID

import psycopg

from flo.modules.org.schemas import MauReport, TenantMau

WINDOW_DAYS = 30

# The join is on organization_code (no RLS): a withdrawn tenant has no code row and vanishes.
# The demo tenant is synthetic and never counts toward the graduation trigger (E18-S09).
# ponytail: day granularity and no pruning; a 400-day prune belongs in E18-S08's retention job.
_FROM = (
    "FROM mau_day m JOIN organization_code c ON c.org_id = m.org_id "
    "WHERE m.day > %s AND m.day <= %s AND NOT c.is_demo"
)

Connection = psycopg.Connection[tuple[object, ...]]


def _window(now: datetime) -> tuple[date, date]:
    """The exclusive start and inclusive end of the window that ends on `now`'s UTC date."""

    today = now.astimezone(UTC).date()
    return today - timedelta(days=WINDOW_DAYS), today


def mau_for_org(conn: Connection, org_id: UUID, *, now: datetime) -> int:
    row = conn.execute(
        f"SELECT count(DISTINCT m.identity_id) {_FROM} AND m.org_id = %s",
        (*_window(now), org_id),
    ).fetchone()
    assert row is not None
    return cast(int, row[0])


def mau_report(conn: Connection, *, now: datetime) -> MauReport:
    window = _window(now)
    total = conn.execute(f"SELECT count(DISTINCT m.identity_id) {_FROM}", window).fetchone()
    assert total is not None
    tenants = conn.execute(
        f"SELECT c.org_id, c.code, c.display_name, count(DISTINCT m.identity_id) AS mau {_FROM} "
        "GROUP BY c.org_id, c.code, c.display_name ORDER BY mau DESC, c.code",
        window,
    ).fetchall()
    return MauReport(
        window_days=WINDOW_DAYS,
        as_of=window[1],
        total=cast(int, total[0]),
        tenants=[
            TenantMau(
                org_id=cast(UUID, org_id),
                code=cast(str, code),
                name=cast(str, name),
                mau=cast(int, mau),
            )
            for org_id, code, name, mau in tenants
        ],
    )
