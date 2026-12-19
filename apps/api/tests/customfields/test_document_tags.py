"""Tags on documents: rules, field-level access, audit, required and concurrency (E16-S07)."""

import time
from collections import Counter
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.models import LabelRepository
from flo.modules.customfields.schemas import LabelGroupCreate, LabelTagCreate
from flo.modules.customfields.service import (
    LabelService,
    export_tags,
    export_tags_many,
    missing_required,
    read_tags,
    set_tags,
)
from flo.modules.identity.service import (
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
)
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService

from .values_db import Db, Worker
from .values_db import db as db


def allow(code: str) -> bool:
    return True


def unit(db: Db, code: str, parent: UUID | None = None) -> UUID:
    return (
        OrgService(db.connection, db.scope(), db.actor)
        .create_unit(
            OrgUnitCreate(code=code, name=code, kind="ou" if parent else "bu", parent_id=parent)
        )
        .id
    )


def labels(db: Db) -> LabelService:
    return LabelService(db.connection, db.scope(), db.actor)


def group(db: Db, name: str, *tags: str, **changes):
    """A group on requisitions and its tags' ids."""
    made = labels(db).create_group(
        LabelGroupCreate.model_validate(
            {"name": name, "selection": "single", "document_types": ["requisition"]} | changes
        )
    )
    return made.id, [labels(db).create_tag(made.id, LabelTagCreate(name=t)).id for t in tags]


def put(db: Db, document: UUID, groups, *, connection=None, **changes):
    arguments = {"unit_id": None, "permits": allow, "final": False} | changes
    return set_tags(
        connection or db.connection,
        db.scope(),
        AuditActor(ActorKind.USER, db.actor),
        "requisition",
        document,
        groups=groups,
        **arguments,
    )


def state(db: Db):
    return (
        db.rows("SELECT document_id, group_id, tag_id FROM document_tag ORDER BY 1, 2, 3"),
        db.rows("SELECT count(*) FROM audit_log"),
    )


def refused(db: Db, document: UUID, groups, label: str, **changes) -> ProblemError:
    before = state(db)
    with pytest.raises(ProblemError) as caught:
        put(db, document, groups, **changes)
    assert caught.value.checks == {"problem": label}
    assert state(db) == before
    return caught.value


def names(tags) -> set[str]:
    return {tag.group_name for tag in tags}


def retire_tag(db: Db, group_id: UUID, tag_id: UUID) -> None:
    labels(db).retire_tag(group_id, tag_id, '"1"')


def test_single_select_retired_tags_and_closed_groups(db):
    document = uuid4()
    one, (a, b) = group(db, "One", "a", "b")
    many, (c, d) = group(db, "Many", "c", "d", selection="multi")
    refused(db, document, {one: [a, b]}, "single_select")
    put(db, document, {one: [a], many: [c]})
    retire_tag(db, many, c)
    refused(db, uuid4(), {many: [c]}, "tag_retired")
    # a held retired tag stays while another is added; groups not named keep their tags
    result = put(db, document, {many: [c, d]})
    assert [(t.tag_name, t.tag_retired) for t in result] == [
        ("c", True),
        ("d", False),
        ("a", False),
    ]
    before = state(db)
    put(db, document, {many: [c, d], one: [a]})
    assert state(db) == before  # unchanged: no row, no audit
    labels(db).retire_group(one, '"1"')
    refused(db, document, {one: [b]}, "group_closed")
    kept = read_tags(db.connection, db.scope(), "requisition", document, allow)
    assert [t.group_retired for t in kept if t.group_id == one] == [True]


