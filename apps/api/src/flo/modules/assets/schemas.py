"""Warehouse request and response contracts."""

import re
from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

CODE = re.compile(r"^[A-Z0-9][A-Z0-9_-]{0,29}$")


def _code(value: str) -> str:
    value = value.strip().upper()
    if not CODE.match(value):
        raise ValueError("Use 1 to 30 letters, digits, dashes or underscores, starting with one.")
    return value


Code = Annotated[str, AfterValidator(_code)]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class LocationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: Code
    name: Name


class LocationPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    active: bool | None = None


class WarehouseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: UUID
    code: Code
    name: Name
    custodian_ids: list[UUID] = Field(default_factory=list, max_length=20)
    category_codes: list[str] = Field(default_factory=list, max_length=100)
    locations: list[LocationCreate] = Field(default_factory=list, max_length=200)


class WarehousePatch(BaseModel):
    """`unit_id` and `code` are immutable: extra="forbid" answers 422 naming the field."""

    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    active: bool | None = None
    custodian_ids: list[UUID] | None = Field(default=None, max_length=20)
    category_codes: list[str] | None = Field(default=None, max_length=100)


class CustodianRead(BaseModel):
    user_id: UUID
    email: str
    name: str | None


class LocationRead(BaseModel):
    id: UUID
    code: str
    name: str
    active: bool


class WarehouseRead(BaseModel):
    id: UUID
    unit_id: UUID
    unit_code: str
    code: str
    name: str
    active: bool
    row_version: int
    custodians: list[CustodianRead]
    category_codes: list[str]
    locations: list[LocationRead]
    created_at: datetime
    updated_at: datetime


class WarehousePage(BaseModel):
    total: int
    rows: list[WarehouseRead]
    next_cursor: str | None
