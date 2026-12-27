"""Thin HTTP adapter for AI assistant connections (E30-S14).

`/token` and `/revoke` answer RFC 6749 JSON errors, not problem documents: OAuth clients read
those, and it is the one exception to the problem format here.
"""

import asyncio
from collections.abc import AsyncIterator
from datetime import datetime, timedelta
from typing import Annotated, cast
from urllib.parse import parse_qs
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from flo.api.admin_users import organization_target
from flo.api.auth import current_session, get_auth_connection
from flo.api.tenant_export import with_second_step
from flo.kernel.authz import public_route, require
from flo.kernel.client_metadata import HttpsClientMetadata
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.ports.client_metadata import ClientMetadata
from flo.kernel.session import assistants
from flo.kernel.session.client_address import throttle_client_value
from flo.kernel.session.stepup import requires_recent_auth
from flo.kernel.session.store import SessionRecord
from flo.kernel.tenancy.context import Scope, use_scope
from flo.kernel.throttle import (
    ASSISTANT_CONSENT,
    ASSISTANT_REFUSED,
    ASSISTANT_TOKEN,
    per_identity,
    refuse,
)
from flo.modules.identity.models import AuthorizationContext
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    is_organization_administrator,
)

_NO_STORE = {"Cache-Control": "no-store"}
_CHALLENGE = (
    f'Bearer resource_metadata="{assistants.ISSUER}{assistants.RESOURCE_METADATA_PATH}", '
    f'scope="{assistants.SCOPE}"'
)
_clients = HttpsClientMetadata()


def product_switch() -> None:
    """Off for the whole product: none of this exists (P1)."""
    if not Settings().ai_assistants_enabled:
        raise ProblemError(ErrorCode.NOT_FOUND)


def get_client_metadata() -> ClientMetadata:
    return _clients


router = APIRouter(dependencies=[Depends(product_switch)])
Connection = Annotated[psycopg.Connection[tuple[object, ...]], Depends(get_auth_connection)]
Clients = Annotated[ClientMetadata, Depends(get_client_metadata)]
CONSENT_THROTTLE = [Depends(per_identity(ASSISTANT_CONSENT))]


def member(session: Annotated[SessionRecord, Depends(current_session)]) -> SessionRecord:
    if session.org_id is None:
        raise ProblemError(ErrorCode.FORBIDDEN, detail="Select an organization first.")
    return session


Member = Annotated[SessionRecord, Depends(member)]


def _org(session: SessionRecord) -> UUID:
    return cast(UUID, session.org_id)


# -- discovery ----------------------------------------------------------------------------------


@router.get("/.well-known/oauth-authorization-server", include_in_schema=False)
@public_route
def server_metadata() -> dict[str, object]:
    issuer = assistants.ISSUER
    return {
        "issuer": issuer,
        "authorization_endpoint": f"{issuer}/connect-assistant",
        "token_endpoint": f"{issuer}/api/v1/oauth/token",
        "revocation_endpoint": f"{issuer}/api/v1/oauth/revoke",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
        "scopes_supported": [assistants.SCOPE],
        "client_id_metadata_document_supported": True,
        "authorization_response_iss_parameter_supported": True,
    }


@router.get(assistants.RESOURCE_METADATA_PATH, include_in_schema=False)
@public_route
def resource_metadata() -> dict[str, object]:
    return {
        "resource": assistants.RESOURCE,
        "authorization_servers": [assistants.ISSUER],
        "scopes_supported": [assistants.SCOPE],
        "bearer_methods_supported": ["header"],
    }


# -- consent ------------------------------------------------------------------------------------


class AuthorizationQuery(BaseModel):
    """The consent page's own query string, as it arrived."""

    model_config = ConfigDict(extra="forbid")

    query: str = Field(max_length=8192)


class AuthorizationConsent(AuthorizationQuery):
    """`expected_organization_id` is the one the page showed. It is only compared: the
    organization itself always comes from the session."""

    expected_organization_id: UUID


class AuthorizationPreview(BaseModel):
    client_name: str
    client_host: str
    redirect_host: str
    loopback: bool
    organization_id: UUID
    organization_name: str
    cancel_to: str


class AuthorizationAnswer(BaseModel):
    redirect_to: str


