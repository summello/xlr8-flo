"""Label groups, tags and the tags a document holds (E16-S07, TAG-004..014).

Other modules import these through `customfields.service`. Lock order: a definition write locks
group then tag; `set_tags` locks document, then groups, then tags.
"""

from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from functools import cache
from typing import NamedTuple, cast
from uuid import UUID, uuid4

import psycopg
from psycopg.errors import UniqueViolation

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import (
    ErrorCode,
    ProblemError,
    ProblemFieldError,
    conflict,
    expected_version,
    stale,
)
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.models import GROUP_EDITABLE, LabelRepository
from flo.modules.customfields.schemas import (
    TAG_DOCUMENT_TYPES,
    DimensionTag,
    DocumentTagOptions,
    DocumentTagRead,
    LabelGroupCreate,
    LabelGroupPatch,
    LabelGroupRead,
    LabelTagCreate,
    LabelTagPatch,
    LabelTagRead,
    ReportDimensionRead,
)
from flo.modules.customfields.validation import bad, check_unit, visible
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    is_permission_code,
)
from flo.modules.org.service import OrgService

# whether the caller holds this permission code on the document's authorization target
type Permits = Callable[[str], bool]
type Connection = psycopg.Connection[tuple[object, ...]]
Row = dict[str, object]


def _tx(connection: Connection, scope: Scope) -> AbstractContextManager[RlsSession]:
    return tenant_transaction(cast(RlsSession, connection), scope)


def _duplicate(what: str) -> ProblemError:
    return conflict(
        "duplicate_name", f"{what} already has that name, possibly a retired one. Choose another."
    )


def _retired(thing: str) -> ProblemError:
    return conflict("retired", f"This {thing} is retired and can no longer be changed.")


