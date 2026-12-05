"""Warehouse request and response contracts."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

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


Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Reference = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
# Decimal end to end; the 4-place limit is checked in the service (422 on `quantity`).
# NUMERIC(18,4): 14 integer digits and 4 places, so the bound is 10**14.
Quantity = Annotated[Decimal, Field(gt=0, lt=10**14, max_digits=18, allow_inf_nan=False)]


class ReceiptCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    quantity: Quantity
    unit_cost: Annotated[Decimal, Field(ge=0, lt=10**14, max_digits=18, allow_inf_nan=False)]
    currency: str | None = Field(default=None, min_length=3, max_length=3)
    location_id: UUID | None = None
    reason: Reason
    reference: Reference | None = None


class DisposalCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    quantity: Quantity
    location_id: UUID | None = None
    reason: Reason
    reference: Reference | None = None


class TransferCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    quantity: Quantity
    to_warehouse_id: UUID
    from_location_id: UUID | None = None
    to_location_id: UUID | None = None
    reason: Reason
    reference: Reference | None = None


Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


OverrideReason = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=10, max_length=500)
]


class OriginQuantity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    origin_receipt_id: UUID
    quantity: Quantity


class AssignmentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    quantity: Quantity
    project_id: UUID | None = None
    custodian_id: UUID | None = None
    location_note: Note | None = None
    from_location_id: UUID | None = None
    reason: Reason
    reference: Reference | None = None
    # present = a FIFO exception: needs asset.fifo_override and a reason (AST-004)
    origins: Annotated[list[OriginQuantity], Field(min_length=1, max_length=100)] | None = None
    override_reason: OverrideReason | None = None


class ReturnCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    assignment_id: UUID
    quantity: Quantity
    location_id: UUID | None = None
    reason: Reason
    reference: Reference | None = None


# a count may find nothing at all, so zero is a quantity here
Counted = Annotated[Decimal, Field(ge=0, lt=10**14, max_digits=18, allow_inf_nan=False)]
CountStatus = Literal["pending", "posted", "rejected"]


class CountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: UUID
    counted_quantity: Counted
    location_id: UUID | None = None
    # base currency; only for found stock where none was held
    unit_cost: Counted | None = None
    reason: Reason
    reference: Reference | None = None


class CountApprove(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: Reason | None = None


class CountReject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: Reason


class CountRead(BaseModel):
    id: UUID
    warehouse_id: UUID
    item_id: UUID
    location_id: UUID | None
    counted_quantity: Decimal
    on_hand_at_count: Decimal
    delta: Decimal
    estimated_value: Decimal  # signed like delta
    currency: str
    unit_cost: Decimal | None  # gains only
    reason: str
    reference: str | None
    status: CountStatus
    requires_approval: bool
    threshold: Decimal | None
    requested_by: UUID
    requested_at: datetime
    decided_by: UUID | None
    decided_at: datetime | None
    decision_note: str | None
    movement_id: UUID | None


class CountPage(BaseModel):
    rows: list[CountRead]
    next_cursor: str | None


class ActorRead(BaseModel):
    user_id: UUID
    email: str
    name: str | None


class MovementRead(BaseModel):
    id: UUID
    warehouse_id: UUID
    item_id: UUID
    item_description: str
    uom_code: str
    location_id: UUID | None
    location_code: str | None
    kind: str
    quantity: Decimal
    unit_cost: Decimal | None
    currency: str | None
    reason: str
    source_type: str
    source_id: UUID | None
    reference: str | None
    transfer_id: UUID | None
    actor: ActorRead
    occurred_at: datetime
    value: Decimal | None  # signed like quantity
    value_currency: str | None


class TransferRead(BaseModel):
    transfer_id: UUID
    out: MovementRead
    in_: MovementRead = Field(serialization_alias="in", validation_alias="in")

    model_config = ConfigDict(populate_by_name=True)


class MovementPage(BaseModel):
    rows: list[MovementRead]
    next_cursor: str | None


class OriginRead(BaseModel):
    origin_receipt_id: UUID
    received_at: datetime
    quantity: Decimal


class AssignmentRead(MovementRead):
    project_id: UUID | None
    custodian: CustodianRead | None
    location_note: str | None
    returned_quantity: Decimal
    returnable_quantity: Decimal
    origins: list[OriginRead]
    fifo_override: bool
    override_reason: str | None


class AssignmentPage(BaseModel):
    rows: list[AssignmentRead]
    next_cursor: str | None


class ReceiptRead(BaseModel):
    reference: str | None
    unit_cost: Decimal
    currency: str
    source_type: str
    source_id: UUID | None


class LineageRow(OriginRead):
    receipt: ReceiptRead


class StockRow(BaseModel):
    item_id: UUID
    description: str
    uom_code: str
    category_code: str | None
    quantity: Decimal
    value: Decimal
    currency: str
    average_cost: Decimal | None


class WarehouseValuation(BaseModel):
    currency: str | None  # None until the organization sets a base currency (then nothing is held)
    total_value: Decimal
    items: int


class StockPage(BaseModel):
    total: int
    rows: list[StockRow]
    next_cursor: str | None


# ---- fixed-asset register (E14-S05) ---------------------------------------------------------

Cost = Annotated[Decimal, Field(ge=0, max_digits=18, decimal_places=4, allow_inf_nan=False)]
Serial = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
CurrencyCode = Annotated[str, StringConstraints(min_length=3, max_length=3, to_upper=True)]


class AssetFields(BaseModel):
    """Writable attributes; `asset_number`, `po_id` and `po_line_no` are refused (extra=forbid)."""

    model_config = ConfigDict(extra="forbid")
    category_code: str | None = None
    status_code: str | None = None
    project_id: UUID | None = None
    purchase_cost: Cost | None = None
    currency: CurrencyCode | None = None
    acquisition_date: date | None = None
    location_id: UUID | None = None
    custodian_id: UUID | None = None
    serial_number: Serial | None = None


class AssetCreate(AssetFields):
    unit_id: UUID
    description: Description


class AssetPatch(AssetFields):
    """Absent = unchanged, explicit null clears; `unit_id` is refused (extra=forbid)."""

    description: Description | None = None


class AssetsFromPo(BaseModel):
    """Turn units of one issued PO line into assets; cost, currency and project come from it."""

    model_config = ConfigDict(extra="forbid")
    po_id: UUID
    line_no: int = Field(ge=1, lt=2**31)
    quantity: int = Field(ge=1, le=100)
    acquisition_date: date
    serial_numbers: list[Serial] | None = Field(default=None, max_length=100)
    description: Description | None = None
    category_code: str | None = None
    status_code: str | None = None
    location_id: UUID | None = None
    custodian_id: UUID | None = None

    @model_validator(mode="after")
    def _serials(self) -> "AssetsFromPo":
        serials = self.serial_numbers
        if serials is not None and (
            len(serials) != self.quantity or len(set(serials)) != len(serials)
        ):
            raise ValueError("Give one different serial number for each asset, or none.")
        return self


class AssetLocationRead(BaseModel):
    id: UUID
    code: str
    warehouse_id: UUID
    warehouse_code: str


class AssetRead(BaseModel):
    id: UUID
    unit_id: UUID
    unit_code: str
    asset_number: str
    description: str
    category_code: str | None
    status_code: str | None
    project_id: UUID | None
    po_id: UUID | None
    po_line_no: int | None
    purchase_cost: Decimal | None
    currency: str | None
    acquisition_date: date | None
    location: AssetLocationRead | None
    custodian: CustodianRead | None
    serial_number: str | None
    row_version: int
    created_at: datetime
    updated_at: datetime


class AssetPage(BaseModel):
    total: int
    rows: list[AssetRead]
    next_cursor: str | None


class AssetsRead(BaseModel):
    items: list[AssetRead]


class PoLineAssetsRead(BaseModel):
    """What a PO line has become; `variance` shows once every unit is an asset (D-41)."""

    quantity: Decimal
    created: int
    allocated: Decimal
    line_total_base: Decimal | None
    currency: str | None
    variance: Decimal | None
