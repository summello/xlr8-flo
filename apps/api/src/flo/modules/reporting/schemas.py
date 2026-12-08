"""KPI definition and value read models."""

from datetime import date, datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from flo.modules.budget.service import Period, SummaryCurrency

ScopeKind = Literal["organization", "unit", "project", "mine"]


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


SummaryName = Literal["ledger_day"]


class SummaryStatus(BaseModel):
    """As-of time and refresh state; every figure read from a summary carries it (RPT-014)."""

    summary: SummaryName
    status: Literal["never", "current", "stale"]
    as_of: datetime | None  # null only when status == "never"
    refreshed_at: datetime | None
    last_attempt_at: datetime | None
    last_attempt: Literal["ok", "failed"] | None


class LedgerDayCurrency(BaseModel):
    currency: str
    allocated: str
    reserved: str
    committed: str
    actual: str


class LedgerDayTotals(BaseModel):
    totals: list[LedgerDayCurrency]
    status: SummaryStatus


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


TimeGrain = Literal["year", "quarter", "fiscal_period", "month", "week", "range"]


class TimeBucket(BaseModel):
    starts_on: date | None  # inclusive, clipped to the window; null only for life, grain range
    ends_on: date  # inclusive, clipped to the window
    fiscal_year: int | None  # year, quarter, fiscal_period grains
    number: int | None  # quarter 1-4, fiscal period 1-12, calendar month 1-12, ISO week 1-53
    allocated: str
    reserved: str
    committed: str
    actual: str
    available: str


class TimeSeriesRead(BaseModel):
    scope: KpiScope
    grain: TimeGrain
    period: Period
    range: KpiRange  # the resolved window (from null for life)
    as_of: date
    # Project currency, or base; null only when base is unset and nothing is visible.
    currency: str | None
    buckets: list[TimeBucket]  # every bucket of the window in date order; [] when never refreshed
    fx: list[KpiFx]
    summary: SummaryStatus


class DrillUnit(BaseModel):
    id: UUID
    parent_id: UUID | None
    code: str
    name: str
    kind: Literal["bu", "ou"]
    active: bool
    totals: list[SummaryCurrency]  # this unit's own projects, visible tree, by currency


class DrillProject(BaseModel):
    id: UUID
    number: str
    name: str
    status: str
    totals: list[SummaryCurrency]  # the project and its visible sub-tree


class DrillOrganization(BaseModel):
    totals: list[SummaryCurrency]  # the sum of every row's totals, across all pages
    rows: list[DrillUnit]
    next_cursor: str | None
    refresh: Literal["live"]
    refreshed_at: datetime


class DrillUnitNode(BaseModel):
    unit: DrillUnit  # unit.totals is the sum of rows' totals across all pages
    units: list[DrillUnit]  # direct child units; not counted in unit.totals
    rows: list[DrillProject]
    next_cursor: str | None
    refresh: Literal["live"]
    refreshed_at: datetime


class DrillProjectNode(BaseModel):
    project: DrillProject  # project.totals is own plus rows' totals
    own: list[SummaryCurrency]
    rows: list[DrillProject]
    next_cursor: str | None
    refresh: Literal["live"]
    refreshed_at: datetime


DocumentSource = Literal["requisition", "purchase_order", "manual", "transfer", "import", "system"]


class DrillDocument(BaseModel):
    source_type: DocumentSource
    document_id: UUID | None  # null: not a document, or one the caller may not view
    number: str | None
    currency: str
    allocated: str
    reserved: str
    committed: str
    actual: str


class DrillDocumentPage(BaseModel):
    project_id: UUID
    rows: list[DrillDocument]
    next_cursor: str | None
    refresh: Literal["live"]
    refreshed_at: datetime


class ReportExportView(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    grain: Literal["year", "quarter", "fiscal_period", "month", "week"]
    period: Literal["mtd", "qtd", "ytd", "fiscal_year", "range"]
    start: date | None = Field(default=None, alias="from")
    end: date | None = Field(default=None, alias="to")


class ReportExportProgress(BaseModel):
    current: int
    total: int
    message: str


class ReportExportRead(BaseModel):
    """A background export as its requester sees it; never the storage key or job (D-60)."""

    id: UUID
    format: Literal["html", "pdf", "xlsx"]
    target: KpiScope
    request: ReportExportView
    status: Literal["queued", "running", "done", "failed", "cancelled", "expired"]
    progress: ReportExportProgress | None
    file_name: str | None
    size_bytes: int | None
    rows: int | None
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None