class LabelService:
    """Definition writes and reads: groups and their tags. Nothing is ever deleted."""

    def __init__(self, connection: Connection, scope: Scope, actor_id: UUID | None = None) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.repo = LabelRepository(connection, scope)

    def _tx(self) -> AbstractContextManager[RlsSession]:
        return _tx(self.connection, self.scope)

    def _audit(
        self, action: str, target_type: str, id: UUID, before: object, after: object
    ) -> None:
        audit_event(
            cast(AuditConnection, self.connection),
            self.scope,
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type=target_type,
            target_id=id,
            outcome=Outcome.SUCCESS,
            before=before,
            after=after,
        )

    def _read_groups(self, rows: list[Row], include_retired: bool = False) -> list[LabelGroupRead]:
        tags = self.repo.tags(
            "AND group_id = ANY(%(ids)s) AND (%(include_retired)s OR retired_at IS NULL) "
            "ORDER BY lower(name)",
            {"ids": [row["id"] for row in rows], "include_retired": include_retired},
        )
        return [
            LabelGroupRead.model_validate(
                row | {"tags": [tag for tag in tags if tag["group_id"] == row["id"]]}
            )
            for row in rows
        ]

    def _read_group(self, id: UUID) -> LabelGroupRead:
        return self._read_groups([cast(Row, self.repo.group(id))])[0]

    def _read_tag(self, id: UUID) -> LabelTagRead:
        return LabelTagRead.model_validate(self.repo.tag(id))

    def _checked(self, row: Row, before: Row | None) -> None:
        for name in ("document_types", "required_on"):
            row[name] = sorted(set(cast(list[str], row[name])))
        check_unit(self.connection, self.scope, cast(UUID | None, row["unit_id"]))
        for name in ("read_permission", "edit_permission"):
            code = cast(str | None, row[name])
            if code is not None and not is_permission_code(code):
                raise bad(name, f"{code} is not a permission code.", "unknown_permission")
        types = set(cast(list[str], row["document_types"]))
        if not set(cast(list[str], row["required_on"])) <= types:
            raise bad(
                "required_on",
                "A group can only be required on a document type it applies to.",
                "required_not_applicable",
            )
        if before is not None and not set(cast(list[str], before["document_types"])) <= types:
            raise bad(
                "document_types",
                "A document type cannot be removed from a group; documents may hold its tags.",
                "document_type_removed",
            )
        if row["reportable"] and (row["sensitive"] or row["read_permission"] is not None):
            raise bad(
                "reportable",
                "A sensitive or permission-restricted group cannot be a reporting dimension.",
                "reportable_restricted",
            )

    def create_group(self, body: LabelGroupCreate) -> LabelGroupRead:
        row: Row = body.model_dump() | {"id": uuid4(), "created_by": self.actor_id}
        id = cast(UUID, row["id"])
        try:
            with self._tx():
                self._checked(row, None)
                self.repo.insert_group(row)
                created = self._read_group(id)
                self._audit(
                    "label_group.create",
                    "label_group",
                    id,
                    None,
                    created.model_dump(mode="json", exclude={"tags"}),
                )
                return created
        except UniqueViolation:
            raise _duplicate("A label group") from None

    def _locked_group(self, id: UUID, lock: str) -> Row:
        row = self.repo.group(id, lock)
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return row

    def update_group(self, id: UUID, body: LabelGroupPatch, if_match: str | None) -> LabelGroupRead:
        expected = expected_version(if_match, "label group")
        patch = body.model_dump(exclude_unset=True)
        try:
            with self._tx():
                before = self._locked_group(id, "UPDATE")
                if before["retired_at"] is not None:
                    raise _retired("label group")
                if before["version"] != expected:
                    raise stale("label group")
                after = before | patch
                self._checked(after, before)
                self.repo.update_group(id, after)
                changed = [name for name in GROUP_EDITABLE if after[name] != before[name]]
                self._audit(
                    "label_group.update",
                    "label_group",
                    id,
                    {name: before[name] for name in changed},
                    {name: after[name] for name in changed},
                )
                return self._read_group(id)
        except UniqueViolation:
            raise _duplicate("A label group") from None

    def retire_group(self, id: UUID, if_match: str | None) -> LabelGroupRead:
        expected = expected_version(if_match, "label group")
        with self._tx():
            before = self._locked_group(id, "UPDATE")
            if before["retired_at"] is not None:
                raise conflict("already_retired", "This label group is already retired.")
            if before["version"] != expected:
                raise stale("label group")
            self.repo.update_group(
                id, before | {"retired_at": datetime.now(UTC), "retired_by": self.actor_id}
            )
            retired = self._read_group(id)
            self._audit(
                "label_group.retire",
                "label_group",
                id,
                {"retired_at": None, "version": before["version"]},
                {"retired_at": retired.retired_at, "version": retired.version},
            )
            return retired

    def get_group(self, id: UUID, granted: GrantedScopes | None = None) -> LabelGroupRead:
        with self._tx():
            row = self.repo.group(id)
            if row is None or not visible(row, granted):
                raise ProblemError(ErrorCode.NOT_FOUND)
            return self._read_groups([row])[0]

    def list_groups(
        self, granted: GrantedScopes, document_type: str | None, include_retired: bool
    ) -> list[LabelGroupRead]:
        if document_type is not None and document_type not in TAG_DOCUMENT_TYPES:
            raise bad("document_type", "Unknown document type.", "unknown_document_type")
        if not granted:  # decision 234: no read grant anywhere is an empty list, no query
            return []
        with self._tx():
            rows = self.repo.groups(
                "AND (%(document_type)s::text IS NULL OR %(document_type)s = ANY(document_types)) "
                "AND (%(include_retired)s OR retired_at IS NULL) ORDER BY lower(name)",
                {"document_type": document_type, "include_retired": include_retired},
            )
            return self._read_groups(
                [row for row in rows if visible(row, granted)], include_retired
            )

    def create_tag(self, group_id: UUID, body: LabelTagCreate) -> LabelTagRead:
        id = uuid4()
        try:
            with self._tx():
                if self._locked_group(group_id, "UPDATE")["retired_at"] is not None:
                    raise _retired("label group")
                self.repo.insert_tag(
                    {
                        "id": id,
                        "group_id": group_id,
                        "name": body.name,
                        "swatch": body.swatch,
                        "created_by": self.actor_id,
                    }
                )
                created = self._read_tag(id)
                self._audit(
                    "label_tag.create", "label_tag", id, None, created.model_dump(mode="json")
                )
                return created
        except UniqueViolation:
            raise _duplicate("A tag in this group") from None

    def _locked_tag(self, group_id: UUID, tag_id: UUID) -> tuple[Row, Row]:
        group = self._locked_group(group_id, "SHARE")
        tag = self.repo.tag(tag_id, "UPDATE")
        if tag is None or tag["group_id"] != group_id:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return group, tag

    def update_tag(
        self, group_id: UUID, tag_id: UUID, body: LabelTagPatch, if_match: str | None
    ) -> LabelTagRead:
        expected = expected_version(if_match, "tag")
        try:
            with self._tx():
                group, before = self._locked_tag(group_id, tag_id)
                if group["retired_at"] is not None:
                    raise _retired("label group")
                if before["retired_at"] is not None:
                    raise _retired("tag")
                if before["version"] != expected:
                    raise stale("tag")
                after = before | body.model_dump(exclude_unset=True)
                self.repo.update_tag(tag_id, after)
                changed = [k for k in ("name", "swatch") if after[k] != before[k]]
                self._audit(
                    "label_tag.update",
                    "label_tag",
                    tag_id,
                    {k: before[k] for k in changed},
                    {k: after[k] for k in changed},
                )
                return self._read_tag(tag_id)
        except UniqueViolation:
            raise _duplicate("A tag in this group") from None

    def retire_tag(self, group_id: UUID, tag_id: UUID, if_match: str | None) -> LabelTagRead:
        expected = expected_version(if_match, "tag")
        with self._tx():
            group, before = self._locked_tag(group_id, tag_id)
            if group["retired_at"] is not None:
                raise _retired("label group")
            if before["retired_at"] is not None:
                raise conflict("already_retired", "This tag is already retired.")
            if before["version"] != expected:
                raise stale("tag")
            self.repo.update_tag(
                tag_id, before | {"retired_at": datetime.now(UTC), "retired_by": self.actor_id}
            )
            retired = self._read_tag(tag_id)
            self._audit(
                "label_tag.retire",
                "label_tag",
                tag_id,
                {"retired_at": None, "version": before["version"]},
                {"retired_at": retired.retired_at, "version": retired.version},
            )
            return retired


