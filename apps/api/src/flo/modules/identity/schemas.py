"""Invitation wire contracts; bearer tokens are deliberately absent."""

import json
import re
from datetime import datetime
from typing import Any, Literal, Self
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from flo.modules.identity.models import ScopeType
from flo.modules.identity.onboarding import TourStep


class InvitationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    role_code: str = Field(min_length=1, max_length=100)
    scope_type: ScopeType
    scope_id: UUID | None = None


class InvitationRecord(BaseModel):
    id: UUID
    org_id: UUID
    email: str
    full_name: str | None
    role_code: str
    scope_type: ScopeType
    scope_id: UUID | None
    invited_by: UUID
    created_at: datetime
    sent_at: datetime
    expires_at: datetime
    resend_counter: int
    used_at: datetime | None
    used_by: UUID | None
    withdrawn_at: datetime | None
    withdrawn_by: UUID | None


class InvitationValid(BaseModel):
    state: Literal["valid"] = "valid"
    org_name: str
    tenant_label: str | None
    inviter_name: str
    inviter_title: str | None
    role_name: str
    access_words: str
    expires_at: datetime
    email: str
    full_name: str | None


class InvitationExpired(BaseModel):
    state: Literal["expired"] = "expired"
    lifetime_days: int


class InvitationAccept(BaseModel):
    model_config = ConfigDict(extra="forbid")
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    password: str | None = Field(default=None, min_length=1, max_length=256)
    accepted_terms: bool = False


class InvitationAccepted(BaseModel):
    next: Literal["enroll", "home"]


_LOCALE = re.compile(r"^[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?$")


class ProfileUpdate(BaseModel):
    """PATCH /me: absent = unchanged; null clears display_name, locale and time_zone;
    theme cannot be null ("system" is the reset value). At least one field is required."""

    model_config = ConfigDict(extra="forbid")
    display_name: str | None = None
    locale: str | None = None
    time_zone: str | None = None
    theme: Literal["light", "dark", "system"] = "system"
    onboarding_tour: Literal["dismissed", "completed"] = "dismissed"

    @model_validator(mode="after")
    def at_least_one(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("Send at least one profile field.")
        return self

    @field_validator("display_name")
    @classmethod
    def trimmed(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        if not 1 <= len(value) <= 200:
            raise ValueError("Use 1 to 200 characters, or clear the name.")
        return value

    @field_validator("locale")
    @classmethod
    def locale_tag(cls, value: str | None) -> str | None:
        if value is not None and (len(value) > 35 or not _LOCALE.match(value)):
            raise ValueError("Use a locale such as en-GB or de-DE.")
        return value

    @field_validator("time_zone")
    @classmethod
    def iana_zone(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                if value in ("", "local"):
                    raise ValueError
                ZoneInfo(value)
            except (ValueError, OSError, ZoneInfoNotFoundError):
                raise ValueError("Use an IANA time zone such as Europe/London.") from None
        return value

    @field_validator("theme", mode="before")
    @classmethod
    def theme_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Choose light, dark or system.")
        return value

    @field_validator("onboarding_tour", mode="before")
    @classmethod
    def tour_not_null(cls, value: object) -> object:
        if value is None:
            raise ValueError("Choose dismissed or completed.")
        return value

    def changes(self) -> dict[str, str | None]:
        return {name: getattr(self, name) for name in self.model_fields_set}


_VIEW_LIMIT = 50


class GridPreferences(BaseModel):
    """A grid's saved density and views; each view is stored as given beyond id and name."""

    model_config = ConfigDict(extra="forbid")
    density: Literal["comfortable", "compact"] = "comfortable"
    views: list[dict[str, Any]] = Field(default_factory=list, max_length=_VIEW_LIMIT)

    @field_validator("views")
    @classmethod
    def named_views(cls, views: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for view in views:
            if not isinstance(view.get("id"), str) or not isinstance(view.get("name"), str):
                raise ValueError("Each view needs a text id and name.")
        return views

    @model_validator(mode="after")
    def small_enough(self) -> Self:
        # the column check is octet_length(preferences::text): UTF-8 bytes, non-ASCII kept unescaped
        if len(json.dumps(self.model_dump(), ensure_ascii=False).encode()) > 65536:
            raise ValueError("Preferences are too large (64 KB limit).")
        return self


class GridPreferencesRead(BaseModel):
    grid_id: str
    preferences: GridPreferences
    stored: bool = True  # False: no row yet, `preferences` is the default document


class Profile(BaseModel):
    email: str
    display_name: str | None
    locale: str | None = None
    time_zone: str | None = None
    theme: Literal["light", "dark", "system"] = "system"
    onboarding_tour: Literal["pending", "dismissed", "completed"] = "pending"
    version: int


class OnboardingTour(BaseModel):
    steps: list[TourStep]
