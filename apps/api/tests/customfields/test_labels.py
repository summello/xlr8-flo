"""Label group and tag definitions and routes (E16-S07: TAG-004, 005, 006, 011, 012, 013, 014)."""

from uuid import UUID, uuid4

import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import LabelGroupCreate, LabelTagCreate
from flo.modules.customfields.service import LabelService, read_tags, set_tags
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.org.schemas import OrgUnitCreate, OrgUnitPatch
from flo.modules.org.service import OrgService
from tests.authz.test_resolver import insert_identity

from .conftest import admin, lcall, reader, version
from .conftest import cf_db as cf_db
from .conftest import labels_db as labels_db
from .test_definitions import audits, problem


def group(**changes):
    return {"name": "Risk Tier", "selection": "single", "document_types": ["project"]} | changes


def post(db, **changes):
    return lcall(db, admin(db), "POST", json=group(**changes))


def make_group(db, org, **changes):
    return LabelService(db.connection, Scope(org), db.actor_id).create_group(
        LabelGroupCreate.model_validate(group(**changes))
    )


def last_audit(db, action):
    with tenant_transaction(db.connection, Scope(db.org_a)):
        return db.connection.execute(
            "SELECT before, after FROM audit_log WHERE action = %s ORDER BY id DESC LIMIT 1",
            (action,),
        ).fetchone()


def test_create_validates_names_rules_and_audits(labels_db):
    db = labels_db
    made = post(db, name="<b>x</b>", document_types=["vendor", "project", "project"])
    assert made.status_code == 201, made.text
    assert made.headers["ETag"] == '"1"'
    assert made.json()["name"] == "<b>x</b>"  # stored and returned verbatim, never interpreted
    assert made.json()["document_types"] == ["project", "vendor"]
    assert audits(db, "label_group.create") == 1
    assert post(db).status_code == 201
    problem(post(db, name="RISK tier"), 409, "duplicate_name")
    for name in ("x" * 61, "bell\u0007", "bidi‮evil"):
        assert post(db, name=name).status_code == 422, repr(name)
    problem(post(db, name="a", required_on=["vendor"]), 422, "required_not_applicable")
    for restriction in ({"sensitive": True}, {"read_permission": "master.read"}):
        problem(
            post(db, name="a", reportable=True, **restriction),
            422,
            "reportable_restricted",
            "reportable",
        )
    problem(post(db, name="a", edit_permission="nope.x"), 422, "unknown_permission")
    service = OrgService(db.connection, Scope(db.org_a), db.actor_id)
    unit = service.create_unit(OrgUnitCreate(code="BU", name="BU", kind="bu"))
    service.update_unit(unit.id, OrgUnitPatch(active=False))
    problem(post(db, name="a", unit_id=str(unit.id)), 422, "inactive_unit", "unit_id")
    problem(post(db, name="a", unit_id=str(uuid4())), 422, "unknown_unit", "unit_id")
    assert audits(db, "label_group.create") == 2


def test_patch_and_retire_never_reinterpret_history(labels_db):
    db = labels_db
    root = admin(db)
    made = post(db, document_types=["project", "vendor"])
    path = f"/{made.json()['id']}"

    def patch(body, match=made):
        return lcall(db, root, "PATCH", path, body, version(match))

    assert patch({"selection": "multi"}).status_code == 422
    problem(patch({"document_types": ["project"]}), 422, "document_type_removed", "document_types")
    problem(patch({"reportable": True, "sensitive": True}), 422, "reportable_restricted")
    assert lcall(db, root, "PATCH", path, {"name": "A"}).status_code == 400
    added = patch({"document_types": ["project", "vendor", "rfq"]})
    assert added.status_code == 200, added.text
    problem(patch({"name": "A"}), 409, "stale_version")
    renamed = patch({"name": "Risk"}, added)
    assert renamed.status_code == 200 and renamed.headers["ETag"] == '"3"'
    assert last_audit(db, "label_group.update") == ({"name": "Risk Tier"}, {"name": "Risk"})
    retired = lcall(db, root, "POST", path + "/retire", headers=version(renamed))
    assert retired.status_code == 200 and retired.json()["retired_at"]
    assert audits(db, "label_group.retire") == 1
    problem(patch({"name": "A"}, retired), 409, "retired")
    problem(
        lcall(db, root, "POST", path + "/retire", headers=version(retired)),
        409,
        "already_retired",
    )
    problem(post(db, name="risk"), 409, "duplicate_name")  # a retired name is still taken
    assert lcall(db, root, "GET").json() == []
    assert len(lcall(db, root, "GET", "?include_retired=true").json()) == 1
    problem(lcall(db, root, "GET", "?document_type=asset"), 422, "unknown_document_type")


