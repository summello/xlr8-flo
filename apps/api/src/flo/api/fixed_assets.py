"""Parse and authorize fixed-asset register operations."""

from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, Response

from flo.api.auth import get_auth_settings
from flo.api.org import Connection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes, require, require_granted
from flo.kernel.config import Settings
from flo.kernel.tenancy.context import current_scope
from flo.modules.assets.schemas import AssetCreate, AssetPage, AssetPatch, AssetRead
from flo.modules.assets.service import AssetService
from flo.modules.identity.models import AuthorizationContext, AuthorizationTarget, ScopeType
from flo.modules.org.service import OrgService

router = APIRouter(prefix="/api/v1/assets", tags=["assets"])


def _unit(unit_id: UUID) -> TargetProtocol:
    return cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, unit_id))


def create_target(body: AssetCreate, connection: Connection) -> TargetProtocol:
    # 404 for a foreign unit, before authorization
    return _unit(OrgService(connection, current_scope()).get_unit(body.unit_id).id)


def asset_target(id: UUID, connection: Connection) -> TargetProtocol:
    return _unit(AssetService(connection, current_scope()).unit_of(id))


CreateContext = Annotated[AuthorizationContext, Depends(require("asset.create", create_target))]
ReadContext = Annotated[AuthorizationContext, Depends(require("asset.view", asset_target))]
EditContext = Annotated[AuthorizationContext, Depends(require("asset.edit", asset_target))]
ListScopes = Annotated[GrantedScopes, Depends(require_granted("asset.view"))]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _etag(response: Response, asset: AssetRead) -> AssetRead:
    response.headers["ETag"] = f'"{asset.row_version}"'
    return asset


@router.post("", status_code=201, response_model=AssetRead)
def create_asset(
    body: AssetCreate,
    context: CreateContext,
    connection: Connection,
    response: Response,
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> AssetRead:
    return _etag(
        response, AssetService(connection, current_scope(), context.user_id, settings).create(body)
    )


@router.get("", response_model=AssetPage)
def list_assets(
    granted: ListScopes,
    connection: Connection,
    unit_id: UUID | None = None,
    status_code: str | None = None,
    category_code: str | None = None,
    project_id: UUID | None = None,
    location_id: UUID | None = None,
    custodian_id: UUID | None = None,
    q: str = "",
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 50,
) -> AssetPage:
    return AssetService(connection, current_scope(), granted.user_id).list(
        granted,
        unit_id=unit_id,
        status_code=status_code,
        category_code=category_code,
        project_id=project_id,
        location_id=location_id,
        custodian_id=custodian_id,
        q=q,
        cursor=cursor,
        page_size=page_size,
    )


@router.get("/{id}", response_model=AssetRead)
def get_asset(
    id: UUID, context: ReadContext, connection: Connection, response: Response
) -> AssetRead:
    return _etag(response, AssetService(connection, current_scope(), context.user_id).get(id))


@router.patch("/{id}", response_model=AssetRead)
def patch_asset(
    id: UUID,
    body: AssetPatch,
    context: EditContext,
    connection: Connection,
    response: Response,
    version: IfMatch = None,
) -> AssetRead:
    return _etag(
        response,
        AssetService(connection, current_scope(), context.user_id).update(id, body, version),
    )
