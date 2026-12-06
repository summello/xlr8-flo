"""Rules on the value write path: chains, D-49, D-50, empties, hooks and races (E16-S05)."""

import logging
from uuid import uuid4

import pytest

from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.errors import ErrorCode, ProblemError
from flo.modules.customfields.schemas import DocumentKey, RulePublish
from flo.modules.customfields.service import copy_values, publish, retire_rule

from .values_db import Db, Worker, other
from .values_db import db as db

DT = "requisition"


def fld(key):
    return {"field": key}


def publish_rule(db: Db, target, expression, expected=0, connection=None):
    return publish(
        connection or db.connection,
        db.scope(),
        db.actor,
        target.id,
        RulePublish(expression=expression),
        f'"{expected}"',
    )


def define(db: Db, key, field_type="number", **changes):
    return db.define(key, field_type, document_type=DT, **changes)


def refused(call, problem, code=ErrorCode.VALIDATION_FAILED):
    with pytest.raises(ProblemError) as caught:
        call()
    assert (caught.value.code, caught.value.checks["problem"]) == (code, problem)
    return caught.value


def chain(db: Db):
    """subtotal = qty x price; total = subtotal + freight, on a requisition."""
    for key in ("qty", "price", "freight"):
        define(
            db,
            key,
            "money" if key != "qty" else "number",
            **({"validation": {"currency": "USD"}} if key != "qty" else {}),
        )
    subtotal = define(db, "subtotal", "money", validation={"currency": "USD"})
    total = define(db, "total", "money", validation={"currency": "USD"})
    one = publish_rule(db, subtotal, {"calc": {"mul": [fld("price"), fld("qty")]}})
    two = publish_rule(db, total, {"calc": {"add": [fld("subtotal"), fld("freight")]}})
    return subtotal, total, one, two


def usd(amount):
    return {"amount": amount, "currency": "USD"}


def save(db: Db, document, values, **changes):
    return db.set(document, values, document_type=DT, **changes)


def stamps(db: Db, document):
    return db.rows("SELECT computed FROM custom_field_value WHERE document_id = %s", (document,))[
        0
    ][0]


def test_chain_is_computed_stamped_counted_and_audited_without_values(db):
    subtotal, total, one, two = chain(db)
    document = uuid4()
    saved = save(db, document, {"qty": "3", "price": usd("2.50"), "freight": usd("1.25")})
    assert saved["subtotal"] == usd("7.50") and saved["total"] == usd("8.75")
    assert stamps(db, document) == {
        "subtotal": {"rule_id": str(one.id), "version": 1},
        "total": {"rule_id": str(two.id), "version": 1},
    }
    assert db.count(subtotal.id) == db.count(total.id) == 1
    (audit,) = db.rows(
        "SELECT after FROM audit_log WHERE action = 'custom_field.values_set' AND target_id = %s",
        (document,),
    )
    after = audit[0]
    assert [r["key"] for r in after["rules"]] == ["subtotal", "total"]
    assert after["rules"][0]["rule_id"] == str(one.id) and after["rules"][0]["version"] == 1
    assert "7.50" not in str(after) and "8.75" not in str(after)


def test_d49_computed_fields_are_read_only_for_everyone_and_free_after_retire(db):
    _, total, _, two = chain(db)
    document = uuid4()
    save(db, document, {"qty": "1", "price": usd("1"), "freight": usd("1")})
    for permits in (None, lambda code: True):
        refused(lambda: save(db, document, {"total": usd("9")}, permits=permits), "field_computed")
    assert db.get(document, DT)["total"] == usd("2.00")
    # no edit permission on total: the 403 comes first
    db.patch(total.id, edit_permission="requisition.approve")
    refused(
        lambda: save(db, document, {"total": usd("9")}, permits=lambda code: False),
        "field_forbidden",
        ErrorCode.FORBIDDEN,
    )
    retire_rule(db.connection, db.scope(), db.actor, total.id, '"1"')
    db.patch(total.id, edit_permission=None)
    save(db, document, {"total": usd("9")})
    assert db.get(document, DT)["total"] == usd("9")
    assert "total" not in stamps(db, document)


