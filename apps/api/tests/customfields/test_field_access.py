"""Field-level authorization, export and log exclusion for custom fields (E16-S03: CUS-008)."""

import logging
from uuid import uuid4

import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import DocumentKey
from flo.modules.customfields.service import (
    export_values,
    read_values,
    set_values,
    write_values,
)
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS, role_code
from flo.modules.identity.service import (
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
)
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService

from .conftest import admin, body, call, version
from .conftest import cf_db as cf_db
from .values_db import ON, Db
from .values_db import db as db

SECRET = "SENSITIVE-7F3A"
STORED = {"cost_code": "CC-1", "notes": "n", "bank_ref": "b"}


class Case:
    """A project-linked requisition with fields A (restricted), B (open) and C (sensitive)."""

    def __init__(self, db: Db) -> None:
        self.db = db
        self.unit = (
            OrgService(db.connection, db.scope(), db.actor)
            .create_unit(OrgUnitCreate(code="BU", name="BU", kind="bu"))
            .id
        )
        project, self.document = uuid4(), uuid4()
        self.identity = IdentityAuthorizationService(db.connection, db.scope(), db.actor)
        self.identity.register_scope(ScopeType.PROJECT, project, ScopeType.BU, self.unit)
        self.target = AuthorizationTarget(ScopeType.PROJECT, project, "requisition", self.document)
        self.a = self.define(
            "cost_code", read_permission="requisition.approve", edit_permission="requisition.edit"
        )
        self.define("notes")
        self.define("bank_ref", sensitive=True)
        db.set(self.document, STORED, "requisition")

    def define(self, key, **changes):
        return self.db.define(key, document_type="requisition", **changes)

    def be(self, role: str) -> None:
        """The one signed-in user holds only `role`, at the project's unit."""
        with tenant_transaction(self.db.connection, self.db.scope()):
            self.db.connection.execute(
                "DELETE FROM user_role WHERE org_id=%s AND user_id=%s",
                (self.db.org, self.db.actor),
            )
            roles = self.identity.seed_baseline_roles()
            self.identity.grant_role(
                self.db.actor,
                roles[role_code(role)].id,
                AuthorizationTarget(ScopeType.BU, self.unit),
            )

    def permits(self, target=None):
        def check(code: str) -> bool:
            with tenant_transaction(self.db.connection, self.db.scope()):
                return (
                    AuthorizationResolver(self.db.connection, self.db.scope())
                    .check(self.db.actor, code, target or self.target)
                    .allowed
                )

        return check

    def read(self, function=read_values, permits=None, document=None):
        return function(
            self.db.connection,
            self.db.scope(),
            "requisition",
            DocumentKey(document or self.document),
            permits or self.permits(),
        )

    def write(self, values, permits=None):
        return write_values(
            self.db.connection,
            self.db.scope(),
            AuditActor(ActorKind.USER, self.db.actor),
            "requisition",
            DocumentKey(self.document),
            permits=permits or self.permits(),
            unit_id=None,
            on=ON,
            document_currency="USD",
            values=values,
            creating=False,
            frozen=False,
        )

    def state(self):
        return (
            self.db.get(self.document, "requisition"),
            self.db.rows("SELECT key, values_count FROM custom_field_definition ORDER BY key"),
            self.db.rows("SELECT field_id, value_norm FROM custom_field_search ORDER BY 1, 2"),
            self.db.rows("SELECT count(*) FROM audit_log"),
        )

    def refused(self, values, status_code, label, permits=None) -> ProblemError:
        before = self.state()
        with pytest.raises(ProblemError) as caught:
            self.write(values, permits)
        assert caught.value.code is status_code
        assert caught.value.checks == {"problem": label}
        assert self.state() == before
        return caught.value


ALL, OPEN = {"cost_code", "notes", "bank_ref"}, {"notes", "bank_ref"}
MATRIX = [
    ("organization-administrator", ALL, True, {"cost_code", "notes"}),
    ("approver", ALL, False, {"cost_code", "notes"}),
    ("requestor", OPEN, False, {"notes"}),
    ("project-manager", OPEN, False, {"notes"}),
    ("auditor", OPEN, False, {"notes"}),
]


@pytest.mark.parametrize("role,readable,writes_a,exported", MATRIX)
def test_authorization_per_role(db: Db, role, readable, writes_a, exported):
    case = Case(db)
    held = BASELINE_ROLE_PERMISSIONS[role_code(role)]  # the matrix follows the catalogue
    assert ("requisition.approve" in held) == ("cost_code" in readable)
    case.be(role)
    assert set(case.read()) == readable
    assert set(case.read(export_values)) == exported
    if writes_a:
        assert case.write({"cost_code": "CC-2"})["cost_code"] == "CC-2"
    else:
        error = case.refused({"cost_code": "CC-2"}, ErrorCode.FORBIDDEN, "field_forbidden")
        assert error.errors[0].field == "custom_fields.cost_code"
    assert case.write({"notes": "changed"})["notes"] == "changed"


def test_edit_requires_read(db: Db):
    case = Case(db)
    case.define("approval_note", read_permission="requisition.approve")
    case.be("requestor")
    case.refused({"approval_note": "x"}, ErrorCode.FORBIDDEN, "field_forbidden")
    case.be("approver")
    assert case.write({"approval_note": "x"})["approval_note"] == "x"


