"""Publish, retire and read custom field rules; the definition hooks (E16-S05, CUS-005..007).

Lock order (m2-conventions R): the per-(org, document type) advisory lock, then the target and
every referenced definition FOR SHARE in one statement by id. A save takes the same definitions
FOR NO KEY UPDATE by id, so a publish and a save queue rather than cross. Audit rows hold the
rule's configuration, never a document's values (AUD-006).
"""

from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg.errors import UniqueViolation

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.models import DefinitionRepository, RuleRepository
from flo.modules.customfields.rules import check_acyclic, check_grammar, check_rule, referenced
from flo.modules.customfields.schemas import (
    ActiveRule,
    FieldDefinitionRead,
    RulePublish,
    RuleVersionRead,
)
from flo.modules.customfields.validation import bad, visible
from flo.modules.customfields.values import _exists
from flo.modules.vendors.schemas import conflict, expected_version, stale

type Connection = psycopg.Connection[tuple[object, ...]]


def _tx(connection: Connection, scope: Scope):  # type: ignore[no-untyped-def]
    return tenant_transaction(cast(RlsSession, connection), scope)


def _audit(
    connection: Connection,
    scope: Scope,
    actor_id: UUID,
    action: str,
    target_id: UUID,
    before: object,
    after: object,
) -> None:
    audit_event(
        cast(AuditConnection, connection),
        scope,
        actor=AuditActor(ActorKind.USER, actor_id),
        action=action,
        target_type="custom_field_definition",
        target_id=target_id,
        outcome=Outcome.SUCCESS,
        before=before,
        after=after,
    )


def _read(row: Mapping[str, object]) -> RuleVersionRead:
    return RuleVersionRead.model_validate(row)


def _locked_target(
    connection: Connection, scope: Scope, target_id: UUID, keys: frozenset[str] | None
) -> tuple[RuleRepository, FieldDefinitionRead, dict[str, FieldDefinitionRead]]:
    """Take the publish lock, then the target and the keys' definitions FOR SHARE by id."""
    definitions, rules = DefinitionRepository(connection, scope), RuleRepository(connection, scope)
    found = definitions.get(target_id)
    if found is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    document_type = cast(str, found["document_type"])
    # ponytail: one advisory lock per (org, document type) serialises every rule publish of that
    # type; fine for administrator traffic.
    rules.lock_publish(document_type)
    if keys is None:
        return rules, FieldDefinitionRead.model_validate(found), {}
    rows = definitions.rows(
        "AND (id = %(target)s OR (document_type = %(dt)s AND key = ANY(%(keys)s))) "
        "ORDER BY id FOR SHARE",
        {"target": target_id, "dt": document_type, "keys": sorted(keys)},
    )
    fields = {cast(str, row["key"]): FieldDefinitionRead.model_validate(row) for row in rows}
    target = next(d for d in fields.values() if d.id == target_id)  # the locked row is current
    return rules, target, fields


def publish(
    connection: Connection,
    scope: Scope,
    actor_id: UUID,
    target_id: UUID,
    body: RulePublish,
    if_match: str | None,
) -> RuleVersionRead:
    expected = expected_version(if_match, "rule")
    check_grammar(body.expression)
    keys = referenced(body.expression)
    with _tx(connection, scope):
        rules, target, fields = _locked_target(connection, scope, target_id, keys)
        if target.retired_at is not None:
            raise conflict("retired", "This field is retired and can no longer take a rule.")
        latest = rules.latest(target.id)
        version = cast(int, latest["version"]) if latest else 0
        if version != expected:
            raise stale("rule")
        operands = check_rule(body.expression, target, fields)
        if target.field_type == "reference":
            _references_exist(connection, scope, body.expression, target)
        graph = {r.target_key: referenced(r.expression) for r in rules.active(target.document_type)}
        check_acyclic(graph | {target.key: operands}, target.key)
        row = {
            "id": uuid4(),
            "target_id": target.id,
            "version": version + 1,
            "expression": body.expression,
            "operand_ids": sorted(fields[key].id for key in operands),
            "created_by": actor_id,
        }
        try:
            rules.insert(row)
        except UniqueViolation:  # the advisory lock makes this a backstop
            raise stale("rule") from None
        _audit(
            connection,
            scope,
            actor_id,
            "custom_field.rule_publish",
            target.id,
            None,
            {
                "rule_id": str(row["id"]),
                "version": version + 1,
                "expression": body.expression,
                "operand_ids": [str(i) for i in cast(list[UUID], row["operand_ids"])],
            },
        )
        return _read(cast(dict[str, object], rules.latest(target.id)))


