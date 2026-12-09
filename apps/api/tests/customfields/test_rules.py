"""The pure evaluator and the publish-time checks, no database (E16-S05, CUS-005/006)."""

from datetime import UTC, date, datetime
from decimal import localcontext
from uuid import uuid4

import pytest

from flo.kernel.errors import ProblemError
from flo.modules.customfields.rules import (
    check_acyclic,
    check_grammar,
    check_rule,
    evaluate,
    referenced,
)
from flo.modules.customfields.schemas import ActiveRule, FieldDefinitionRead

NOW = datetime(2026, 1, 1, tzinfo=UTC)


def field(key, field_type="number", **changes):
    row = {
        "id": uuid4(), "document_type": "requisition", "key": key, "field_type": field_type,
        "label": key, "help_text": key, "required": False, "default_value": None,
        "validation": {}, "unit_id": None, "effective_from": date(2026, 1, 1),
        "effective_to": None, "display_order": 0, "read_permission": None,
        "edit_permission": None, "searchable": False, "reportable": False,
        "sensitive": False, "propagate_from": None, "created_at": NOW, "created_by": uuid4(),
        "retired_at": None, "retired_by": None, "version": 1, "values_count": 0,
    }  # fmt: skip
    return FieldDefinitionRead.model_validate(row | changes)


def fields(*definitions):
    return {d.key: d for d in definitions}


def rule(key, expression, version=1):
    return ActiveRule(uuid4(), uuid4(), key, version, expression)


def money(amount, currency):
    return {"amount": amount, "currency": currency}


def fld(key):
    return {"field": key}


def problem(call, *args):
    with pytest.raises(ProblemError) as caught:
        call(*args)
    return caught.value


def run(expression, values, *definitions, target=None, currency=None):
    target = target or definitions[-1]
    result = evaluate([rule(target.key, expression)], values, fields(*definitions), currency)
    return result[target.key]


def test_number_money_rounding_and_zero():
    qty, price = (
        field("qty", validation={"decimal_places": 0}),
        field("price", "money", validation={"currency": "KWD"}),
    )
    total = field("total", "money", validation={"currency": "KWD"})
    mul = {"calc": {"mul": [fld("qty"), fld("price")]}}
    assert run(mul, {"qty": "3", "price": money("10.125", "KWD")}, qty, price, total) == money(
        "30.375", "KWD"
    )
    usd = field("t", "money", validation={"currency": "USD"})
    half = {"calc": {"mul": [{"const": money("0.125", "USD")}, {"const": "1"}]}}
    assert run(half, {}, usd) == money("0.13", "USD")  # HALF_UP; half-even gives 0.12
    jpy = field("j", "money", validation={"currency": "JPY"})
    assert run({"calc": {"const": money("10", "JPY")}}, {}, jpy) == money("10", "JPY")
    n = field("n")
    assert run({"calc": {"sub": [{"const": "2"}, {"const": "2"}]}}, {}, n) == "0"
    assert run({"calc": {"mul": [{"const": "-1"}, {"const": "0"}]}}, {}, n) == "0"


def test_precision_currency_and_empty():
    n = field("n", validation={"decimal_places": 4})
    big = {"const": "99999999999999"}
    error = problem(run, {"calc": {"mul": [big, big, big]}}, {}, n)
    assert error.checks["problem"] == "rule_precision"
    low = field("low", validation={"decimal_places": 0})
    stored = {"low": "1.5"}  # since lowered: the stored operand has more places than allowed
    error = problem(run, {"calc": {"mul": [fld("low"), {"const": "1"}]}}, stored, low, field("t"))
    assert error.checks["problem"] == "rule_precision"
    e = field("e", "money", validation={"currency": "EUR"})
    t = field("t", "money", validation={"currency": "USD"})
    mix = {"calc": {"add": [fld("e"), {"const": money("1", "USD")}]}}
    error = problem(run, mix, {"e": money("1", "EUR")}, e, t)
    assert error.checks["problem"] == "rule_currency_mismatch"
    total = field("total")
    assert (
        run({"calc": {"add": [fld("a"), fld("b")]}}, {"a": "1"}, field("a"), field("b"), total)
        is None
    )