@router.post(
    "/api/v1/oauth/request", response_model=AuthorizationPreview, dependencies=CONSENT_THROTTLE
)
@public_route
async def authorization_request(
    body: AuthorizationQuery,
    session: Member,
    connection: Connection,
    clients: Clients,
    response: Response,
) -> AuthorizationPreview:
    """Writes nothing; a POST so that `state` and the challenge stay out of the access log."""
    name = assistants.switched_on(connection, _org(session))
    checked = await asyncio.to_thread(assistants.check_request, body.query, clients)
    response.headers.update(_NO_STORE)
    return AuthorizationPreview(
        client_name=checked.client_name,
        client_host=checked.client_host,
        redirect_host=checked.redirect_host,
        loopback=checked.loopback,
        organization_id=_org(session),
        organization_name=name,
        cancel_to=checked.answer(error="access_denied"),
    )


@router.post(
    "/api/v1/oauth/consent", response_model=AuthorizationAnswer, dependencies=CONSENT_THROTTLE
)
@public_route
@requires_recent_auth(max_age=timedelta(minutes=15))
async def authorization_consent(
    request: Request,
    body: AuthorizationConsent,
    session: Member,
    connection: Connection,
    clients: Clients,
    response: Response,
) -> AuthorizationAnswer:
    if body.expected_organization_id != _org(session):
        # Another tab switched organization after the page named this one.
        raise ProblemError(
            ErrorCode.CONFLICT,
            detail="Your organization changed. Nothing was connected.",
            checks={"problem": "organization_changed"},
            headers=_NO_STORE,
        )
    assistants.switched_on(connection, _org(session))
    checked = await asyncio.to_thread(assistants.check_request, body.query, clients)
    response.headers.update(_NO_STORE)
    return AuthorizationAnswer(
        redirect_to=assistants.consent(
            connection, session.id, _org(session), session.identity_id, checked
        )
    )


# -- tokens -------------------------------------------------------------------------------------


def _token_error(
    error: str, description: str | None = None, status: int = 400, **headers: str
) -> JSONResponse:
    content = {"error": error}
    if description is not None:
        content["error_description"] = description
    return JSONResponse(content, status_code=status, headers=_NO_STORE | headers)


def _throttled(request: Request) -> JSONResponse | None:
    wait = ASSISTANT_TOKEN.check(throttle_client_value(request))
    if wait is None:
        return None
    return _token_error("temporarily_unavailable", status=429, **{"Retry-After": str(wait)})


async def _form(request: Request, *required: str) -> dict[str, str]:
    """A form body in which no field is repeated and every `required` one is present."""
    try:
        values = parse_qs(
            (await request.body()).decode("ascii"), keep_blank_values=True, max_num_fields=20
        )
    except ValueError:
        raise assistants.TokenError("invalid_request") from None
    # No field of ours holds a control character, and Postgres refuses to compare a NUL.
    if any(len(found) != 1 or not found[0].isprintable() for found in values.values()):
        raise assistants.TokenError("invalid_request")
    form = {name: found[0] for name, found in values.items()}
    if any(not form.get(name) for name in required):
        raise assistants.TokenError("invalid_request")
    return form


@router.post("/api/v1/oauth/token")
@public_route
async def token(request: Request, connection: Connection) -> JSONResponse:
    if (refused := _throttled(request)) is not None:
        return refused
    try:
        form = await _form(request, "grant_type", "client_id")
        grant = form["grant_type"]
        if grant == "authorization_code":
            form = await _form(request, "code", "redirect_uri", "code_verifier", "resource")
        elif grant == "refresh_token":
            form = await _form(request, "refresh_token", "resource")
        else:
            raise assistants.TokenError("unsupported_grant_type")
        if form["resource"] != assistants.RESOURCE:
            raise assistants.TokenError("invalid_target")
        if form.get("scope", assistants.SCOPE) != assistants.SCOPE:
            raise assistants.TokenError("invalid_scope")
        client_id = form.get("client_id", "")
        if grant == "authorization_code":
            issued = assistants.exchange_code(
                connection, form["code"], client_id, form["redirect_uri"], form["code_verifier"]
            )
        else:
            issued = assistants.refresh(connection, form["refresh_token"], client_id)
    except assistants.TokenError as error:
        return _token_error(error.error, error.description)
    return JSONResponse(
        {
            "access_token": issued.access_token,
            "token_type": "Bearer",
            "expires_in": int(assistants.ACCESS_TTL.total_seconds()),
            "refresh_token": issued.refresh_token,
            "scope": assistants.SCOPE,
        },
        headers=_NO_STORE,
    )


