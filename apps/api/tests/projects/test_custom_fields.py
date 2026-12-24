"""E16-S06: custom fields on projects, through create, PATCH and the two form-field routes."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import DocumentKey, FieldDefinitionCreate, RulePublish
from flo.modules.customfields.service import CustomFieldService, get_values, publish
from tests.authz.test_effective_access import grant_permissions
from tests.authz.test_resolver import insert_identity

from .conftest import app_for, body, service, unit

SECRET = "CF-7F3A"
DEFAULT_SECRET = "DEF-91B2"


def send(db, method, path, json=None, headers=None, viewer=None):
    async def go():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app_for(db, viewer)), base_url="https://testserver"
        ) as client:
            return await client.request(
                method, "/api/v1/projects" + path, json=json, headers=headers
            )

    return asyncio.run(go())


def define(db, key, field_type="text", org=None, **changes):
    return CustomFieldService(db.connection, Scope(org or db.org_a), db.actor_id).create(
        FieldDefinitionCreate.model_validate(
            {
                "document_type": "project",
                "key": key,
                "field_type": field_type,
                "label": key.title(),
                "help_text": f"Help for {key}.",
            }
            | changes
        )
    )


def create(db, bu, custom, **kw):
    payload = body(bu).model_dump(mode="json") | {"custom_fields": custom}
    return send(db, "POST", "", json=payload, **kw)


def stored(db, project_id):
    return get_values(db.connection, Scope(db.org_a), "project", DocumentKey(project_id))


def patch(db, project, changes, **kw):
    return send(
        db,
        "PATCH",
        f"/{project}",
        json=changes,
        headers={"If-Match": "1"} | kw.pop("headers", {}),
        **kw,
    )


def project_count(db):
    with tenant_transaction(db.connection, Scope(db.org_a)):
        return db.connection.execute("SELECT count(*) FROM project").fetchone()[0]


def problem(response):
    return response.json()["errors"][0]["field"], response.json()["checks"]["problem"]


def test_create_every_type_stores_audits_and_rolls_back(project_db):
    db = project_db
    bu = unit(db)
    existing = service(db).create(body(bu)).id
    options = [{"code": "A", "label": "A"}, {"code": "B", "label": "B"}]
    define(db, "note")
    define(db, "qty", "number", validation={"decimal_places": 2})
    define(db, "budget", "money")
    define(db, "starts", "date")
    define(db, "stamp", "datetime")
    define(db, "flag", "boolean")
    define(db, "kind", "single_select", validation={"options": options})
    define(db, "tags", "multi_select", validation={"options": options})
    define(db, "link", "reference", validation={"target": "project"})
    custom = {
        "note": "x",
        "qty": "1.50",
        "budget": {"amount": "10.00", "currency": "USD"},
        "starts": "2026-12-01",
        "stamp": "2026-12-01T10:00:00+05:30",
        "flag": True,
        "kind": "A",
        "tags": ["A", "B"],
        "link": str(existing),
    }
    response = create(db, bu, custom)
    assert response.status_code == 201, response.text
    assert stored(db, response.json()["id"]) == custom
    assert "custom_fields" not in response.json()
    with tenant_transaction(db.connection, Scope(db.org_a)):
        audit = db.connection.execute(
            "SELECT after FROM audit_log WHERE action = 'custom_field.values_set' "
            "AND target_id = %s",
            (response.json()["id"],),
        ).fetchall()
    assert len(audit) == 1 and sorted(audit[0][0]["changed"]) == sorted(custom)
    before = project_count(db)
    bad = create(db, bu, {"qty": 1.5})
    assert bad.status_code == 422 and problem(bad) == ("custom_fields.qty", "invalid_decimal")
    assert project_count(db) == before  # rolled back


def test_required_default_unknown_retired_and_out_of_scope(project_db):
    db = project_db
    bu, other = unit(db), unit(db, "OTHER")
    define(db, "must", required=True)
    define(db, "with_default", default_value="dflt")
    define(db, "elsewhere", unit_id=other.id)
    options = [{"code": "A", "label": "A"}, {"code": "GONE", "label": "G", "retired": True}]
    define(db, "pick", "single_select", validation={"options": options})
    before = project_count(db)
    missing = create(db, bu, {})
    assert missing.status_code == 422 and problem(missing) == ("custom_fields.must", "required")
    assert project_count(db) == before
    ok = create(db, bu, {"must": "m"})
    assert ok.status_code == 201
    assert stored(db, ok.json()["id"]) == {"must": "m", "with_default": "dflt"}
    assert problem(create(db, bu, {"must": "m", "nope": "x"}))[1] == "unknown_field"
    assert problem(create(db, bu, {"must": "m", "elsewhere": "x"}))[1] == "unknown_field"
    assert problem(create(db, bu, {"must": "m", "pick": "GONE"}))[1] == "retired_option"


def test_field_permissions_without_a_new_permission(project_db):
    db = project_db
    bu = unit(db)
    define(db, "gated", edit_permission="project.approve")
    forbidden = create(db, bu, {"gated": "x"})
    assert forbidden.status_code == 403 and problem(forbidden)[1] == "field_forbidden"
    with pytest.raises(ProblemError) as caught:  # no field_permits: _no_field_grants
        service(db).create(body(bu, custom_fields={"gated": "x"}))
    assert caught.value.checks["problem"] == "field_forbidden"
    plain = create(db, bu, {})
    patched = patch(db, plain.json()["id"], {"custom_fields": {"gated": "y"}})
    assert patched.status_code == 403 and problem(patched)[1] == "field_forbidden"
    grant_permissions(db, db.actor_id, "project.approve")
    assert create(db, bu, {"gated": "x"}).status_code == 201
    assert patch(db, plain.json()["id"], {"custom_fields": {"gated": "y"}}).status_code == 200


def rule(db, target, expression, expected=0):
    return publish(
        db.connection,
        Scope(db.org_a),
        db.actor_id,
        target.id,
        RulePublish(expression=expression),
        f'"{expected}"',
    )


def stamp_version(db, project_id):
    with tenant_transaction(db.connection, Scope(db.org_a)):
        row = db.connection.execute(
            "SELECT computed FROM custom_field_value WHERE document_id = %s", (project_id,)
        ).fetchone()
    return row[0]["total"]["version"]


def test_rule_driven_fields_d49_and_d50(project_db):
    db = project_db
    bu = unit(db)
    define(db, "qty", "number")
    define(db, "price", "number")
    total = define(db, "total", "number")
    calc = {"calc": {"mul": [{"field": "qty"}, {"field": "price"}]}}
    rule(db, total, calc)
    refused = create(db, bu, {"qty": "2", "price": "3", "total": "9"})
    assert refused.status_code == 422 and problem(refused) == (
        "custom_fields.total",
        "field_computed",
    )
    made = create(db, bu, {"qty": "2", "price": "3"})
    assert made.status_code == 201
    project = made.json()["id"]
    assert stamp_version(db, project) == 1
    again = patch(db, project, {"custom_fields": {"total": "1"}})
    assert problem(again) == ("custom_fields.total", "field_computed")
    rule(db, total, {"calc": {"add": [{"field": "qty"}, {"field": "price"}]}}, expected=1)
    renamed = patch(db, project, {"name": "x"})  # D-50: no custom_fields, still recomputes
    assert renamed.status_code == 200, renamed.text
    assert stamp_version(db, project) == 2
    form = send(db, "GET", f"/custom-fields?bu_id={bu.id}").json()
    entry = next(f for f in form if f["key"] == "total")
    assert entry["computed"] is True and entry["editable"] is False


@pytest.mark.parametrize("status", ["completed", "abandoned"])
def test_final_projects_freeze_custom_fields_d26(project_db, status):
    db = project_db
    bu = unit(db)
    define(db, "qty", "number")
    total = define(db, "total", "number")
    rule(db, total, {"calc": {"add": [{"field": "qty"}, {"field": "qty"}]}})
    project = create(db, bu, {"qty": "2"}).json()["id"]
    with tenant_transaction(db.connection, Scope(db.org_a)):
        db.connection.execute("UPDATE project SET status = %s WHERE id = %s", (status, project))
    before = stored(db, project)
    rule(db, total, {"calc": {"mul": [{"field": "qty"}, {"field": "qty"}]}}, expected=1)
    frozen = patch(db, project, {"custom_fields": {"qty": "5"}})
    assert frozen.status_code == 409 and frozen.json()["checks"]["problem"] == "document_frozen"
    assert patch(db, project, {"name": "renamed"}).status_code == 200
    assert stored(db, project) == before and stamp_version(db, project) == 1


def test_active_project_recomputes_rules(project_db):
    db = project_db
    bu = unit(db)
    define(db, "qty", "number")
    total = define(db, "total", "number")
    rule(db, total, {"calc": {"add": [{"field": "qty"}, {"field": "qty"}]}})
    project = create(db, bu, {"qty": "2"}).json()["id"]
    with tenant_transaction(db.connection, Scope(db.org_a)):
        db.connection.execute("UPDATE project SET status = 'active' WHERE id = %s", (project,))
    rule(db, total, {"calc": {"mul": [{"field": "qty"}, {"field": "qty"}]}}, expected=1)
    assert patch(db, project, {"name": "again"}).status_code == 200
    assert stamp_version(db, project) == 2


def test_form_field_reads_mask_hide_and_order(project_db):
    db = project_db
    bu = unit(db)
    today = datetime.now(UTC).date()  # the API's today() is UTC
    define(db, "zed", display_order=2)
    define(db, "alpha", display_order=1)
    expired = define(db, "expired")
    with tenant_transaction(db.connection, Scope(db.org_a)):  # an effective_to in the past
        db.connection.execute(
            "UPDATE custom_field_definition SET effective_from = %s, effective_to = %s "
            "WHERE id = %s",
            (today - timedelta(days=9), today - timedelta(days=1), expired.id),
        )
    retired = define(db, "retired")
    define(db, "secret", sensitive=True, default_value=DEFAULT_SECRET)
    define(db, "hidden", read_permission="project.approve")
    CustomFieldService(db.connection, Scope(db.org_a), db.actor_id).retire(
        retired.id, f'"{retired.version}"'
    )
    new = send(db, "GET", f"/custom-fields?bu_id={bu.id}")
    assert new.status_code == 200
    assert [f["key"] for f in new.json()] == ["secret", "alpha", "zed"]
    masked = new.json()[0]
    assert masked["masked"] is True and masked["value"] is None and masked["default_value"] is None
    assert DEFAULT_SECRET not in new.text
    project = create(db, bu, {"alpha": "a", "secret": SECRET})
    assert project.status_code == 201
    pid = project.json()["id"]
    # a field closed after the value was stored still shows, read-only
    CustomFieldService(db.connection, Scope(db.org_a), db.actor_id)
    with tenant_transaction(db.connection, Scope(db.org_a)):
        db.connection.execute(
            "UPDATE custom_field_definition SET effective_from = %s, effective_to = %s "
            "WHERE key = 'alpha'",
            (today - timedelta(days=9), today - timedelta(days=1)),
        )
    record = send(db, "GET", f"/{pid}/custom-fields")
    by_key = {f["key"]: f for f in record.json()}
    assert by_key["alpha"]["editable"] is False and by_key["alpha"]["value"] == "a"
    assert by_key["secret"]["masked"] is True and by_key["secret"]["value"] is None
    assert "hidden" not in by_key and "hidden" not in {f["key"] for f in new.json()}
    assert SECRET not in record.text and DEFAULT_SECRET not in record.text


def test_custom_field_routes_conceal_foreign_tenants_and_check_permissions(project_db):
    db = project_db
    bu = unit(db)
    foreign_bu = unit(db, "FB", org=db.org_b)
    foreign_project = service(db, db.org_b).create(body(foreign_bu))
    mine = service(db).create(body(bu))
    assert send(db, "GET", f"/custom-fields?bu_id={foreign_bu.id}").status_code == 404
    assert send(db, "GET", f"/{foreign_project.id}/custom-fields").status_code == 404
    nobody = insert_identity(db, "nobody")
    assert send(db, "GET", f"/custom-fields?bu_id={bu.id}", viewer=nobody).status_code == 404
    assert send(db, "GET", f"/{mine.id}/custom-fields", viewer=nobody).status_code == 404
    reader = insert_identity(db, "reader")
    grant_permissions(db, reader, "project.read")
    assert send(db, "GET", f"/custom-fields?bu_id={bu.id}", viewer=reader).status_code == 403
    assert send(db, "GET", f"/{mine.id}/custom-fields", viewer=reader).status_code == 200
    creator = insert_identity(db, "creator")
    grant_permissions(db, creator, "project.create")
    assert send(db, "GET", f"/custom-fields?bu_id={bu.id}", viewer=creator).status_code == 200
    assert send(db, "GET", f"/{mine.id}/custom-fields", viewer=creator).status_code == 403


def test_no_value_reaches_a_log_an_audit_row_a_detail_or_the_project_body(project_db, caplog):
    db = project_db
    bu = unit(db)
    define(db, "code", validation={"max_length": 20})
    define(db, "qty", "number")
    define(db, "gated", edit_permission="project.approve")
    caplog.set_level(logging.DEBUG)
    ok = create(db, bu, {"code": SECRET})
    assert ok.status_code == 201 and SECRET not in ok.text
    bad = create(db, bu, {"code": SECRET, "qty": SECRET})
    assert bad.status_code == 422 and SECRET not in bad.text
    forbidden = create(db, bu, {"code": SECRET, "gated": SECRET})
    assert forbidden.status_code == 403 and SECRET not in forbidden.text
    with tenant_transaction(db.connection, Scope(db.org_a)):
        rows = db.connection.execute("SELECT before, after FROM audit_log").fetchall()
    assert SECRET not in str(rows)
    assert SECRET not in caplog.text
