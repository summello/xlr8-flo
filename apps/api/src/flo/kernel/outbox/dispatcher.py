"""Exactly-once provider handoff for claimed transactional outbox rows."""

from __future__ import annotations

import base64
import binascii
import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, cast

from psycopg import sql

from flo.kernel.audit import ActorKind, AuditActor, AuditWriter, Outcome
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.jobs.backoff import RandomFraction, backoff_seconds
from flo.kernel.logging import correlation_context
from flo.kernel.outbox.store import (
    EMAIL_DAILY_CAP,
    EMAIL_TRANSACTIONAL_RESERVE,
    EmailHold,
    OutboxConnection,
    OutboxRecord,
    PlanHold,
    WorkerOutboxStore,
)
from flo.kernel.ports.email import (
    EmailAttachment,
    EmailSender,
    PermanentEmailError,
    TransientEmailError,
)
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

_logger = logging.getLogger(__name__)


class TransientOutboxError(RuntimeError):
    """A classified provider failure safe to retry with the same key."""


class PermanentOutboxError(RuntimeError):
    """An invalid external effect routed immediately to operator review."""


class Transaction(Protocol):
    def __enter__(self) -> object: ...

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: object,
    ) -> bool | None: ...


class DispatcherConnection(Protocol):
    def execute(
        self,
        query: str | sql.Composed,
        params: Mapping[str, object] | None = None,
    ) -> object: ...

    def transaction(self) -> Transaction: ...


type OutboxHandler = Callable[[OutboxRecord], str]
type MonotonicClock = Callable[[], float]
REQUIRED_OUTBOX_TOPICS = frozenset({"email"})
DEMO_SUPPRESSED_ERROR = "demo tenant: external delivery suppressed"


@dataclass(frozen=True, slots=True)
class OutboxSummary:
    claimed: int = 0
    sent: int = 0
    retried: int = 0
    dead: int = 0


def _attachments(raw: object) -> list[EmailAttachment]:
    if not isinstance(raw, list):
        raise PermanentOutboxError("outbox email attachments are invalid")
    out: list[EmailAttachment] = []
    for item in raw:
        if not (
            isinstance(item, dict)
            and set(item) == {"filename", "content_type", "content_b64"}
            and all(isinstance(v, str) for v in item.values())
        ):
            raise PermanentOutboxError("outbox email attachments are invalid")
        try:
            content = base64.b64decode(item["content_b64"], validate=True)
        except (binascii.Error, ValueError):
            raise PermanentOutboxError("outbox email attachment is not valid base64") from None
        out.append(EmailAttachment(item["filename"], item["content_type"], content))
    return out


def email_handler(
    sender: EmailSender, *, domain_gate: Callable[[str], str | None] | None = None
) -> OutboxHandler:
    """Map the closed email payload contract onto the provider-neutral port.

    `domain_gate(template)` returns a refusal reason or None; it never touches the database."""

    def deliver(row: OutboxRecord) -> str:
        required = {"to", "template", "context"}
        missing = required - set(row.payload)
        if missing:
            raise PermanentOutboxError(
                f"MISSING outbox email payload fields: {', '.join(sorted(missing))}"
            )
        to = row.payload["to"]
        template = row.payload["template"]
        context = row.payload["context"]
        if (
            not isinstance(to, str)
            or not isinstance(template, str)
            or not isinstance(context, Mapping)
        ):
            raise PermanentOutboxError("outbox email payload has invalid field types")
        if domain_gate is not None and (reason := domain_gate(template)) is not None:
            raise PermanentOutboxError(reason)
        extra: dict[str, object] = {}
        if "attachments" in row.payload:  # absent: call send exactly as before
            extra["attachments"] = _attachments(row.payload["attachments"])
        if "subject" in row.payload:
            if not isinstance(row.payload["subject"], str):
                raise PermanentOutboxError("outbox email payload has invalid field types")
            extra["subject"] = row.payload["subject"]
        try:
            return sender.send(
                to,
                template,
                cast(Mapping[str, object], context),
                row.idempotency_key,
                **extra,  # type: ignore[arg-type]
            )
        except TransientEmailError as error:
            raise TransientOutboxError(str(error)) from None
        except PermanentEmailError as error:
            raise PermanentOutboxError(str(error)) from None

    return deliver


