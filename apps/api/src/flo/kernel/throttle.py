"""Per-process fixed-window abuse throttle for the expensive endpoints (SEC-010)."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from hashlib import sha256

from starlette.requests import Request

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


def _refuse(window: FixedWindow, key: str) -> None:
    wait = window.check(key)
    if wait is None:
        return
    digest = sha256(key.encode()).hexdigest()[:8]
    _logger.warning("request.throttled group=%s key=%s", window.name, digest)
    raise ProblemError(ErrorCode.TOO_MANY_REQUESTS, headers={"Retry-After": str(wait)})


def per_identity(window: FixedWindow) -> Callable[[Request], None]:
    """Route-level dependency, so it runs before authorization and the body."""

    def enforce(request: Request) -> None:
        session = getattr(request.state, "session", None)
        if session is not None:  # without one the route's own authorization refuses
            _refuse(window, str(session.identity_id))

    enforce.throttle = window.name  # type: ignore[attr-defined]  # read by the route gate
    return enforce


def per_client(window: FixedWindow) -> Callable[[Request], None]:
    def enforce(request: Request) -> None:
        _refuse(window, throttle_client_value(request))

    enforce.throttle = window.name  # type: ignore[attr-defined]
    return enforce
