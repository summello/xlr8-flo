"""Rule routes: versions, If-Match, authorization and tenancy (E16-S05, CUS-005/006/007)."""

from uuid import uuid4

import pytest

from tests.authz.test_resolver import insert_identity

from .conftest import admin, call, make, reader
from .conftest import cf_db as cf_db

ADD = {"calc": {"add": [{"field": "a"}, {"field": "b"}]}}


def fields(db, **extra):
    admin(db)
    for key in ("a", "b", "c"):
        make(db, key=key, document_type="requisition", field_type="number")
    return make(db, key="t", document_type="requisition", field_type="number", **extra)


def publish(db, target, expression, match, viewer=None):
    return call(
        db,
        viewer or db.actor_id,
        "POST",
        f"/{target.id}/rule",
        {"expression": expression},
        {"If-Match": match} if match is not None else None,
    )


def test_versions_if_match_and_retire(cf_db):
    t = fields(cf_db)
    assert publish(cf_db, t, ADD, None).status_code == 400
    first = publish(cf_db, t, ADD, '"0"')
    assert first.status_code == 201 and first.headers["ETag"] == '"1"'
    assert first.json()["operand_ids"] and first.json()["expression"] == ADD
    stale = publish(cf_db, t, ADD, '"0"')
    assert (stale.status_code, stale.json()["checks"]["problem"]) == (409, "stale_version")
    second = publish(cf_db, t, {"calc": {"sub": [{"field": "a"}, {"field": "b"}]}}, '"1"')
    assert second.status_code == 201 and second.json()["version"] == 2
    listed = call(cf_db, cf_db.actor_id, "GET", f"/{t.id}/rule")
    assert [v["version"] for v in listed.json()] == [1, 2] and listed.headers["ETag"] == '"2"'
    retired = call(
        cf_db, cf_db.actor_id, "POST", f"/{t.id}/rule/retire", headers={"If-Match": '"2"'}
    )
    assert retired.status_code == 200 and retired.json()["expression"] is None
    assert retired.json()["version"] == 3 and retired.headers["ETag"] == '"3"'
    again = call(cf_db, cf_db.actor_id, "POST", f"/{t.id}/rule/retire", headers={"If-Match": '"3"'})
    assert (again.status_code, again.json()["checks"]["problem"]) == (409, "no_active_rule")
    back = publish(cf_db, t, ADD, '"3"')
    assert back.status_code == 201 and back.json()["version"] == 4


def test_publish_reports_the_failing_check_with_its_path(cf_db):
    t = fields(cf_db)
    bad = publish(cf_db, t, {"calc": {"add": [{"field": "a"}, {"field": "zz"}]}}, '"0"')
    assert (bad.status_code, bad.json()["checks"]["problem"]) == (422, "unknown_operand")
    shape = publish(cf_db, t, {"calc": {"sub": [{"field": "a"}]}}, '"0"')
    assert shape.json()["errors"][0]["field"] == "expression.calc.sub"
    assert publish(cf_db, t, {"calc": {"const": 12}}, '"0"').json()["checks"]["problem"] == (
        "invalid_decimal"
    )


def test_cycles_name_their_path(cf_db):
    admin(cf_db)
    made = {
        key: make(cf_db, key=key, document_type="requisition", field_type="number")
        for key in ("a", "b", "c", "subtotal", "total")
    }
    assert (
        publish(
            cf_db, made["subtotal"], {"calc": {"mul": [{"field": "a"}, {"field": "b"}]}}, '"0"'
        ).status_code
        == 201
    )
    assert (
        publish(
            cf_db, made["total"], {"calc": {"add": [{"field": "subtotal"}, {"field": "c"}]}}, '"0"'
        ).status_code
        == 201
    )
    loop = publish(
        cf_db, made["subtotal"], {"calc": {"mul": [{"field": "total"}, {"field": "b"}]}}, '"1"'
    )
    assert loop.status_code == 422 and loop.json()["checks"] == {
        "problem": "rule_cycle",
        "path": "subtotal → total → subtotal",
    }
    selfish = publish(cf_db, made["a"], {"calc": {"add": [{"field": "a"}, {"field": "b"}]}}, '"0"')
    assert selfish.json()["checks"]["path"] == "a → a"


def test_authorization_per_role(cf_db):
    t = fields(cf_db)
    plain = reader(cf_db)
    for path in ("", "/retire"):
        response = call(
            cf_db, plain, "POST", f"/{t.id}/rule{path}", {"expression": ADD}, {"If-Match": '"0"'}
        )
        assert response.status_code == 403
    assert call(cf_db, plain, "GET", f"/{t.id}/rule").status_code == 200
    stranger = insert_identity(cf_db, "stranger")  # master.read nowhere
    assert call(cf_db, stranger, "GET", f"/{t.id}/rule").status_code == 404


def test_rule_routes_conceal_foreign_tenants(cf_db):
    admin(cf_db)
    foreign = make(
        cf_db, org=cf_db.org_b, key="f", document_type="requisition", field_type="number"
    )
    path = f"/{foreign.id}/rule"
    root = cf_db.actor_id
    assert call(cf_db, root, "GET", path).status_code == 404
    assert (
        call(cf_db, root, "POST", path, {"expression": ADD}, {"If-Match": '"0"'}).status_code == 404
    )
    assert (
        call(cf_db, root, "POST", path + "/retire", headers={"If-Match": '"1"'}).status_code == 404
    )
    mine = make(cf_db, key="t", document_type="requisition", field_type="number")
    make(cf_db, org=cf_db.org_b, key="only_b", document_type="requisition", field_type="number")
    leak = publish(cf_db, mine, {"calc": {"field": "only_b"}}, '"0"')
    assert (leak.status_code, leak.json()["checks"]["problem"]) == (422, "unknown_operand")
    assert call(cf_db, root, "GET", f"/{uuid4()}/rule").status_code == 404


@pytest.mark.parametrize("path", ["/rule", "/rule/retire"])
def test_unknown_ids_are_404_for_the_administrator(cf_db, path):
    admin(cf_db)
    response = call(
        cf_db, cf_db.actor_id, "POST", f"/{uuid4()}{path}", {"expression": ADD}, {"If-Match": '"0"'}
    )
    assert response.status_code == 404
