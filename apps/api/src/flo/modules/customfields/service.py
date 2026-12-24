"""Custom field definitions: the only file other modules import."""

from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg.errors import UniqueViolation
from pydantic import JsonValue

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, conflict, expected_version, stale
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.labels import (
    LabelService,
    MissingGroup,
    copy_tags,
    document_tag_options,
    export_tags,
    export_tags_many,
    lock_tags,
    matching_roots,
    missing_required,
    not_reportable,
    permits_at,
    read_tags,
    reportable_groups,
    require_tags,
    set_tags,
)
from flo.modules.customfields.models import EDITABLE, DefinitionRepository
from flo.modules.customfields.propagation import check_propagation, copy_values, propagate
from flo.modules.customfields.rule_store import (
    active_rules,
    assert_not_in_rule,
    check_rules,
    publish,
    retire_rule,
    rule_versions,
)
from flo.modules.customfields.schemas import (
    DOCUMENT_TYPES,
    PROPAGATION_TARGETS,
    TAG_DOCUMENT_TYPES,
    ActiveRule,
    DocumentKey,
    DocumentTagOptions,
    DocumentTagRead,
    DocumentTagsWrite,
    FieldDefinitionCreate,
    FieldDefinitionPatch,
    FieldDefinitionRead,
    FieldFilter,
    FieldPermits,
    FormField,
    ImportField,
    ReportDimensionRead,
    RulePublish,
    RuleVersionRead,
)
from flo.modules.customfields.search import (
    check_searchable,
    find_documents,
    is_projected,
    sync_projection,
)
from flo.modules.customfields.validation import (
    bad,
    cell_value,
    check_options_kept,
    check_unit,
    check_validation,
    check_value,
    validate_value,
    visible,
)
from flo.modules.customfields.values import (
    can_edit,
    can_read,
    export_values,
    filter_documents,
    form_fields,
    get_values,
    grid_fields,
    grid_values,
    import_fields,
    read_values,
    set_values,
    write_values,
)
from flo.modules.identity.service import is_permission_code
from flo.modules.org.service import OrgService, today, validate_master_dates

__all__ = [
    "DOCUMENT_TYPES",
    "PROPAGATION_TARGETS",
    "TAG_DOCUMENT_TYPES",
    "ActiveRule",
    "CustomFieldService",
    "DocumentKey",
    "DocumentTagOptions",
    "DocumentTagRead",
    "DocumentTagsWrite",
    "FieldFilter",
    "FieldPermits",
    "FormField",
    "ImportField",
    "LabelService",
    "MissingGroup",
    "ReportDimensionRead",
    "RulePublish",
    "RuleVersionRead",
    "active_rules",
    "can_edit",
    "can_read",
    "cell_value",
    "copy_tags",
    "copy_values",
    "definitions_for",
    "document_tag_options",
    "export_tags",
    "export_tags_many",
    "export_values",
    "filter_documents",
    "find_documents",
    "form_fields",
    "get_definition",
    "get_values",
    "grid_fields",
    "grid_values",
    "import_fields",
    "matching_roots",
    "missing_required",
    "permits_at",
    "lock_tags",
    "require_tags",
    "not_reportable",
    "propagate",
    "publish",
    "read_tags",
    "read_values",
    "reportable_groups",
    "retire_rule",
    "rule_versions",
    "set_tags",
    "set_values",
    "validate_value",
    "write_values",
]


def _read(row: dict[str, object]) -> FieldDefinitionRead:
    return FieldDefinitionRead.model_validate(row)


def _default(field_type: str, rule: dict[str, JsonValue], value: JsonValue) -> None:
    """The stored default must pass the same rules as a value; a reference has none."""
    if value is None:
        return
    if field_type == "money" and "currency" not in rule:
        raise bad(
            "default_value",
            "A money default needs a fixed currency in validation.currency.",
            "default_needs_currency",
        )
    if field_type == "reference":
        raise bad("default_value", "A reference field cannot have a default.", "invalid_default")
    try:
        check_value(field_type, rule, value, "default_value")
    except ProblemError as error:
        raise bad("default_value", error.detail or "Invalid default.", "invalid_default") from None


