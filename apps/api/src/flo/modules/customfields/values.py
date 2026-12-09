"""Custom field values: one JSONB document per record (D-12).

Lock order (m2-conventions R): the caller's document row, then the value row, then the touched
definition rows by id. Values never reach the audit log, a log line or a problem detail
(CUS-008, AUD-006). Consumers use read_values / write_values / export_values, which apply the
field permissions on top of the document's own, already checked by the caller.
"""

from collections.abc import Mapping, Sequence
from datetime import date
from functools import cache
from typing import cast
from uuid import UUID

import psycopg
from pydantic import JsonValue

from flo.kernel.audit import AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.models import DefinitionRepository, RuleRepository, ValueRepository
from flo.modules.customfields.rules import evaluate, referenced
from flo.modules.customfields.schemas import (
    DOCUMENT_TYPES,
    DocumentKey,
    FieldDefinitionRead,
    FieldFilter,
    FieldPermits,
    FormField,
    ImportField,
)
from flo.modules.customfields.search import (
    UNSTORABLE,
    find_documents,
    is_projected,
    projected,
)
from flo.modules.customfields.validation import bad, validate_value
from flo.modules.org.service import OrgService
from flo.modules.vendors.schemas import conflict


def _check_target(document_type: str, key: DocumentKey) -> None:
    """A caller bug, not a 422: the same rule as the table CHECKs."""
    line = document_type == "purchase_order_line"
    if document_type not in DOCUMENT_TYPES or not (key.line_no >= 1 if line else key.line_no == 0):
        raise ValueError(f"not a custom field target: {document_type} line {key.line_no}")


def _refused(key: str, problem: str, rule: str) -> ProblemError:
    """Names the key and the rule, never the value."""
    message = f"{key}: {rule}"
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=f"custom_fields.{key}", message=message),),
        checks={"problem": problem},
    )


def can_read(definition: FieldDefinitionRead, permits: FieldPermits) -> bool:
    return definition.read_permission is None or permits(definition.read_permission)


def can_edit(definition: FieldDefinitionRead, permits: FieldPermits) -> bool:
    """Edit requires read: a field the caller cannot see is never overwritten blindly."""
    return can_read(definition, permits) and (
        definition.edit_permission is None or permits(definition.edit_permission)
    )


def _forbidden(key: str) -> ProblemError:
    message = f"{key}: you may not change this field."
    return ProblemError(
        ErrorCode.FORBIDDEN,
        detail=message,
        errors=(ProblemFieldError(field=f"custom_fields.{key}", message=message),),
        checks={"problem": "field_forbidden"},
    )


def _exists(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, target: str, id: UUID
) -> bool:
    """Existence in this organisation only; active or inactive is not checked."""
    try:
        if target == "vendor":  # imported here: vendors will import customfields.service
            from flo.modules.vendors.service import VendorService

            VendorService(connection, scope).get(id)
        elif target == "project":  # same cycle
            from flo.modules.projects.service import ProjectService

            ProjectService(connection, scope).get(id)
        else:
            OrgService(connection, scope).get_master(target.removeprefix("master:"), id)
    except ProblemError as error:
        if error.code is not ErrorCode.NOT_FOUND:
            raise
        return False
    return True


def _checked(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    definition: FieldDefinitionRead,
    value: JsonValue,
    document_currency: str | None,
) -> JsonValue:
    key, rule = definition.key, definition.validation
    effective = definition
    if definition.field_type == "money" and "currency" not in rule:
        if document_currency is None:
            raise _refused(key, "currency_required", "this document has no currency.")
        effective = definition.model_copy(
            update={"validation": rule | {"currency": document_currency}}
        )
    if isinstance(value, str) and UNSTORABLE.search(value):
        raise _refused(key, definition.field_type, "the text holds an unsupported character.")
    try:
        validate_value(effective, value)
    except ProblemError as error:
        # validate_value's messages may quote the value; keep its checks, not its words.
        problem = str((error.checks or {}).get("problem", "invalid_value"))
        raise _refused(key, problem, f"does not meet the {problem} rule.") from None
    if definition.field_type == "reference" and not _exists(
        connection, scope, cast(str, rule["target"]), UUID(cast(str, value))
    ):
        raise _refused(key, "unknown_reference", "no such record.")
    return value