def _check_type(document_type: str) -> None:
    """A caller bug, not a 422: the same rule as the table CHECK."""
    if document_type not in TAG_DOCUMENT_TYPES:
        raise ValueError(f"not a tag document type: {document_type}")


def _readable(group: Mapping[str, object], permits: Permits) -> bool:
    code = cast(str | None, group["read_permission"])
    return code is None or permits(code)


def _editable(group: Mapping[str, object], permits: Permits) -> bool:
    code = cast(str | None, group["edit_permission"])
    return _readable(group, permits) and (code is None or permits(code))


def _restricted(group: Mapping[str, object]) -> bool:
    return bool(group["sensitive"]) or group["read_permission"] is not None


def _held(connection: Connection, scope: Scope, document_type: str, document_id: UUID) -> list[Row]:
    _check_type(document_type)
    with _tx(connection, scope):
        return LabelRepository(connection, scope).held(document_type, document_id)


def read_tags(
    connection: Connection, scope: Scope, document_type: str, document_id: UUID, permits: Permits
) -> list[DocumentTagRead]:
    """Every tag the document holds (retired tags and groups included: history), in groups the
    caller can read."""
    permits = cache(permits)
    return [
        DocumentTagRead.model_validate(row)
        for row in _held(connection, scope, document_type, document_id)
        if _readable(row, permits)
    ]


def document_tag_options(
    connection: Connection,
    scope: Scope,
    document_type: str,
    document_id: UUID,
    *,
    unit_id: UUID | None,
    permits: Permits,
    can_edit: bool,
    final: bool,
    can_manage_groups: bool,
) -> DocumentTagOptions:
    """Groups the caller can read that are open to the document, or whose tags it still holds."""
    _check_type(document_type)
    permits = cache(permits)
    repo = LabelRepository(connection, scope)
    chain = OrgService(connection, scope).unit_chain(unit_id) if unit_id is not None else []
    with _tx(connection, scope):
        chosen: dict[object, list[object]] = {}
        for row in repo.held(document_type, document_id):
            chosen.setdefault(row["group_id"], []).append(row["tag_id"])
        shown: list[tuple[Row, bool]] = []  # (group, open to this document)
        for group in repo.groups(
            "AND (%(document_type)s = ANY(document_types) OR id = ANY(%(held)s)) "
            "ORDER BY lower(name)",
            {"document_type": document_type, "held": list(chosen)},
        ):
            is_open = group["retired_at"] is None and (
                group["unit_id"] is None or group["unit_id"] in chain
            )
            if _readable(group, permits) and (is_open or group["id"] in chosen):
                shown.append((group, is_open))
        tags = repo.tags(
            "AND group_id = ANY(%(ids)s) ORDER BY lower(name)",
            {"ids": [group["id"] for group, _ in shown]},
        )
    return DocumentTagOptions.model_validate(
        {
            "can_edit": can_edit,
            "final": final,
            "can_manage_groups": can_manage_groups,
            # ponytail: every tag of every group per request; page them past ~200 tags a group
            "groups": [
                {
                    "id": group["id"],
                    "name": group["name"],
                    "retired": group["retired_at"] is not None,
                    "editable": can_edit and is_open and _editable(group, permits),
                    "selection": group["selection"],
                    "required": document_type in cast(list[str], group["required_on"]),
                    "tags": [
                        tag | {"retired": tag["retired_at"] is not None}
                        for tag in tags
                        if tag["group_id"] == group["id"]
                        and (tag["retired_at"] is None or tag["id"] in chosen.get(group["id"], []))
                    ],
                    "chosen": chosen.get(group["id"], []),
                }
                for group, is_open in shown
            ],
        }
    )


