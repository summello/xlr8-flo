"""30-day trials (E30-S09, D-72): what a trial shows, the daily job, and the operator commands.

    python -m flo.modules.org.trial convert --org-code X
    python -m flo.modules.org.trial extend --org-code X --days N

The daily job ends a trial (the ordinary suspension, flagged), reminds its administrators, and
deletes one that was never converted: 90 days after it ended, and only after a warning that was
delivered at least 14 days earlier. Exit 2: unknown code. Exit 3: refused, nothing changed.
"""

from __future__ import annotations

import argparse
import logging
import math
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.identity import IdentityId
from flo.kernel.identity.google import sweep_expired
from flo.kernel.identity.reset import ResetConnection
from flo.kernel.logging import correlation_context
from flo.kernel.ports.storage import Storage
from flo.kernel.storage import create_storage
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.kernel.tenancy.suspension import read_only_until
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    is_organization_administrator,
)
from flo.modules.notifications.service import notify
from flo.modules.org import deletion, plans, suspension
from flo.modules.org.schemas import TrialLimits, TrialOffer, TrialStatus

TRIAL_DAYS = 30
DELETE_AFTER = timedelta(days=90)
WARN_AFTER = timedelta(days=76)
NOTICE = timedelta(days=14)
_PER_RUN = 5
_DELETION_TEMPLATE = "trial-deletion-v1"
_logger = logging.getLogger(__name__)

type Connection = psycopg.Connection[tuple[object, ...]]


class Refused(Exception):
    pass


def offer(connection: Connection) -> TrialOffer:
    row = connection.execute(
        "SELECT max_users, max_projects, max_storage_bytes FROM plan WHERE code = 'trial'"
    ).fetchone()
    assert row is not None
    users, projects, storage_bytes = cast(tuple[int, int, int], row)
    return TrialOffer(days=TRIAL_DAYS, users=users, projects=projects, storage_bytes=storage_bytes)


def status(connection: Connection, org_id: UUID) -> TrialStatus | None:
    """What a tenant on the trial plan shows its own people; None for any other plan."""

    row = connection.execute(
        "SELECT trial_ends_at, suspended_by_trial FROM organization_code "
        "WHERE org_id = %s AND plan_code = 'trial'",
        (org_id,),
    ).fetchone()
    if row is None:
        return None
    ends_at, ended = cast(tuple[datetime, bool], row)
    limits = {
        name: cast(int, plans._effective(connection, org_id, name))
        for name in ("users", "projects", "storage", "emails")
    }
    return TrialStatus(
        ends_at=ends_at,
        ended=ended,
        delete_not_before=ends_at + DELETE_AFTER,
        limits=TrialLimits(
            users=limits["users"],
            projects=limits["projects"],
            storage_bytes=limits["storage"],
            monthly_emails=limits["emails"],
        ),
    )


# -- operator commands ---------------------------------------------------------------------


def _locked_trial(connection: Connection, org_code: str) -> tuple[UUID, datetime] | None:
    row = connection.execute(
        "SELECT org_id, plan_code, trial_ends_at FROM organization_code WHERE code = %s FOR UPDATE",
        (org_code.upper(),),
    ).fetchone()
    if row is None:
        return None
    org_id, plan, ends_at = cast("tuple[UUID, str, datetime]", row)
    if plan != "trial":
        raise Refused(f"{org_code.upper()} is not on the trial plan")
    return org_id, ends_at


def _record(
    connection: Connection, org_id: UUID, action: str, before: datetime, after: datetime | None
) -> None:
    scope = Scope(org_id)
    with tenant_transaction(cast(RlsSession, connection), scope):
        audit_event(
            cast(AuditConnection, connection),
            scope,
            actor=AuditActor(ActorKind.SYSTEM),
            action=action,
            target_type="organization",
            target_id=org_id,
            before={"trial_ends_at": before.isoformat()},
            after={"trial_ends_at": after and after.isoformat()},
        )