def _apply(
    repo: ValueRepository,
    definitions: DefinitionRepository,
    document_type: str,
    key: DocumentKey,
    touched: Sequence[FieldDefinitionRead],
    previous: Mapping[str, JsonValue],
    merged: Mapping[str, JsonValue],
) -> None:
    """Move the counters and search rows of the `touched` (locked, id order) definitions."""
    # ponytail: values_count is one row per field, so writes of one field serialise on its
    # definition row until commit; move to per-org counter rows summed on read if a field
    # sees ~50 writes/s.
    for definition in touched:
        delta = (definition.key in merged) - (definition.key in previous)
        if delta:
            definitions.add_values_count(definition.id, delta)
    for definition in touched:
        if not is_projected(definition.field_type, definition.searchable):
            continue
        repo.delete_projection(definition.id, *key)
        if definition.key in merged:
            repo.insert_projections(
                [
                    {
                        "field_id": definition.id,
                        "document_type": document_type,
                        "document_id": key.document_id,
                        "line_no": key.line_no,
                        **projected(definition.field_type, merged[definition.key])._asdict(),
                    }
                ]
            )


def set_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    key: DocumentKey,
    *,
    unit_id: UUID | None,
    on: date,
    document_currency: str | None,
    values: Mapping[str, JsonValue],
    creating: bool,
    frozen: bool,
    permits: FieldPermits | None,
) -> dict[str, JsonValue]:
    """Merge `values` into the document's stored map and return the whole stored map.

    `None` clears a key. `frozen=True` (the caller's document is final) refuses any write.
    `permits=None` is a system write with no field-level check. The returned map is unfiltered.
    """
    # service.py re-exports this module, so definitions_for is imported here (cycle).
    from flo.modules.customfields.service import definitions_for

    _check_target(document_type, key)
    if frozen:
        raise conflict(
            "document_frozen", "This document is final; its custom fields cannot change."
        )
    with tenant_transaction(cast(RlsSession, connection), scope):
        repo = ValueRepository(connection, scope)
        definitions = DefinitionRepository(connection, scope)
        previous = repo.ensure_and_lock(document_type, *key)
        previous_stamps = repo.computed(document_type, *key)
        # ponytail: active rules are read on every save of the type; cache per transaction if a
        # type passes ~100 rules.
        rules_repo = RuleRepository(connection, scope)
        rules = rules_repo.active(document_type)
        targets = {r.target_key for r in rules}
        # Serialises with PATCH and retire, so a searchable flip never interleaves. Computed
        # targets are locked like written keys: _apply moves their counters and search rows.
        locked = {
            cast(str, row["key"]): FieldDefinitionRead.model_validate(row)
            for row in definitions.lock_for_values(
                document_type,
                [k for k in values if not UNSTORABLE.search(k)] + sorted(targets),
                creating,
            )
        }
        rules = rules_repo.active(document_type)  # again after the lock: a publish may have waited
        if {r.target_key for r in rules} != targets:
            raise conflict("rules_changed", "Rules changed while saving. Save again.")
        if permits is not None:  # before field_closed, which would reveal a stored value
            held = cache(permits)
            for name in sorted(values):
                found = locked.get(name)  # retired definitions included
                if found is not None and not can_edit(found, held):
                    raise _forbidden(name)
        for name in sorted(values):  # D-49, for every caller: a rule-driven field is read-only
            if name in targets:
                raise _refused(
                    name,
                    "field_computed",
                    "this field is calculated by a rule and cannot be changed.",
                )
        # Read after the lock; a definition created since is not locked, so not yet open.
        opened = {
            d.key: d
            for d in definitions_for(connection, scope, document_type, unit_id, on)
            if d.key in locked
        }
        merged = dict(previous)
        for name, value in values.items():
            definition = opened.get(name)
            if definition is None:
                if name in previous:
                    raise _refused(name, "field_closed", "this field is closed to changes.")
                raise _refused(name, "unknown_field", "no such field for this document.")
            if value is None:
                if definition.required:
                    raise _refused(name, "required", "a value is required.")
                merged.pop(name, None)
            else:
                merged[name] = _checked(connection, scope, definition, value, document_currency)
        if creating:
            for name, definition in opened.items():
                if name not in merged and definition.default_value is not None:
                    merged[name] = _checked(
                        connection, scope, definition, definition.default_value, document_currency
                    )
                if definition.required and merged.get(name) is None:
                    raise _refused(name, "required", "a value is required.")
        applicable = [r for r in rules if r.target_key in opened]
        stamps = dict(previous_stamps)
        if applicable:
            wanted = {r.target_key for r in applicable}.union(
                *(referenced(r.expression) for r in applicable)
            )
            fields = {
                cast(str, row["key"]): FieldDefinitionRead.model_validate(row)
                for row in definitions.rows(
                    "AND document_type = %(document_type)s AND key = ANY(%(keys)s)",
                    {"document_type": document_type, "keys": sorted(wanted)},
                )
            }
            results = evaluate(applicable, merged, fields, document_currency)
            by_key = {r.target_key: r for r in applicable}
            for name, result in results.items():
                if result is None:
                    merged.pop(name, None)
                    stamps.pop(name, None)
                    continue
                try:
                    merged[name] = _checked(
                        connection, scope, opened[name], result, document_currency
                    )
                except ProblemError as error:
                    if error.code is not ErrorCode.VALIDATION_FAILED:
                        raise
                    problem = (error.checks or {}).get("problem", "invalid_value")
                    raise _refused(
                        name,
                        "rule_result_invalid",
                        f"rule version {by_key[name].version} gave a result that fails the "
                        f"{problem} rule.",
                    ) from None
                stamps[name] = {"rule_id": str(by_key[name].id), "version": by_key[name].version}
        for name in values:  # a user write after a rule's retire drops the old stamp
            stamps.pop(name, None)
        stamps = {name: stamp for name, stamp in stamps.items() if name in merged}
        if merged == previous and stamps == previous_stamps:
            return previous
        changed = sorted(
            name
            for name in previous.keys() | merged.keys()
            if (name in previous) != (name in merged) or previous.get(name) != merged.get(name)
        )
        repo.update(document_type, *key, merged, computed=stamps)
        touched = [d for name, d in locked.items() if name in changed]  # in id order
        _apply(repo, definitions, document_type, key, touched, previous, merged)
        stamped = [
            {"key": name, **cast(dict[str, JsonValue], stamps[name])}
            for name in changed
            if name in stamps
        ]
        audit_event(
            cast(AuditConnection, connection),
            scope,
            actor=actor,
            action="custom_field.values_set",
            target_type=document_type,
            target_id=key.document_id,
            outcome=Outcome.SUCCESS,
            after={"changed": changed, "line_no": key.line_no}  # keys only, never values
            | ({"rules": stamped} if stamped else {}),
        )
        return merged


