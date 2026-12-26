"""Tenant writes and internal SKIP LOCKED claims for the outbox."""

from __future__ import annotations

import base64
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol, cast
from uuid import UUID, uuid4

from psycopg.types.json import Jsonb

from flo.kernel.audit.writer import CorrelationMissing
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import current_correlation_id
from flo.kernel.ports.email import EmailAttachment, is_po_template
from flo.kernel.tenancy.context import Scope

type DatabaseRow = Sequence[object] | Mapping[str, object]
type JsonObject = dict[str, object]

# Resend's free tier, platform-wide per 24 hours, and the part of it digests may not spend.
EMAIL_DAILY_CAP = 100
EMAIL_TRANSACTIONAL_RESERVE = 30
# TEN-011: a demo organization's own daily ceiling (UTC calendar day), under the platform one.
DEMO_EMAIL_DAILY_CAP = 10
DEMO_CAP_ERROR = "demo tenant: daily email cap reached"
# D-68: PO transmissions are never counted or blocked by a plan (nor is mail with no org_id:
# sign-in, MFA, reset, signup). Literal because the kernel imports no module; a test keeps it
# equal to purchasing/transmission.py.
# E30-S09: the trial notices go even when the trial's own email limit is used up.
UNMETERED_EMAIL_TEMPLATES = (
    "po-issued-v1",
    "po-cancelled-v1",
    "trial-ending-v1",
    "trial-ended-v1",
    "trial-deletion-v1",
)
_UNMETERED = ", ".join(f"'{name}'" for name in UNMETERED_EMAIL_TEMPLATES)
# Organizations at or over their monthly email limit (TEN-004): sent since the month began,
# plus rows in flight.
_OVER_PLAN_SQL = f"""
SELECT o.org_id FROM outbox o
JOIN organization_code c ON c.org_id = o.org_id
JOIN plan p ON p.code = c.plan_code
WHERE o.topic = 'email'
  AND COALESCE(o.payload->>'template', '') NOT IN ({_UNMETERED})
  AND (o.sent_at >= %(month)s OR (o.state IN ('pending', 'failed')
       AND o.locked_at > now() - interval '5 minutes'))
GROUP BY o.org_id, c.max_monthly_emails, p.max_monthly_emails
HAVING count(*) >= COALESCE(c.max_monthly_emails, p.max_monthly_emails)
"""
# P8: what a claim may take. Rows with no org_id and unmetered templates always pass.
_PLAN_ALLOWS = (
    "(topic <> 'email' OR org_id IS NULL "
    f"OR payload->>'template' IN ({_UNMETERED}) "
    f"OR org_id NOT IN ({_OVER_PLAN_SQL}))"
)
EMAIL_SENDS_24H_SQL = (
    "SELECT count(*) FROM outbox WHERE topic = 'email' AND sent_at > now() - interval '24 hours'"
)
# A claimed row has no sent_at until delivery commits; it counts while its claim lock lasts.
_EMAIL_IN_FLIGHT_SQL = (
    "SELECT count(*) FROM outbox WHERE topic = 'email' AND state IN ('pending', 'failed') "
    "AND locked_at > now() - interval '5 minutes'"
)


