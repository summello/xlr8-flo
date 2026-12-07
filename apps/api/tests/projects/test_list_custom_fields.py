"""E16-S12: custom field columns, values and filters on the project grid."""

import json
from urllib.parse import quote
from uuid import uuid4

from flo.modules.identity.models import AuthorizationTarget, ScopeType
from tests.authz.test_resolver import insert_identity, service_for

from .conftest import body, service, unit
from .test_custom_fields import create, define, send

SECRET, NOTE = "SECRET-7F3A", "NOTE-91B2"
OPTIONS = [{"code": "EU", "label": "Europe"}, {"code": "US", "label": "United States"}]
ELIGIBLE = ["cost_centre", "capex", "go_live", "flag", "regions"]
HIDDEN = ["secret", "board_note", "sponsor_ref", "old", "nope"]


def fields(db):
    from flo.kernel.tenancy.context import Scope
    from flo.modules.customfields.service import CustomFieldService

    define(db, "cost_centre", searchable=True, display_order=1)
    define(db, "capex", "money", searchable=True, display_order=2, validation={"currency": "USD"})
    define(db, "go_live", "date", searchable=True, display_order=3)
    define(db, "flag", "boolean", display_order=4)
    define(
        db,
        "regions",
        "multi_select",
        searchable=True,
        display_order=5,
        validation={"options": OPTIONS},
    )
    define(db, "secret", sensitive=True)
    define(db, "board_note", read_permission="project.update")
    define(db, "sponsor_ref", "reference", validation={"target": "project"})
    old = define(db, "old", searchable=True)
    CustomFieldService(db.connection, Scope(db.org_a), db.actor_id).retire(old.id, str(old.version))


def project(db, bu, custom=None):
    response = create(db, bu, custom or {})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def values_of(db, ids, viewer=None):
    query = "&".join(f"ids={id}" for id in ids)
    return send(db, "GET", f"/custom-field-values?{query}", viewer=viewer)


def listing(db, filters, extra="", viewer=None):
    raw = filters if isinstance(filters, str) else json.dumps(filters)
    return send(db, "GET", f"?cf={quote(raw)}{extra}", viewer=viewer)


def ids_of(response):
    assert response.status_code == 200, response.text
    page = response.json()
    assert page["total"] == len(page["rows"])
    return {row["id"] for row in page["rows"]}


def reader(db, name, scope_type, scope_id):
    from flo.kernel.tenancy.context import Scope

    viewer = insert_identity(db, name)
    with service_for(db, Scope(db.org_a), name) as identity:
        role = identity.create_role(name, name)
        identity.grant_permission(role.id, "project.read")
        identity.grant_role(viewer, role.id, AuthorizationTarget(scope_type, scope_id))
    return viewer


def test_columns_are_the_eligible_fields_only(project_db):
    db = project_db
    fields(db)
    response = send(db, "GET", "/custom-field-columns")
    assert response.status_code == 200, response.text
    assert [f["key"] for f in response.json()] == ELIGIBLE


def test_values_are_eligible_only_and_only_for_listable_projects(project_db):
    db = project_db
    bu, other = unit(db, "A"), unit(db, "B")
    fields(db)
    money = {"amount": "-5.00", "currency": "USD"}
    a = project(
        db,
        bu,
        {"cost_centre": "CC-1", "capex": money, "secret": SECRET, "board_note": NOTE},
    )
    empty = project(db, bu)
    outside = project(db, other, {"cost_centre": "CC-9"})
    deleted = project(db, bu)
    # Migration 0075 (soft delete) is not in this fixture; only its project status is needed.
    db.connection.execute("ALTER TABLE project DROP CONSTRAINT project_status_check")
    db.connection.execute("UPDATE project SET status='deleted' WHERE id=%s", (deleted,))

    response = values_of(db, [a, empty])
    assert response.status_code == 200, response.text
    assert response.json()["rows"] == [
        {"id": a, "values": {"cost_centre": "CC-1", "capex": money}},
        {"id": empty, "values": {}},
    ]
    assert SECRET not in response.text and NOTE not in response.text

    viewer = reader(db, "bu-a", ScopeType.BU, bu.id)
    narrowed = values_of(db, [outside, deleted, str(uuid4()), a], viewer=viewer)
    assert narrowed.status_code == 200, narrowed.text
    assert [row["id"] for row in narrowed.json()["rows"]] == [a]

    assert send(db, "GET", "/custom-field-values").status_code == 422
    assert values_of(db, [uuid4() for _ in range(51)]).status_code == 422
    assert values_of(db, [uuid4() for _ in range(50)]).status_code == 200


