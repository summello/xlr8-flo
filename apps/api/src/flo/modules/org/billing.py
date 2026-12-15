"""The billing hookpoint (E18-S05, TEN-006): the operator records status and period.

    python -m flo.modules.org.billing set --org-code X \\
        --status none|active|past_due|cancelled [--period-start YYYY-MM-DD --period-end YYYY-MM-DD]

No payment processor, and nothing reads these columns to allow or refuse anything.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import date
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

type Connection = psycopg.Connection[tuple[object, ...]]

STATUSES = ("none", "active", "past_due", "cancelled")


def _billing(status: object, start: object, end: object) -> dict[str, str | None]:
    return {
        "status": str(status),
        "period_start": None if start is None else str(start),
        "period_end": None if end is None else str(end),
    }


def set_billing(
    connection: Connection, org_code: str, status: str, start: date | None, end: date | None
) -> bool:
    """Set one tenant's billing state and audit it. False: unknown code or demo tenant.

    An invalid combination raises ValueError or psycopg's CheckViolation; nothing is written.
    """
    if status == "active" and (start is None or end is None):
        raise ValueError("active needs both --period-start and --period-end")
    if status == "none" and (start is not None or end is not None):
        raise ValueError("none takes no period")
    with connection.transaction(), correlation_context(str(uuid4())):
        row = connection.execute(
            "SELECT org_id, billing_status, billing_period_start, billing_period_end "
            "FROM organization_code WHERE code = %s AND NOT is_demo FOR UPDATE",
            (org_code.upper(),),
        ).fetchone()
        if row is None:
            return False
        org_id = cast(UUID, row[0])
        if status != "none":  # omitted dates keep the stored ones
            start = start or cast("date | None", row[2])
            end = end or cast("date | None", row[3])
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, connection), scope):
            connection.execute(
                "UPDATE organization_code SET billing_status = %s, billing_period_start = %s, "
                "billing_period_end = %s WHERE org_id = %s",
                (status, start, end, org_id),
            )
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.billing_changed",
                target_type="organization",
                target_id=org_id,
                before=_billing(*row[1:]),
                after=_billing(status, start, end),
            )
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("set")
    command.add_argument("--org-code", required=True)
    command.add_argument("--status", required=True, choices=STATUSES)
    command.add_argument("--period-start", type=date.fromisoformat)
    command.add_argument("--period-end", type=date.fromisoformat)
    args = parser.parse_args(argv)  # exits 2 on a bad status or date
    url = Settings().database_url
    if url is None:
        print("Configure DATABASE_URL before changing billing.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url.get_secret_value(), autocommit=True) as connection:
            if not set_billing(
                connection, args.org_code, args.status, args.period_start, args.period_end
            ):
                print("Unknown or demo organization code.", file=sys.stderr)
                return 2
    except (ValueError, psycopg.errors.CheckViolation):
        print(
            "Invalid combination: active and past_due need a period, the end must not precede "
            "the start, and none takes no dates.",
            file=sys.stderr,
        )
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