def test_scope_applicability_and_ownership_of_tags(db):
    parent = unit(db, "BU")
    child = unit(db, "OU", parent)
    sibling = unit(db, "SIB")
    scoped, (a,) = group(db, "Scoped", "a", unit_id=parent)
    other, _ = group(db, "Other", "b")
    vendors, (v,) = group(db, "Vendors", "v", document_types=["vendor"])
    refused(db, uuid4(), {scoped: [a]}, "group_closed")
    refused(db, uuid4(), {scoped: [a]}, "group_closed", unit_id=sibling)
    assert names(put(db, uuid4(), {scoped: [a]}, unit_id=child)) == {"Scoped"}
    refused(db, uuid4(), {vendors: [v]}, "group_not_applicable")
    refused(db, uuid4(), {other: [a]}, "unknown_tag")
    refused(db, uuid4(), {uuid4(): []}, "unknown_group")
    with pytest.raises(ValueError, match="not a tag document type"):
        read_tags(db.connection, db.scope(), "purchase_order_line", uuid4(), allow)


def test_a_final_document_cannot_lose_a_required_tag(db):
    document = uuid4()
    one, (a,) = group(db, "One", "a", required_on=["requisition"])
    put(db, document, {one: [a]}, final=True)
    refused(db, document, {one: []}, "required", final=True)
    assert put(db, document, {one: []}, final=False) == []


def test_missing_required_lists_only_active_in_scope_untagged_groups(db):
    parent = unit(db, "BU")
    sibling = unit(db, "SIB")
    required = {"required_on": ["requisition"]}
    wanted, _ = group(db, "Wanted", **required)
    scoped, _ = group(db, "Scoped", unit_id=parent, **required)
    tagged, (t,) = group(db, "Tagged", "t", **required)
    retired, _ = group(db, "Retired", **required)
    group(db, "Away", unit_id=sibling, **required)
    group(db, "Elsewhere", document_types=["requisition", "vendor"], required_on=["vendor"])
    labels(db).retire_group(retired, '"1"')
    document = uuid4()
    put(db, document, {tagged: [t]})

    def missing(unit_id):
        found = missing_required(db.connection, db.scope(), "requisition", document, unit_id)
        return [g.id for g in found]

    assert missing(parent) == sorted([wanted, scoped])
    assert missing(None) == [wanted]


class Field:
    """Groups R (restricted), S (sensitive) and P (open), tagged by the administrator."""

    def __init__(self, db: Db) -> None:
        self.db = db
        self.unit = unit(db, "BU")
        self.document = uuid4()
        self.target = AuthorizationTarget(ScopeType.BU, self.unit, "requisition", self.document)
        self.identity = IdentityAuthorizationService(db.connection, db.scope(), db.actor)
        self.r, (self.r1, self.r2) = group(
            db,
            "R",
            "r1",
            "r2",
            read_permission="requisition.approve",
            edit_permission="requisition.edit",
        )
        self.s, (self.s1,) = group(db, "S", "s1", sensitive=True)
        self.p, (self.p1, self.p2) = group(db, "P", "p1", "p2")
        put(db, self.document, {self.r: [self.r1], self.s: [self.s1], self.p: [self.p1]})

    def holding(self, *permissions: str):
        """The signed-in user holds only these permissions, at the document's unit."""
        db = self.db
        with tenant_transaction(db.connection, db.scope()):
            db.connection.execute(
                "DELETE FROM user_role WHERE org_id=%s AND user_id=%s", (db.org, db.actor)
            )
            role = self.identity.create_role(f"r{uuid4().hex[:8]}", "Test role")
            for permission in permissions:
                self.identity.grant_permission(role.id, permission)
            self.identity.grant_role(
                db.actor, role.id, AuthorizationTarget(ScopeType.BU, self.unit)
            )

        def permits(code: str) -> bool:
            with tenant_transaction(db.connection, db.scope()):
                return (
                    AuthorizationResolver(db.connection, db.scope())
                    .check(db.actor, code, self.target)
                    .allowed
                )

        return permits

    def read(self, permits, function=read_tags):
        return names(
            function(self.db.connection, self.db.scope(), "requisition", self.document, permits)
        )


