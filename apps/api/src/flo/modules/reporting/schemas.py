"""KPI definition and value read models."""

from datetime import date, datetime
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from flo.modules.budget.service import Period, SummaryCurrency
from flo.modules.customfields.schemas import TagSwatch
from flo.modules.customfields.service import ReportDimensionRead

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


class BreakdownRow(BaseModel):
    tag_id: UUID | None  # null: the "(No value)" row (D-65)
    name: str
    retired: bool
    swatch: TagSwatch | None  # null: the "(No value)" row
    trees: int  # top-level projects counted in this row
    totals: list[SummaryCurrency]


class BreakdownRead(BaseModel):
    """No total field: rows may overlap (D-64)."""

    group: ReportDimensionRead
    scope: KpiScope
    overlapping: bool
    rows: list[BreakdownRow]
    refreshed_at: datetime
    refresh: Literal["live"]


ViewGrain = Literal["year", "quarter", "fiscal_period", "month", "week"]  # TimeGrain minus "range"
ViewPeriod = Literal["mtd", "qtd", "ytd", "fiscal_year", "range"]  # budget Period minus "life"


class SharedViewWrite(BaseModel):
    """POST and PUT body: the full definition both times. A pointer to a report, never figures."""

    model_config = ConfigDict(extra="forbid")
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
    unit_id: UUID | None = None
    project_id: UUID | None = None
    grain: ViewGrain
    period: ViewPeriod
    from_date: date | None = None
    to_date: date | None = None
    tag_ids: Annotated[list[UUID], Field(max_length=10)] = []
    no_value_ids: Annotated[list[UUID], Field(max_length=5)] = []

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        # Sorted and unique: stable audit diffs and equality.
        self.tag_ids = sorted(set(self.tag_ids))
        self.no_value_ids = sorted(set(self.no_value_ids))
        if self.project_id is not None and (self.tag_ids or self.no_value_ids):
            raise ValueError("Tag filters apply to organisation and unit views.")
        if self.unit_id is not None and self.project_id is not None:
            raise ValueError("Choose a unit or a project, not both.")
        if self.period == "range":
            if self.from_date is None or self.to_date is None or self.from_date > self.to_date:
                raise ValueError("A range needs from_date on or before to_date.")
        elif self.from_date is not None or self.to_date is not None:
            raise ValueError("Only a range takes dates.")
        return self


class SharedViewRead(BaseModel):
    id: UUID
    name: str
    unit_id: UUID | None
    project_id: UUID | None
    grain: ViewGrain
    period: ViewPeriod
    from_date: date | None
    to_date: date | None
    tag_ids: list[UUID]
    no_value_ids: list[UUID]
    status: Literal["published", "retired"]
    version: int


class SharedViewList(BaseModel):
    views: list[SharedViewRead]
    can_publish: bool  # shapes the page only; every write is re-authorized (USR-005)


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