@router.post("/api/v1/oauth/revoke")
@public_route
async def revoke(request: Request, connection: Connection) -> JSONResponse:
    if (refused := _throttled(request)) is not None:
        return refused
    try:
        form = await _form(request, "token", "client_id")
    except assistants.TokenError as error:
        return _token_error(error.error)
    assistants.revoke_token(connection, form["token"], form["client_id"])
    return JSONResponse({}, headers=_NO_STORE)


async def assistant_connection(
    request: Request, connection: Connection
) -> AsyncIterator[assistants.AssistantAccess]:
    """The bearer token's connection, with its tenant set; for E30-S15's endpoint (P8)."""
    product_switch()
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    access = (
        assistants.live_access(connection, value.strip()) if scheme.lower() == "bearer" else None
    )
    if access is None:
        refuse(ASSISTANT_REFUSED, throttle_client_value(request))  # 429 past 60 a minute
        raise ProblemError(ErrorCode.UNAUTHORIZED, headers={"WWW-Authenticate": _CHALLENGE})
    with use_scope(Scope(access.org_id)):
        yield access


# -- disconnect and the organization's switch ----------------------------------------------------


class AssistantRead(BaseModel):
    id: UUID
    client_name: str
    client_host: str
    created_at: datetime
    last_used_at: datetime | None


class OrganizationAssistantRead(AssistantRead):
    person: str


class OwnAssistants(BaseModel):
    enabled: bool
    can_manage: bool
    connections: list[AssistantRead]


class OrganizationAssistants(BaseModel):
    enabled: bool
    connections: list[OrganizationAssistantRead]


class AssistantSwitch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool


Administrator = Annotated[
    AuthorizationContext, Depends(require("organization.admin", organization_target))
]
SwitchContext = Annotated[AuthorizationContext, Depends(with_second_step)]


@router.get("/api/v1/auth/assistants", response_model=OwnAssistants)
@public_route
def own_assistants(session: Member, connection: Connection) -> OwnAssistants:
    org_id = _org(session)
    return OwnAssistants.model_validate(
        {
            "enabled": assistants.is_switched_on(connection, org_id),
            "can_manage": is_organization_administrator(
                cast(IdentityAuthorizationConnection, connection), org_id, session.identity_id
            ),
            "connections": assistants.list_connections(connection, org_id, session.identity_id),
        }
    )


@router.delete("/api/v1/auth/assistants/{id}", status_code=204)
@public_route
def disconnect_own_assistant(id: UUID, session: Member, connection: Connection) -> Response:
    assistants.disconnect(connection, _org(session), id, session.identity_id, own_only=True)
    return Response(status_code=204)


@router.get("/api/v1/organization/ai-assistants", response_model=OrganizationAssistants)
def organization_assistants(
    context: Administrator, session: Member, connection: Connection
) -> OrganizationAssistants:
    org_id = _org(session)
    return OrganizationAssistants.model_validate(
        {
            "enabled": assistants.is_switched_on(connection, org_id),
            "connections": assistants.list_connections(connection, org_id),
        }
    )


@router.put("/api/v1/organization/ai-assistants", response_model=AssistantSwitch)
@requires_recent_auth(max_age=timedelta(minutes=15))
async def switch_assistants(
    request: Request,
    body: AssistantSwitch,
    context: SwitchContext,
    session: Member,
    connection: Connection,
) -> AssistantSwitch:
    assistants.set_switch(connection, _org(session), context.user_id, body.enabled)
    return body


@router.delete("/api/v1/organization/ai-assistants/{id}", status_code=204)
def disconnect_assistant(
    id: UUID, context: Administrator, session: Member, connection: Connection
) -> Response:
    assistants.disconnect(connection, _org(session), id, context.user_id, own_only=False)
    return Response(status_code=204)