def _references_exist(
    connection: Connection,
    scope: Scope,
    expression: Mapping[str, object],
    target: FieldDefinitionRead,
) -> None:
    for index, case in enumerate(cast(list[dict[str, object]], expression.get("cases", []))):
        if not _exists(
            connection,
            scope,
            cast(str, target.validation["target"]),
            UUID(cast(str, case["value"])),
        ):
            raise bad(f"expression.cases.{index}.value", "No such record.", "unknown_reference")


def retire_rule(
    connection: Connection, scope: Scope, actor_id: UUID, target_id: UUID, if_match: str | None
) -> RuleVersionRead:
    expected = expected_version(if_match, "rule")
    with _tx(connection, scope):
        rules, target, _ = _locked_target(connection, scope, target_id, None)
        latest = rules.latest(target_id)
        if latest is None or latest["expression"] is None:
            raise conflict("no_active_rule", f"{target.key} has no active rule to retire.")
        if latest["version"] != expected:
            raise stale("rule")
        row = {
            "id": uuid4(),
            "target_id": target_id,
            "version": latest["version"] + 1,
            "expression": None,
            "operand_ids": [],
            "created_by": actor_id,
        }
        rules.insert(row)
        _audit(
            connection,
            scope,
            actor_id,
            "custom_field.rule_retire",
            target_id,
            {"rule_id": str(latest["id"]), "version": latest["version"]},
            {"rule_id": str(row["id"]), "version": row["version"]},
        )
        return _read(cast(dict[str, object], rules.latest(target_id)))


def rule_versions(
    connection: Connection, scope: Scope, target_id: UUID, granted: GrantedScopes
) -> list[RuleVersionRead]:
    """Every version ascending; a definition outside the caller's visibility is 404."""
    with _tx(connection, scope):
        row = DefinitionRepository(connection, scope).get(target_id)
        if row is None or not visible(row, granted):
            raise ProblemError(ErrorCode.NOT_FOUND)
        return [_read(version) for version in RuleRepository(connection, scope).versions(target_id)]


def active_rules(connection: Connection, scope: Scope, document_type: str) -> list[ActiveRule]:
    with _tx(connection, scope):
        return RuleRepository(connection, scope).active(document_type)


def _attribute(
    problem: str,
    target: FieldDefinitionRead,
    operands: list[FieldDefinitionRead],
    checks: Mapping[str, str],
) -> str:
    if problem == "target_not_plain":
        return checks["attribute"]
    if problem == "restricted_operand":
        return (
            "sensitive"
            if any(d.sensitive for d in operands) and not target.sensitive
            else "read_permission"
        )
    return "validation"


def check_rules(connection: Connection, scope: Scope, row: Mapping[str, object]) -> None:
    """Definition PATCH hook: every active rule touching `row` must still pass P3-P8 (CUS-007)."""
    definitions = DefinitionRepository(connection, scope)
    merged = FieldDefinitionRead.model_validate(row)
    for rule in RuleRepository(connection, scope).touching(merged.id):
        # ponytail: the rule's other definitions are read unlocked; two operands patched at once
        # each see the other's old state. Lock them FOR SHARE by id if that ever matters.
        keys = referenced(rule.expression)
        loaded = definitions.rows(
            "AND (id = %(target)s OR (document_type = %(dt)s AND key = ANY(%(keys)s)))",
            {"target": rule.target_id, "dt": merged.document_type, "keys": sorted(keys)},
        )
        fields = {
            d.key: d
            for d in (FieldDefinitionRead.model_validate(r) for r in loaded)
            if d.id != merged.id
        }
        fields[merged.key] = merged
        target = next(d for d in fields.values() if d.id == rule.target_id)
        try:
            check_rule(rule.expression, target, fields)
        except ProblemError as error:
            checks = error.checks or {}
            problem = str(checks.get("problem"))
            operands = [fields[key] for key in keys if key in fields]
            attribute = _attribute(problem, target, operands, checks)
            message = f"{target.key}: its rule version {rule.version} would no longer hold."
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=message + " Retire the rule first.",
                errors=(ProblemFieldError(field=attribute, message=message),),
                checks={"problem": "rule_conflict", "reason": problem},
            ) from None


def assert_not_in_rule(connection: Connection, scope: Scope, definition_id: UUID) -> None:
    """Definition retire hook: an active rule never reads a retired definition (default B)."""
    for rule in RuleRepository(connection, scope).touching(definition_id):
        raise conflict("field_in_rule", f"Retire the rule on {rule.target_key} first.")
