"""Thin document collaboration routes with record concealment before dynamic permissions."""

import asyncio
import io
from typing import Annotated
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.responses import StreamingResponse

from flo.api.auth import get_auth_settings
from flo.api.org import Connection
from flo.kernel.adapters.malwarebazaar import create_hash_lookup
from flo.kernel.authz import AuthorizationContext, AuthorizationTarget, require, require_member
from flo.kernel.config import Settings
from flo.kernel.multipart import read_multipart
from flo.kernel.ports.scan import HashReputation
from flo.kernel.ports.storage import Storage
from flo.kernel.storage import create_storage
from flo.kernel.tenancy.context import current_scope
from flo.kernel.throttle import UPLOADS, per_identity
from flo.modules.collaboration.scan_rules import MAX_FILE_BYTES
from flo.modules.collaboration.schemas import (
    AttachmentRead,
    NoteCreate,
    NotePatch,
    NoteRead,
    NoteRevisionRead,
    SubscriptionRead,
)
from flo.modules.collaboration.service import CollaborationService
from flo.modules.customfields.service import (
    DocumentTagOptions,
    DocumentTagRead,
    DocumentTagsWrite,
)

router = APIRouter(prefix="/api/v1", tags=["collaboration"])


def get_collaboration_storage(settings: Annotated[Settings, Depends(get_auth_settings)]) -> Storage:
    return create_storage(settings)


StoragePort = Annotated[Storage, Depends(get_collaboration_storage)]


def get_hash_lookup(
    settings: Annotated[Settings, Depends(get_auth_settings)],
) -> HashReputation | None:
    return create_hash_lookup(settings)


HashLookup = Annotated[HashReputation | None, Depends(get_hash_lookup)]


def document_target(
    document_type: str, document_id: UUID, connection: Connection
) -> AuthorizationTarget:
    return CollaborationService(connection, current_scope()).document_target(
        document_type, document_id
    )


def note_target(id: UUID, connection: Connection) -> AuthorizationTarget:
    service = CollaborationService(connection, current_scope())
    return service.document_target(*service.linked_document("note", id))


def attachment_target(id: UUID, connection: Connection) -> AuthorizationTarget:
    service = CollaborationService(connection, current_scope())
    return service.document_target(*service.linked_document("attachment", id))


DocumentContext = Annotated[AuthorizationContext, Depends(require("record.read", document_target))]
NoteContext = Annotated[AuthorizationContext, Depends(require("record.read", note_target))]
AttachmentContext = Annotated[
    AuthorizationContext, Depends(require("record.read", attachment_target))
]


def service(
    connection: Connection,
    request: Request,
    storage: Storage | None = None,
    reputation: HashReputation | None = None,
) -> CollaborationService:
    return CollaborationService(
        connection,
        current_scope(),
        request.state.session.identity_id,
        storage,
        reputation=reputation,
    )


@router.get("/documents/{document_type}/{document_id}/notes", response_model=list[NoteRead])
def notes(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> list[NoteRead]:
    return service(connection, request).notes(request, document_type, document_id)


@router.post(
    "/documents/{document_type}/{document_id}/notes", status_code=201, response_model=NoteRead
)
def add_note(
    document_type: str,
    document_id: UUID,
    body: NoteCreate,
    context: DocumentContext,
    connection: Connection,
    request: Request,
    response: Response,
) -> NoteRead:
    row = service(connection, request).add_note(request, document_type, document_id, body)
    response.headers["ETag"] = f'"{row.version}"'
    return row


@router.patch("/notes/{id}", response_model=NoteRead)
def edit_note(
    id: UUID,
    body: NotePatch,
    context: NoteContext,
    connection: Connection,
    request: Request,
    response: Response,
    version: Annotated[str | None, Header(alias="If-Match")] = None,
) -> NoteRead:
    row = service(connection, request).edit_note(request, id, body, version)
    response.headers["ETag"] = f'"{row.version}"'
    return row


@router.get("/notes/{id}/revisions", response_model=list[NoteRevisionRead])
def revisions(
    id: UUID, context: NoteContext, connection: Connection, request: Request
) -> list[NoteRevisionRead]:
    return service(connection, request).revisions(request, id)


@router.get(
    "/documents/{document_type}/{document_id}/subscription", response_model=SubscriptionRead
)
def subscription(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> SubscriptionRead:
    return service(connection, request).subscription(request, document_type, document_id)


@router.put(
    "/documents/{document_type}/{document_id}/subscription", response_model=SubscriptionRead
)
def follow(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> SubscriptionRead:
    return service(connection, request).subscription(
        request, document_type, document_id, follow=True
    )


@router.delete(
    "/documents/{document_type}/{document_id}/subscription",
    status_code=204,
    dependencies=[Depends(require_member())],
)
def unfollow(
    document_type: str, document_id: UUID, connection: Connection, request: Request
) -> Response:
    service(connection, request).unsubscribe(document_type, document_id)
    return Response(status_code=204)


@router.get(
    "/documents/{document_type}/{document_id}/attachments", response_model=list[AttachmentRead]
)
def attachments(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> list[AttachmentRead]:
    return service(connection, request).attachments(request, document_type, document_id)


UPLOAD_SCHEMA = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {"file": {"type": "string", "format": "binary"}},
                }
            }
        },
    }
}