def convert(connection: Connection, org_code: str) -> bool:
    """Keep the tenant and its data on the free plan. False: unknown code."""

    with connection.transaction(), correlation_context(str(uuid4())):
        found = _locked_trial(connection, org_code)
        if found is None:
            return False
        org_id, ends_at = found
        suspension.resume(connection, org_code, by_trial=True)  # never an operator's suspension
        connection.execute(
            "UPDATE organization_code SET plan_code = 'free', trial_ends_at = NULL "
            "WHERE org_id = %s",
            (org_id,),
        )
        _record(connection, org_id, "org.trial_converted", ends_at, None)
    return True


def extend(connection: Connection, org_code: str, days: int) -> bool:
    """End later, counting from now if it already ended. False: unknown code."""

    with connection.transaction(), correlation_context(str(uuid4())):
        found = _locked_trial(connection, org_code)
        if found is None:
            return False
        org_id, ends_at = found
        later = max(ends_at, datetime.now(UTC)) + timedelta(days=days)
        suspension.resume(connection, org_code, by_trial=True)
        connection.execute(
            "UPDATE organization_code SET trial_ends_at = %s WHERE org_id = %s", (later, org_id)
        )
        _record(connection, org_id, "org.trial_extended", ends_at, later)
    return True


# -- the daily job -------------------------------------------------------------------------


@dataclass
class JobReport:
    organizations: int = 0
    deleted: int = 0
    failures: int = 0


def _date(moment: datetime) -> str:
    day = moment.astimezone(UTC)
    return f"{day.day} {day:%B %Y}"


def _administrators(connection: Connection, org_id: UUID) -> list[UUID]:
    # A trial has a handful of members, so asking about each one is cheap.
    members = connection.execute(
        "SELECT m.identity_id FROM identity_membership m JOIN identity i ON i.id = m.identity_id "
        "WHERE m.org_id = %s AND i.status = 'active'",
        (org_id,),
    ).fetchall()
    return [
        cast(UUID, identity_id)
        for (identity_id,) in members
        if is_organization_administrator(
            cast(IdentityAuthorizationConnection, connection),
            org_id,
            IdentityId(cast(UUID, identity_id)),
        )
    ]


def _send(
    connection: Connection, org_id: UUID, event: str, key: str, context: dict[str, object]
) -> None:
    """Once per person and key: the notification row makes a repeat do nothing."""

    scope = Scope(org_id)
    with tenant_transaction(cast(RlsSession, connection), scope):
        notify(
            connection,
            scope,
            event=event,
            recipients=_administrators(connection, org_id),
            link="/",
            reference=None,
            context=context,
            idempotency_key=key,
        )


def _remind(
    connection: Connection,
    org_id: UUID,
    now: datetime,
    ends_at: datetime,
    suspended_at: datetime | None,
    grace_days: int,
    by_trial: bool,
) -> None:
    """At most one a run, the latest that applies, so a late job never sends two."""

    key = f"trial:{ends_at.astimezone(UTC).date().isoformat()}"
    if now >= ends_at:
        if suspended_at is not None and by_trial:
            _send(
                connection,
                org_id,
                "account.trial_ended",
                f"{key}:0",
                {
                    "read_until": _date(read_only_until(suspended_at, grace_days)),
                    "delete_on": _date(max(ends_at + DELETE_AFTER, now + NOTICE)),
                },
            )
        return
    moment = next((d for d in (1, 7) if now >= ends_at - timedelta(days=d)), None)
    if moment is None or suspended_at is not None:
        return
    _send(
        connection,
        org_id,
        "account.trial_ending",
        f"{key}:{moment}",
        {
            "days_left": math.ceil((ends_at - now) / timedelta(days=1)),
            "ends_on": _date(ends_at),
        },
    )


def _warned(connection: Connection, org_id: UUID, ends_at: datetime, now: datetime) -> bool:
    """A deletion warning for this end date was delivered at least 14 days ago."""

    prefix = f"trial:{ends_at.astimezone(UTC).date().isoformat()}:deletion:"
    with tenant_transaction(cast(RlsSession, connection), Scope(org_id)):
        return (
            connection.execute(
                "SELECT 1 FROM outbox WHERE org_id = %s AND payload->>'template' = %s "
                "AND starts_with(idempotency_key, %s) AND sent_at <= %s",
                (org_id, _DELETION_TEMPLATE, prefix, now - NOTICE),
            ).fetchone()
            is not None
        )


