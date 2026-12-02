"""KPI definition and value read models."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from flo.modules.budget.service import Period

ScopeKind = Literal["organization", "unit", "project"]


class KpiDefinitionRead(BaseModel):
    code: str
    version: int
    name: str
    definition: str
    source: str
    calculation: str
    time_basis: dict[ScopeKind, list[Period]]
    currency_basis: str
    refresh: Literal["live"]
    audiences: list[Literal["executive", "operational"]]
    unit: Literal["money", "percent"]


class KpiScope(BaseModel):
    kind: ScopeKind
    id: UUID | None


class KpiRange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    start: date | None = Field(alias="from")
    end: date | None = Field(alias="to")


class KpiFx(BaseModel):
    from_currency: str
    rate: str
    effective_date: date
    source: str


class KpiValueRead(BaseModel):
    code: str
    version: int
    scope: KpiScope
    period: Period
    range: KpiRange | None
    as_of: date
    # Null only for an organization or unit with no budget rows and no base currency yet.
    currency: str | None
    value: str | None
    fx: list[KpiFx]
    refresh: Literal["live"]
    refreshed_at: datetime