def export_tags(
    connection: Connection, scope: Scope, document_type: str, document_id: UUID, permits: Permits
) -> list[DocumentTagRead]:
    """`read_tags` minus sensitive groups: the only tag source for an export."""
    permits = cache(permits)
    return [
        DocumentTagRead.model_validate(row)
        for row in _held(connection, scope, document_type, document_id)
        if not row["sensitive"] and _readable(row, permits)
    ]


def export_tags_many(
    connection: Connection,
    scope: Scope,
    document_type: str,
    document_ids: Sequence[UUID],
    permits: Permits,
) -> dict[UUID, list[DocumentTagRead]]:
    """`export_tags` for many documents in one query; every id is a key."""
    _check_type(document_type)
    permits = cache(permits)
    with _tx(connection, scope):
        held = LabelRepository(connection, scope).held_many(document_type, document_ids)
    return {
        document_id: [
            DocumentTagRead.model_validate(row)
            for row in held.get(document_id, [])
            if not row["sensitive"] and _readable(row, permits)
        ]
        for document_id in document_ids
    }


def _refuse(group_id: UUID, message: str, problem: str) -> ProblemError:
    return bad(f"tags.{group_id}", message, problem)


def lock_tags(connection: Connection, scope: Scope, document_type: str, document_id: UUID) -> None:
    """Take the document's tag lock in the caller's transaction, after any lock on its own row."""
    LabelRepository(connection, scope).lock_document(document_type, document_id)


def copy_tags(
    connection: Connection,
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    source: UUID,
    target: UUID,
) -> None:
    """Carry every tag to a successor document (a PO revision), retired ones included. No rule is
    checked: the tags were accepted on `source`, and the change order is already approved."""
    with _tx(connection, scope):
        repo = LabelRepository(connection, scope)
        repo.lock_document(document_type, source)
        held = repo.held(document_type, source)
        if not held:
            return
        repo.add_tags(
            [
                {
                    "document_type": document_type,
                    "document_id": target,
                    "group_id": row["group_id"],
                    "tag_id": row["tag_id"],
                }
                for row in held
            ]
        )
        audit_event(
            cast(AuditConnection, connection),
            scope,
            actor=actor,
            action="document_tags.copied",
            target_type=document_type,
            target_id=target,
            outcome=Outcome.SUCCESS,
            after={"from": str(source), "groups": sorted({str(row["group_id"]) for row in held})},
        )