def test_d50_next_save_recomputes_and_frozen_never(db):
    _, total, _, two = chain(db)
    document = uuid4()
    save(db, document, {"qty": "1", "price": usd("1"), "freight": usd("1")})
    freight = db.rows("SELECT id FROM custom_field_definition WHERE key = 'freight'")[0][0]
    publish_rule(db, total, {"calc": {"sub": [fld("subtotal"), fld("freight")]}}, expected=1)
    assert db.get(document, DT)["total"] == usd("2.00")  # untouched until the next save
    assert stamps(db, document)["total"]["version"] == 1
    refused(
        lambda: save(db, document, {"qty": "2"}, frozen=True), "document_frozen", ErrorCode.CONFLICT
    )
    assert db.get(document, DT)["total"] == usd("2.00")
    define(db, "note", "text")
    save(db, document, {"note": "x"})  # an unrelated key: the rules still run
    assert db.get(document, DT)["total"] == usd("0.00")
    assert stamps(db, document)["total"]["version"] == 2
    del freight


def test_copy_values_carries_stamps_and_recomputes_nothing(db):
    chain(db)
    source, target = uuid4(), uuid4()
    save(db, source, {"qty": "1", "price": usd("1"), "freight": usd("1")})
    copy_values(
        db.connection,
        db.scope(),
        AuditActor(ActorKind.USER, db.actor),
        DT,
        DocumentKey(source),
        DocumentKey(target),
    )
    assert stamps(db, target) == stamps(db, source) != {}
    assert db.get(target, DT) == db.get(source, DT)


def test_empty_operand_clears_results_and_projection(db):
    subtotal = None
    for key in ("qty", "price"):
        define(db, key)
    subtotal = define(db, "subtotal", searchable=True)
    publish_rule(db, subtotal, {"calc": {"mul": [fld("qty"), fld("price")]}})
    document = uuid4()
    save(db, document, {"qty": "2", "price": "3"})
    assert db.find({"key": "subtotal", "eq": "6"}, document_type=DT) == {document}
    save(db, document, {"qty": None})
    assert "subtotal" not in db.get(document, DT) and stamps(db, document) == {}
    assert db.count(subtotal.id) == 0
    assert db.rows(
        "SELECT count(*) FROM custom_field_search WHERE field_id = %s", (subtotal.id,)
    ) == [(0,)]


def test_scoped_target_does_not_run_and_a_bad_result_fails_the_save(db):
    from flo.modules.org.schemas import OrgUnitCreate
    from flo.modules.org.service import OrgService

    unit = OrgService(db.connection, db.scope(), db.actor).create_unit(
        OrgUnitCreate(code="BU", name="BU", kind="bu")
    )
    define(db, "a")
    other_unit = define(db, "scoped", unit_id=str(unit.id))
    publish_rule(db, other_unit, {"calc": {"add": [fld("a"), {"const": "1"}]}})
    document = uuid4()
    save(db, document, {"a": "1"})  # no unit on the document: the target is closed here
    assert "scoped" not in db.get(document, DT)
    save(db, document, {"a": "2"}, unit_id=unit.id)
    assert db.get(document, DT)["scoped"] == "3"
    small = define(db, "small", validation={"max": "5"})
    publish_rule(db, small, {"calc": {"mul": [fld("a"), {"const": "10"}]}})
    error = refused(lambda: save(db, document, {"a": "9"}, unit_id=unit.id), "rule_result_invalid")
    assert error.errors[0].field == "custom_fields.small" and "version 1" in error.detail
    assert db.get(document, DT)["a"] == "2"


def test_propagated_operand_triggers_evaluation_on_create(db):
    """A create writes every open definition; the rule target is computed in the same save."""
    a = define(db, "a", default_value="4")
    t = define(db, "t")
    publish_rule(db, t, {"calc": {"mul": [fld("a"), {"const": "2"}]}})
    document = uuid4()
    saved = save(db, document, {}, creating=True)
    assert saved["a"] == "4" and saved["t"] == "8"
    del a


def test_definition_hooks_refuse_unsound_patches_and_retires(db):
    a = define(db, "a", validation={"decimal_places": 2})
    t = define(db, "t", validation={"decimal_places": 2})
    publish_rule(db, t, {"calc": fld("a")})

    def conflict(target, field, **changes):
        error = refused(lambda: db.patch(target.id, **changes), "rule_conflict")
        assert error.errors[0].field == field

    conflict(a, "sensitive", sensitive=True)
    conflict(a, "validation", validation={"decimal_places": 3})
    conflict(t, "required", required=True)
    conflict(a, "read_permission", read_permission="requisition.approve")
    db.patch(a.id, label="Renamed")  # an unrelated PATCH
    for definition in (a, t):
        refused(lambda: db.retire(definition.id), "field_in_rule", ErrorCode.CONFLICT)
    retire_rule(db.connection, db.scope(), db.actor, t.id, '"1"')
    db.patch(a.id, sensitive=True)
    db.retire(t.id)
    db.retire(a.id)


