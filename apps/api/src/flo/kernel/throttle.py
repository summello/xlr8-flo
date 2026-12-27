"""Per-process fixed-window abuse throttle for the expensive endpoints (SEC-010)."""

from __future__ import annotations

import logging
import math
import re
import threading
import time
from collections.abc import Callable
from hashlib import sha256

from starlette.requests import Request
from starlette.types import Scope

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.session.client_address import throttle_client_value

MAX_KEYS = 10_000
_logger = logging.getLogger(__name__)


class FixedWindow:
    """ponytail: per instance, so N instances allow N x the limit; the Cloudflare rule on
    /api/* is the aggregate limit (docs/ops/security-operations.md)."""

    def __init__(
        self,
        name: str,
        limit: int,
        seconds: int = 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.name = name
        self.limit = limit
        self.seconds = seconds
        self.clock = clock
        # Insertion order is window-start order, so the first key is always the oldest.
        self.windows: dict[str, tuple[float, int]] = {}
        self._lock = threading.Lock()

    def check(self, key: str) -> int | None:
        """Count one request; the seconds to wait when it is over the limit."""
        with self._lock:
            now = self.clock()
            start, count = self.windows.get(key, (now, 0))
            if now - start >= self.seconds:
                del self.windows[key]
                start, count = now, 0
            if key not in self.windows and len(self.windows) >= MAX_KEYS:
                del self.windows[next(iter(self.windows))]
            self.windows[key] = (start, count + 1)
        if count < self.limit:
            return None
        return max(1, math.ceil(start + self.seconds - now))


IMPORTS = FixedWindow("imports", 10)
EXPORTS = FixedWindow("exports", 10)
TENANT_EXPORTS = FixedWindow("tenant_exports", 10)
UPLOADS = FixedWindow("uploads", 60)
EMAIL_WEBHOOK = FixedWindow("email_webhook", 600)
ASSISTANT_CONSENT = FixedWindow("assistant_consent", 20)
ASSISTANT_TOKEN = FixedWindow("assistant_token", 60)
# E30-S15 P7. ponytail: the counts live in one process's memory and reset when it restarts; use a
# table if an organization gets near the daily 1,000.
ASSISTANT_CALLS = FixedWindow("assistant_calls", 30)
ASSISTANT_DAILY = FixedWindow("assistant_daily", 1000, seconds=86400)
ASSISTANT_REFUSED = FixedWindow("assistant_refused", 60)

# The routes on the uploads window. They carry an Idempotency-Key, whose middleware reads the whole
# file before any route dependency runs, so it asks `refuse_upload` first (E30-S13 P3).
_UPLOAD_PATHS = re.compile(
    r"^/api/v1/(?:documents/[^/]+/[^/]+/attachments|attachments/[^/]+/versions"
    r"|projects/[^/]+/budget/actuals)/?$"
)
_COUNTED = "upload_counted"


def refuse(window: FixedWindow, key: str) -> None:
    wait = window.check(key)
    if wait is None:
        return
    digest = sha256(key.encode()).hexdigest()[:8]
    _logger.warning("request.throttled group=%s key=%s", window.name, digest)
    raise ProblemError(ErrorCode.TOO_MANY_REQUESTS, headers={"Retry-After": str(wait)})


def refuse_upload(scope: Scope) -> None:
    """Count an upload before its body is read; the route's own dependency then skips it."""
    if scope.get("method") != "POST" or not _UPLOAD_PATHS.match(str(scope.get("path", ""))):
        return
    request = Request(scope)
    per_identity(UPLOADS)(request)
    setattr(request.state, _COUNTED, True)


def per_identity(window: FixedWindow) -> Callable[[Request], None]:
    """Route-level dependency, so it runs before authorization and the body."""

    def enforce(request: Request) -> None:
        if window is UPLOADS and getattr(request.state, _COUNTED, False):
            return
        session = getattr(request.state, "session", None)
        if session is not None:  # without one the route's own authorization refuses
            refuse(window, str(session.identity_id))

    enforce.throttle = window.name  # type: ignore[attr-defined]  # read by the route gate
    return enforce


def per_client(window: FixedWindow) -> Callable[[Request], None]:
    def enforce(request: Request) -> None:
        refuse(window, throttle_client_value(request))

    enforce.throttle = window.name  # type: ignore[attr-defined]
    return enforce
