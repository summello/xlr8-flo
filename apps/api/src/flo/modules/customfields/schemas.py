"""Wire and read shapes for custom field definitions, value search and label groups."""

import unicodedata
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Final, Literal, NamedTuple
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StringConstraints,
)

DOCUMENT_TYPES: Final = (
    "project",
    "requisition",
    "requisition_line",
    "vendor",
    "rfq",
    "purchase_order",
    "purchase_order_line",
)
# the downstream documents with exactly one project (CUS-004)
PROPAGATION_TARGETS: Final = ("requisition", "purchase_order")
type DocumentType = Literal[
    "project",
    "requisition",
    "requisition_line",
    "vendor",
    "rfq",
    "purchase_order",
    "purchase_order_line",
]
type FieldType = Literal[
    "text",
    "number",
    "money",
    "date",
    "datetime",
    "boolean",
    "single_select",
    "multi_select",
    "reference",
]
type Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
type HelpText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]
type Order = Annotated[int, Field(ge=0, le=10000)]
# whether the caller holds this permission code on the document's authorization target
type FieldPermits = Callable[[str], bool]


class FieldDefinitionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: DocumentType
    key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")]
    field_type: FieldType
    label: Label
    help_text: HelpText
    required: bool = False
    default_value: JsonValue = None
    validation: dict[str, JsonValue] = Field(default_factory=dict)
    unit_id: UUID | None = None
    effective_from: date | None = None
    effective_to: date | None = None
    display_order: Order = 0
    read_permission: str | None = None
    edit_permission: str | None = None
    searchable: bool = False
    reportable: bool = False
    sensitive: bool = False
    propagate_from: UUID | None = None


class FieldDefinitionPatch(BaseModel):
    """`key`, `document_type` and `field_type` are absent on purpose: extra=forbid answers 422."""

    model_config = ConfigDict(extra="forbid")
    label: Label = None  # type: ignore[assignment]
    help_text: HelpText = None  # type: ignore[assignment]
    required: bool = None  # type: ignore[assignment]
    default_value: JsonValue = None
    validation: dict[str, JsonValue] = None  # type: ignore[assignment]
    unit_id: UUID | None = None
    effective_from: date = None  # type: ignore[assignment]
    effective_to: date | None = None
    display_order: Order = None  # type: ignore[assignment]
    read_permission: str | None = None
    edit_permission: str | None = None
    searchable: bool = None  # type: ignore[assignment]
    reportable: bool = None  # type: ignore[assignment]
    sensitive: bool = None  # type: ignore[assignment]
    propagate_from: UUID | None = None


class FormField(BaseModel):
    """One field as a form or record page shows it."""

    key: str
    label: str
    help_text: str
    field_type: str
    required: bool
    validation: dict[str, JsonValue]
    default_value: JsonValue
    editable: bool
    computed: bool
    masked: bool
    value: JsonValue = None


class FieldDefinitionRead(BaseModel):
    id: UUID
    document_type: str
    key: str
    field_type: str
    label: str
    help_text: str
    required: bool
    default_value: JsonValue
    validation: dict[str, JsonValue]
    unit_id: UUID | None
    effective_from: date
    effective_to: date | None
    display_order: int
    read_permission: str | None
    edit_permission: str | None
    searchable: bool
    reportable: bool
    sensitive: bool
    propagate_from: UUID | None
    created_at: datetime
    created_by: UUID
    retired_at: datetime | None
    retired_by: UUID | None
    version: int
    values_count: int


class DocumentKey(NamedTuple):
    """A document, or a PO line (`document_id` is the PO, `line_no` its line)."""

    document_id: UUID
    line_no: int = 0


class FieldFilter(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str
    eq: JsonValue | None = None
    gte: JsonValue | None = None
    lte: JsonValue | None = None
    prefix: str | None = None
    contains: str | None = None


TAG_DOCUMENT_TYPES: Final = ("project", "requisition", "vendor", "rfq", "purchase_order")
type TagDocumentType = Literal["project", "requisition", "vendor", "rfq", "purchase_order"]
# MASTER §2.4 order, frozen by the tag_swatch golden vectors (E16-S08).
TAG_SWATCHES: Final = (
    "slate", "blue", "azure", "cyan", "teal", "green", "lime",
    "gold", "amber", "orange", "rose", "magenta", "violet", "indigo",
)  # fmt: skip
type TagSwatch = Literal[
    "slate", "blue", "azure", "cyan", "teal", "green", "lime",
    "gold", "amber", "orange", "rose", "magenta", "violet", "indigo",
]  # fmt: skip


def _printable(value: str) -> str:
    # every "C" category: control, format (bidi overrides), surrogate, private use, unassigned
    if any(unicodedata.category(character).startswith("C") for character in value):
        raise ValueError("Use letters, digits, spaces and punctuation only.")
    return value


type LabelName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=60),
    AfterValidator(_printable),
]
type TagDocumentTypes = Annotated[list[TagDocumentType], Field(min_length=1)]


class LabelGroupCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: LabelName
    help_text: HelpText | None = None
    selection: Literal["single", "multi"]
    document_types: TagDocumentTypes
    required_on: list[TagDocumentType] = []
    reportable: bool = False
    sensitive: bool = False
    read_permission: str | None = None
    edit_permission: str | None = None
    unit_id: UUID | None = None


class LabelGroupPatch(BaseModel):
    """`selection` is absent on purpose: extra=forbid answers 422."""

    model_config = ConfigDict(extra="forbid")
    name: LabelName = None  # type: ignore[assignment]
    help_text: HelpText | None = None
    document_types: TagDocumentTypes = None  # type: ignore[assignment]
    required_on: list[TagDocumentType] = None  # type: ignore[assignment]
    reportable: bool = None  # type: ignore[assignment]
    sensitive: bool = None  # type: ignore[assignment]
    read_permission: str | None = None
    edit_permission: str | None = None
    unit_id: UUID | None = None


class LabelTagCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: LabelName
    swatch: TagSwatch | None = None  # None: the database assigns one from the name


class LabelTagPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: LabelName = None  # type: ignore[assignment]
    swatch: TagSwatch = None  # type: ignore[assignment]  # explicit null is a 422


class LabelTagRead(BaseModel):
    id: UUID
    group_id: UUID
    name: str
    swatch: TagSwatch
    created_at: datetime
    created_by: UUID
    retired_at: datetime | None
    retired_by: UUID | None
    version: int


class LabelGroupRead(BaseModel):
    id: UUID
    name: str
    help_text: str | None
    selection: str
    document_types: list[str]
    required_on: list[str]
    reportable: bool
    sensitive: bool
    read_permission: str | None
    edit_permission: str | None
    unit_id: UUID | None
    created_at: datetime
    created_by: UUID
    retired_at: datetime | None
    retired_by: UUID | None
    version: int
    tags: list[LabelTagRead]


class DocumentTagRead(BaseModel):
    """What a document shows: "Risk Tier: High"."""

    group_id: UUID
    group_name: str
    tag_id: UUID
    tag_name: str
    tag_swatch: TagSwatch
    tag_retired: bool
    group_retired: bool


class TagOptionTag(BaseModel):
    id: UUID
    name: str
    swatch: TagSwatch
    retired: bool


class TagOptionGroup(BaseModel):
    id: UUID
    name: str
    retired: bool
    editable: bool
    selection: Literal["single", "multi"]
    required: bool
    tags: list[TagOptionTag]  # retired ones only when chosen
    chosen: list[UUID]


class DocumentTagOptions(BaseModel):
    """What the Tags card and Edit Tags sheet show for one document (E24-S08)."""

    groups: list[TagOptionGroup]
    can_edit: bool
    final: bool
    can_manage_groups: bool


class DocumentTagsWrite(BaseModel):
    """Replace the tags in each named group; groups not named are untouched."""

    model_config = ConfigDict(extra="forbid")

    groups: dict[UUID, Annotated[list[UUID], Field(max_length=100)]] = Field(max_length=50)


class ActiveRule(NamedTuple):
    """The active rule of one target: its highest version row, when not a retire."""

    id: UUID
    target_id: UUID
    target_key: str
    version: int
    expression: dict[str, JsonValue]


class RulePublish(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expression: dict[str, JsonValue]


class RuleVersionRead(BaseModel):
    id: UUID
    target_id: UUID
    version: int
    expression: dict[str, JsonValue] | None
    operand_ids: list[UUID]
    created_at: datetime
    created_by: UUID


class ImportField(NamedTuple):
    definition: FieldDefinitionRead
    refused: str | None  # None | "field_sensitive" | "field_restricted" | "field_computed"


class DimensionTag(BaseModel):
    id: UUID
    name: str
    swatch: TagSwatch
    retired: bool


class ReportDimensionRead(BaseModel):
    """A reportable label group: a filter facet, breakdown axis and export column (TAG-007)."""

    id: UUID
    name: str
    selection: Literal["single", "multi"]
    tags: list[DimensionTag]  # retired included, ordered lower(name)