def test_cases_and_conditions():
    status, amount, out = field("s", "text"), field("a", "number"), field("o", "text")
    first = {"cmp": "eq", "field": "s", "to": {"const": "OPEN"}}
    cases = {
        "cases": [
            {"when": first, "value": "one"},
            {"when": {"cmp": "filled", "field": "s"}, "value": "two"},
        ]
    }
    assert run(cases, {"s": "OPEN"}, status, amount, out) == "one"  # the first match wins
    assert run(cases, {"s": "open"}, status, amount, out) == "two"  # no case folding
    assert run(cases, {}, status, amount, out) is None
    ne = {"cases": [{"when": {"cmp": "ne", "field": "s", "to": {"const": "X"}}, "value": "v"}]}
    assert run(ne, {}, status, amount, out) is None  # an empty side is false, ne included
    eq = {"cases": [{"when": {"cmp": "eq", "field": "a", "to": {"const": "12.50"}}, "value": "v"}]}
    assert run(eq, {"a": "12.5"}, status, amount, out) == "v"
    when = field("w", "datetime")
    same = {"cmp": "eq", "field": "w", "to": {"const": "2026-01-01T01:00:00+01:00"}}
    assert (
        run({"cases": [{"when": same, "value": "v"}]}, {"w": "2026-01-01T00:00:00Z"}, when, out)
        == "v"
    )
    multi = field("m", "multi_select", validation={"options": []})
    has = {"cmp": "has", "field": "m", "to": {"const": "A"}}
    assert run({"cases": [{"when": has, "value": "v"}]}, {"m": ["A", "B"]}, multi, out) == "v"
    both = {"all": [first, {"not": {"cmp": "empty", "field": "s"}}]}
    assert run({"cases": [{"when": both, "value": "v"}]}, {"s": "OPEN"}, status, out) == "v"


def test_deterministic_and_order_independent():
    defs = fields(field("qty"), field("price"), field("freight"), field("subtotal"), field("total"))
    rules = [
        rule("total", {"calc": {"add": [fld("subtotal"), fld("freight")]}}),
        rule("subtotal", {"calc": {"mul": [fld("qty"), fld("price")]}}),
    ]
    values = {"qty": "2", "price": "5", "freight": "1"}
    first = evaluate(rules, values, defs, None)
    assert first == {"subtotal": "10", "total": "11"}  # chain: total reads subtotal's result
    assert evaluate(list(reversed(rules)), values, defs, None) == first
    with localcontext() as context:
        context.prec = 6
        assert evaluate(rules, values, defs, None) == first


def test_three_key_cycle_direction_and_self_reference():
    graph = {"a": frozenset({"b", "d"}), "b": frozenset({"c", "d"}), "c": frozenset({"a", "d"})}
    error = problem(check_acyclic, graph, "c")
    assert error.checks == {"problem": "rule_cycle", "path": "c → a → b → c"}
    assert problem(check_acyclic, {"a": frozenset({"a"})}, "a").checks["path"] == "a → a"
    check_acyclic({"a": frozenset({"b"}), "b": frozenset({"c"})}, "a")


def _grammar(expression):
    return problem(check_grammar, expression)


def test_grammar_table():
    cases = [
        ({"calc": {"field": "a", "const": "1"}}, "rule_invalid", "expression.calc"),
        ({"calc": {"sub": [fld("a"), fld("b"), fld("c")]}}, "rule_invalid", "expression.calc.sub"),
        ({"calc": {"add": [fld("a")]}}, "rule_invalid", "expression.calc.add"),
        ({"cases": []}, "rule_invalid", "expression.cases"),
        ({"calc": {"const": 12}}, "invalid_decimal", "expression.calc.const"),
        ({"calc": {"const": "1e2"}}, "invalid_decimal", "expression.calc.const"),
        ({"calc": {"const": "1" * 15}}, "invalid_decimal", "expression.calc.const"),
        (
            {"calc": {"add": [fld("a"), {"field": 1}]}},
            "rule_invalid",
            "expression.calc.add.1.field",
        ),
        (
            {"cases": [{"when": {"cmp": "gt", "field": "a"}, "value": "1"}]},
            "rule_invalid",
            "expression.cases.0.when",
        ),
        (
            {
                "cases": [
                    {
                        "when": {"cmp": "gt", "field": "a", "to": {"const": "1"}, "x": 1},
                        "value": "1",
                    }
                ],
            },
            "rule_invalid",
            "expression.cases.0.when",
        ),
        ({"calc": fld("a"), "cases": []}, "rule_invalid", "expression"),
    ]
    for expression, name, path in cases:
        error = _grammar(expression)
        assert error.checks["problem"] == name, expression
        assert error.errors[0].field == path, expression


def test_object_ceiling_is_exactly_200():
    def sized(objects):  # root + add node + (objects - 2) field operands
        return {"calc": {"add": [fld("a")] * (objects - 2)}}

    check_grammar(sized(200))
    assert _grammar(sized(201)).checks["problem"] == "rule_too_large"