class OutboxDispatcher:
    """Drain outbox rows while preserving provider idempotency on every retry."""

    def __init__(
        self,
        connection: DispatcherConnection,
        handlers: Mapping[str, OutboxHandler],
        *,
        random_fraction: RandomFraction,
        monotonic: MonotonicClock = time.monotonic,
        email_daily_cap: int = EMAIL_DAILY_CAP,
        email_transactional_reserve: int = EMAIL_TRANSACTIONAL_RESERVE,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        missing = REQUIRED_OUTBOX_TOPICS - set(handlers)
        if missing:
            raise RuntimeError(f"MISSING outbox handlers: {', '.join(sorted(missing))}")
        self._connection = connection
        self._handlers = dict(handlers)
        self._store = WorkerOutboxStore(cast(OutboxConnection, connection), clock)
        self._random_fraction = random_fraction
        self._monotonic = monotonic
        self._cap = email_daily_cap
        self._reserve = email_transactional_reserve

    def run(self, time_budget_seconds: float = 50.0) -> OutboxSummary:
        if time_budget_seconds <= 0 or time_budget_seconds > 50:
            raise ValueError("outbox tick budget must be in (0, 50] seconds")
        deadline = self._monotonic() + time_budget_seconds
        claimed = sent = retried = dead = 0
        hold: EmailHold | None = None
        plan_hold: PlanHold | None = None
        while self._monotonic() < deadline:
            with self._connection.transaction():
                row = self._store.claim(self._cap, self._reserve)
            hold = self._store.email_hold or hold
            plan_hold = self._store.plan_hold or plan_hold
            if row is None:
                break
            claimed += 1
            outcome = self._deliver(row)
            if outcome == "sent":
                sent += 1
            elif outcome == "retried":
                retried += 1
            else:
                dead += 1
        if hold is not None:
            _logger.error(
                "business_monitor=email_cap_reached sent=%s cap=%s reserve=%s held=%s "
                "runbook=docs/ops/email.md",
                hold.sent,
                self._cap,
                self._reserve,
                hold.held,
                extra={
                    "business_monitor": "email_cap_reached",
                    "sent": hold.sent,
                    "cap": self._cap,
                    "reserve": self._reserve,
                    "held": hold.held,
                },
            )
        if plan_hold is not None:
            _logger.warning(
                "quota.plan_email_hold orgs=%s held=%s runbook=docs/ops/plans.md",
                plan_hold.orgs,
                plan_hold.held,
            )
        return OutboxSummary(claimed=claimed, sent=sent, retried=retried, dead=dead)

    def _deliver(self, row: OutboxRecord) -> str:
        handler = self._handlers.get(row.topic)
        # TEN-011: nothing but email leaves a demo tenant (email is capped in claim).
        if row.org_id is not None and row.topic != "email" and self._store.is_demo(row.org_id):
            self._record_dead(row, DEMO_SUPPRESSED_ERROR)
            return "dead"
        try:
            if handler is None:
                raise PermanentOutboxError("outbox topic has no registered handler")
            provider_message_id = handler(row)
            with correlation_context(row.correlation_id), self._delivery_transaction(row):
                self._store.sent(row, provider_message_id)
                if row.org_id is not None:
                    self._audit(row, "outbox.sent", Outcome.SUCCESS)
            return "sent"
        except TransientOutboxError as error:
            if row.attempts >= row.max_attempts:
                self._record_dead(row, _safe_error(error))
                return "dead"
            delay = backoff_seconds(row.attempts, self._random_fraction)
            with correlation_context(row.correlation_id), self._delivery_transaction(row):
                self._store.retry(row, delay_seconds=delay, last_error=_safe_error(error))
                if row.org_id is not None:
                    self._audit(row, "outbox.retry", Outcome.ERROR, _safe_error(error))
            return "retried"
        except Exception as error:
            self._record_dead(row, _safe_error(error))
            return "dead"

    def _record_dead(self, row: OutboxRecord, last_error: str) -> None:
        with correlation_context(row.correlation_id), self._delivery_transaction(row):
            self._store.dead(row, last_error=last_error)
            if row.org_id is not None:
                self._audit(row, "outbox.dead", Outcome.ERROR, last_error)

    @contextmanager
    def _delivery_transaction(self, row: OutboxRecord) -> Iterator[None]:
        if row.org_id is not None:
            with tenant_transaction(cast(RlsSession, self._connection), Scope(row.org_id)):
                yield
            return

        with self._connection.transaction():
            self._connection.execute(
                "SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'"
            )
            self._connection.execute("SET LOCAL app.worker = 'jobs'")
            yield

    def _audit(
        self,
        row: OutboxRecord,
        action: str,
        outcome: Outcome,
        reason: str | None = None,
    ) -> None:
        if row.org_id is None:
            raise RuntimeError("identity-scoped outbox delivery has no tenant audit scope")
        AuditWriter(cast(AuditConnection, self._connection), Scope(row.org_id)).write(
            actor=AuditActor(ActorKind.JOB),
            action=action,
            target_type="outbox",
            target_id=row.id,
            outcome=outcome,
            reason=reason,
        )


def _safe_error(error: BaseException) -> str:
    if isinstance(error, (TransientOutboxError, PermanentOutboxError)) and str(error):
        return str(error)[:500]
    return type(error).__name__
