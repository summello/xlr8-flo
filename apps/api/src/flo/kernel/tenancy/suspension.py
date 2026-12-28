"""Tenant suspension gate (TEN-007, D-69): writes stop at once, reads last for the grace period.

Runs after session and tenancy, before idempotency, so a refused request claims no key. It acts
only when the session holds an organization; webhooks, cron and internal jobs carry no session.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from starlette.requests import Request
from starlette.types import ASGIApp, Receive, Scope, Send

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.session.store import SessionRecord

type AccessState = Literal["active", "suspended", "ended"]
# (suspended_at, grace_days) for one organization; None when it has no registry row.
type SuspensionLookup = Callable[[UUID], tuple[datetime | None, int] | None]

_SAFE = frozenset({"GET", "HEAD", "OPTIONS"})
_PREFIX = "/api/v1"

# DECISIONS 317: the whole list of writes a suspended organization still accepts. Literal paths
# and ids as one segment; no prefix matches.
GRACE_WRITES = re.compile(
    r"^/api/v1/(?:auth/(?:login|logout|organization|reset|reset-request"
    r"|mfa/enroll|mfa/confirm|mfa/verify|google/start|google/disconnect)"
    r"|signup/google"
    # Joining another organization writes nothing here; that organization's own state is checked.
    r"|invitations/accept"
    r"|notifications/read-all|notifications/[^/]+/read"
    r"|reporting/exports|reporting/exports/[^/]+/cancel|organization/export)$"
)
_GRACE_DELETE = "/api/v1/auth/mfa"
# E30-S14 P10: disconnecting one's own assistant works, as disconnecting Google does.
_OWN_ASSISTANT = re.compile(r"^/api/v1/auth/assistants/[^/]+$")
# After grace: only what sign-in, the organization chooser and the Access Ended screen need.
ENDED_ANY = frozenset(
    {
        f"{_PREFIX}/auth/login",
        f"{_PREFIX}/auth/logout",
        f"{_PREFIX}/auth/organization",
        f"{_PREFIX}/auth/reset",
        f"{_PREFIX}/auth/reset-request",
        f"{_PREFIX}/auth/mfa/enroll",
        f"{_PREFIX}/auth/mfa/confirm",
        f"{_PREFIX}/auth/mfa/verify",
        f"{_PREFIX}/auth/mfa",
        f"{_PREFIX}/auth/google/start",
        f"{_PREFIX}/auth/google/callback",
        f"{_PREFIX}/auth/google/disconnect",
        # E30-S09: a browser still signed in to a suspended tenant may start as somebody else.
        f"{_PREFIX}/signup/google",
        # E30 review: an ended trial must not keep a person out of the organization inviting them.
        f"{_PREFIX}/invitations/accept",
    }
)
ENDED_READS = frozenset(
    {
        f"{_PREFIX}/auth/me",
        f"{_PREFIX}/auth/sessions",
        f"{_PREFIX}/auth/organizations",
        f"{_PREFIX}/auth/csrf",
        f"{_PREFIX}/auth/google",
        f"{_PREFIX}/invitations/by-token",
    }
)


def read_only_until(suspended_at: datetime, grace_days: int) -> datetime:
    return suspended_at + timedelta(days=grace_days)


def access_state(
    suspended_at: datetime | None, grace_days: int, now: datetime | None = None
) -> AccessState:
    """`ended` at or after the grace end instant."""
    if suspended_at is None:
        return "active"
    ended = read_only_until(suspended_at, grace_days) <= (now or datetime.now(UTC))
    return "ended" if ended else "suspended"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _refused(state: AccessState, method: str, path: str) -> bool:
    path = path.rstrip("/") or "/"
    if method == "DELETE" and _OWN_ASSISTANT.match(path):
        return False
    if state == "ended":
        return path not in ENDED_ANY and not (method in _SAFE and path in ENDED_READS)
    if method in _SAFE:
        return False
    if method == "DELETE":
        return path != _GRACE_DELETE
    return not (method == "POST" and GRACE_WRITES.match(path))


def suspension_refusal(state: AccessState) -> ProblemError:
    """The 403 for a write (grace) or anything (ended) on a suspended organization."""
    suspended = state == "suspended"
    return ProblemError(
        ErrorCode.FORBIDDEN,
        detail=(
            "Your organization is suspended and read-only. Nothing was saved."
            if suspended
            else "Access to this organization has ended."
        ),
        checks={"problem": "organization_suspended" if suspended else "organization_access_ended"},
    )


class SuspensionMiddleware:
    def __init__(self, app: ASGIApp, lookup: SuspensionLookup) -> None:
        self._app = app
        self._lookup = lookup

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            session = getattr(Request(scope).state, "session", None)
            org_id = session.org_id if isinstance(session, SessionRecord) else None
            if org_id is not None:
                row = self._lookup(org_id)
                clock = getattr(scope["app"].state, "suspension_clock", _utc_now)
                state = "active" if row is None else access_state(*row, clock())
                if state != "active" and _refused(state, scope["method"], scope["path"]):
                    raise suspension_refusal(state)
        await self._app(scope, receive, send)
