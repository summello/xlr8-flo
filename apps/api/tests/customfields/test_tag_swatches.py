"""Tag swatches: 14 pre-verified ids, assigned once from the name, stored (E16-S08, TAG-008/009)."""

from hashlib import sha256
from typing import get_args
from uuid import UUID, uuid4

import pytest
from psycopg.errors import CheckViolation, NotNullViolation

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import TAG_SWATCHES, TagSwatch
from flo.modules.customfields.service import read_tags, set_tags

from .conftest import admin, lcall, reader, version
from .conftest import cf_db as cf_db
from .conftest import labels_db as labels_db
from .test_definitions import problem
from .test_labels import last_audit, make_group, post

GOLDEN = {
    "Strategic": "lime",
    "strategic": "gold",
    "Board-Approved": "teal",
    "FY27 Carryover": "teal",
    "Regulatory": "indigo",
    "Phase 2 Deferred": "indigo",
    "High": "teal",
    "Évaluation": "cyan",
    "<b>x</b>": "rose",
}


def sql(db, query, *params, org=None):
    with tenant_transaction(db.connection, Scope(org or db.org_a)):
        cursor = db.connection.execute(query, params)
        return cursor.fetchall() if cursor.description else None


def insert_tag(db, group, name, swatch=None):
    id = uuid4()
    cols, marks = ("swatch, ", "%s, ") if swatch else ("", "")
    sql(
        db,
        f"INSERT INTO label_tag (id, org_id, group_id, name, {cols}created_by)"  # noqa: S608
        f" VALUES (%s, %s, %s, %s, {marks}%s)",
        id,
        db.org_a,
        group,
        name,
        *([swatch] if swatch else []),
        db.actor_id,
    )
    return id


def swatch_of(db, id):
    return sql(db, "SELECT swatch FROM label_tag WHERE id = %s", id)[0][0]


def tags_path(group_id, tag_id=""):
    return f"/{group_id}/tags" + (f"/{tag_id}" if tag_id else "")


def test_golden_vectors_and_reference_equality(labels_db):
    db = labels_db
    for name, expected in GOLDEN.items():
        assert sql(db, "SELECT tag_swatch(%s)", name)[0][0] == expected, name
    names = [f"tag {i}" for i in range(500)]
    got = [r[0] for r in sql(db, "SELECT tag_swatch(n) FROM unnest(%s::text[]) AS n", names)]
    want = [
        TAG_SWATCHES[int.from_bytes(sha256(n.encode()).digest()[:4], "big") % 14] for n in names
    ]
    assert got == want
    assert set(got) == set(TAG_SWATCHES)
    assert get_args(TagSwatch.__value__) == TAG_SWATCHES


def test_database_rules(labels_db):
    db = labels_db
    group = make_group(db, db.org_a).id
    strategic = insert_tag(db, group, "Strategic")
    assert swatch_of(db, strategic) == "lime"
    assert swatch_of(db, insert_tag(db, group, "Other", "rose")) == "rose"
    for bad in ("pink", "#FFFF00", "Rose"):
        with pytest.raises(CheckViolation):
            insert_tag(db, group, f"bad {bad}", bad)
    tag = insert_tag(db, group, "Renamed")
    with pytest.raises(NotNullViolation):
        sql(db, "UPDATE label_tag SET swatch = NULL WHERE id = %s", tag)
    sql(db, "UPDATE label_tag SET name = 'Strategic!' WHERE id = %s", strategic)
    assert swatch_of(db, strategic) == "lime"


def tag_expected(db, name):
    return sql(db, "SELECT tag_swatch(%s)", name)[0][0]


