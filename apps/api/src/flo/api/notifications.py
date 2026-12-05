"""Thin notification routes: every route reads or changes only the caller's own rows."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from flo.api.org import Connection
from flo.kernel.authz import require_member
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import current_scope
from flo.modules.notifications import service
from flo.modules.notifications.schemas import (
    MarkedRead,
    NotificationPage,
    NotificationRead,
    PreferenceList,
    PreferenceRead,
    PreferenceWrite,
)

router = APIRouter(prefix="/api/v1", tags=["notifications"])
Member = Annotated[IdentityId, Depends(require_member())]


@router.get("/notifications", response_model=NotificationPage)
def list_route(
    user: Member,
    connection: Connection,
    unread: bool = False,
    cursor: str | None = None,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
) -> NotificationPage:
    return service.list_notifications(
        connection, current_scope(), user, unread=unread, cursor=cursor, page_size=page_size
    )


@router.post("/notifications/read-all", response_model=MarkedRead)
def read_all_route(user: Member, connection: Connection) -> MarkedRead:
    return service.mark_all_read(connection, current_scope(), user)


@router.post("/notifications/{id}/read", response_model=NotificationRead)
def read_route(id: UUID, user: Member, connection: Connection) -> NotificationRead:
    return service.mark_read(connection, current_scope(), user, id)


@router.get("/me/notification-preferences", response_model=PreferenceList)
def preferences_route(user: Member, connection: Connection) -> PreferenceList:
    return service.list_preferences(connection, current_scope(), user)


@router.put("/me/notification-preferences/{event}", response_model=PreferenceRead)
def set_preference_route(
    event: str, body: PreferenceWrite, user: Member, connection: Connection
) -> PreferenceRead:
    return service.set_preference(
        connection, current_scope(), user, event, in_app=body.in_app, email=body.email
    )