class CustomFieldService:
    def __init__(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        scope: Scope,
        actor_id: UUID | None = None,
    ) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.repo = DefinitionRepository(connection, scope)

    def _tx(self) -> AbstractContextManager[RlsSession]:
        return tenant_transaction(cast(RlsSession, self.connection), self.scope)

    def _audit(self, action: str, id: UUID, before: object, after: object) -> None:
        audit_event(
            cast(AuditConnection, self.connection),
            self.scope,
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type="custom_field_definition",
            target_id=id,
            outcome=Outcome.SUCCESS,
            before=before,
            after=after,
        )

    def _checked(self, row: dict[str, object], before: dict[str, object] | None) -> None:
        """Steps 1 of the packet's Behaviour on the (merged) definition."""
        validate_master_dates(
            cast(date, row["effective_from"]), cast(date | None, row["effective_to"])
        )
        check_unit(self.connection, self.scope, cast(UUID | None, row["unit_id"]))
        for name in ("read_permission", "edit_permission"):
            code = cast(str | None, row[name])
            if code is not None and not is_permission_code(code):
                raise bad(name, f"{code} is not a permission code.", "unknown_permission")
        field_type = cast(str, row["field_type"])
        rule = check_validation(field_type, cast(dict[str, JsonValue], row["validation"]))
        if before is not None:
            check_options_kept(cast(dict[str, JsonValue], before["validation"]), rule, field_type)
        row["validation"] = rule
        _default(field_type, rule, cast(JsonValue, row["default_value"]))
        check_searchable(row)
        check_propagation(self.connection, self.scope, row, before)
        if before is not None:
            check_rules(self.connection, self.scope, row)

    def create(self, body: FieldDefinitionCreate) -> FieldDefinitionRead:
        row: dict[str, object] = body.model_dump() | {
            "id": uuid4(),
            "created_by": self.actor_id,
            "effective_from": body.effective_from or today(),
        }
        try:
            with self._tx():
                self._checked(row, None)
                self.repo.insert(row)
                created = _read(cast(dict[str, object], self.repo.get(cast(UUID, row["id"]))))
                self._audit(
                    "custom_field.create", created.id, None, created.model_dump(mode="json")
                )
                return created
        except UniqueViolation:
            raise conflict(
                "duplicate_key",
                "This document type already has a field with that key, possibly a retired one. "
                "Choose another key.",
            ) from None

    def update(
        self, id: UUID, body: FieldDefinitionPatch, if_match: str | None
    ) -> FieldDefinitionRead:
        expected = expected_version(if_match, "custom field")
        patch = body.model_dump(exclude_unset=True)
        with self._tx():
            before = self.repo.get(id, lock=True)
            if before is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            self._locked(before, expected)
            after = before | patch
            self._checked(after, before)
            self.repo.update(id, after)
            updated = _read(cast(dict[str, object], self.repo.get(id)))
            sync_projection(
                self.connection,
                self.scope,
                updated,
                was_projected=is_projected(before["field_type"], before["searchable"]),
            )
            changed = [name for name in EDITABLE if after[name] != before[name]]
            self._audit(
                "custom_field.update",
                id,
                {name: before[name] for name in changed},
                {name: after[name] for name in changed},
            )
            return updated

    def retire(self, id: UUID, if_match: str | None) -> FieldDefinitionRead:
        expected = expected_version(if_match, "custom field")
        with self._tx():
            before = self.repo.get(id, lock=True)
            if before is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            assert_not_in_rule(self.connection, self.scope, id)
            if before["retired_at"] is not None:
                raise conflict("already_retired", "This field is already retired.")
            if before["version"] != expected:
                raise stale("custom field")
            self.repo.update(
                id, before | {"retired_at": datetime.now(UTC), "retired_by": self.actor_id}
            )
            retired = _read(cast(dict[str, object], self.repo.get(id)))
            self._audit(
                "custom_field.retire",
                id,
                {"retired_at": None, "version": before["version"]},
                {"retired_at": retired.retired_at, "version": retired.version},
            )
            return retired

    @staticmethod
    def _locked(row: dict[str, object], expected: int) -> None:
        if row["retired_at"] is not None:
            raise conflict("retired", "This field is retired and can no longer be changed.")
        if row["version"] != expected:
            raise stale("custom field")

    def get(self, id: UUID, granted: GrantedScopes | None = None) -> FieldDefinitionRead:
        with self._tx():
            row = self.repo.get(id)
        if row is None or not visible(row, granted):
            raise ProblemError(ErrorCode.NOT_FOUND)
        return _read(row)

    def list(
        self,
        granted: GrantedScopes,
        document_type: str | None,
        include_retired: bool,
        on: date | None,
    ) -> list[FieldDefinitionRead]:
        if not granted:  # decision 234: no read grant anywhere is an empty list, no query
            return []
        if document_type is not None and document_type not in DOCUMENT_TYPES:
            raise bad("document_type", "Unknown document type.", "unknown_document_type")
        with self._tx():
            rows = self.repo.rows(
                """AND (%(document_type)s::text IS NULL OR document_type = %(document_type)s)
                AND (%(include_retired)s OR retired_at IS NULL)
                AND (%(on)s::date IS NULL OR (effective_from <= %(on)s
                  AND (effective_to IS NULL OR effective_to >= %(on)s)))
                AND (%(org_wide)s OR unit_id IS NULL OR unit_id = ANY(%(bus)s))
                ORDER BY document_type, display_order, key""",
                {
                    "document_type": document_type,
                    "include_retired": include_retired,
                    "on": on,
                    "org_wide": granted.org_wide,
                    "bus": list(granted.bu_ids),
                },
            )
        return [_read(row) for row in rows]


def definitions_for(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    unit_id: UUID | None,
    on: date,
) -> list[FieldDefinitionRead]:
    """Definitions open for new entry on `on`: org-wide plus the unit's and its ancestors'."""
    chain = OrgService(connection, scope).unit_chain(unit_id) if unit_id is not None else []
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = DefinitionRepository(connection, scope).rows(
            """AND document_type = %(document_type)s AND retired_at IS NULL
            AND effective_from <= %(on)s AND (effective_to IS NULL OR effective_to >= %(on)s)
            AND (unit_id IS NULL OR unit_id = ANY(%(chain)s))
            ORDER BY display_order, key""",
            {"document_type": document_type, "on": on, "chain": chain},
        )
    return [_read(row) for row in rows]


def get_definition(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, id: UUID
) -> FieldDefinitionRead:
    """One definition, retired included; a foreign id is 404."""
    return CustomFieldService(connection, scope).get(id)