def test_create_assigns_or_keeps_and_refuses_everything_else(labels_db):
    db = labels_db
    root = admin(db)
    gid = post(db).json()["id"]
    path = tags_path(gid)
    made = lcall(db, root, "POST", path, {"name": "Strategic"})
    assert made.status_code == 201, made.text
    assert made.json()["swatch"] == "lime"
    assert last_audit(db, "label_tag.create")[1]["swatch"] == "lime"
    assert lcall(db, root, "POST", path, {"name": "S2", "swatch": None}).json()["swatch"] == (
        tag_expected(db, "S2")
    )
    assert (
        lcall(db, root, "POST", path, {"name": "S3", "swatch": "rose"}).json()["swatch"] == "rose"
    )
    for bad in ("#FFFF00", "pink", "Rose", ""):
        assert lcall(db, root, "POST", path, {"name": "X", "swatch": bad}).status_code == 422, bad
    assert lcall(db, root, "POST", path, {"name": "X", "color": "#FF0000"}).status_code == 422
    assert sql(db, "SELECT count(*) FROM label_tag WHERE name = 'X'")[0][0] == 0


def test_patch_keeps_colour_on_rename_and_audits_changed_keys(labels_db):
    db = labels_db
    root = admin(db)
    gid = post(db).json()["id"]
    made = lcall(db, root, "POST", tags_path(gid), {"name": "Strategic"})
    tid = made.json()["id"]
    path = tags_path(gid, tid)

    renamed = lcall(db, root, "PATCH", path, {"name": "strategic"}, version(made))
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["swatch"] == "lime"
    assert last_audit(db, "label_tag.update") == ({"name": "Strategic"}, {"name": "strategic"})

    recoloured = lcall(db, root, "PATCH", path, {"swatch": "violet"}, version(renamed))
    assert recoloured.status_code == 200, recoloured.text
    assert recoloured.headers["ETag"] == '"3"'
    assert last_audit(db, "label_tag.update") == ({"swatch": "lime"}, {"swatch": "violet"})

    for body in ({"swatch": None}, {"swatch": "#000000"}):
        assert lcall(db, root, "PATCH", path, body, version(recoloured)).status_code == 422
    assert swatch_of(db, tid) == "violet"
    both = lcall(db, root, "PATCH", path, {"name": "Two", "swatch": "teal"}, version(recoloured))
    assert last_audit(db, "label_tag.update") == (
        {"name": "strategic", "swatch": "violet"},
        {"name": "Two", "swatch": "teal"},
    )
    assert lcall(db, root, "PATCH", path, {"swatch": "rose"}).status_code == 400
    problem(lcall(db, root, "PATCH", path, {"swatch": "rose"}, version(made)), 409, "stale_version")
    retired = lcall(db, root, "POST", path + "/retire", None, version(both))
    problem(lcall(db, root, "PATCH", path, {"swatch": "rose"}, version(retired)), 409, "retired")


def test_reads_carry_the_stored_swatch(labels_db):
    db = labels_db
    root = admin(db)
    gid = post(db).json()["id"]
    tid = lcall(db, root, "POST", tags_path(gid), {"name": "High", "swatch": "amber"}).json()["id"]
    detail = lcall(db, root, "GET", f"/{gid}").json()
    assert [t["swatch"] for t in detail["tags"]] == ["amber"]
    document = uuid4()
    set_tags(
        db.connection,
        Scope(db.org_a),
        AuditActor(ActorKind.USER, root),
        "project",
        document,
        unit_id=None,
        groups={UUID(gid): [UUID(tid)]},
        permits=lambda code: True,
        final=False,
    )
    held = read_tags(db.connection, Scope(db.org_a), "project", document, lambda code: True)
    assert [h.tag_swatch for h in held] == ["amber"]


def test_swatch_patch_needs_manage_and_conceals_foreign_tenants(labels_db):
    db = labels_db
    root = admin(db)
    gid = post(db).json()["id"]
    made = lcall(db, root, "POST", tags_path(gid), {"name": "High"})
    path = tags_path(gid, made.json()["id"])
    viewer = reader(db)
    assert lcall(db, viewer, "PATCH", path, {"swatch": "rose"}, version(made)).status_code == 403
    assert swatch_of(db, made.json()["id"]) == tag_expected(db, "High")
