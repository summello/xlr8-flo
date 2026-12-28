"""Thin HTTP adapter for self-serve signup (E18-S02)."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute

from flo.api.auth import (
    _GOOGLE_COOKIE,
    _signed_in,
    _without_google_cookie,
    get_auth_connection,
    get_auth_settings,
    get_login_throttle,
    get_mfa_service,
    get_session_store,
)
from flo.kernel.authz import public_route
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.errors.handler import problem_exception_handler
from flo.kernel.identity import MfaService
from flo.kernel.identity.google import VerifiedTrial
from flo.kernel.identity.throttle import LoginThrottle
from flo.kernel.session.client_address import throttle_client_value
from flo.kernel.session.store import SessionStore, request_device
from flo.modules.org.schemas import (
    SignupConfig,
    SignupGoogle,
    SignupGoogleRequest,
    SignupRequest,
    SignupResendRequest,
    SignupVerified,
    SignupVerifyRequest,
)
from flo.modules.org.signup import Kind, SignupService
from flo.modules.org.trial import offer

# Above the cost of one Argon2id hash, so new and existing addresses both end here (AUTH-007).
_SIGNUP_MIN_SECONDS = 1.0
_KINDS: dict[str, Kind] = {
    "/api/v1/signup": "signup",
    "/api/v1/signup/resend": "resend",
    "/api/v1/signup/verify": "verify",
}


@contextmanager
def signup_service(settings: Settings) -> Iterator[SignupService]:
    with contextmanager(get_auth_connection)(settings) as connection:
        yield SignupService(connection, settings)


def get_signup_service(
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> Iterator[SignupService]:
    with signup_service(settings) as service:
        yield service


class _SignupRoute(APIRoute):
    """Flag and rate limit run before the body is parsed, so every request is counted."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        kind = _KINDS.get(self.path)
        if kind is None:
            return handler

        async def guarded(request: Request) -> Response:
            settings = get_auth_settings()
            if not settings.signup_enabled:
                raise ProblemError(ErrorCode.NOT_FOUND)
            try:
                body = json.loads(await request.body())
            except ValueError:
                body = None
            email = body.get("email") if isinstance(body, dict) else None
            with signup_service(settings) as service:
                request.state.signup_silenced = service.throttle(
                    kind, throttle_client_value(request), email
                )
            return await handler(request)

        return guarded


_logger = logging.getLogger(__name__)


router = APIRouter(prefix="/api/v1/signup", tags=["signup"], route_class=_SignupRoute)


async def _accepted(started_at: float) -> Response:
    remaining = _SIGNUP_MIN_SECONDS - (time.perf_counter() - started_at)
    if remaining > 0:
        await asyncio.sleep(remaining)
    return Response(status_code=202)


@router.get("/config", response_model=SignupConfig)
@public_route
def signup_config(settings: Annotated[Settings, Depends(get_auth_settings)]) -> SignupConfig:
    if not settings.trial_enabled:
        return SignupConfig(enabled=settings.signup_enabled)
    with contextmanager(get_auth_connection)(settings) as connection:
        return SignupConfig(enabled=settings.signup_enabled, trial=offer(connection))


def require_trial_google(settings: Annotated[Settings, Depends(get_auth_settings)]) -> None:
    if not (settings.trial_enabled and settings.google_sign_in_enabled):
        raise ProblemError(ErrorCode.NOT_FOUND)


def _live_attempt(service: SignupService, request: Request) -> VerifiedTrial:
    attempt = service.google.verified_trial(request.cookies.get(_GOOGLE_COOKIE, ""))
    if attempt is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    return attempt


@router.get("/google", response_model=SignupGoogle, dependencies=[Depends(require_trial_google)])
@public_route
async def signup_google(
    request: Request,
    settings: Annotated[Settings, Depends(get_auth_settings)],
    service: Annotated[SignupService, Depends(get_signup_service)],
    throttle: Annotated[LoginThrottle, Depends(get_login_throttle)],
) -> SignupGoogle:
    """Who this browser's Google round trip says is signing up."""

    if throttle.check_client(throttle_client_value(request)):
        await throttle.jitter()
        raise ProblemError(
            ErrorCode.UNAUTHORIZED, headers={"Retry-After": str(settings.login_window_seconds)}
        )
    attempt = _live_attempt(service, request)
    return SignupGoogle(email=attempt.email, full_name=attempt.full_name)


@router.post("/google", status_code=204, dependencies=[Depends(require_trial_google)])
@public_route
async def complete_signup_google(
    body: SignupGoogleRequest,
    request: Request,
    settings: Annotated[Settings, Depends(get_auth_settings)],
    service: Annotated[SignupService, Depends(get_signup_service)],
    store: Annotated[SessionStore, Depends(get_session_store)],
    mfa: Annotated[MfaService, Depends(get_mfa_service)],
) -> Response:
    """Create the trial and sign its administrator in; the second step is still to enrol."""

    attempt = _live_attempt(service, request)
    if service.throttle("signup", throttle_client_value(request), attempt.email):
        raise ProblemError(
            ErrorCode.TOO_MANY_REQUESTS,
            headers={"Retry-After": str(settings.signup_rate_window_seconds)},
        )
    identity_id = await service.complete_google(request.cookies[_GOOGLE_COOKIE], body)
    try:
        response = _signed_in(
            request, identity_id, request_device(request), store, mfa, Response(status_code=204)
        )
    except Exception as error:
        # The trial is complete and Google opens it, so it stays. The class name only.
        _logger.warning("signup.google_sign_in_failed error=%s", type(error).__name__)
        # Rendered here: the error handler drops Set-Cookie from a raised problem.
        refused = ProblemError(
            ErrorCode.CONFLICT,
            detail="Your trial is ready. Sign in with Google to open it.",
            checks={"problem": "sign_in_again"},
        )
        return _without_google_cookie(await problem_exception_handler(request, refused))
    return _without_google_cookie(response)


@router.post("", status_code=202)
@public_route
async def request_signup(
    body: SignupRequest,
    request: Request,
    service: Annotated[SignupService, Depends(get_signup_service)],
) -> Response:
    """Answer identically whether or not the address is already registered."""

    started_at = time.perf_counter()
    if not request.state.signup_silenced:
        await service.request(body)
    return await _accepted(started_at)


@router.post("/resend", status_code=202)
@public_route
async def resend_signup(
    body: SignupResendRequest,
    service: Annotated[SignupService, Depends(get_signup_service)],
) -> Response:
    started_at = time.perf_counter()
    service.resend(body.email)
    return await _accepted(started_at)


@router.post("/verify", response_model=SignupVerified)
@public_route
async def verify_signup(
    body: SignupVerifyRequest,
    service: Annotated[SignupService, Depends(get_signup_service)],
) -> SignupVerified:
    await service.verify(body)
    return SignupVerified()