def test_tags_are_unique_per_group_renamable_and_retired_not_deleted(labels_db):
    db = labels_db
    root = admin(db)
    first = post(db).json()["id"]
    second = post(db, name="Funding").json()["id"]
    made = lcall(db, root, "POST", f"/{first}/tags", {"name": "High"})
    assert made.status_code == 201 and made.headers["ETag"] == '"1"', made.text
    assert audits(db, "label_tag.create") == 1
    problem(lcall(db, root, "POST", f"/{first}/tags", {"name": "high"}), 409, "duplicate_name")
    assert lcall(db, root, "POST", f"/{second}/tags", {"name": "High"}).status_code == 201
    tag = made.json()["id"]
    path = f"/{first}/tags/{tag}"
    document = uuid4()
    scope = Scope(db.org_a)
    set_tags(
        db.connection,
        scope,
        AuditActor(ActorKind.USER, db.actor_id),
        "project",
        document,
        unit_id=None,
        groups={UUID(first): [UUID(tag)]},
        permits=lambda code: True,
        final=False,
    )
    renamed = lcall(db, root, "PATCH", path, {"name": "Severe"}, version(made))
    assert renamed.status_code == 200, renamed.text
    assert last_audit(db, "label_tag.update") == ({"name": "High"}, {"name": "Severe"})
    [held] = read_tags(db.connection, scope, "project", document, lambda code: True)
    assert (str(held.tag_id), held.group_name, held.tag_name) == (tag, "Risk Tier", "Severe")
    problem(lcall(db, root, "PATCH", path, {"name": "A"}, version(made)), 409, "stale_version")
    wrong = f"/{second}/tags/{tag}"
    assert lcall(db, root, "PATCH", wrong, {"name": "A"}, version(renamed)).status_code == 404
    assert lcall(db, root, "POST", wrong + "/retire", headers=version(renamed)).status_code == 404
    retired = lcall(db, root, "POST", path + "/retire", headers=version(renamed))
    assert retired.status_code == 200 and retired.json()["retired_at"]
    problem(
        lcall(db, root, "POST", path + "/retire", headers=version(retired)),
        409,
        "already_retired",
    )
    problem(lcall(db, root, "PATCH", path, {"name": "A"}, version(retired)), 409, "retired")
    assert lcall(db, root, "GET", f"/{first}").json()["tags"] == []
    listed = lcall(db, root, "GET", "?include_retired=true&document_type=project").json()
    assert [t["name"] for g in listed if g["id"] == first for t in g["tags"]] == ["Severe"]
    group_etag = {"If-Match": lcall(db, root, "GET", f"/{first}").headers["ETag"]}
    assert lcall(db, root, "POST", f"/{first}/retire", headers=group_etag).status_code == 200
    problem(lcall(db, root, "POST", f"/{first}/tags", {"name": "New"}), 409, "retired")


def test_reads_need_master_read_in_scope_and_writes_need_master_manage(labels_db):
    db = labels_db
    root = admin(db)
    service = OrgService(db.connection, Scope(db.org_a), db.actor_id)
    here = service.create_unit(OrgUnitCreate(code="U", name="U", kind="bu")).id
    there = service.create_unit(OrgUnitCreate(code="S", name="S", kind="bu")).id
    scoped = post(db, unit_id=str(here)).json()["id"]
    tag = lcall(db, root, "POST", f"/{scoped}/tags", {"name": "High"}).json()["id"]

    plain = reader(db, label="plain")
    etag = {"If-Match": "1"}
    for method, path, body in (
        ("POST", "", group(name="x")),
        ("PATCH", f"/{scoped}", {"name": "x"}),
        ("POST", f"/{scoped}/retire", None),
        ("POST", f"/{scoped}/tags", {"name": "x"}),
        ("PATCH", f"/{scoped}/tags/{tag}", {"name": "x"}),
        ("POST", f"/{scoped}/tags/{tag}/retire", None),
    ):
        assert lcall(db, plain, method, path, body, etag).status_code == 403, (method, path)

    sibling = reader(db, AuthorizationTarget(ScopeType.BU, there), "sibling")
    assert lcall(db, sibling, "GET").json() == []
    assert lcall(db, sibling, "GET", f"/{scoped}").status_code == 404
    local = reader(db, AuthorizationTarget(ScopeType.BU, here), "local")
    assert [g["id"] for g in lcall(db, local, "GET").json()] == [scoped]
    assert lcall(db, local, "GET", f"/{scoped}").status_code == 200
    nobody = insert_identity(db, "nobody")
    assert lcall(db, nobody, "GET").json() == []
    problem(lcall(db, nobody, "GET", "?document_type=asset"), 422, "unknown_document_type")


def test_label_routes_conceal_foreign_tenants(labels_db):
    db = labels_db
    root = admin(db)
    foreign = make_group(db, db.org_b)
    theirs = LabelService(db.connection, Scope(db.org_b), db.actor_id).create_tag(
        foreign.id, LabelTagCreate(name="High")
    )
    own = post(db, name="Own").json()["id"]
    etag = {"If-Match": "1"}
    base = f"/{foreign.id}"
    for method, path, body in (
        ("GET", base, None),
        ("PATCH", base, {"name": "X"}),
        ("POST", base + "/retire", None),
        ("POST", base + "/tags", {"name": "X"}),
        ("PATCH", f"{base}/tags/{theirs.id}", {"name": "X"}),
        ("PATCH", f"{base}/tags/{theirs.id}", {"swatch": "rose"}),
        ("POST", f"{base}/tags/{theirs.id}/retire", None),
        ("PATCH", f"/{own}/tags/{theirs.id}", {"name": "X"}),
        ("POST", f"/{own}/tags/{theirs.id}/retire", None),
    ):
        assert lcall(db, root, method, path, body, etag).status_code == 404, (method, path)
    assert [g["id"] for g in lcall(db, root, "GET").json()] == [own]

    scope = Scope(db.org_a)
    actor = AuditActor(ActorKind.USER, root)
    for groups, label in (
        ({foreign.id: [theirs.id]}, "unknown_group"),
        ({UUID(own): [theirs.id]}, "unknown_tag"),
    ):
        with pytest.raises(ProblemError) as caught:
            set_tags(
                db.connection,
                scope,
                actor,
                "project",
                uuid4(),
                unit_id=None,
                groups=groups,
                permits=lambda code: True,
                final=False,
            )
        assert caught.value.checks == {"problem": label}
    document = uuid4()
    set_tags(
        db.connection,
        Scope(db.org_b),
        actor,
        "project",
        document,
        unit_id=None,
        groups={foreign.id: [theirs.id]},
        permits=lambda code: True,
        final=False,
    )
    assert read_tags(db.connection, scope, "project", document, lambda code: True) == []