class OutboxState(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
    DEAD = "dead"


@dataclass(frozen=True, slots=True)
class OutboxRecord:
    id: UUID
    org_id: UUID | None
    identity_id: UUID | None
    topic: str
    payload: JsonObject = field(repr=False)
    state: OutboxState
    attempts: int
    max_attempts: int
    run_after: datetime
    locked_at: datetime | None
    last_error: str | None
    provider_message_id: str | None
    idempotency_key: str
    correlation_id: str
    expires_at: datetime | None
    signup_id: UUID | None = None


class QueryResult(Protocol):
    rowcount: int

    def fetchone(self) -> DatabaseRow | None: ...

    def fetchall(self) -> list[DatabaseRow]: ...


class OutboxConnection(Protocol):
    def execute(
        self,
        query: str,
        params: Mapping[str, object] | None = None,
    ) -> QueryResult: ...


_RETURNING = """
id, org_id, identity_id, topic, payload, state, attempts, max_attempts, run_after,
locked_at, last_error, provider_message_id, idempotency_key, correlation_id, expires_at,
signup_id
"""


def _value(row: DatabaseRow, index: int, name: str) -> object:
    if isinstance(row, Mapping):
        return row[name]
    return row[index]


def email_sends_24h(connection: OutboxConnection) -> int:
    """Emails sent in the last 24 hours; the connection must carry the worker marker."""
    row = connection.execute(EMAIL_SENDS_24H_SQL).fetchone()
    if row is None:
        raise RuntimeError("email count returned no row")
    return cast(int, _value(row, 0, "count"))


@dataclass(frozen=True, slots=True)
class PlanHold:
    """Email rows a claim left waiting because their organizations reached the monthly limit."""

    orgs: int
    held: int


@dataclass(frozen=True, slots=True)
class EmailHold:
    """Email rows a claim left waiting because of the daily cap."""

    sent: int
    held: int


def _record(row: DatabaseRow) -> OutboxRecord:
    return OutboxRecord(
        id=cast(UUID, _value(row, 0, "id")),
        org_id=cast(UUID | None, _value(row, 1, "org_id")),
        identity_id=cast(UUID | None, _value(row, 2, "identity_id")),
        topic=cast(str, _value(row, 3, "topic")),
        payload=cast(JsonObject, _value(row, 4, "payload")),
        state=OutboxState(cast(str, _value(row, 5, "state"))),
        attempts=cast(int, _value(row, 6, "attempts")),
        max_attempts=cast(int, _value(row, 7, "max_attempts")),
        run_after=cast(datetime, _value(row, 8, "run_after")),
        locked_at=cast(datetime | None, _value(row, 9, "locked_at")),
        last_error=cast(str | None, _value(row, 10, "last_error")),
        provider_message_id=cast(str | None, _value(row, 11, "provider_message_id")),
        idempotency_key=cast(str, _value(row, 12, "idempotency_key")),
        correlation_id=cast(str, _value(row, 13, "correlation_id")),
        expires_at=cast(datetime | None, _value(row, 14, "expires_at")),
        signup_id=cast(UUID | None, _value(row, 15, "signup_id")),
    )


class IdentityInactive(RuntimeError):
    """An identity-scoped email was refused: the identity is not active."""


class OutboxStore(ScopedRepo[OutboxRecord]):
    """Append external effects on the caller's active business transaction."""

    def __init__(self, connection: OutboxConnection, scope: Scope) -> None:
        super().__init__(connection, scope)
        self._connection = connection

    def add(
        self,
        topic: str,
        payload: Mapping[str, object],
        *,
        idempotency_key: str,
        max_attempts: int = 5,
        priority: Literal["transactional", "digest"] = "transactional",
    ) -> OutboxRecord:
        correlation_id = current_correlation_id()
        if not correlation_id:
            raise CorrelationMissing("outbox writes require a correlation id")
        if not topic:
            raise ValueError("outbox topic must be non-empty")
        if not idempotency_key:
            raise ValueError("outbox idempotency key must be non-empty")
        if max_attempts < 1 or max_attempts > 5:
            raise ValueError("outbox max_attempts must be between 1 and 5")
        row = self._connection.execute(
            f"""
            INSERT INTO outbox (
                id, org_id, topic, payload, max_attempts,
                idempotency_key, correlation_id, priority
            )
            SELECT %(id)s, %(org_id)s, %(topic)s, %(payload)s::jsonb, %(max_attempts)s,
                   %(idempotency_key)s, %(correlation_id)s, %(priority)s
              FROM organization_code WHERE org_id = %(org_id)s FOR KEY SHARE
            RETURNING {_RETURNING}
            """,
            self.scoped_params(
                {
                    "id": uuid4(),
                    "topic": topic,
                    "payload": Jsonb(dict(payload)),
                    "max_attempts": max_attempts,
                    "idempotency_key": idempotency_key,
                    "correlation_id": correlation_id,
                    "priority": {"transactional": 0, "digest": 1}[priority],
                }
            ),
        ).fetchone()
        if row is None:
            # The code row is gone: the tenant is deleted or withdrawn (E18-S08 P17).
            raise ProblemError(ErrorCode.NOT_FOUND)
        return _record(row)

    def add_email(
        self,
        *,
        to: str,
        template: str,
        context: Mapping[str, object],
        idempotency_key: str,
        attachments: Sequence[EmailAttachment] = (),
        priority: Literal["transactional", "digest"] = "transactional",
        subject: str | None = None,
    ) -> OutboxRecord:
        payload: JsonObject = {"to": to, "template": template, "context": dict(context)}
        if subject is not None:
            payload["subject"] = subject
        if attachments:
            payload["attachments"] = [
                {
                    "filename": a.filename,
                    "content_type": a.content_type,
                    "content_b64": base64.b64encode(a.content).decode("ascii"),
                }
                for a in attachments
            ]
        return self.add("email", payload, idempotency_key=idempotency_key, priority=priority)

    def discard_email(self, idempotency_key: str) -> int:
        """Remove undelivered bearer-link payloads without deleting sent evidence."""
        return self._connection.execute(
            "DELETE FROM outbox WHERE org_id = %(org_id)s AND topic = 'email' "
            "AND idempotency_key = %(key)s AND state IN ('pending', 'failed', 'dead')",
            self.scoped_params({"key": idempotency_key}),
        ).rowcount

    def count_dead(self, since: datetime) -> int:
        """Rows that gave up since `since`; a demo tenant's suppressed sends are not failures."""
        row = self._connection.execute(
            "SELECT count(*) FROM outbox WHERE org_id = %(org_id)s AND state = 'dead' "
            "AND run_after >= %(since)s "
            "AND COALESCE(last_error, '') NOT LIKE 'demo tenant:%%'",
            self.scoped_params({"since": since}),
        ).fetchone()
        if row is None:
            raise RuntimeError("dead-outbox count returned no row")
        return cast(int, _value(row, 0, "count"))

    def list_dead(self, limit: int = 100) -> list[OutboxRecord]:
        if limit < 1 or limit > 1000:
            raise ValueError("dead-outbox limit must be between 1 and 1000")
        rows = self._connection.execute(
            f"""
            SELECT {_RETURNING}
            FROM outbox
            WHERE org_id = %(org_id)s AND state = 'dead'
            ORDER BY run_after DESC, id
            LIMIT %(limit)s
            """,
            self.scoped_params({"limit": limit}),
        ).fetchall()
        return [_record(row) for row in rows]


def count_dead_platform(connection: OutboxConnection, since: datetime) -> int:
    """Dead mail with no organization (sign-up, password reset); call inside a transaction."""
    connection.execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
    connection.execute("SET LOCAL app.worker = 'jobs'")
    row = connection.execute(
        "SELECT count(*) FROM outbox WHERE org_id IS NULL AND state = 'dead' "
        "AND run_after >= %(since)s",
        {"since": since},
    ).fetchone()
    if row is None:
        raise RuntimeError("dead-outbox count returned no row")
    return cast(int, _value(row, 0, "count"))


class WorkerOutboxStore:
    """Cross-tenant claim surface reserved for the authenticated cron worker."""

    def __init__(
        self, connection: OutboxConnection, clock: Callable[[], datetime] | None = None
    ) -> None:
        self._connection = connection
        self._clock = clock or (lambda: datetime.now(UTC))
        self.email_hold: EmailHold | None = None
        self.plan_hold: PlanHold | None = None

    def claim(
        self, cap: int = EMAIL_DAILY_CAP, reserve: int = EMAIL_TRANSACTIONAL_RESERVE
    ) -> OutboxRecord | None:
        # See WorkerJobQueue: the marker is local to this authenticated cron
        # transaction and grants only SELECT/UPDATE on durable work tables.
        self._connection.execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
        self._connection.execute("SET LOCAL app.worker = 'jobs'")
        # Only the pre-authentication scopes (identity, signup) carry expires_at. The bearer link
        # goes on time; a sent row stays a month for the send counts (the daily cap, the monthly
        # total) and a dead one for the monitor (E18-S13 P13).
        self._connection.execute(
            "UPDATE outbox SET payload = '{}' WHERE expires_at <= CURRENT_TIMESTAMP "
            "AND state IN ('sent', 'dead') AND payload <> '{}'"
        )
        self._connection.execute(
            "DELETE FROM outbox WHERE expires_at <= CURRENT_TIMESTAMP "
            "AND (state NOT IN ('sent', 'dead') "
            "OR expires_at <= CURRENT_TIMESTAMP - INTERVAL '31 days')"
        )
        # Held until this claim commits: two workers cannot both spend the last send.
        self._connection.execute("SELECT pg_advisory_xact_lock(hashtext('outbox-email-cap'))")
        # One statement, one snapshot: a row moving from in flight to sent is never missed.
        counted = self._connection.execute(
            f"SELECT ({EMAIL_SENDS_24H_SQL}) + ({_EMAIL_IN_FLIGHT_SQL}) AS used"
        ).fetchone()
        if counted is None:
            raise RuntimeError("email count returned no row")
        used = cast(int, _value(counted, 0, "used"))
        blocked = None
        if used >= cap:
            blocked = "topic = 'email'"
        elif used >= cap - reserve:
            blocked = "topic = 'email' AND priority = 1"
        self.email_hold = None
        if blocked is not None:
            waiting = self._connection.execute(
                f"SELECT count(*) FROM outbox WHERE {blocked} AND state IN ('pending', 'failed') "
                "AND (locked_at IS NULL OR locked_at <= now() - interval '5 minutes')"
            ).fetchone()
            if waiting is not None and (held := cast(int, _value(waiting, 0, "count"))):
                self.email_hold = EmailHold(sent=used, held=held)
        month = (
            self._clock().astimezone(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        )
        self.plan_hold = None
        skipped = self._connection.execute(
            f"SELECT count(DISTINCT org_id) AS orgs, count(*) AS held FROM outbox "
            f"WHERE NOT {_PLAN_ALLOWS} AND state IN ('pending', 'failed') "
            "AND (locked_at IS NULL OR locked_at <= now() - interval '5 minutes')",
            {"month": month},
        ).fetchone()
        if skipped is not None and (held := cast(int, _value(skipped, 1, "held"))):
            self.plan_hold = PlanHold(orgs=cast(int, _value(skipped, 0, "orgs")), held=held)
        while (row := self._claim_next(blocked, month)) is not None and self._over_demo_cap(row):
            self.dead(row, last_error=DEMO_CAP_ERROR)
        return row

    def is_demo(self, org_id: UUID) -> bool:
        found = self._connection.execute(
            "SELECT is_demo FROM organization_code WHERE org_id = %(org_id)s", {"org_id": org_id}
        ).fetchone()
        return found is not None and cast(bool, _value(found, 0, "is_demo"))

    def _over_demo_cap(self, row: OutboxRecord) -> bool:
        """Runs under the claim's advisory lock, so two workers cannot both spend the last send."""
        if row.topic != "email" or row.org_id is None or not self.is_demo(row.org_id):
            return False
        day_start = self._clock().astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
        counted = self._connection.execute(
            "SELECT count(*) FROM outbox WHERE org_id = %(org_id)s AND topic = 'email' "
            "AND id <> %(id)s AND (sent_at >= %(day)s OR (state IN ('pending', 'failed') "
            "AND locked_at > now() - interval '5 minutes'))",
            {"org_id": row.org_id, "id": row.id, "day": day_start},
        ).fetchone()
        assert counted is not None
        return cast(int, _value(counted, 0, "count")) >= DEMO_EMAIL_DAILY_CAP

    def _claim_next(self, blocked: str | None, month: datetime) -> OutboxRecord | None:
        row = self._connection.execute(
            f"""
            UPDATE outbox
            SET locked_at = CURRENT_TIMESTAMP, attempts = attempts + 1,
                last_error = NULL
            WHERE id = (
                SELECT id FROM outbox
                WHERE state IN ('pending', 'failed')
                  AND run_after <= CURRENT_TIMESTAMP
                  AND (
                      locked_at IS NULL
                      OR locked_at < CURRENT_TIMESTAMP - INTERVAL '5 minutes'
                  )
                  {"" if blocked is None else f"AND NOT ({blocked})"}
                  AND {_PLAN_ALLOWS}
                ORDER BY priority, run_after, id
                FOR UPDATE SKIP LOCKED
                LIMIT 1
            )
            RETURNING {_RETURNING}
            """,
            {"month": month},
        ).fetchone()
        return None if row is None else _record(row)

    def sent(self, row: OutboxRecord, provider_message_id: str) -> None:
        if not provider_message_id:
            raise ValueError("provider message id must be non-empty")
        self._transition(
            row,
            # The template name is not personal data and the monthly count needs it.
            "state = 'sent', locked_at = NULL, "
            "payload = jsonb_strip_nulls(jsonb_build_object('template', payload->'template')), "
            "provider_message_id = %(message_id)s, sent_at = CURRENT_TIMESTAMP",
            {"message_id": provider_message_id},
        )
        # E13-S10: a provider event names only the message id; this row says whose it is. Only
        # PO emails are routed (their transmission row is written with the outbox row).
        if (
            row.org_id is not None
            and row.topic == "email"
            and is_po_template(row.payload.get("template"))
        ):
            self._connection.execute(
                "INSERT INTO email_message_route (provider_message_id, org_id, outbox_id) "
                "VALUES (%(message_id)s, %(org_id)s, %(id)s) "
                "ON CONFLICT (provider_message_id) DO NOTHING",
                {"message_id": provider_message_id, "org_id": row.org_id, "id": row.id},
            )

    def retry(self, row: OutboxRecord, *, delay_seconds: float, last_error: str) -> None:
        self._transition(
            row,
            "state = 'failed', locked_at = NULL, "
            "run_after = CURRENT_TIMESTAMP + %(delay_seconds)s * INTERVAL '1 second', "
            "last_error = %(last_error)s",
            {"delay_seconds": delay_seconds, "last_error": last_error},
        )

    def dead(self, row: OutboxRecord, *, last_error: str) -> None:
        self._transition(
            row,
            # run_after: when it gave up, however long a cap held it before (the monitor's window).
            "state = 'dead', locked_at = NULL, run_after = CURRENT_TIMESTAMP, "
            "last_error = %(last_error)s",
            {"last_error": last_error},
        )

    def _transition(
        self,
        row: OutboxRecord,
        assignment: str,
        params: Mapping[str, object],
    ) -> None:
        updated = self._connection.execute(
            f"UPDATE outbox SET {assignment} "
            "WHERE id = %(id)s "
            "AND org_id IS NOT DISTINCT FROM %(org_id)s "
            "AND identity_id IS NOT DISTINCT FROM %(identity_id)s "
            "AND signup_id IS NOT DISTINCT FROM %(signup_id)s "
            "AND state IN ('pending', 'failed') AND locked_at IS NOT NULL",
            {
                "id": row.id,
                "org_id": row.org_id,
                "identity_id": row.identity_id,
                "signup_id": row.signup_id,
                **params,
            },
        )
        if updated.rowcount != 1:
            raise RuntimeError("claimed outbox row changed before delivery completed")


class IdentityOutboxStore:
    """Pre-authentication email handoff scoped to one resolved identity."""

    # Fixed identifiers, never input: they are interpolated into SQL below.
    _column = "identity_id"
    _setting = "app.identity_id"

    def __init__(self, connection: OutboxConnection, scope_id: UUID) -> None:
        self._connection = connection
        self._scope_id = scope_id

    def _enter_scope(self) -> None:
        """RLS reads, inserts and deletes only the rows of the scope named here."""

        self._connection.execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
        self._connection.execute(
            f"SELECT set_config('{self._setting}', %(scope_id)s::text, true)",
            {"scope_id": self._scope_id},
        )

    def _require_live_scope(self) -> None:
        """No mail for a deactivated identity; a tenant deletion holds its row (E18-S08 P22)."""
        live = self._connection.execute(
            "SELECT 1 FROM identity WHERE id = %(scope_id)s AND status = 'active' FOR SHARE",
            {"scope_id": self._scope_id},
        ).fetchone()
        if live is None:
            raise IdentityInactive

    def has_email(self, idempotency_key: str) -> bool:
        self._enter_scope()
        row = self._connection.execute(
            f"SELECT 1 FROM outbox WHERE {self._column} = %(scope_id)s "
            "AND idempotency_key = %(key)s",
            {"scope_id": self._scope_id, "key": idempotency_key},
        ).fetchone()
        return row is not None

    def add_email(
        self,
        *,
        to: str,
        template: str,
        context: Mapping[str, object],
        idempotency_key: str,
        created_at: datetime,
        expires_at: datetime,
        subject: str | None = None,
    ) -> OutboxRecord:
        correlation_id = current_correlation_id()
        if not correlation_id:
            raise CorrelationMissing("outbox writes require a correlation id")
        if not idempotency_key:
            raise ValueError("outbox idempotency key must be non-empty")
        payload: JsonObject = {"to": to, "template": template, "context": dict(context)}
        if subject is not None:
            payload["subject"] = subject
        self._enter_scope()
        self._require_live_scope()
        try:
            row = self._connection.execute(
                f"""
                INSERT INTO outbox (
                    id, {self._column}, topic, payload, idempotency_key,
                    correlation_id, created_at, expires_at
                ) VALUES (
                    %(id)s, %(scope_id)s, 'email', %(payload)s,
                    %(idempotency_key)s, %(correlation_id)s, %(created_at)s,
                    %(expires_at)s
                )
                RETURNING {_RETURNING}
                """,
                {
                    "id": uuid4(),
                    "scope_id": self._scope_id,
                    "payload": Jsonb(payload),
                    "idempotency_key": idempotency_key,
                    "correlation_id": correlation_id,
                    "created_at": created_at,
                    "expires_at": expires_at,
                },
            ).fetchone()
        except Exception:
            # The database error may echo the failing JSON row. Suppressing its
            # context keeps a reset token out of the request error log.
            raise RuntimeError("identity-scoped outbox write failed") from None
        if row is None:
            raise RuntimeError("outbox insert did not return its row")
        return _record(row)

    def discard_pending_email(self, template: str) -> int:
        """Remove obsolete, unsent reset links before issuing a replacement."""

        self._enter_scope()
        result = self._connection.execute(
            f"""
            DELETE FROM outbox
             WHERE {self._column} = %(scope_id)s
               AND topic = 'email'
               AND state IN ('pending', 'failed')
               AND payload->>'template' = %(template)s
            """,
            {"scope_id": self._scope_id, "template": template},
        )
        return result.rowcount


class SignupOutboxStore(IdentityOutboxStore):
    """The third scope (E18-S02): a pending signup has neither a tenant nor an identity."""

    _column = "signup_id"
    _setting = "app.signup_id"

    def _require_live_scope(self) -> None:
        """A pending signup has no identity."""


def email_route(connection: OutboxConnection, provider_message_id: str) -> tuple[UUID, UUID] | None:
    """(org, outbox id) of a sent PO email, for the unauthenticated webhook. Own transaction:
    the `webhook` flag grants SELECT on the route table only and dies with it."""
    with connection.transaction():  # type: ignore[attr-defined]
        connection.execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
        connection.execute("SET LOCAL app.worker = 'webhook'")
        row = connection.execute(
            "SELECT org_id, outbox_id FROM email_message_route "
            "WHERE provider_message_id = %(message_id)s",
            {"message_id": provider_message_id},
        ).fetchone()
    return (
        None
        if row is None
        else (cast(UUID, _value(row, 0, "org_id")), cast(UUID, _value(row, 1, "outbox_id")))
    )
