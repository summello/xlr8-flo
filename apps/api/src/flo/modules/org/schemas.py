"""Organization HTTP contracts."""

from datetime import UTC, date, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class OrgUnitCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    parent_id: UUID | None = Field(
        default=None,
        description=(
            "Parent unit: settings precedence, and a role granted on the parent also applies here."
        ),
    )
    code: str = Field(
        min_length=1, description="Immutable code, stored uppercase and unique per organization."
    )
    name: str = Field(min_length=1)
    kind: Literal["bu", "ou"]

    @field_validator("code", "name")
    @classmethod
    def nonempty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Must not be blank")
        return value.strip()


class OrgUnitPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1)
    active: bool | None = None

    @field_validator("name", "active")
    @classmethod
    def nonnull(cls, value: str | bool | None) -> str | bool:
        if value is None or isinstance(value, str) and not value.strip():
            raise ValueError("Must not be null or blank")
        return value.strip() if isinstance(value, str) else value


class OrgUnitRead(BaseModel):
    id: UUID
    parent_id: UUID | None
    code: str
    name: str
    kind: Literal["bu", "ou"]
    active: bool
    created_at: datetime


class OrgUnitPage(BaseModel):
    rows: list[OrgUnitRead]
    next_cursor: UUID | None


class SettingPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_id: UUID | None = None
    value: JsonValue = Field(
        description="Replaces the whole inherited value; values are never merged."
    )


class SettingSource(BaseModel):
    scope: Literal["unit", "org", "default"]
    unit_id: UUID | None = None
    unit_code: str | None = None


class EffectiveSetting(BaseModel):
    value: JsonValue
    source: SettingSource


class OrgAddressCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["bill_to", "ship_to"]
    line1: str = Field(min_length=1)
    line2: str | None = None
    city: str = Field(min_length=1)
    region: str | None = None
    postal_code: str | None = None
    country: str = Field(min_length=2, max_length=2)
    effective_from: date
    effective_to: date | None = None

    @model_validator(mode="after")
    def valid_range(self) -> "OrgAddressCreate":
        if self.effective_to is not None and self.effective_to < self.effective_from:
            raise ValueError("effective_to must be on or after effective_from")
        return self


class OrgAddressClose(BaseModel):
    model_config = ConfigDict(extra="forbid")
    effective_to: date = Field(description="Close an open address; closed history cannot change.")


class OrgAddressRead(OrgAddressCreate):
    id: UUID
    unit_id: UUID
    created_by: UUID
    created_at: datetime


class MasterCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    code: str = Field(min_length=1, description="Immutable; trimmed and stored uppercase.")
    name: str = Field(min_length=1)
    attributes: dict[str, JsonValue] = Field(default_factory=dict)
    # UTC, like org.service.today() that lookups use: a local date made new master data not yet
    # effective in a time zone ahead of UTC (22 Oct 2026, IST before 05:30).
    effective_from: date = Field(default_factory=lambda: datetime.now(UTC).date())
    effective_to: date | None = None
    active: bool = True

    @field_validator("code", "name")
    @classmethod
    def nonblank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Must not be blank")
        return value.strip()


class MasterPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1)
    attributes: dict[str, JsonValue] | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    active: bool | None = None

    @model_validator(mode="after")
    def nonnull(self) -> "MasterPatch":
        for key in self.model_fields_set - {"effective_to"}:
            if getattr(self, key) is None:
                raise ValueError(f"{key} must not be null")
        if self.name is not None:
            if not self.name.strip():
                raise ValueError("name must not be blank")
            self.name = self.name.strip()
        return self


class MasterRef(MasterCreate):
    id: UUID
    kind: str
    created_at: datetime
    updated_at: datetime


class MasterPage(BaseModel):
    rows: list[MasterRef]
    next_cursor: UUID | None


class BaseCurrencyPut(BaseModel):
    model_config = ConfigDict(extra="forbid")
    currency: str = Field(pattern=r"^[A-Z]{3}$")


class BaseCurrencyRead(BaseModel):
    currency: str | None


class FxRateRead(BaseModel):
    base: str
    quote: str
    rate: str
    source: str
    effective_date: date


class FxLastRun(BaseModel):
    status: Literal["ok", "failed"]
    finished_at: datetime
    rows_inserted: int
    error_class: str | None


class FxStatus(BaseModel):
    last_run: FxLastRun | None
    newest_rate_date: date | None


class FxIngestReport(BaseModel):
    status: Literal["ok"]
    rows_inserted: int
    newest_effective_date: date | None


class CurrencyRead(BaseModel):
    code: str
    exponent: int


type CodeStatus = Literal["usable", "missing", "unknown", "inactive", "not_effective"]


class CodeState(BaseModel):
    code: str | None
    status: CodeStatus


class CodesRead(BaseModel):
    """A document's two master codes judged against today's master data (D-M2-25)."""

    department: CodeState
    ledger_account: CodeState

    @property
    def expired(self) -> bool:
        # An absent code (a blank draft) is not an expired one.
        return any(
            c.status not in ("usable", "missing") for c in (self.department, self.ledger_account)
        )


class TenantMau(BaseModel):
    org_id: UUID
    code: str
    name: str
    mau: int


class MauReport(BaseModel):
    window_days: int
    as_of: date
    total: int
    tenants: list[TenantMau]


class SignupRequest(BaseModel):
    """Self-serve signup (E18-S02). Fields default to empty so the service owns every message."""

    model_config = ConfigDict(extra="forbid")

    full_name: str = ""
    company: str = ""
    email: str = ""


class SignupResendRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: str = ""


class SignupVerifyRequest(BaseModel):
    """The link holder sets the password and accepts the terms (E18-S10)."""

    model_config = ConfigDict(extra="forbid")

    token: str = ""
    password: str = ""
    # Untyped on the wire: only the literal ``true`` is agreement.
    accept_terms: Any = Field(default=None, json_schema_extra={"type": "boolean"})


class TrialOffer(BaseModel):
    days: int
    users: int
    projects: int
    storage_bytes: int


class TrialLimits(BaseModel):
    users: int
    projects: int
    storage_bytes: int
    monthly_emails: int


class TrialStatus(BaseModel):
    ends_at: datetime
    ended: bool
    delete_not_before: datetime
    limits: TrialLimits


class SignupGoogle(BaseModel):
    """Who Google says is finishing a trial (E30-S09)."""

    email: str
    full_name: str


class SignupGoogleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    company: str = ""
    # Untyped on the wire: only the literal ``true`` is agreement.
    accept_terms: Any = Field(default=None, json_schema_extra={"type": "boolean"})


class SignupConfig(BaseModel):
    enabled: bool
    trial: TrialOffer | None = None


class SignupVerified(BaseModel):
    status: Literal["verified"] = "verified"
