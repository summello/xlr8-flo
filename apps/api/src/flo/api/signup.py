"""Thin HTTP adapter for self-serve signup (E18-S02)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute

from flo.api.auth import get_auth_connection, get_auth_settings
from flo.kernel.authz import public_route
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.session.client_address import throttle_client_value
from flo.modules.org.schemas import (
    SignupConfig,
    SignupRequest,
    SignupResendRequest,
    SignupVerified,
    SignupVerifyRequest,
)
from flo.modules.org.signup import Kind, SignupService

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


router = APIRouter(prefix="/api/v1/signup", tags=["signup"], route_class=_SignupRoute)


async def _accepted(started_at: float) -> Response:
    remaining = _SIGNUP_MIN_SECONDS - (time.perf_counter() - started_at)
    if remaining > 0:
        await asyncio.sleep(remaining)
    return Response(status_code=202)


@router.get("/config", response_model=SignupConfig)
@public_route
def signup_config(settings: Annotated[Settings, Depends(get_auth_settings)]) -> SignupConfig:
    return SignupConfig(enabled=settings.signup_enabled)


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
    await service.verify(body.token)
    return SignupVerified()