def get_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    key: DocumentKey,
) -> dict[str, JsonValue]:
    """The whole stored map, `{}` when the document has none. No field permissions: internal."""
    _check_target(document_type, key)
    with tenant_transaction(cast(RlsSession, connection), scope):
        return ValueRepository(connection, scope).read(document_type, *key)


def _visible(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    stored: Mapping[str, JsonValue],
    permits: FieldPermits,
    *,
    exporting: bool,
) -> dict[str, JsonValue]:
    """`stored` without the keys the caller may not have; a key with no definition is dropped."""
    held = cache(permits)  # a resolver check is a query: once per distinct code
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = DefinitionRepository(connection, scope).rows(
            "AND document_type = %(document_type)s AND key = ANY(%(keys)s)",
            {"document_type": document_type, "keys": list(stored)},
        )
        allowed = {
            d.key
            for d in map(FieldDefinitionRead.model_validate, rows)
            if can_read(d, held) and not (exporting and d.sensitive)
        }
    return {k: v for k, v in stored.items() if k in allowed}


def read_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    key: DocumentKey,
    permits: FieldPermits,
) -> dict[str, JsonValue]:
    """The stored map restricted to keys the caller can read."""
    stored = get_values(connection, scope, document_type, key)
    return _visible(connection, scope, document_type, stored, permits, exporting=False)


def export_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    key: DocumentKey,
    permits: FieldPermits,
) -> dict[str, JsonValue]:
    """read_values minus every sensitive key: the only value source for an export (IMP-010)."""
    stored = get_values(connection, scope, document_type, key)
    return _visible(connection, scope, document_type, stored, permits, exporting=True)