def set_tags(
    connection: Connection,
    scope: Scope,
    actor: AuditActor,
    document_type: str,
    document_id: UUID,
    *,
    unit_id: UUID | None,
    groups: Mapping[UUID, Collection[UUID]],
    permits: Permits,
    final: bool,
) -> list[DocumentTagRead]:
    """Replace the document's tags in each named group; groups not named are untouched.

    `unit_id` is the document's unit (None: only org-wide groups are open). `final`: the document
    is past submission (D-31 keeps it editable, but a required group may not be emptied); the caller
    reads it under `lock_tags`, so it is the state a competing submit committed.
    """
    _check_type(document_type)
    permits = cache(permits)
    repo = LabelRepository(connection, scope)
    named = sorted(groups)
    with _tx(connection, scope):
        repo.lock_document(document_type, document_id)
        found = {
            cast(UUID, row["id"]): row
            for row in repo.groups("AND id = ANY(%(ids)s) ORDER BY id FOR SHARE", {"ids": named})
        }
        for group_id in named:
            if group_id not in found:
                raise _refuse(group_id, f"Unknown label group {group_id}.", "unknown_group")
            if document_type not in cast(list[str], found[group_id]["document_types"]):
                raise _refuse(
                    group_id,
                    f"Group {group_id} does not apply to this document type.",
                    "group_not_applicable",
                )
        # before any tag lookup: a caller who cannot edit learns nothing about stored tags
        for group_id in named:
            if not _editable(found[group_id], permits):
                message = "You may not change this group's tags."
                raise ProblemError(
                    ErrorCode.FORBIDDEN,
                    detail=message,
                    errors=(ProblemFieldError(field=f"tags.{group_id}", message=message),),
                    checks={"problem": "tag_forbidden"},
                )
        tags = {
            cast(UUID, row["id"]): row
            for row in repo.tags(
                "AND id = ANY(%(ids)s) ORDER BY id FOR SHARE",
                {"ids": [tag_id for wanted in groups.values() for tag_id in wanted]},
            )
        }
        for group_id in named:
            for tag_id in groups[group_id]:
                if tag_id not in tags or tags[tag_id]["group_id"] != group_id:
                    raise _refuse(
                        group_id, f"Unknown tag {tag_id} in group {group_id}.", "unknown_tag"
                    )
        held = repo.held(document_type, document_id)
        chain = OrgService(connection, scope).unit_chain(unit_id) if unit_id is not None else []
        changes: list[tuple[UUID, list[UUID], list[UUID]]] = []
        for group_id in named:
            group, wanted = found[group_id], set(groups[group_id])
            current = {cast(UUID, row["tag_id"]) for row in held if row["group_id"] == group_id}
            if wanted == current:
                continue
            if group["retired_at"] is not None or (
                group["unit_id"] is not None and group["unit_id"] not in chain
            ):
                raise _refuse(
                    group_id, f"Group {group_id} is closed to this document.", "group_closed"
                )
            added = sorted(wanted - current)
            for tag_id in added:
                if tags[tag_id]["retired_at"] is not None:
                    raise _refuse(group_id, f"Tag {tag_id} is retired.", "tag_retired")
            if group["selection"] == "single" and len(wanted) > 1:
                raise _refuse(group_id, f"Group {group_id} takes one tag.", "single_select")
            if final and not wanted and document_type in cast(list[str], group["required_on"]):
                raise _refuse(group_id, f"Group {group_id} is required.", "required")
            changes.append((group_id, added, sorted(current - wanted)))
        if changes:
            repo.remove_tags(
                document_type, document_id, [tag for _, _, removed in changes for tag in removed]
            )
            repo.add_tags(
                [
                    {
                        "document_type": document_type,
                        "document_id": document_id,
                        "group_id": group_id,
                        "tag_id": tag_id,
                    }
                    for group_id, added, _ in changes
                    for tag_id in added
                ]
            )
            # audit readers need not hold a restricted group's read permission: its id only
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=actor,
                action="document_tags.set",
                target_type=document_type,
                target_id=document_id,
                outcome=Outcome.SUCCESS,
                after={
                    "groups": [
                        {"group_id": str(group_id)}
                        if _restricted(found[group_id])
                        else {
                            "group_id": str(group_id),
                            "added": [str(tag_id) for tag_id in added],
                            "removed": [str(tag_id) for tag_id in removed],
                        }
                        for group_id, added, removed in changes
                    ]
                },
            )
        return read_tags(connection, scope, document_type, document_id, permits)


class MissingGroup(NamedTuple):
    id: UUID
    name: str
    sensitive: bool
    read_permission: str | None


def missing_required(
    connection: Connection,
    scope: Scope,
    document_type: str,
    document_id: UUID,
    unit_id: UUID | None,
    *,
    lock: bool = False,
) -> list[MissingGroup]:
    """Active groups open for `unit_id` and required on `document_type` that the document holds
    no tag of. `lock=True` runs in the caller's open transaction and first takes the document's tag
    lock (held to commit), so a concurrent `set_tags` and this check serialize."""
    _check_type(document_type)
    chain = OrgService(connection, scope).unit_chain(unit_id) if unit_id is not None else []
    repo = LabelRepository(connection, scope)
    with nullcontext() if lock else _tx(connection, scope):
        if lock:
            repo.lock_document(document_type, document_id)
        required = repo.groups(
            "AND retired_at IS NULL AND %(document_type)s = ANY(required_on) "
            "AND (unit_id IS NULL OR unit_id = ANY(%(chain)s)) ORDER BY id",
            {"document_type": document_type, "chain": chain},
        )
        held = {row["group_id"] for row in repo.held(document_type, document_id)}
    return [
        MissingGroup(
            cast(UUID, row["id"]),
            cast(str, row["name"]),
            bool(row["sensitive"]),
            cast(str | None, row["read_permission"]),
        )
        for row in required
        if row["id"] not in held
    ]


