"""The operator console (E20-S06). Platform totals only; a tenant user sees 404, never 403."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any, cast

import psycopg
from fastapi import APIRouter, Depends, Request

from flo.api.auth import production_mfa_service_factory
from flo.kernel.authz import public_route
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.identity.mfa import MfaAccessRequirement
from flo.kernel.session import SessionRecord
from flo.modules.identity.service import identity_email
from flo.modules.ops.graduation import dashboard
from flo.modules.ops.schemas import GraduationRead
from flo.modules.org.mau import mau_report


def get_operator_settings() -> Settings:
    return Settings()


def _connect(settings: Settings) -> psycopg.Connection[tuple[object, ...]]:
    if settings.database_url is None:
        raise RuntimeError("DATABASE_URL is not configured")
    try:
        return psycopg.connect(settings.database_url.get_secret_value())
    except psycopg.Error:
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE) from None


def _mfa_enrolled(identity_id: IdentityId) -> bool:
    with production_mfa_service_factory()() as service:
        return service.access_requirement(identity_id) is MfaAccessRequirement.VERIFY


def require_operator(
    request: Request, settings: Annotated[Settings, Depends(get_operator_settings)]
) -> None:
    """The whole access rule (B1): signed in, MFA enrolled and verified, and an allow-listed email.

    Everything but "no session" answers 404, so the console's existence is not disclosed. A
    session that still owes MFA never reaches here: the MFA gate answers it on every path alike.
    """

    session = getattr(request.state, "session", None)
    if not isinstance(session, SessionRecord):
        raise ProblemError(ErrorCode.UNAUTHORIZED)
    allowed = {email.casefold() for email in settings.operator_emails.split()}
    # login stamps mfa_verified_at even when no factor is required, so enrolment is checked too
    if not allowed or session.mfa_verified_at is None or not _mfa_enrolled(session.identity_id):
        raise ProblemError(ErrorCode.NOT_FOUND)
    with _connect(settings) as connection:
        email = identity_email(cast(Any, connection), session.identity_id)
    if email is None or email.casefold() not in allowed:
        raise ProblemError(ErrorCode.NOT_FOUND)


router = APIRouter(tags=["operator"])


@router.get(
    "/api/v1/operator/graduation",
    response_model=GraduationRead,
    dependencies=[Depends(require_operator)],
)
@public_route
def read_graduation(
    settings: Annotated[Settings, Depends(get_operator_settings)],
) -> GraduationRead:
    """MAU, paying customers and the section 7 triggers, across all tenants."""

    with _connect(settings) as connection:
        total = mau_report(connection, now=datetime.now(UTC)).total
        return dashboard(connection, mau_total=total)