def write_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    key: DocumentKey,
    *,
    permits: FieldPermits,
    unit_id: UUID | None,
    on: date,
    document_currency: str | None,
    values: Mapping[str, JsonValue],
    creating: bool,
    frozen: bool,
) -> dict[str, JsonValue]:
    """set_values under the caller's field permissions, returned as read_values would."""
    held = cache(permits)
    stored = set_values(
        connection,
        scope,
        actor,
        document_type,
        key,
        permits=held,
        unit_id=unit_id,
        on=on,
        document_currency=document_currency,
        values=values,
        creating=creating,
        frozen=frozen,
    )
    return _visible(connection, scope, document_type, stored, held, exporting=False)


def form_fields(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    key: DocumentKey | None,
    *,
    unit_id: UUID | None,
    on: date,
    permits: FieldPermits,
) -> list[FormField]:
    """The fields a form or record page shows: open ones, plus closed ones holding a value."""
    from flo.modules.customfields.service import definitions_for  # cycle, as in set_values

    held = cache(permits)
    opened = definitions_for(connection, scope, document_type, unit_id, on)
    stored = get_values(connection, scope, document_type, key) if key is not None else {}
    with tenant_transaction(cast(RlsSession, connection), scope):
        taken = {d.key for d in opened}
        closed = [
            d
            for d in map(
                FieldDefinitionRead.model_validate,
                DefinitionRepository(connection, scope).rows(
                    "AND document_type = %(document_type)s AND key = ANY(%(keys)s) "
                    "ORDER BY display_order, key",
                    {"document_type": document_type, "keys": list(stored)},
                ),
            )
            if d.key not in taken
        ]
        targets = {r.target_key for r in RuleRepository(connection, scope).active(document_type)}
    return [
        FormField(
            key=d.key,
            label=d.label,
            help_text=d.help_text,
            field_type=d.field_type,
            required=d.required,
            validation=d.validation,
            default_value=None if d.sensitive else d.default_value,
            editable=d in opened and can_edit(d, held) and d.key not in targets,
            computed=d.key in targets,
            masked=d.sensitive,
            value=None if d.sensitive else stored.get(d.key),
        )
        for d in [*opened, *closed]
        if can_read(d, held)
    ]


def import_fields(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, document_type: str
) -> list[ImportField]:
    """Non-retired definitions with why an import may not write each, if it may not."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = DefinitionRepository(connection, scope).rows(
            "AND document_type = %(document_type)s AND retired_at IS NULL "
            "ORDER BY display_order, key",
            {"document_type": document_type},
        )
        targets = {r.target_key for r in RuleRepository(connection, scope).active(document_type)}
    # Sensitive and restricted: the error report echoes the source cell to any import.read holder.
    return [
        ImportField(
            d,
            "field_sensitive"
            if d.sensitive
            else "field_restricted"
            if d.read_permission is not None
            else "field_computed"
            if d.key in targets
            else None,
        )
        for d in map(FieldDefinitionRead.model_validate, rows)
    ]


def grid_fields(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, document_type: str
) -> list[FieldDefinitionRead]:
    """Definitions a list grid may show. Fail-closed: everyone who sees the row sees the value, so
    no sensitive or read-restricted field; no reference (an id needs a label lookup)."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = DefinitionRepository(connection, scope).rows(
            "AND document_type = %(document_type)s AND retired_at IS NULL "
            "AND NOT sensitive AND read_permission IS NULL AND field_type <> 'reference' "
            "ORDER BY display_order, key",
            {"document_type": document_type},
        )
    return [FieldDefinitionRead.model_validate(row) for row in rows]


def grid_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    ids: Sequence[UUID],
) -> dict[UUID, dict[str, JsonValue]]:
    """Grid-eligible header values of documents the caller has already authorized."""
    if not ids:
        return {}
    with tenant_transaction(cast(RlsSession, connection), scope):
        keys = {d.key for d in grid_fields(connection, scope, document_type)}
        stored = ValueRepository(connection, scope).read_many(document_type, ids)
    return {id: {k: v for k, v in stored.get(id, {}).items() if k in keys} for id in ids}


def filter_documents(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    filters: Sequence[FieldFilter],
) -> list[UUID]:
    """`find_documents` over grid-eligible fields only. One answer for every other key, so a
    hidden field's existence cannot be probed."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        eligible = {d.key for d in grid_fields(connection, scope, document_type)}
        for wanted in filters:
            if wanted.key not in eligible:
                raise bad(
                    f"filters.{wanted.key}",
                    f"{wanted.key} cannot be used to filter this list.",
                    "not_filterable",
                )
        found = find_documents(connection, scope, document_type, filters)
    return [key.document_id for key in found if key.line_no == 0]
