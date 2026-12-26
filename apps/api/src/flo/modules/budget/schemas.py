"""Internal balance read contract."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from flo.modules.budget.models import LedgerEntry as LedgerEntry


@dataclass(frozen=True, slots=True)
class BalanceRead:
    project_id: UUID
    org_id: UUID
    bu_id: UUID
    currency: str
    allocated: Decimal
    reserved: Decimal
    committed: Decimal
    actual: Decimal
    available: Decimal
    version: int
    updated_at: datetime


class AdjustmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Decimal = Field(max_digits=18, decimal_places=4, allow_inf_nan=False)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    effective_date: date
    reason: str = Field(min_length=10)
    evidence_ref: str | None = Field(default=None, min_length=1)

    @field_validator("amount", mode="before", json_schema_input_type=str)
    @classmethod
    def decimal_string(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("Supply the amount as a decimal string.")
        return value

    @field_validator("amount")
    @classmethod
    def nonzero(cls, value: Decimal) -> Decimal:
        if value == 0:
            raise ValueError("Supply a non-zero amount.")
        return value

    @field_validator("reason", "evidence_ref")
    @classmethod
    def meaningful_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Supply non-blank text.")
        return value


class AllocationCreate(AdjustmentCreate):
    @field_validator("amount")
    @classmethod
    def positive(cls, value: Decimal) -> Decimal:
        if value <= 0:
            raise ValueError("Supply a positive allocation.")
        return value


class PoolFundingCreate(AdjustmentCreate):
    """Money into the organization pool; a negative amount withdraws it."""


class PoolEntryRead(BaseModel):
    id: int
    kind: Literal["funding", "draw", "return"]
    amount: str
    currency: str
    reason: str
    effective_date: date
    evidence_ref: str | None
    actor_id: UUID
    ledger_entry_id: int | None
    posted_at: datetime


class PoolBalanceRead(BaseModel):
    currency: str
    funded: str
    drawn: str
    available: str


class PoolRead(BaseModel):
    balances: list[PoolBalanceRead]
    entries: list[PoolEntryRead]


def trimmed_reason(value: str) -> str:
    # Trim first: padding must not satisfy the minimum (the database checks the trimmed text).
    value = value.strip()
    if not 10 <= len(value) <= 500:
        raise ValueError("Supply a reason of 10 to 500 characters.")
    return value


class ManualActualCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    amount: Decimal = Field(gt=0, max_digits=18, decimal_places=4, allow_inf_nan=False)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    effective_date: date
    reason: str
    commitment_entry_id: int | None = None

    @field_validator("amount", mode="before", json_schema_input_type=str)
    @classmethod
    def decimal_string(cls, value: object) -> object:
        if not isinstance(value, str):
            raise ValueError("Supply the amount as a decimal string.")
        return value

    check_reason = field_validator("reason")(trimmed_reason)


class ManualActualReverse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    effective_date: date
    reason: str

    check_reason = field_validator("reason")(trimmed_reason)


class ManualActualRead(BaseModel):
    id: UUID
    project_id: UUID
    amount: Decimal
    currency: str
    effective_date: date
    reason: str
    commitment_entry_id: int | None
    evidence_attachment_id: UUID | None
    status: Literal["pending_approval", "posted", "rejected", "withdrawn", "reversed"]
    ledger_entry_id: int | None
    requested_by: UUID
    created_at: datetime
    decided_at: datetime | None
    reversal_entry_id: int | None = None
    reversed_by: UUID | None = None
    reversed_at: datetime | None = None
    reversal_reason: str | None = None


@dataclass(frozen=True, slots=True)
class LedgerEntryRead(LedgerEntry):
    """Wire view of the immutable ledger row."""


class AllocationResult(BaseModel):
    entries: list[LedgerEntryRead] = Field(
        description="One direct allocation, or the parent debit and child credit in roll-down mode."
    )
    balance: BalanceRead


class BalanceRange(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    start: date | None = Field(alias="from")
    end: date | None = Field(alias="to")


class BalanceQueryRead(BaseModel):
    project_id: UUID
    currency: str
    as_of: date
    range: BalanceRange
    allocated: str
    reserved: str
    committed: str
    actual: str
    available: str
    consumption_pct: str | None
    variance: str
    reconciles: bool | None


class ReconciliationRead(BaseModel):
    balance: BalanceQueryRead
    entries_total_by_bucket: dict[str, str]
    difference_by_bucket: dict[str, str]


class LedgerPage(BaseModel):
    entries: list[LedgerEntryRead]
    next_cursor: str | None


class TransferCreate(AllocationCreate):
    from_project_id: UUID
    to_project_id: UUID


class TransferRead(BaseModel):
    transfer_group_id: UUID
    entries: list[LedgerEntryRead]


class AggregateBuckets(BaseModel):
    allocated: str
    reserved: str
    committed: str
    actual: str
    available: str


class CurrencyAggregate(BaseModel):
    currency: str
    own: AggregateBuckets
    descendants: AggregateBuckets
    total: AggregateBuckets


class AggregateRead(BaseModel):
    mode: Literal["roll_down", "roll_up"]
    totals: list[CurrencyAggregate]
    node_count: int


class BudgetChangeRequestRead(BaseModel):
    id: UUID
    kind: Literal["adjustment", "allocation", "transfer"]
    project_id: UUID
    payload: dict[str, JsonValue]
    amount: Decimal
    currency: str
    requested_by: UUID
    idempotency_key: str
    status: Literal["pending", "approved", "rejected", "withdrawn", "deleted"]
    created_at: datetime
    decided_at: datetime | None
    result: dict[str, JsonValue] | None


@dataclass(frozen=True)
class ReservationState:
    project_id: UUID
    amount: Decimal
    remaining: Decimal
    currency: str
    department_code: str
    ledger_account_code: str
