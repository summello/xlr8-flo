"""Label group and tag definition routes (E16-S07). Back end only; no document-tag route yet."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Response

from flo.api.admin_users import organization_target
from flo.api.org import Connection
from flo.kernel.authz import GrantedScopes, require, require_granted
from flo.kernel.tenancy.context import current_scope
from flo.modules.customfields.schemas import (
    LabelGroupCreate,
    LabelGroupPatch,
    LabelGroupRead,
    LabelTagCreate,
    LabelTagPatch,
    LabelTagRead,
)
from flo.modules.customfields.service import LabelService
from flo.modules.identity.models import AuthorizationContext

router = APIRouter(prefix="/api/v1/label-groups", tags=["label-groups"])

ReadContext = Annotated[GrantedScopes, Depends(require_granted("master.read"))]
ManageContext = Annotated[
    AuthorizationContext, Depends(require("master.manage", organization_target))
]
IfMatch = Annotated[str | None, Header(alias="If-Match")]


def _etag[T: (LabelGroupRead, LabelTagRead)](response: Response, read: T) -> T:
    response.headers["ETag"] = f'"{read.version}"'
    return read


@router.get("", response_model=list[LabelGroupRead])
def list_label_groups(
    context: ReadContext,
    connection: Connection,
    document_type: str | None = None,
    include_retired: bool = False,
) -> list[LabelGroupRead]:
    # ponytail: unpaged; page when an org passes ~500 groups
    return LabelService(connection, current_scope(), context.user_id).list_groups(
        context, document_type, include_retired
    )


@router.get("/{id}", response_model=LabelGroupRead)
def get_label_group(
    id: UUID, context: ReadContext, connection: Connection, response: Response
) -> LabelGroupRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.get_group(id, context))


@router.post("", status_code=201, response_model=LabelGroupRead)
def create_label_group(
    body: LabelGroupCreate, context: ManageContext, connection: Connection, response: Response
) -> LabelGroupRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.create_group(body))


@router.patch("/{id}", response_model=LabelGroupRead)
def update_label_group(
    id: UUID,
    body: LabelGroupPatch,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> LabelGroupRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.update_group(id, body, if_match))


@router.post("/{id}/retire", response_model=LabelGroupRead)
def retire_label_group(
    id: UUID,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> LabelGroupRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.retire_group(id, if_match))


@router.post("/{id}/tags", status_code=201, response_model=LabelTagRead)
def create_label_tag(
    id: UUID,
    body: LabelTagCreate,
    context: ManageContext,
    connection: Connection,
    response: Response,
) -> LabelTagRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.create_tag(id, body))


@router.patch("/{id}/tags/{tag_id}", response_model=LabelTagRead)
def update_label_tag(
    id: UUID,
    tag_id: UUID,
    body: LabelTagPatch,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> LabelTagRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.update_tag(id, tag_id, body, if_match))


@router.post("/{id}/tags/{tag_id}/retire", response_model=LabelTagRead)
def retire_label_tag(
    id: UUID,
    tag_id: UUID,
    context: ManageContext,
    connection: Connection,
    response: Response,
    if_match: IfMatch = None,
) -> LabelTagRead:
    service = LabelService(connection, current_scope(), context.user_id)
    return _etag(response, service.retire_tag(id, tag_id, if_match))
