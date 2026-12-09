"""Project field values copied into new documents, and carried across PO revisions (CUS-004).

Both are system writes: no field permission applies. Audit rows name keys and rules, never values.
"""

from collections.abc import Mapping
from datetime import date
from typing import cast
from uuid import UUID

import psycopg
from pydantic import JsonValue

from flo.kernel.audit import AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.models import DefinitionRepository, ValueRepository
from flo.modules.customfields.schemas import PROPAGATION_TARGETS, DocumentKey, FieldDefinitionRead
from flo.modules.customfields.validation import bad
from flo.modules.customfields.values import _apply, _check_target, _checked, set_values


def restricted(definition: FieldDefinitionRead) -> bool:
    """A restricted project value is guarded on the project; it never leaves it (fail closed)."""
    return definition.read_permission is not None or definition.sensitive


def check_propagation(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    row: Mapping[str, object],
    before: Mapping[str, object] | None,
) -> None:
    """The rule on a (merged) definition; the source is re-checked only when the rule changes."""
    source_id = cast(UUID | None, row.get("propagate_from"))
    if source_id is None:
        return
    if row["document_type"] not in PROPAGATION_TARGETS:
        raise _bad_rule(
            "propagation_target",
            "Only requisition and purchase order fields can take a value from a project field.",
        )
    if before is not None and before["propagate_from"] == source_id:
        return
    found = DefinitionRepository(connection, scope).get(source_id)
    if found is None:
        raise _bad_rule("unknown_source", "Unknown source field. Choose a project field.")
    source = FieldDefinitionRead.model_validate(found)
    if source.document_type != "project":
        raise _bad_rule("propagation_source", "The source must be a project field.")
    if source.field_type != row["field_type"]:
        raise _bad_rule("propagation_type_mismatch", "The source field must have the same type.")
    if source.retired_at is not None:
        raise _bad_rule("source_retired", "The source field is retired. Choose another.")
    if restricted(source):
        raise _bad_rule(
            "source_restricted", "A sensitive or read-restricted field cannot be a source."
        )


def _bad_rule(problem: str, message: str) -> ProblemError:
    return bad("propagate_from", message, problem)


def propagate(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    key: DocumentKey,
    *,
    project_id: UUID,
    unit_id: UUID | None,
    on: date,
    document_currency: str | None,
) -> None:
    """Copy the project's values into the new document's propagating fields (CUS-004).

    Fills absent keys only; skips and records values the target refuses; never raises for a value.
    """
    # service.py re-exports this module, so definitions_for is imported here (cycle).
    from flo.modules.customfields.service import definitions_for

    if document_type not in PROPAGATION_TARGETS:
        raise ValueError(f"nothing propagates into {document_type}")
    _check_target(document_type, key)
    with tenant_transaction(cast(RlsSession, connection), scope):
        targets = [
            d
            for d in definitions_for(connection, scope, document_type, unit_id, on)
            if d.propagate_from is not None
        ]
        if not targets:
            return
        sources = {
            row["id"]: FieldDefinitionRead.model_validate(row)
            for row in DefinitionRepository(connection, scope).rows(
                "AND id = ANY(%(ids)s)", {"ids": [d.propagate_from for d in targets]}
            )
        }
        project = ValueRepository(connection, scope).read("project", project_id, 0)
        applied: dict[str, JsonValue] = {}
        skipped: list[tuple[str, str]] = []
        for target in targets:  # (display_order, key) order
            source = sources[cast(UUID, target.propagate_from)]
            if source.key not in project:
                continue
            if source.retired_at is not None:
                skipped.append((target.key, "source_retired"))
            elif restricted(source):
                skipped.append((target.key, "source_restricted"))
            else:
                try:
                    applied[target.key] = _checked(
                        connection, scope, target, project[source.key], document_currency
                    )
                except ProblemError as error:
                    if error.code is not ErrorCode.VALIDATION_FAILED:
                        raise
                    skipped.append((target.key, str((error.checks or {})["problem"])))
        if applied:
            # ponytail: a definition PATCH committed between _checked and set_values' lock can
            # still make set_values answer 422 and fail the create; the user retries. Lock the
            # targets before reading if that is ever seen.
            set_values(
                connection,
                scope,
                actor,
                document_type,
                key,
                unit_id=unit_id,
                on=on,
                document_currency=document_currency,
                values=applied,
                creating=False,
                frozen=False,
                permits=None,
            )
        if applied or skipped:  # the monitor for a configured value that did not flow
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=actor,
                action="custom_field.propagated",
                target_type=document_type,
                target_id=key.document_id,
                outcome=Outcome.SUCCESS,
                after={
                    "project_id": str(project_id),
                    "applied": sorted(applied),
                    "skipped": [{"key": k, "problem": p} for k, p in sorted(skipped)],
                },
            )


def copy_values(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    source: DocumentKey,
    target: DocumentKey,
) -> None:
    """Carry one stored map verbatim to a successor document (a PO revision).

    No validation: the map is history (CUS-007). The target must hold no values yet.
    """
    _check_target(document_type, source)
    _check_target(document_type, target)
    with tenant_transaction(cast(RlsSession, connection), scope):
        repo = ValueRepository(connection, scope)
        stored = repo.read(document_type, *source)
        if not stored:
            return
        if repo.ensure_and_lock(document_type, *target):
            raise ValueError("copy_values needs a target that holds no values")
        definitions = DefinitionRepository(connection, scope)
        locked = [
            FieldDefinitionRead.model_validate(row)
            for row in definitions.lock_for_values(document_type, list(stored), creating=False)
        ]
        repo.update(document_type, *target, stored, computed=repo.computed(document_type, *source))
        _apply(repo, definitions, document_type, target, locked, {}, stored)
        audit_event(
            cast(AuditConnection, connection),
            scope,
            actor=actor,
            action="custom_field.values_copied",
            target_type=document_type,
            target_id=target.document_id,
            outcome=Outcome.SUCCESS,
            after={  # keys only, never values
                "from": str(source.document_id),
                "changed": sorted(stored),
                "line_no": target.line_no,
            },
        )
