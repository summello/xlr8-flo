"""Custom field definition routes and service (E16-S01: CUS-001, 002, 003, 010)."""

import threading
from datetime import date
from uuid import uuid4

import psycopg
import pytest

from flo.kernel.errors import ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.service import definitions_for, get_definition, validate_value
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.identity.service import is_permission_code
from flo.modules.org.schemas import OrgUnitCreate, OrgUnitPatch
from flo.modules.org.service import OrgService

from .conftest import admin, body, call, make, reader, version
from .conftest import cf_db as cf_db

OPTIONS = [{"code": "A", "label": "Alpha"}, {"code": "B", "label": "Beta"}]
NINE = [
    ("text", {"max_length": 5}, "ok", "toolong!"),
    ("number", {"decimal_places": 1}, "1.5", "1.55"),
    ("money", {"currency": "USD"}, {"amount": "1.50", "currency": "USD"}, "1.50"),
    ("date", {}, "2026-02-28", "2026-02-30"),
    ("datetime", {}, "2026-02-28T10:00:00Z", "2026-02-28T10:00:00"),
    ("boolean", {}, True, "yes"),
    ("single_select", {"options": OPTIONS}, "A", "Z"),
    ("multi_select", {"options": OPTIONS}, ["A", "B"], ["A", "A"]),
    ("reference", {"target": "vendor"}, None, "0f8fad5b-d9cb-469f-a165-70867728950e"),
]


def problem(response, status, label=None, field=None):
    assert response.status_code == status, response.text
    if label:
        assert response.json()["checks"]["problem"] == label
    if field:
        assert response.json()["errors"][0]["field"] == field


def post(db, **changes):
    return call(db, admin(db), "POST", json=body(**changes))


def audits(db, action):
    with tenant_transaction(db.connection, Scope(db.org_a)):
        return db.connection.execute(
            "SELECT count(*) FROM audit_log WHERE action = %s", (action,)
        ).fetchone()[0]


@pytest.mark.parametrize("field_type,rule,good,bad", NINE)
def test_every_type_accepts_a_valid_default_and_refuses_an_invalid_one(
    cf_db, field_type, rule, good, bad
):
    admin(cf_db)
    key = field_type
    ok = post(cf_db, key=key, field_type=field_type, validation=rule, default_value=good)
    assert ok.status_code == 201, ok.text
    assert ok.headers["ETag"] == '"1"' and ok.json()["version"] == 1
    refused = post(cf_db, key=key + "_x", field_type=field_type, validation=rule, default_value=bad)
    problem(refused, 422, "invalid_default", "default_value")


def test_a_reference_never_has_a_default(cf_db):
    problem(
        post(
            cf_db,
            field_type="reference",
            validation={"target": "vendor"},
            default_value="0f8fad5b-d9cb-469f-a165-70867728950e",
        ),
        422,
        field="default_value",
    )


def test_number_default_must_be_a_decimal_string_within_places(cf_db):
    for default in ("12.345", 12.34, "1e2", "NaN"):
        response = post(
            cf_db, field_type="number", validation={"decimal_places": 2}, default_value=default
        )
        problem(response, 422, field="default_value")
    assert (
        post(
            cf_db, field_type="number", validation={"decimal_places": 2}, default_value="12.34"
        ).status_code
        == 201
    )


def test_money_rules_follow_the_currency_exponent_and_refuse_instead_of_rounding(cf_db):
    def money(key, currency, amount, default_currency=None):
        return post(
            cf_db,
            key=key,
            field_type="money",
            validation={"currency": currency},
            default_value={"amount": amount, "currency": default_currency or currency},
        )

    assert money("jpy_ok", "JPY", "10").status_code == 201
    problem(money("jpy_bad", "JPY", "10.5"), 422, field="default_value")
    problem(money("jpy_usd", "JPY", "10", "USD"), 422, field="default_value")
    assert money("kwd_ok", "KWD", "1.234").status_code == 201
    problem(money("kwd_bad", "KWD", "1.2345"), 422, field="default_value")
    problem(
        post(
            cf_db,
            field_type="money",
            default_value={"amount": "1", "currency": "USD"},
        ),
        422,
        "default_needs_currency",
        "default_value",
    )
    problem(
        post(cf_db, field_type="money", validation={"currency": "XYZ"}),
        422,
        "unknown_currency",
        "validation.currency",
    )