@router.post(
    "/documents/{document_type}/{document_id}/attachments",
    status_code=201,
    dependencies=[Depends(per_identity(UPLOADS))],
    response_model=AttachmentRead,
    openapi_extra=UPLOAD_SCHEMA,
)
async def upload(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
    storage: StoragePort,
    reputation: HashLookup,
) -> AttachmentRead:
    svc = service(connection, request, storage, reputation)
    svc.authorize(request, document_type, document_id, write=True)
    file = await read_multipart(
        request, text_fields={}, required=frozenset(), max_file_bytes=MAX_FILE_BYTES
    )
    # Off the loop: the plan lock may wait for a request whose commit needs the loop.
    return await asyncio.to_thread(svc.upload, request, document_type, document_id, file)


@router.post(
    "/attachments/{id}/versions",
    status_code=201,
    dependencies=[Depends(per_identity(UPLOADS))],
    response_model=AttachmentRead,
    openapi_extra=UPLOAD_SCHEMA,
)
async def upload_version(
    id: UUID,
    context: AttachmentContext,
    connection: Connection,
    request: Request,
    storage: StoragePort,
    reputation: HashLookup,
) -> AttachmentRead:
    svc = service(connection, request, storage, reputation)
    svc.authorize(request, *svc.linked_document("attachment", id), write=True)
    file = await read_multipart(
        request, text_fields={}, required=frozenset(), max_file_bytes=MAX_FILE_BYTES
    )
    return await asyncio.to_thread(svc.upload_version, request, id, file)


@router.get("/attachments/{id}/content")
def content(
    id: UUID,
    context: AttachmentContext,
    connection: Connection,
    request: Request,
    storage: StoragePort,
    version: int | None = None,
) -> StreamingResponse:
    row, data = service(connection, request, storage).content(request, id, version)
    return StreamingResponse(
        io.BytesIO(data),
        media_type=row.media_type,
        headers={
            "Content-Disposition": "attachment; filename*=UTF-8''"
            + quote(row.display_name, safe=""),
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "sandbox",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete("/attachments/{id}", status_code=204)
def delete(
    id: UUID, context: AttachmentContext, connection: Connection, request: Request
) -> Response:
    service(connection, request).delete(request, id)
    return Response(status_code=204)


@router.get("/documents/{document_type}/{document_id}/tags", response_model=list[DocumentTagRead])
def document_tags(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> list[DocumentTagRead]:
    return service(connection, request).tags(request, document_type, document_id)


@router.put("/documents/{document_type}/{document_id}/tags", response_model=list[DocumentTagRead])
def set_document_tags(
    document_type: str,
    document_id: UUID,
    body: DocumentTagsWrite,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> list[DocumentTagRead]:
    return service(connection, request).set_tags(request, document_type, document_id, body)


@router.get(
    "/documents/{document_type}/{document_id}/tags/options", response_model=DocumentTagOptions
)
def document_tag_options(
    document_type: str,
    document_id: UUID,
    context: DocumentContext,
    connection: Connection,
    request: Request,
) -> DocumentTagOptions:
    return service(connection, request).tag_options(request, document_type, document_id)
