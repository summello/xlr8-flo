"""Propagation rules on definitions, and the two system write paths (E16-S04, CUS-004)."""

from uuid import uuid4

import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.service import DocumentKey, copy_values, propagate

from .conftest import admin, body, call, make, version
from .conftest import cf_db as cf_db
from .test_definitions import audits, problem
from .values_db import ON, Db
from .values_db import db as db

SECRET = "PROPAGATE-7F3A"


def target(**changes):
    return body(document_type="requisition", key="t") | changes


def test_rule_validation_on_post(cf_db):
    viewer = admin(cf_db)
    source = make(cf_db, key="src")
    number = make(cf_db, key="num", field_type="number")
    wrong_type = make(cf_db, document_type="requisition", key="other")
    guarded = make(cf_db, key="guarded", read_permission="master.read")
    hidden = make(cf_db, key="hidden", sensitive=True)
    retired = make(cf_db, key="old")
    assert (
        call(
            cf_db, viewer, "POST", f"/{retired.id}/retire", headers={"If-Match": '"1"'}
        ).status_code
        == 200
    )
    foreign = make(cf_db, cf_db.org_b, key="theirs")

    def post(**changes):
        return call(cf_db, viewer, "POST", json=target(**changes))

    for changes, label in (
        ({"document_type": "vendor", "propagate_from": str(source.id)}, "propagation_target"),
        ({"propagate_from": str(uuid4())}, "unknown_source"),
        ({"propagate_from": str(foreign.id)}, "unknown_source"),
        ({"propagate_from": str(wrong_type.id)}, "propagation_source"),
        ({"propagate_from": str(number.id)}, "propagation_type_mismatch"),
        ({"propagate_from": str(retired.id)}, "source_retired"),
        ({"propagate_from": str(guarded.id)}, "source_restricted"),
        ({"propagate_from": str(hidden.id)}, "source_restricted"),
    ):
        problem(post(**changes), 422, label, "propagate_from")
    created = post(propagate_from=str(source.id))
    assert created.status_code == 201, created.text
    read = call(cf_db, viewer, "GET", f"/{created.json()['id']}")
    assert read.json()["propagate_from"] == str(source.id)


def test_patch_sets_clears_and_does_not_recheck_an_unchanged_rule(cf_db):
    viewer = admin(cf_db)
    source = make(cf_db, key="src")
    number = make(cf_db, key="num", field_type="number")
    row = call(cf_db, viewer, "POST", json=target())
    path = f"/{row.json()['id']}"

    def patch(response, **changes):
        return call(cf_db, viewer, "PATCH", path, json=changes, headers=version(response))

    problem(patch(row, propagate_from=str(number.id)), 422, "propagation_type_mismatch")
    ruled = patch(row, propagate_from=str(source.id))
    assert ruled.status_code == 200 and ruled.json()["propagate_from"] == str(source.id)
    call(cf_db, viewer, "POST", f"/{source.id}/retire", headers={"If-Match": '"1"'})
    relabelled = patch(ruled, label="New label")
    assert relabelled.status_code == 200, relabelled.text
    cleared = patch(relabelled, propagate_from=None)
    assert cleared.status_code == 200 and cleared.json()["propagate_from"] is None
    assert audits(cf_db, "custom_field.update") == 3
    from flo.kernel.tenancy.rls import tenant_transaction

    with tenant_transaction(cf_db.connection, Scope(cf_db.org_a)):
        last = cf_db.connection.execute(
            "SELECT before, after FROM audit_log WHERE action = 'custom_field.update' "
            "ORDER BY occurred_at DESC LIMIT 1"
        ).fetchone()
    assert last == ({"propagate_from": str(source.id)}, {"propagate_from": None})


def run(db: Db, key: DocumentKey, project_id, document_type="requisition", org=None):
    propagate(
        db.connection,
        db.scope(org),
        AuditActor(ActorKind.USER, db.actor_b if org == db.org_b else db.actor),
        document_type,
        key,
        project_id=project_id,
        unit_id=None,
        on=ON,
        document_currency="USD",
    )


def test_a_wrong_document_type_and_a_second_copy_are_caller_bugs(db: Db):
    with pytest.raises(ValueError):
        run(db, DocumentKey(uuid4()), uuid4(), "rfq")
    db.define("a", document_type="purchase_order")
    old, new = uuid4(), uuid4()
    db.set(old, {"a": "x"}, "purchase_order")
    db.set(new, {"a": "y"}, "purchase_order")
    with pytest.raises(ValueError):
        copy_values(
            db.connection,
            db.scope(),
            AuditActor(ActorKind.USER, db.actor),
            "purchase_order",
            DocumentKey(old),
            DocumentKey(new),
        )
    assert db.get(new, "purchase_order") == {"a": "y"}


def test_another_organisations_project_gives_nothing(db: Db):
    theirs = db.define("s", org=db.org_b)
    project = uuid4()
    db.set(project, {"s": "foreign"}, org=db.org_b)
    mine = db.define("s")
    db.define("t", document_type="requisition", searchable=True, propagate_from=mine.id)
    document = uuid4()
    run(db, DocumentKey(document), project)
    assert db.get(document, "requisition") == {}
    assert db.find({"key": "t", "eq": "foreign"}, document_type="requisition") == set()
    run(db, DocumentKey(document), project)  # still nothing, and no audit row
    assert db.rows("SELECT count(*) FROM audit_log WHERE action = 'custom_field.propagated'") == [
        (0,)
    ]
    with pytest.raises(ProblemError) as refused:
        db.define("u", document_type="requisition", propagate_from=theirs.id)
    assert refused.value.checks["problem"] == "unknown_source"


def test_no_value_reaches_the_audit_log_or_a_problem(db: Db):
    source = db.define("s")
    db.define("fits", document_type="requisition", propagate_from=source.id)
    db.define(
        "short", document_type="requisition", validation={"max_length": 3}, propagate_from=source.id
    )
    project, document = uuid4(), uuid4()
    db.set(project, {"s": SECRET})
    run(db, DocumentKey(document), project)  # raises nothing
    assert db.get(document, "requisition") == {"fits": SECRET}
    logged = db.rows(
        "SELECT action, coalesce(before::text,'') || coalesce(after::text,'') "
        "|| coalesce(reason,'') FROM audit_log"
    )
    assert "custom_field.propagated" in {action for action, _ in logged}
    assert not [action for action, text in logged if SECRET in text]