def test_referenced_ignores_constants():
    expression = {
        "cases": [
            {
                "when": {"all": [{"cmp": "gt", "field": "a", "to": fld("b")},
                                 {"cmp": "eq", "field": "c", "to": {"const": "x"}}]},
                "value": {"field": "not-a-key"},
            }
        ]
    }  # fmt: skip
    assert referenced(expression) == {"a", "b", "c"}


def check(expression, target, *others):
    return check_rule(expression, target, fields(target, *others))


@pytest.mark.parametrize(
    ("expression", "target", "others", "name"),
    [
        ({"calc": fld("zz")}, field("t"), (), "unknown_operand"),
        (
            {"calc": fld("r")},
            field("t"),
            (field("r", retired_at=NOW, retired_by=uuid4()),),
            "unknown_operand",
        ),
        ({"calc": fld("x")}, field("t"), (field("x", "text"),), "type_mismatch"),
        ({"calc": {"const": "1"}}, field("t", "text"), (), "type_mismatch"),
        (
            {"calc": {"add": [fld("m"), {"const": "1"}]}},
            field("t", "money"),
            (field("m", "money"),),
            "type_mismatch",
        ),
        (
            {"calc": {"mul": [fld("m"), fld("m")]}},
            field("t", "money"),
            (field("m", "money"),),
            "type_mismatch",
        ),
        (
            {"calc": {"add": [{"const": "1"}, {"const": "2"}]}},
            field("t", "money"),
            (),
            "type_mismatch",
        ),
        (
            {"cases": [{"when": {"cmp": "lt", "field": "s", "to": {"const": "a"}}, "value": "1"}]},
            field("t"),
            (field("s", "text"),),
            "type_mismatch",
        ),
        (
            {"cases": [{"when": {"cmp": "has", "field": "s", "to": {"const": "A"}}, "value": "1"}]},
            field("t"),
            (field("s", "single_select", validation={"options": [{"code": "A", "label": "A"}]}),),
            "type_mismatch",
        ),
        (
            {"cases": [{"when": {"cmp": "eq", "field": "s", "to": fld("n")}, "value": "1"}]},
            field("t"),
            (field("s", "text"), field("n")),
            "type_mismatch",
        ),
        (
            {"calc": {"add": [fld("e"), fld("m")]}},
            field("t", "money", validation={"currency": "USD"}),
            (
                field("e", "money", validation={"currency": "EUR"}),
                field("m", "money", validation={"currency": "USD"}),
            ),
            "currency_mix",
        ),
        (
            {"calc": {"add": [fld("m"), {"const": money("1", "USD")}]}},
            field("t", "money"),
            (field("m", "money"),),
            "currency_mix",
        ),
        (
            {"cases": [{"when": {"cmp": "filled", "field": "m"}, "value": money("1", "USD")}]},
            field("t", "money"),
            (field("m", "text"),),
            "currency_mix",
        ),
        (
            {"calc": {"mul": [fld("q"), fld("p")]}},
            field("t", validation={"decimal_places": 3}),
            (
                field("q", validation={"decimal_places": 2}),
                field("p", validation={"decimal_places": 2}),
            ),
            "precision",
        ),
        ({"calc": fld("s")}, field("t"), (field("s", sensitive=True),), "restricted_operand"),
        (
            {"calc": fld("s")},
            field("t"),
            (field("s", read_permission="requisition.approve"),),
            "restricted_operand",
        ),
        ({"calc": fld("s")}, field("t", required=True), (field("s"),), "target_not_plain"),
        ({"calc": fld("s")}, field("t", default_value="1"), (field("s"),), "target_not_plain"),
        ({"calc": fld("s")}, field("t", propagate_from=uuid4()), (field("s"),), "target_not_plain"),
    ],
)
def test_publish_checks_refuse(expression, target, others, name):
    check_grammar(expression)
    assert problem(check, expression, target, *others).checks["problem"] == name


def test_publish_checks_accept():
    q, p = (
        field("q", validation={"decimal_places": 2}),
        field("p", validation={"decimal_places": 2}),
    )
    target = field("t", validation={"decimal_places": 4})
    assert check({"calc": {"mul": [fld("q"), fld("p")]}}, target, q, p) == {"q", "p"}
    s = field("s", read_permission="requisition.approve", sensitive=True)
    keep = field("t2", read_permission="requisition.approve", sensitive=True)
    assert check(
        {"calc": fld("n")}, keep, field("n", read_permission="requisition.approve", sensitive=True)
    )
    expression = {"cases": [{"when": {"cmp": "filled", "field": "s"}, "value": "3"}]}
    assert check(expression, keep.model_copy(update={"field_type": "number"}), s) == {"s"}