def test_a_restricted_target_may_relax_only_with_the_rule_retired(db):
    a = define(db, "a", read_permission="requisition.approve")
    t = define(db, "t", read_permission="requisition.approve")
    publish_rule(db, t, {"calc": fld("a")})
    error = refused(lambda: db.patch(t.id, read_permission=None), "rule_conflict")
    assert error.errors[0].field == "read_permission"
    del a


def test_a_rule_published_during_a_save_makes_the_save_ask_again(db):
    a, t = define(db, "a"), define(db, "t")
    document = uuid4()
    with other(db) as first, first.transaction():
        publish_rule(db, t, {"calc": {"add": [fld("a"), {"const": "1"}]}}, connection=first)
        waiting = Worker(db, lambda c: save(db, document, {"t": "5"}, connection=c))
        waiting.start()
        waiting.join(1)
        assert waiting.is_alive()
    waiting.join(15)
    assert isinstance(waiting.error, ProblemError)
    assert waiting.error.checks["problem"] == "rules_changed"
    assert db.get(document, DT) == {}
    del a


def test_concurrent_publishes_of_a_cycle_let_exactly_one_win(db):
    define(db, "c")
    x, y = define(db, "x"), define(db, "y")
    with other(db) as first, first.transaction():
        publish_rule(db, x, {"calc": {"add": [fld("y"), fld("c")]}}, connection=first)
        second = Worker(
            db, lambda c: publish_rule(db, y, {"calc": {"add": [fld("x"), fld("c")]}}, connection=c)
        )
        second.start()
        second.join(1)
        assert second.is_alive()
    second.join(15)
    assert isinstance(second.error, ProblemError)
    assert second.error.checks["problem"] == "rule_cycle"
    assert len(db.rows("SELECT 1 FROM custom_field_rule")) == 1


def test_publish_waits_for_a_patch_of_its_operand_and_a_patch_for_a_publish(db):
    x, t = define(db, "x"), define(db, "t")
    with other(db) as first, first.transaction():
        publish_rule(db, t, {"calc": fld("x")}, connection=first)
        patch = Worker(db, lambda c: db.patch(x.id, connection=c, sensitive=True))
        patch.start()
        patch.join(1)
        assert patch.is_alive()
    patch.join(15)
    assert isinstance(patch.error, ProblemError)
    assert patch.error.checks["problem"] == "rule_conflict"


def test_concurrent_publishes_with_one_version_let_one_win(db):
    t = define(db, "t")
    with other(db) as first, first.transaction():
        publish_rule(db, t, {"calc": {"const": "1"}}, connection=first)
        second = Worker(db, lambda c: publish_rule(db, t, {"calc": {"const": "2"}}, connection=c))
        second.start()
        second.join(1)
        assert second.is_alive()
    second.join(15)
    assert isinstance(second.error, ProblemError)
    assert second.error.checks["problem"] == "stale_version"


def test_no_value_reaches_a_log_an_audit_row_or_a_problem(db, caplog):
    secret = "RULE-7F3A"
    status = define(db, "status", "text", validation={"max_length": 40})
    amount = define(db, "amount", "money", validation={"currency": "USD"})
    out = define(db, "out", "text", validation={"max_length": 3})
    doubled = define(db, "doubled", "money", validation={"currency": "USD"})
    cases = {
        "cases": [{"when": {"cmp": "eq", "field": "status", "to": {"const": "OK"}}, "value": "abc"}]
    }
    publish_rule(db, out, cases)
    publish_rule(db, doubled, {"calc": {"mul": [fld("amount"), {"const": "2"}]}})
    document = uuid4()
    caplog.set_level(logging.DEBUG)
    problems = []
    save(db, document, {"status": "OK", "amount": usd("11.11")})
    for values in ({"doubled": usd("1")}, {"out": secret}):
        with pytest.raises(ProblemError) as caught:
            save(db, document, values | {"status": secret})
        problems.append(caught.value)
    too_long = {"cases": [{"when": {"cmp": "filled", "field": "status"}, "value": secret}]}
    with pytest.raises(ProblemError) as caught:
        publish_rule(db, define(db, "short", "text", validation={"max_length": 3}), too_long)
    problems.append(caught.value)
    text = " ".join(str(p.detail) + str(p.errors) for p in problems)
    assert secret not in text and secret not in caplog.text
    assert "22.22" not in text and "22.22" not in caplog.text
    audited = str(db.rows("SELECT after FROM audit_log WHERE left(action, 13) = 'custom_field.'"))
    assert "22.22" not in audited and "11.11" not in audited and secret not in audited
    del status, amount