def test_restricted_groups_are_omitted_and_edit_requires_read(db):
    case = Field(db)

    approver = case.holding("requisition.approve")
    assert case.read(approver) == {"R", "S", "P"}
    error = refused(db, case.document, {case.r: [case.r2]}, "tag_forbidden", permits=approver)
    assert error.code is ErrorCode.FORBIDDEN
    assert error.errors[0].field == f"tags.{case.r}"
    # refused before any tag lookup: an unknown tag answers the same 403
    refused(db, case.document, {case.r: [uuid4()]}, "tag_forbidden", permits=approver)

    requestor = case.holding("requisition.edit")
    assert case.read(requestor) == {"S", "P"}
    refused(db, case.document, {case.r: [case.r2]}, "tag_forbidden", permits=requestor)
    result = put(db, case.document, {case.p: [case.p2]}, permits=requestor)
    assert names(result) == {"S", "P"}

    administrator = case.holding("requisition.approve", "requisition.edit")
    assert case.read(administrator, export_tags) == {"R", "P"}


def test_permits_is_asked_once_per_code(db):
    case = Field(db)
    r2, (x,) = group(db, "R2", "x", read_permission="requisition.approve")
    put(db, case.document, {r2: [x]})
    calls: Counter[str] = Counter()

    def counting(code: str) -> bool:
        calls[code] += 1
        return True

    assert case.read(counting) == {"R", "R2", "S", "P"}
    assert calls == {"requisition.approve": 1}


def test_audit_names_ids_only_and_hides_restricted_changes(db):
    case = Field(db)
    put(db, case.document, {case.r: [case.r2], case.p: [case.p2]})
    [(after,)] = db.rows(
        "SELECT after FROM audit_log WHERE action = 'document_tags.set' AND target_id = %s "
        "ORDER BY id DESC LIMIT 1",
        (case.document,),
    )
    entries = {entry["group_id"]: entry for entry in after["groups"]}
    assert entries == {
        str(case.r): {"group_id": str(case.r)},
        str(case.p): {
            "group_id": str(case.p),
            "added": [str(case.p2)],
            "removed": [str(case.p1)],
        },
    }
    for name in ("r1", "r2", "p1", "p2"):
        assert f'"{name}"' not in str(after) and f"'{name}'" not in str(after)


def test_concurrent_writes_on_one_document_keep_single_select(db):
    document = uuid4()
    one, (a, b) = group(db, "One", "a", "b")
    worker = Worker(db, lambda connection: put(db, document, {one: [b]}, connection=connection))
    with tenant_transaction(db.connection, db.scope()):
        put(db, document, {one: [a]})
        worker.start()
        deadline = time.monotonic() + 10
        while worker.is_alive() and time.monotonic() < deadline:
            waiting = db.connection.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted"
            ).fetchone()
            if waiting[0]:
                break
            time.sleep(0.05)
    worker.finish()
    assert db.rows("SELECT tag_id FROM document_tag WHERE group_id = %s", (one,)) == [(b,)]


def test_export_tags_many_equals_the_per_document_read_in_one_query(db, monkeypatch):
    open_group, (a, b) = group(db, "Open", "a", "b", selection="multi")
    secret, (s1,) = group(db, "Secret", "s1", sensitive=True)
    ids = [uuid4() for _ in range(50)]
    for index, document in enumerate(ids[:-1]):  # the last holds nothing
        put(db, document, {open_group: [a, b] if index % 2 else [b], secret: [s1]})
    scope = db.scope()

    statements: list[str] = []

    class Recording(psycopg.Cursor):
        def execute(self, query, *args, **kwargs):
            statements.append(str(query))
            return super().execute(query, *args, **kwargs)

    monkeypatch.setattr(db.connection, "cursor_factory", Recording)
    many = export_tags_many(db.connection, scope, "requisition", ids, allow)
    monkeypatch.undo()
    assert len([q for q in statements if "document_tag" in q]) == 1, statements
    assert set(many) == set(ids)
    assert not many[ids[-1]]
    for document in ids:
        assert many[document] == export_tags(db.connection, scope, "requisition", document, allow)
    assert all(t.group_name == "Open" for tags in many.values() for t in tags)


def test_held_many_with_no_ids_issues_no_query(db):
    class Refuses:
        def execute(self, *args, **kwargs):
            raise AssertionError("a query ran")

    assert LabelRepository(Refuses(), db.scope()).held_many("requisition", []) == {}
