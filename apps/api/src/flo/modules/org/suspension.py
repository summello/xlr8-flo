"""Tenant suspension (TEN-007, D-69): the lookup the gate uses, and the operator commands.

    python -m flo.modules.org.suspension suspend --org-code X [--grace-days N]
    python -m flo.modules.org.suspension resume --org-code X

Suspending blocks writes at once; reads and export stay for the grace period (30 days unless N).
The gate is `kernel/tenancy/suspension.py`; sessions are not revoked and billing is independent.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime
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

DEFAULT_GRACE_DAYS = 30


class TrialSuspended(Exception):
    """An operator may not resume a tenant whose trial ended: the daily job would suspend it
    again. `trial extend` or `trial convert` is the way."""


def suspension_of(connection: Connection, org_id: UUID) -> tuple[datetime | None, int] | None:
    """(suspended_at, grace_days) from the global registry, or None with no registry row."""
    row = connection.execute(
        "SELECT suspended_at, suspension_grace_days FROM organization_code WHERE org_id = %s",
        (org_id,),
    ).fetchone()
    return None if row is None else (cast(datetime | None, row[0]), cast(int, row[1]))


def _change(
    connection: Connection,
    org_code: str,
    resume: bool,
    grace_days: int | None,
    by_trial: bool,
) -> bool:
    """The only writer of `suspended_at` and `suspended_by_trial`. `by_trial` is the trial job
    suspending, or `trial convert`/`extend` lifting what that job did."""
    with connection.transaction(), correlation_context(str(uuid4())):
        row = connection.execute(
            "SELECT org_id, suspended_at, suspension_grace_days, suspended_by_trial "
            "FROM organization_code WHERE code = %s FOR UPDATE",
            (org_code.upper(),),
        ).fetchone()
        if row is None:
            return False
        org_id, was_at, was_days = cast(UUID, row[0]), cast("datetime | None", row[1]), row[2]
        was_trial = cast(bool, row[3])
        flag = False
        if resume:
            if was_at is None or (by_trial and not was_trial):
                return True
            if was_trial and not by_trial:
                raise TrialSuspended
            query = (
                "UPDATE organization_code SET suspended_at = NULL, suspended_by_trial = %s, "
                "suspension_grace_days = %s WHERE org_id = %s "
                "RETURNING suspended_at, suspension_grace_days"
            )
            params: tuple[object, ...] = (flag, DEFAULT_GRACE_DAYS, org_id)
            action = "org.resumed"
        elif was_at is None:
            flag = by_trial
            query = (
                "UPDATE organization_code SET suspended_at = now(), suspended_by_trial = %s, "
                "suspension_grace_days = %s WHERE org_id = %s "
                "RETURNING suspended_at, suspension_grace_days"
            )
            days = DEFAULT_GRACE_DAYS if grace_days is None else grace_days
            params, action = (flag, days, org_id), "org.suspended"
        elif by_trial or (not was_trial and grace_days in (None, was_days)):
            return True  # a repeat never moves the start and writes nothing
        else:
            # An operator on top of the trial's suspension makes it the operator's.
            query = (
                "UPDATE organization_code SET suspended_by_trial = %s, suspension_grace_days = %s "
                "WHERE org_id = %s RETURNING suspended_at, suspension_grace_days"
            )
            days = cast(int, was_days) if grace_days is None else grace_days
            params, action = (flag, days, org_id), "org.suspended"
        before: dict[str, object] = {
            "suspended_at": was_at and was_at.isoformat(),
            "grace_days": was_days,
        }
        trial = {"suspended_by_trial": flag} if was_trial or flag else {}
        if trial:
            before["suspended_by_trial"] = was_trial
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, connection), scope):
            after = connection.execute(query, params).fetchone()
            assert after is not None
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action=action,
                target_type="organization",
                target_id=org_id,
                before=before,
                after={
                    "suspended_at": None
                    if after[0] is None
                    else cast(datetime, after[0]).isoformat(),
                    "grace_days": after[1],
                    **trial,
                },
            )
    return True


def suspend(
    connection: Connection, org_code: str, grace_days: int | None = None, *, by_trial: bool = False
) -> bool:
    """Suspend, or change the grace of a suspended tenant. False: unknown code."""
    return _change(connection, org_code, False, grace_days, by_trial)


def resume(connection: Connection, org_code: str, *, by_trial: bool = False) -> bool:
    """Lift a suspension and reset the grace to 30. False: unknown code."""
    return _change(connection, org_code, True, None, by_trial)


def _days(value: str) -> int:
    number = int(value)
    if not 0 <= number <= 3650:
        raise ValueError
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("suspend", "resume"):
        command = commands.add_parser(name)
        command.add_argument("--org-code", required=True)
        if name == "suspend":
            command.add_argument("--grace-days", type=_days)
    args = parser.parse_args(argv)  # exits 2 on grace days outside 0..3650
    url = Settings().database_url
    if url is None:
        print("Configure DATABASE_URL before changing a suspension.", file=sys.stderr)
        return 2
    with psycopg.connect(url.get_secret_value(), autocommit=True) as connection:
        try:
            done = (
                resume(connection, args.org_code)
                if args.command == "resume"
                else suspend(connection, args.org_code, args.grace_days)
            )
        except TrialSuspended:
            print(
                "This trial has ended. Use `python -m flo.modules.org.trial extend` or "
                "`trial convert`. Nothing changed.",
                file=sys.stderr,
            )
            return 3
        if not done:
            print("Unknown organization code.", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
