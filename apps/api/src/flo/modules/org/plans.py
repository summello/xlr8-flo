"""Plan limits (TEN-004, D-68): the server-side check, and the operator command that raises one.

    python -m flo.modules.org.plans set-limit --org-code X \\
        --limit users|projects|storage|emails --max N|plan

Only writes are checked; no read, export, sign-in or approval path calls this (TEN-005). The
monthly email limit is applied by the outbox claim (`kernel/outbox/store.py`), which queues.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Literal, cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

type Connection = psycopg.Connection[tuple[object, ...]]
type Limit = Literal["users", "members", "projects", "storage"]

_COLUMNS = {
    "users": "max_users",
    "projects": "max_projects",
    "storage": "max_storage_bytes",
    "emails": "max_monthly_emails",
}

_MEMBERS = (
    "SELECT count(*) FROM identity_membership m JOIN identity i ON i.id = m.identity_id "
    "WHERE m.org_id = %(org_id)s AND i.status = 'active'"
)
_USED = {
    "members": _MEMBERS,
    # members plus invitations that still hold a seat
    "users": f"SELECT ({_MEMBERS}) + (SELECT count(*) FROM invitation WHERE org_id = %(org_id)s "
    "AND used_at IS NULL AND withdrawn_at IS NULL AND expires_at > COALESCE(%(at)s, now()))",
    # generated sub-projects come from approvals and are never counted or blocked
    "projects": "SELECT count(*) FROM project WHERE org_id = %(org_id)s AND status <> 'deleted' "
    "AND generated_by_requisition_id IS NULL AND source_requisition_id IS NULL",
    # attachment versions plus import source files (the stored object exists in every status)
    "storage": "SELECT (SELECT COALESCE(sum(size_bytes), 0) FROM attachment_version "
    "WHERE org_id = %(org_id)s)::bigint + (SELECT COALESCE(sum(file_size), 0) "
    "FROM import_batch WHERE org_id = %(org_id)s)::bigint",
}


def format_bytes(count: int) -> str:
    """Decimal units, truncated, integer arithmetic only."""
    if count >= 10**9:
        whole, tenth = divmod(count // 10**8, 10)
        return f"{whole}.{tenth} GB" if tenth else f"{whole} GB"
    if count >= 10**6:
        return f"{count // 10**6} MB"
    return f"{count} bytes"


def _effective(connection: Connection, org_id: UUID, limit: str) -> int | None:
    column = _COLUMNS[limit]
    row = connection.execute(
        f"SELECT COALESCE(c.{column}, p.{column}) FROM organization_code c "
        "JOIN plan p ON p.code = c.plan_code WHERE c.org_id = %s",
        (org_id,),
    ).fetchone()
    return None if row is None else cast(int, row[0])


def assert_within(
    connection: Connection,
    org_id: UUID,
    limit: Limit,
    adding: int = 1,
    at: datetime | None = None,
) -> None:
    """Refuse a write that would pass the plan limit. Call inside the write's transaction.

    ponytail: one advisory lock per organization, held to commit, so an organization's uploads
    serialize (object put included); split the key per limit if that ever shows up.
    """
    connection.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s::text || ':plan', 0))", (str(org_id),)
    )
    name = "users" if limit == "members" else limit
    maximum = _effective(connection, org_id, name)
    if maximum is None:  # no registry row: unlimited
        return
    row = connection.execute(_USED[limit], {"org_id": org_id, "at": at}).fetchone()
    assert row is not None
    used = cast(int, row[0])
    if used + adding <= maximum:
        return
    detail = {
        "users": f"Your plan allows {maximum} users and all are in use. Withdraw an invitation, "
        "deactivate a user, or contact XLR8 FLO support to upgrade your plan.",
        "projects": f"Your plan allows {maximum} projects and all are in use. "
        "Contact XLR8 FLO support to upgrade your plan.",
        "storage": "This file would take your organization over its "
        f"{format_bytes(maximum)} storage limit. Contact XLR8 FLO support to upgrade your plan.",
    }[name]
    raise ProblemError(
        ErrorCode.CONFLICT,
        detail=detail,
        checks={
            "problem": "plan_limit_reached",
            "limit": name,
            "used": str(used),
            "max": str(maximum),
        },
    )


def set_limit(connection: Connection, org_code: str, limit: str, maximum: int | None) -> bool:
    """Set (or with None clear) one tenant's override and audit it. False: unknown code."""
    column = _COLUMNS[limit]
    with connection.transaction(), correlation_context(str(uuid4())):
        row = connection.execute(
            "SELECT org_id FROM organization_code WHERE code = %s FOR UPDATE", (org_code.upper(),)
        ).fetchone()
        if row is None:
            return False
        org_id = cast(UUID, row[0])
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, connection), scope):
            before = _effective(connection, org_id, limit)
            connection.execute(
                f"UPDATE organization_code SET {column} = %s WHERE org_id = %s", (maximum, org_id)
            )
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.plan_limit_changed",
                target_type="organization",
                target_id=org_id,
                before={"limit": limit, "max": before},
                after={"limit": limit, "max": _effective(connection, org_id, limit)},
            )
    return True


def _maximum(value: str) -> int | None:
    if value == "plan":
        return None
    number = int(value)
    if not 0 < number < 2**63:
        raise ValueError
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("set-limit")
    command.add_argument("--org-code", required=True)
    command.add_argument("--limit", required=True, choices=sorted(_COLUMNS))
    command.add_argument("--max", required=True, type=_maximum)
    args = parser.parse_args(argv)  # exits 2 on a bad limit or N
    url = Settings().database_url
    if url is None:
        print("Configure DATABASE_URL before changing a limit.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url.get_secret_value(), autocommit=True) as connection:
            if not set_limit(connection, args.org_code, args.limit, args.max):
                print("Unknown organization code.", file=sys.stderr)
                return 2
    except psycopg.errors.NumericValueOutOfRange:
        print("That number is too large for this limit.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
