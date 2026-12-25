"""Wire shapes of the Bin (E30-S03)."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

BinType = Literal["requisition", "project", "workflow_version"]


class BinItem(BaseModel):
    type: BinType
    id: UUID  # for a workflow, the definition
    workflow_version: int | None
    number: str | None
    title: str
    deleted_by: UUID | None
    deleted_by_name: str | None
    deleted_at: datetime | None
    lock_version: int


class BinPage(BaseModel):
    rows: list[BinItem]
    next_cursor: str | None


class BinRestore(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workflow_version: int | None = Field(default=None, ge=1, le=2_147_483_647)


class BinRestored(BaseModel):
    type: BinType
    id: UUID
    workflow_version: int | None
    workflow_retired: bool