def require_tags(
    connection: Connection,
    scope: Scope,
    document_type: str,
    document_id: UUID,
    unit_id: UUID | None,
    permits: Permits,
) -> None:
    """The submit guard: 422 `required_tags_missing` when a required group is empty. Call inside
    the transaction that changes state. A group the submitter cannot read is not named (P3c)."""
    permits = cache(permits)
    missing = missing_required(connection, scope, document_type, document_id, unit_id, lock=True)
    if not missing:
        return
    errors = [
        ProblemFieldError(field=f"tags.{g.id}", message=f"Choose a {g.name}.")
        for g in missing
        if _readable({"read_permission": g.read_permission}, permits)
    ]
    if len(errors) < len(missing):
        errors.append(
            ProblemFieldError(
                field="tags",
                message="A required label you cannot see is missing. Ask an administrator.",
            )
        )
    raise ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail="Choose the required labels before submitting.",
        errors=tuple(errors),
        checks={"problem": "required_tags_missing"},
    )


def permits_at(
    connection: Connection, scope: Scope, actor_id: UUID | None, target: TargetProtocol
) -> Permits:
    """Whether `actor_id` holds a permission code at the document's target."""
    resolver = AuthorizationResolver(cast(AuthorizationConnection, connection), scope)
    return lambda code: (
        actor_id is not None and resolver.check(IdentityId(actor_id), code, target).allowed
    )


def reportable_groups(
    connection: Connection, scope: Scope, granted: GrantedScopes
) -> list[ReportDimensionRead]:
    """Project reporting dimensions the `report.view` grant shows (TAG-007). A reportable group
    is never sensitive or read-restricted (table rule, E16-S07 Decision 8)."""
    if not granted:
        return []
    repo = LabelRepository(connection, scope)
    with _tx(connection, scope):
        rows = [
            row
            for row in repo.groups(
                "AND reportable AND retired_at IS NULL AND 'project' = ANY(document_types) "
                "ORDER BY lower(name)"
            )
            if visible(row, granted)
        ]
        tags = repo.tags(
            "AND group_id = ANY(%(ids)s) ORDER BY lower(name)", {"ids": [r["id"] for r in rows]}
        )
    return [
        ReportDimensionRead.model_validate(
            row
            | {
                "tags": [
                    DimensionTag.model_validate(tag | {"retired": tag["retired_at"] is not None})
                    for tag in tags
                    if tag["group_id"] == row["id"]
                ]
            }
        )
        for row in rows
    ]


def matching_roots(
    connection: Connection,
    scope: Scope,
    granted: GrantedScopes,
    tags: Sequence[UUID],
    no_value: Sequence[UUID],
) -> frozenset[UUID] | None:
    """Top-level projects matching the filter: any tag within a group, every group (D-66)."""
    if len(tags) > 10 or len(no_value) > 5:
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            detail="Filter on at most 10 tags and 5 groups without a value.",
            checks={"problem": "too_many_filters"},
        )
    if not tags and not no_value:
        return None
    with _tx(connection, scope):
        dimensions = reportable_groups(connection, scope, granted)
        group_of = {tag.id: group.id for group in dimensions for tag in group.tags}
        # One answer for every refusal, so nothing about hidden labels is learned (SEC-008).
        if not set(tags) <= group_of.keys() or not set(no_value) <= {g.id for g in dimensions}:
            raise not_reportable()
        held = (
            "SELECT {} FROM document_tag d WHERE d.org_id = p.org_id "
            "AND d.document_type = 'project' AND d.document_id = p.id "
        )
        rows = connection.execute(
            "SELECT p.id FROM project p WHERE p.org_id = %(org_id)s "
            "AND p.parent_id IS NULL AND p.status <> 'deleted' "
            f"AND ({held.format('count(DISTINCT d.group_id)')}"  # noqa: S608
            "AND d.tag_id = ANY(%(tags)s::uuid[])) = %(groups)s "
            f"AND NOT EXISTS ({held.format('1')}AND d.group_id = ANY(%(no_value)s::uuid[]))",
            LabelRepository(connection, scope).scoped_params(
                {
                    "tags": list(tags),
                    "groups": len({group_of[tag] for tag in tags}),
                    "no_value": list(no_value),
                }
            ),
        ).fetchall()
    return frozenset(cast(UUID, row[0]) for row in rows)


def not_reportable() -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail="Filter on a reporting dimension you can see.",
        checks={"problem": "not_reportable"},
    )