def _tenant(connection: Connection, org_id: UUID, now: datetime, may_delete: bool) -> bool:
    """One tenant, one transaction, everything read under its row lock. True: deleted."""

    query = (
        "SELECT code, plan_code, trial_ends_at, suspended_at, suspension_grace_days, "
        "suspended_by_trial, legal_hold_reason FROM organization_code WHERE org_id = %s FOR UPDATE"
    )
    with connection.transaction():
        row = connection.execute(query, (org_id,)).fetchone()
        if row is None or row[1] != "trial":
            return False
        code, ends_at = cast(str, row[0]), cast(datetime, row[2])
        if ends_at <= now and row[3] is None:
            suspension.suspend(connection, code, by_trial=True)
            row = connection.execute(query, (org_id,)).fetchone()
            assert row is not None
        suspended_at, grace_days, by_trial, hold = cast(
            "tuple[datetime | None, int, bool, str | None]", row[3:]
        )
        _remind(connection, org_id, now, ends_at, suspended_at, grace_days, by_trial)
        if not by_trial or hold is not None or now < ends_at + WARN_AFTER:
            return False
        _send(
            connection,
            org_id,
            "account.trial_deletion",
            f"trial:{ends_at.astimezone(UTC).date().isoformat()}:deletion",
            {"delete_on": _date(max(ends_at + DELETE_AFTER, now + NOTICE))},
        )
        if not may_delete or now < ends_at + DELETE_AFTER:
            return False
        if not _warned(connection, org_id, ends_at, now):
            return False
        try:
            deletion.delete(connection, code, "trial not converted")
        except deletion.Refused as refused:
            _logger.warning("trial.deletion_refused org_id=%s reason=%s", org_id, refused)
            return False
    return True


def _unfinished(connection: Connection, now: datetime) -> list[UUID]:
    rows = connection.execute(
        "SELECT org_id FROM tenant_deletion WHERE certificate->>'completed_at' IS NULL "
        "AND deleted_at < %s ORDER BY deleted_at",
        (now - timedelta(hours=1),),
    ).fetchall()
    return [cast(UUID, row[0]) for row in rows]


def run(connection: Connection, now: datetime, storage: Callable[[], Storage]) -> JobReport:
    """One daily pass over every trial on an autocommit connection. Safe to repeat."""

    report = JobReport()
    with correlation_context("trials"):
        sweep_expired(cast(ResetConnection, connection), now)
        trials = connection.execute(
            "SELECT org_id FROM organization_code WHERE plan_code = 'trial' ORDER BY org_id"
        ).fetchall()
        unfinished = _unfinished(connection, now)
    for (value,) in trials:
        org_id = cast(UUID, value)
        report.organizations += 1
        try:
            with correlation_context("trials"):
                if _tenant(connection, org_id, now, report.deleted < _PER_RUN):
                    report.deleted += 1
                    deletion.resume(connection, storage(), org_id)
        except Exception as error:  # its text can hold a row, and so an email address
            report.failures += 1
            _logger.error("trial.job_failed org_id=%s error=%s", org_id, type(error).__name__)
    finished = 0  # successes, so deletions that keep failing never keep newer ones waiting
    for org_id in unfinished:
        if finished == _PER_RUN:
            break
        try:
            deletion.resume(connection, storage(), org_id)
            finished += 1
        except Exception as error:
            report.failures += 1
            _logger.error(
                "trial.deletion_unfinished org_id=%s error=%s", org_id, type(error).__name__
            )
    return report


def production_storage(settings: Settings) -> Callable[[], Storage]:
    return lambda: create_storage(settings)


def _days(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 90:
        raise ValueError
    return number


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("convert", "extend"):
        command = commands.add_parser(name)
        command.add_argument("--org-code", required=True)
        if name == "extend":
            command.add_argument("--days", required=True, type=_days)
    args = parser.parse_args(argv)  # exits 2 on days outside 1..90
    url = Settings().database_url
    if url is None:
        print("Configure DATABASE_URL before changing a trial.", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(url.get_secret_value(), autocommit=True) as connection:
            done = (
                convert(connection, args.org_code)
                if args.command == "convert"
                else extend(connection, args.org_code, args.days)
            )
    except Refused as refused:
        print(str(refused), file=sys.stderr)
        return 3
    if not done:
        print("Unknown organization code.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