def test_validation_keys_are_closed_per_type(cf_db):
    problem(
        post(cf_db, field_type="date", validation={"min": "x"}),
        422,
        "unknown_validation_key",
        "validation.min",
    )
    problem(
        post(cf_db, validation={"min_length": 5, "max_length": 2}),
        422,
        field="validation.min_length",
    )


def test_reference_targets(cf_db):
    ok = post(cf_db, field_type="reference", validation={"target": "master:department"})
    assert ok.status_code == 201
    problem(
        post(cf_db, key="bad", field_type="reference", validation={"target": "master:nope"}),
        422,
        field="validation.target",
    )
    assert (
        post(cf_db, key="v", field_type="reference", validation={"target": "vendor"}).status_code
        == 201
    )


def test_create_validates_unit_permissions_dates_and_shape(cf_db):
    service = OrgService(cf_db.connection, Scope(cf_db.org_a), cf_db.actor_id)
    live = service.create_unit(OrgUnitCreate(code="BU", name="BU", kind="bu"))
    dead = service.create_unit(OrgUnitCreate(code="OLD", name="Old", kind="bu"))
    service.update_unit(dead.id, OrgUnitPatch(active=False))
    problem(post(cf_db, unit_id=str(uuid4())), 422, "unknown_unit", "unit_id")
    problem(post(cf_db, key="b", unit_id=str(dead.id)), 422, "inactive_unit", "unit_id")
    assert post(cf_db, key="c", unit_id=str(live.id)).status_code == 201
    problem(
        post(cf_db, key="d", read_permission="nope.x"), 422, "unknown_permission", "read_permission"
    )
    problem(
        post(cf_db, key="e", effective_from="2026-05-01", effective_to="2026-04-01"),
        422,
        field="effective_to",
    )
    for changes in ({"help_text": "  "}, {"key": "Bad Key"}, {"document_type": "nope"}, {"x": 1}):
        assert post(cf_db, **changes).status_code == 422


def test_duplicate_key_conflicts_even_when_retired(cf_db):
    first = post(cf_db)
    problem(post(cf_db), 409, "duplicate_key")
    retired = call(
        cf_db, admin(cf_db), "POST", f"/{first.json()['id']}/retire", headers=version(first)
    )
    assert retired.status_code == 200
    problem(post(cf_db), 409, "duplicate_key")


def test_two_concurrent_creates_give_one_201_and_one_409(cf_db):
    from flo.modules.customfields.schemas import FieldDefinitionCreate
    from flo.modules.customfields.service import CustomFieldService

    info = cf_db.connection.info
    outcomes: list[object] = []
    barrier = threading.Barrier(2)

    def attempt():
        with (
            psycopg.connect(info.dsn, password=info.password, autocommit=True) as connection,
            correlation_context("concurrent-create"),
        ):
            barrier.wait()
            try:
                CustomFieldService(connection, Scope(cf_db.org_a), cf_db.actor_id).create(
                    FieldDefinitionCreate.model_validate(body())
                )
                outcomes.append("created")
            except ProblemError as error:
                outcomes.append(error.checks["problem"])

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(map(str, outcomes)) == ["created", "duplicate_key"]


def test_patch_rules_option_history_and_immutable_fields(cf_db):
    admin(cf_db)
    made = post(cf_db, key="pick", field_type="single_select", validation={"options": OPTIONS})
    id_ = made.json()["id"]

    def patch(response, json, headers=None):
        return call(
            cf_db,
            cf_db.actor_id,
            "PATCH",
            f"/{id_}",
            json,
            version(response) if headers is None else headers,
        )

    problem(patch(made, {"validation": {"options": OPTIONS[:1]}}), 422, "option_removed")
    retired_b = patch(
        made,
        {"validation": {"options": [OPTIONS[0], {"code": "B", "label": "Beta", "retired": True}]}},
    )
    assert retired_b.status_code == 200 and retired_b.json()["version"] == 2
    definition = get_definition(cf_db.connection, Scope(cf_db.org_a), retired_b.json()["id"])
    with pytest.raises(ProblemError) as caught:
        validate_value(definition, "B")
    assert caught.value.checks == {"problem": "retired_option"}
    assert validate_value(definition, "A") == "A"
    relabel = patch(
        retired_b,
        {
            "validation": {
                "options": [
                    {"code": "A", "label": "Alfa"},
                    {"code": "B", "label": "B2", "retired": True},
                ]
            }
        },
    )
    assert relabel.status_code == 200
    for forbidden in ("key", "document_type", "field_type"):
        problem(patch(relabel, {forbidden: "x"}), 422, field=forbidden)
    problem(patch(relabel, {"label": "X"}, {}), 400, "if_match_required")
    assert patch(relabel, {"label": "X"}, {"If-Match": "abc"}).status_code == 400
    problem(patch(relabel, {"label": "X"}, {"If-Match": '"1"'}), 409, "stale_version")
    problem(patch(relabel, {"label": None}), 422)
    ok = patch(relabel, {"label": "Renamed", "required": True, "display_order": 7})
    assert ok.json()["label"] == "Renamed" and ok.json()["version"] == 4


