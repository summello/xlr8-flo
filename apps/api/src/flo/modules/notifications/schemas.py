from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class NotificationRead(BaseModel):
    id: UUID
    event: str
    title: str
    reference: str | None
    link: str
    created_at: datetime
    read_at: datetime | None


class NotificationPage(BaseModel):
    items: list[NotificationRead]
    next_cursor: str | None
    unread_count: int


class MarkedRead(BaseModel):
    marked: int


class PreferenceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    in_app: bool
    email: bool


class PreferenceRead(BaseModel):
    event: str
    label: str
    category: str
    channels_offered: list[str]
    in_app: bool
    email: bool
    locked: bool


class PreferenceList(BaseModel):
    items: list[PreferenceRead]
