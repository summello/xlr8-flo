"""Feedback capture (person and tenant from the session) and the operator's cross-tenant read."""

import math
from datetime import datetime
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.support.schemas import FeedbackRead, FeedbackReport, FeedbackWrite

__all__ = ["create_feedback", "list_for_operator"]

type Conn = psycopg.Connection[tuple[object, ...]]

LIMIT_PER_HOUR = 10


def create_feedback(conn: Conn, scope: Scope, user_id: UUID, body: FeedbackWrite) -> FeedbackRead:
    with tenant_transaction(cast(RlsSession, conn), scope):
        # Serialises one person's submissions so the 11th in an hour is always refused.
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"{scope.org_id}:feedback:{user_id}",),
        )
        # RLS scopes the count to the session's organization.
        recent = conn.execute(
            "SELECT created_at, now() FROM feedback WHERE org_id = %s AND identity_id = %s "
            "AND created_at > now() - interval '1 hour' ORDER BY created_at DESC LIMIT %s",
            (scope.org_id, user_id, LIMIT_PER_HOUR),
        ).fetchall()
        if len(recent) >= LIMIT_PER_HOUR:
            oldest, now = cast(datetime, recent[-1][0]), cast(datetime, recent[-1][1])
            wait = max(1, math.ceil(3600 - (now - oldest).total_seconds()))
            raise ProblemError(
                ErrorCode.TOO_MANY_REQUESTS,
                detail="You have sent a lot of feedback. Try again later.",
                headers={"Retry-After": str(wait)},
                checks={"problem": "feedback_throttled"},
            )
        row = conn.execute(
            "INSERT INTO feedback (id, org_id, identity_id, route, correlation_id, message) "
            "VALUES (%s, %s, %s, %s, %s, %s) RETURNING id, created_at",
            (uuid4(), scope.org_id, user_id, body.route, body.correlation_id, body.message),
        ).fetchone()
        assert row is not None
        feedback_id = cast(UUID, row[0])
        # Audit names the row and its route, never the message text.
        audit_event(
            cast(AuditConnection, conn),
            scope,
            actor=AuditActor(ActorKind.USER, user_id),
            action="feedback.create",
            target_type="feedback",
            target_id=feedback_id,
            after={"route": body.route},
        )
    return FeedbackRead(id=feedback_id, created_at=cast(datetime, row[1]))


def list_for_operator(conn: Conn, since: datetime | None) -> list[FeedbackReport]:
    """Newest first, at most 200, one tenant scope at a time (no RLS bypass)."""
    with conn.transaction():
        orgs = conn.execute("SELECT org_id, code FROM organization_code").fetchall()
    found: list[FeedbackReport] = []
    for org_id, code in orgs:
        scope = Scope(cast(UUID, org_id))
        with tenant_transaction(cast(RlsSession, conn), scope):
            rows = conn.execute(
                "SELECT route, correlation_id, message, created_at FROM feedback "
                "WHERE org_id = %s AND (%s::timestamptz IS NULL OR created_at >= %s) "
                "ORDER BY created_at DESC LIMIT 200",
                (org_id, since, since),
            ).fetchall()
        found += [
            FeedbackReport(
                org_code=cast(str, code),
                route=cast(str, r[0]),
                correlation_id=cast(str | None, r[1]),
                message=cast(str, r[2]),
                created_at=cast(datetime, r[3]),
            )
            for r in rows
        ]
    found.sort(key=lambda f: f.created_at, reverse=True)
    return found[:200]