def test_a_refusal_never_reveals_that_a_closed_field_holds_a_value(db: Db):
    case = Case(db)
    db.retire(case.a.id)
    case.be("requestor")
    for value in ("CC-2", None):
        case.refused({"cost_code": value}, ErrorCode.FORBIDDEN, "field_forbidden")
    case.be("organization-administrator")
    case.refused({"cost_code": "CC-2"}, ErrorCode.VALIDATION_FAILED, "field_closed")


def test_the_map_returned_by_a_write_is_filtered(db: Db):
    case = Case(db)
    case.be("requestor")
    assert case.write({"notes": "new"}) == {"notes": "new", "bank_ref": "b"}


def test_each_permission_code_is_asked_once_per_call(db: Db):
    case = Case(db)
    case.define("second", read_permission="requisition.approve")
    db.set(case.document, {"second": "s"}, "requisition")
    asked: list[str] = []

    def permits(code: str) -> bool:
        asked.append(code)
        return True

    for call_ in (
        lambda: case.read(permits=permits),
        lambda: case.read(export_values, permits),
        lambda: case.write({"cost_code": "CC-3", "second": "t"}, permits),
    ):
        asked.clear()
        call_()
        assert asked.count("requisition.approve") == 1
        assert len(asked) == len(set(asked))


def test_another_tenant_is_invisible(db: Db):
    case = Case(db)
    foreign = uuid4()
    db.define("theirs", org=db.org_b, document_type="requisition")
    db.set(foreign, {"theirs": "x"}, "requisition", org=db.org_b)
    case.be("organization-administrator")
    assert case.read(document=foreign) == {}
    assert case.read(export_values, document=foreign) == {}
    case.refused({"theirs": "y"}, ErrorCode.VALIDATION_FAILED, "unknown_field")
    elsewhere = case.permits(AuthorizationTarget.organization(db.org_b))
    assert elsewhere("requisition.approve") is False
    assert set(case.read(permits=elsewhere)) == OPEN


def test_no_value_reaches_a_log_the_audit_log_or_a_problem(db: Db, caplog):
    case = Case(db)
    caplog.set_level(logging.DEBUG)
    db.set(case.document, {"bank_ref": SECRET}, "requisition")
    case.be("requestor")
    case.write({"notes": SECRET})
    problems = [
        case.refused({"cost_code": SECRET}, ErrorCode.FORBIDDEN, "field_forbidden"),
        case.refused({"nope": SECRET}, ErrorCode.VALIDATION_FAILED, "unknown_field"),
    ]
    assert case.read()["bank_ref"] == SECRET
    assert "bank_ref" not in case.read(export_values)
    assert all(
        SECRET not in str(record.__dict__) + record.getMessage() for record in caplog.records
    )
    audit = db.rows("SELECT before::text, after::text, reason FROM audit_log")
    assert audit and SECRET not in str(audit)
    for error in problems:
        assert SECRET not in f"{error.detail} {error.errors}"


def test_definitions_carry_sensitive_and_restricted_fields_are_not_searchable(cf_db):
    actor = admin(cf_db)

    def send(method, path="", json=None, headers=None):
        return call(cf_db, actor, method, path, json, headers)

    def restricted(response):
        assert response.status_code == 422, response.text
        assert response.json()["checks"]["problem"] == "searchable_restricted"
        assert response.json()["errors"][0]["field"] == "searchable"

    created = send("POST", json=body(sensitive=True))
    assert created.status_code == 201, created.text
    assert send("GET", f"/{created.json()['id']}").json()["sensitive"] is True
    restricted(send("POST", json=body(key="s", sensitive=True, searchable=True)))
    restricted(send("POST", json=body(key="r", read_permission="master.read", searchable=True)))

    found = send("POST", json=body(key="found", searchable=True))
    path = f"/{found.json()['id']}"
    for change in ({"sensitive": True}, {"read_permission": "master.read"}):
        restricted(send("PATCH", path, change, version(found)))
    scope = Scope(cf_db.org_a)
    set_values(
        cf_db.connection,
        scope,
        AuditActor(ActorKind.USER, actor),
        "project",
        DocumentKey(uuid4()),
        permits=None,
        unit_id=None,
        on=ON,
        document_currency="USD",
        values={"found": "x"},
        creating=False,
        frozen=False,
    )

    def one(query):
        with tenant_transaction(cf_db.connection, scope):
            return cf_db.connection.execute(query, (found.json()["id"],)).fetchone()

    rows = "SELECT count(*) FROM custom_field_search WHERE field_id = %s"
    stored = (
        "SELECT values_count, (SELECT count(*) FROM custom_field_value WHERE fields ? 'found') "
        "FROM custom_field_definition WHERE id = %s"
    )
    assert one(rows) == (1,) and one(stored) == (1, 1)
    patched = send("PATCH", path, {"searchable": False, "sensitive": True}, version(found))
    assert patched.status_code == 200, patched.text
    assert patched.json()["sensitive"] is True
    assert one(rows) == (0,) and one(stored) == (1, 1)
    audit = one(
        "SELECT before, after FROM audit_log WHERE action = 'custom_field.update' "
        "AND target_id = %s"
    )
    assert (audit[0]["sensitive"], audit[1]["sensitive"]) == (False, True)
