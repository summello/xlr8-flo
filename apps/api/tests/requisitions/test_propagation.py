"""Project field values flow into a new requisition (E16-S04, CUS-004)."""

from datetime import date, timedelta
from uuid import uuid4

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.customfields.schemas import FieldDefinitionCreate, FieldDefinitionPatch
from flo.modules.customfields.service import (
    CustomFieldService,
    DocumentKey,
    get_values,
    set_values,
)
from flo.modules.org.service import today
from flo.modules.requisitions.schemas import RequisitionPatch
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import draft, project, svc, unit
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401

OPTIONS = [{"code": "A", "label": "Alpha"}, {"code": "B", "label": "Beta"}]


def fields(db):
    return CustomFieldService(db[0], Scope(db[1]), db[3])


def define(db, key, document_type="project", field_type="text", **changes):
    with correlation_context("define"):
        return fields(db).create(
            FieldDefinitionCreate.model_validate(
                {
                    "document_type": document_type,
                    "key": key,
                    "field_type": field_type,
                    "label": key,
                    "help_text": "Help.",
                    "effective_from": "2026-01-01",
                }
                | changes
            )
        )


def patch(db, field, **changes):
    with correlation_context("patch"):
        current = fields(db).get(field.id)
        return fields(db).update(
            field.id, FieldDefinitionPatch.model_validate(changes), f'"{current.version}"'
        )


def retire(db, field):
    with correlation_context("retire"):
        fields(db).retire(field.id, f'"{fields(db).get(field.id).version}"')


def pair(db, key, target="requisition", field_type="text", source=None, **changes):
    """A project field and the `target` field of the same key that takes its value."""
    source = source or define(
        db, key, field_type=field_type, **{k: v for k, v in changes.items() if k == "validation"}
    )
    return source, define(db, key, target, field_type, propagate_from=source.id, **changes)


def put(db, document_id, values, document_type="project", line_no=0):
    with correlation_context("put"):
        set_values(
            db[0],
            Scope(db[1]),
            AuditActor(ActorKind.USER, db[3]),
            document_type,
            DocumentKey(document_id, line_no),
            unit_id=None,
            on=today(),
            document_currency="USD",
            values=values,
            creating=False,
            frozen=False,
            permits=None,
        )


def stored(db, document_id, document_type="requisition", line_no=0):
    return get_values(db[0], Scope(db[1]), document_type, DocumentKey(document_id, line_no))


def audits(db, action, document_id):
    return [
        r[0]
        for r in sql(
            db,
            "SELECT after FROM audit_log WHERE action=%s AND target_id=%s ORDER BY occurred_at",
            (action, document_id),
        )
    ]


def value_rows(db):
    return sql(
        db,
        "SELECT (SELECT count(*) FROM custom_field_value WHERE document_type<>'project'),"
        "(SELECT count(*) FROM audit_log WHERE action='custom_field.propagated')",
    )[0]


def test_a_linked_requisition_takes_the_projects_values_once(lifecycle_db):
    db, _ = lifecycle_db
    bu = unit(db)
    p, other = project(db, bu), project(db, bu)
    money = {"validation": {"currency": "USD"}}
    targets = [
        pair(db, "cost_code")[1],
        pair(db, "phase", field_type="single_select", validation={"options": OPTIONS})[1],
        pair(db, "budget_ref", field_type="money", **money)[1],
    ]
    values = {
        "cost_code": "CC-1",
        "phase": "B",
        "budget_ref": {"amount": "12.50", "currency": "USD"},
    }
    put(db, p.id, values)
    put(db, other.id, {"cost_code": "CC-2"})
    row = draft(db, p=p)
    assert stored(db, row.id) == values
    assert [fields(db).get(t.id).values_count for t in targets] == [1, 1, 1]
    assert audits(db, "custom_field.propagated", row.id) == [
        {"project_id": str(p.id), "applied": sorted(values), "skipped": []}
    ]
    assert len(audits(db, "custom_field.values_set", row.id)) == 1
    # copied, never live: neither a project edit nor a project switch rewrites the draft
    put(db, p.id, {"cost_code": "CHANGED"})
    assert stored(db, row.id) == values
    current = svc(db).get(row.id)
    with correlation_context("switch"):
        svc(db).update(
            row.id, RequisitionPatch(project_id=other.id), str(current.version), lambda p: True
        )
    assert stored(db, row.id) == values


def test_a_value_the_target_refuses_is_skipped_and_named(lifecycle_db):
    db, _ = lifecycle_db
    p = project(db)
    full = define(db, "phase", field_type="single_select", validation={"options": OPTIONS})
    define(
        db,
        "phase",
        "requisition",
        "single_select",
        validation={"options": OPTIONS[:1]},
        propagate_from=full.id,
    )
    long = define(db, "name")
    define(db, "name", "requisition", validation={"max_length": 3}, propagate_from=long.id)
    gone, _ = pair(db, "gone")
    later, _ = pair(db, "later")
    secret, _ = pair(db, "secret")
    pair(db, "empty")
    pair(db, "fine")
    values = {"phase": "B", "name": "toolong", "gone": "x", "later": "y", "secret": "z"}
    put(db, p.id, values | {"fine": "ok"})
    retire(db, gone)
    patch(db, later, read_permission="master.read")
    patch(db, secret, sensitive=True)
    row = draft(db, p=p)
    assert stored(db, row.id) == {"fine": "ok"}
    [after] = audits(db, "custom_field.propagated", row.id)
    assert after["applied"] == ["fine"]
    assert after["skipped"] == [
        {"key": "gone", "problem": "source_retired"},
        {"key": "later", "problem": "source_restricted"},
        {"key": "name", "problem": "text"},
        {"key": "phase", "problem": "unknown_option"},
        {"key": "secret", "problem": "source_restricted"},
    ]


def test_closed_targets_no_values_and_standalone_requests_copy_nothing(lifecycle_db):
    db, _ = lifecycle_db
    p = project(db)
    row = draft(db, p=p)  # no rule at all
    assert value_rows(db) == (0, 0)
    pair(db, "empty")  # the project holds no value for it
    elsewhere = unit(db, "ELSE")
    source, retired = pair(db, "retired")
    retire(db, retired)
    scoped = define(db, "scoped")
    define(db, "scoped", "requisition", propagate_from=scoped.id, unit_id=elsewhere.id)
    ended = define(db, "ended")
    define(
        db,
        "ended",
        "requisition",
        propagate_from=ended.id,
        effective_to=(today() - timedelta(days=1)).isoformat(),
        effective_from=date(2026, 1, 1).isoformat(),
    )
    put(db, p.id, {"retired": "a", "scoped": "b", "ended": "c"})
    row = draft(db, p=p)
    assert stored(db, row.id) == {} and value_rows(db) == (0, 0)
    live, _ = pair(db, "live")
    put(db, p.id, {"live": "d"})
    standalone = draft(db, bu=unit(db, uuid4().hex))
    assert standalone.project_id is None
    assert stored(db, standalone.id) == {} and value_rows(db) == (0, 0)
