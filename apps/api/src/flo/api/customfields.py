"""Custom field definition routes (E16-S01). Back end only; the admin screen is a GAP."""

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from flo.api.admin_users import organization_target
from flo.api.org import Connection
from flo.kernel.authz import GrantedScopes, require, require_granted
from flo.kernel.tenancy.context import current_scope
from flo.modules.customfields.schemas import (
    FieldDefinitionCreate,
    FieldDefinitionPatch,
    FieldDefinitionRead,
)
from flo.modules.customfields.service import CustomFieldService
from flo.modules.identity.models import AuthorizationContext

router = APIRouter(prefix="/api/v1/custom-fields", tags=["custom-fields"])

ReadContext = Annotated[GrantedScopes, Depends(require_granted("master.read"))]
ManageContext = Annotated[
    AuthorizationContext, Depends(require("master.manage", organization_target))
]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _etag(response: Response, definition: FieldDefinitionRead) -> FieldDefinitionRead:
    response.headers["ETag"] = f'"{definition.version}"'
    return definition


@router.get("", response_model=list[FieldDefinitionRead])
def list_definitions(
    context: ReadContext,
    connection: Connection,
    document_type: str | None = None,
    include_retired: bool = False,
    on: date | None = None,
) -> list[FieldDefinitionRead]:
    # ponytail: unpaged; page when an org passes ~500 definitions
    return CustomFieldService(connection, current_scope(), context.user_id).list(
        context, document_type, include_retired, on
    )


@router.get("/{id}", response_model=FieldDefinitionRead)
def get_one(
    id: UUID, context: ReadContext, connection: Connection, response: Response
) -> FieldDefinitionRead:
    return _etag(
        response,
        CustomFieldService(connection, current_scope(), context.user_id).get(id, context),
    )


@router.post("", status_code=201, response_model=FieldDefinitionRead)
def create(
    body: FieldDefinitionCreate, context: ManageContext, connection: Connection, response: Response
) -> FieldDefinitionRead:
    return _etag(
        response, CustomFieldService(connection, current_scope(), context.user_id).create(body)
    )


@router.patch("/{id}", response_model=FieldDefinitionRead)
def patch(
    id: UUID,
    body: FieldDefinitionPatch,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> FieldDefinitionRead:
    return _etag(
        response,
        CustomFieldService(connection, current_scope(), context.user_id).update(id, body, if_match),
    )


@router.post("/{id}/retire", response_model=FieldDefinitionRead)
def retire(
    id: UUID,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> FieldDefinitionRead:
    return _etag(
        response,
        CustomFieldService(connection, current_scope(), context.user_id).retire(id, if_match),
    )