def test_a_patch_that_breaks_the_stored_default_is_refused(cf_db):
    made = post(cf_db, field_type="text", validation={"max_length": 10}, default_value="abcdefgh")
    response = call(
        cf_db,
        cf_db.actor_id,
        "PATCH",
        f"/{made.json()['id']}",
        {"validation": {"max_length": 3}},
        version(made),
    )
    problem(response, 422, "invalid_default", "default_value")


def test_retire_is_final_and_the_definition_stays_readable(cf_db):
    made = post(cf_db)
    id_ = made.json()["id"]
    retired = call(cf_db, cf_db.actor_id, "POST", f"/{id_}/retire", headers=version(made))
    assert retired.status_code == 200
    assert retired.json()["retired_at"] and retired.json()["version"] == 2
    again = call(cf_db, cf_db.actor_id, "POST", f"/{id_}/retire", headers=version(retired))
    problem(again, 409, "already_retired")
    problem(call(cf_db, cf_db.actor_id, "POST", f"/{id_}/retire", headers={"If-Match": "9"}), 409)
    problem(
        call(cf_db, cf_db.actor_id, "PATCH", f"/{id_}", {"label": "X"}, version(retired)),
        409,
        "retired",
    )
    assert call(cf_db, cf_db.actor_id, "GET", f"/{id_}").status_code == 200
    assert call(cf_db, cf_db.actor_id, "GET").json() == []
    listed = call(cf_db, cf_db.actor_id, "GET", "?include_retired=true").json()
    assert [row["id"] for row in listed] == [id_]
    assert (
        definitions_for(cf_db.connection, Scope(cf_db.org_a), "project", None, date(2026, 6, 1))
        == []
    )


def test_definitions_for_golden_list(cf_db):
    service = OrgService(cf_db.connection, Scope(cf_db.org_a), cf_db.actor_id)
    bu = service.create_unit(OrgUnitCreate(code="BU", name="BU", kind="bu"))
    child = service.create_unit(OrgUnitCreate(code="OU", name="OU", kind="ou", parent_id=bu.id))
    other = service.create_unit(OrgUnitCreate(code="BU2", name="BU2", kind="bu"))
    admin(cf_db)
    common = {"effective_from": "2026-01-01"}
    make(cf_db, key="org_f", display_order=3, **common)
    make(cf_db, key="bu_f", display_order=1, unit_id=bu.id, **common)
    make(cf_db, key="child_f", display_order=1, unit_id=child.id, **common)
    make(cf_db, key="other_f", unit_id=other.id, **common)
    make(cf_db, key="future_f", effective_from=date(2027, 1, 1))
    make(cf_db, key="ended_f", effective_from=date(2025, 1, 1), effective_to=date(2026, 1, 1))
    dead = make(cf_db, key="retired_f", **common)
    call(cf_db, cf_db.actor_id, "POST", f"/{dead.id}/retire", headers={"If-Match": "1"})
    make(cf_db, key="task_f", document_type="requisition", **common)
    on = date(2026, 6, 1)
    scope = Scope(cf_db.org_a)
    keys = lambda unit: [  # noqa: E731
        d.key for d in definitions_for(cf_db.connection, scope, "project", unit, on)
    ]
    assert keys(child.id) == ["bu_f", "child_f", "org_f"]
    assert keys(bu.id) == ["bu_f", "org_f"]
    assert keys(None) == ["org_f"]