def test_filters_narrow_rows_and_total_together(project_db):
    db = project_db
    bu, other = unit(db, "A"), unit(db, "B")
    fields(db)

    def usd(amount):
        return {"amount": amount, "currency": "USD"}

    a = project(
        db,
        bu,
        {
            "cost_centre": "CC-10",
            "capex": usd("1500.00"),
            "go_live": "2026-01-31",
            "regions": ["EU"],
        },
    )
    b = project(
        db,
        other,
        {
            "cost_centre": "CC-11",
            "capex": usd("999.00"),
            "go_live": "2026-06-30",
            "regions": ["US"],
        },
    )
    c = project(db, bu, {"cost_centre": "ZZ-1"})
    db.connection.execute("UPDATE project SET status='active' WHERE id IN (%s, %s)", (a, b))

    prefix = [{"key": "cost_centre", "prefix": "CC-1"}]
    assert ids_of(send(db, "GET", "")) == ids_of(listing(db, [])) == {a, b, c}
    assert ids_of(listing(db, prefix)) == {a, b}
    first = listing(db, prefix, "&page_size=1").json()
    assert first["total"] == 2 and len(first["rows"]) == 1
    rest = listing(db, prefix, f"&page_size=1&cursor={first['next_cursor']}").json()
    assert rest["total"] == 2 and rest["next_cursor"] is None
    assert {first["rows"][0]["id"], rest["rows"][0]["id"]} == {a, b}

    assert ids_of(listing(db, [{"key": "capex", "gte": usd("1000.00")}])) == {a}
    assert ids_of(listing(db, [{"key": "go_live", "lte": "2026-02-01"}])) == {a}
    assert ids_of(listing(db, [{"key": "regions", "eq": "US"}])) == {b}
    assert ids_of(listing(db, prefix + [{"key": "regions", "eq": "EU"}])) == {a}
    assert ids_of(listing(db, prefix, f"&status=active&bu_id={other.id}")) == {b}
    assert ids_of(listing(db, [{"key": "cost_centre", "eq": "ZZ-1"}], "&status=active")) == set()

    viewer = reader(db, "bu-a-filter", ScopeType.BU, bu.id)
    only_b = [{"key": "cost_centre", "eq": "CC-11"}]
    assert ids_of(listing(db, only_b, viewer=viewer)) == set()


def test_filter_refusals_do_not_reveal_hidden_fields(project_db):
    db = project_db
    fields(db)
    bodies = []
    for key in HIDDEN:
        response = listing(db, [{"key": key, "eq": "x"}])
        assert response.status_code == 422, response.text
        problem = response.json()
        assert problem["errors"][0]["field"] == f"filters.{key}"
        assert problem["checks"]["problem"] == "not_filterable"
        problem.pop("correlation_id")
        bodies.append(json.dumps(problem, sort_keys=True).replace(key, "KEY"))
    assert len(set(bodies)) == 1

    unsearchable = listing(db, [{"key": "flag", "eq": True}])
    assert unsearchable.status_code == 422
    assert unsearchable.json()["checks"]["problem"] == "not_searchable"

    six = [{"key": "cost_centre", "eq": "x"}] * 6
    for raw in (
        "[",
        '{"key":"cost_centre"}',
        json.dumps(six),
        '[{"eq":"x"}]',
        '[{"key":"a","x":1}]',
    ):
        response = listing(db, raw)
        assert response.status_code == 422, raw
        assert response.json()["errors"][0]["field"] == "cf", raw
    assert listing(db, six[:5]).status_code == 200


def test_grid_field_routes_conceal_foreign_tenants(project_db):
    db = project_db
    own = project(db, unit(db, "A"))
    define(db, "mine")
    define(db, "theirs", org=db.org_b, searchable=True)
    foreign = str(service(db, db.org_b).create(body(unit(db, "F", db.org_b))).id)

    assert [f["key"] for f in send(db, "GET", "/custom-field-columns").json()] == ["mine"]
    response = values_of(db, [foreign, own])
    assert response.status_code == 200
    assert [row["id"] for row in response.json()["rows"]] == [own]
    refused = listing(db, [{"key": "theirs", "eq": "x"}])
    assert refused.json()["checks"]["problem"] == "not_filterable"

    nobody = insert_identity(db, "no-grant")
    assert send(db, "GET", "/custom-field-columns", viewer=nobody).json() == []
    assert values_of(db, [own], viewer=nobody).json() == {"rows": []}