def test_authorization_by_role_and_scope(cf_db):
    root = admin(cf_db)
    service = OrgService(cf_db.connection, Scope(cf_db.org_a), cf_db.actor_id)
    x = service.create_unit(OrgUnitCreate(code="X", name="X", kind="bu"))
    y = service.create_unit(OrgUnitCreate(code="Y", name="Y", kind="bu"))
    org_wide = call(cf_db, root, "POST", json=body(key="org_wide"))
    in_x = call(cf_db, root, "POST", json=body(key="in_x", unit_id=str(x.id)))
    in_y = call(cf_db, root, "POST", json=body(key="in_y", unit_id=str(y.id)))
    assert {r.status_code for r in (org_wide, in_x, in_y)} == {201}

    plain = reader(cf_db)  # master.read, not master.manage
    assert call(cf_db, plain, "POST", json=body(key="n")).status_code == 403
    assert (
        call(
            cf_db, plain, "PATCH", f"/{org_wide.json()['id']}", {"label": "Z"}, version(org_wide)
        ).status_code
        == 403
    )
    assert (
        call(
            cf_db, plain, "POST", f"/{org_wide.json()['id']}/retire", headers=version(org_wide)
        ).status_code
        == 403
    )
    assert len(call(cf_db, plain, "GET").json()) == 3
    assert call(cf_db, plain, "GET", f"/{in_y.json()['id']}").status_code == 200

    only_x = reader(cf_db, AuthorizationTarget(ScopeType.BU, x.id), "only-x")
    keys = [row["key"] for row in call(cf_db, only_x, "GET").json()]
    assert keys == ["in_x", "org_wide"]
    assert call(cf_db, only_x, "GET", f"/{in_x.json()['id']}").status_code == 200
    assert call(cf_db, only_x, "GET", f"/{in_y.json()['id']}").status_code == 404

    from tests.authz.test_resolver import insert_identity

    nobody = insert_identity(cf_db, "nobody")
    empty = call(cf_db, nobody, "GET")
    assert empty.status_code == 200 and empty.json() == []
    assert call(cf_db, nobody, "GET", f"/{org_wide.json()['id']}").status_code == 404
    assert call(cf_db, root, "GET", "?document_type=nope").status_code == 422


def test_each_write_audits_once_and_a_failed_write_audits_nothing(cf_db):
    made = post(cf_db)
    assert audits(cf_db, "custom_field.create") == 1
    post(cf_db, key="b", help_text=" ")
    assert audits(cf_db, "custom_field.create") == 1
    patched = call(
        cf_db, cf_db.actor_id, "PATCH", f"/{made.json()['id']}", {"label": "N"}, version(made)
    )
    assert audits(cf_db, "custom_field.update") == 1
    call(cf_db, cf_db.actor_id, "POST", f"/{made.json()['id']}/retire", headers=version(patched))
    assert audits(cf_db, "custom_field.retire") == 1
    with tenant_transaction(cf_db.connection, Scope(cf_db.org_a)):
        before, after = cf_db.connection.execute(
            "SELECT before, after FROM audit_log WHERE action = 'custom_field.update'"
        ).fetchone()
    assert before == {"label": "Cost centre"} and after == {"label": "N"}


def test_custom_field_routes_conceal_foreign_tenants(cf_db):
    root = admin(cf_db)
    foreign = make(cf_db, org=cf_db.org_b)
    path = f"/{foreign.id}"
    assert call(cf_db, root, "GET", path).status_code == 404
    assert call(cf_db, root, "PATCH", path, {"label": "X"}, {"If-Match": "1"}).status_code == 404
    assert call(cf_db, root, "POST", path + "/retire", headers={"If-Match": "1"}).status_code == 404
    assert call(cf_db, root, "GET").json() == []
    with pytest.raises(ProblemError):
        get_definition(cf_db.connection, Scope(cf_db.org_a), foreign.id)
    # the same key is free in the other tenant: uniqueness is per organization
    assert post(cf_db).status_code == 201


def test_is_permission_code():
    assert is_permission_code("master.read") and not is_permission_code("nope.x")


def test_a_patch_rechecks_the_unit_even_when_it_did_not_change(cf_db):
    service = OrgService(cf_db.connection, Scope(cf_db.org_a), cf_db.actor_id)
    unit = service.create_unit(OrgUnitCreate(code="BU", name="BU", kind="bu"))
    made = post(cf_db, unit_id=str(unit.id))
    service.update_unit(unit.id, OrgUnitPatch(active=False))
    response = call(
        cf_db, cf_db.actor_id, "PATCH", f"/{made.json()['id']}", {"label": "X"}, version(made)
    )
    problem(response, 422, "inactive_unit", "unit_id")
