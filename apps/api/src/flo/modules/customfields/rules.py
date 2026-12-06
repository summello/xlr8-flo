"""Custom field rules: grammar, publish-time checks and the pure evaluator (E16-S05).

Pure on purpose (CUS-006): no database, clock, randomness or I/O, and no `eval`. A rule is a JSON
object checked against a fixed grammar and interpreted here, never compiled. Messages name keys
and rules, never a value (AUD-006).
"""

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from graphlib import CycleError, TopologicalSorter
from typing import cast
from uuid import UUID

from pydantic import JsonValue

from flo.kernel.money import CurrencyMismatch, Money, quantize
from flo.modules.customfields.schemas import ActiveRule, FieldDefinitionRead
from flo.modules.customfields.validation import _decimal, bad, check_value, parse_datetime

__all__ = ["check_acyclic", "check_grammar", "check_rule", "evaluate", "referenced"]

type Node = dict[str, JsonValue]
LIMIT = 200  # objects per expression; the same ceiling as a field's option list
ORDERED = ("number", "money", "date", "datetime")
COMPARES = {"eq", "ne", "lt", "lte", "gt", "gte", "has", "empty", "filled"}


# ---------------------------------------------------------------- grammar (P2)


def check_grammar(expression: JsonValue) -> None:
    """422 `rule_invalid` / `rule_too_large` / a constant's own problem, on the first failure."""
    seen = 0

    def obj(node: JsonValue, path: str) -> Node:
        nonlocal seen
        if not isinstance(node, dict):
            raise bad(path, "Expected an object.", "rule_invalid")
        seen += 1
        if seen > LIMIT:
            raise bad("expression", f"A rule may hold at most {LIMIT} objects.", "rule_too_large")
        return node

    def one(node: JsonValue, path: str, names: set[str]) -> tuple[str, JsonValue]:
        found = obj(node, path)
        if len(found) != 1 or next(iter(found)) not in names:
            raise bad(path, f"Use exactly one of: {', '.join(sorted(names))}.", "rule_invalid")
        return next(iter(found.items()))

    def items(value: JsonValue, path: str, low: int, high: int | None = None) -> list[JsonValue]:
        if not isinstance(value, list) or len(value) < low or (high and len(value) > high):
            count = f"{low}" if high == low else f"{low} or more"
            raise bad(path, f"Give {count} entries.", "rule_invalid")
        return value

    def num(node: JsonValue, path: str) -> None:
        name, value = one(node, path, {"field", "const", "add", "sub", "mul"})
        here = f"{path}.{name}"
        if name == "field":
            if not isinstance(value, str) or not value:
                raise bad(here, "Name a field key.", "rule_invalid")
        elif name == "const":
            if isinstance(value, dict):
                check_value("money", {}, obj(value, here), here)
            else:
                _decimal(value, here, 4)
        else:
            exact = 2 if name == "sub" else None
            for index, operand in enumerate(items(value, here, exact or 2, exact)):
                num(operand, f"{here}.{index}")

    def cond(node: JsonValue, path: str) -> None:
        if isinstance(node, dict) and "cmp" in node:
            found = obj(node, path)
            op = found["cmp"]
            if op not in COMPARES:
                raise bad(f"{path}.cmp", "Unknown comparison.", "rule_invalid")
            unary = op in ("empty", "filled")
            if found.keys() != ({"cmp", "field"} if unary else {"cmp", "field", "to"}):
                raise bad(
                    path,
                    "A comparison has cmp, field and (except empty, filled) to.",
                    "rule_invalid",
                )
            if not isinstance(found["field"], str) or not found["field"]:
                raise bad(f"{path}.field", "Name a field key.", "rule_invalid")
            if not unary:
                side, _ = one(found["to"], f"{path}.to", {"field", "const"})
                if side == "field" and not isinstance(cast(Node, found["to"])["field"], str):
                    raise bad(f"{path}.to.field", "Name a field key.", "rule_invalid")
            return
        name, value = one(node, path, {"all", "any", "not"})
        here = f"{path}.{name}"
        if name == "not":
            cond(value, here)
        else:
            for index, part in enumerate(items(value, here, 1)):
                cond(part, f"{here}.{index}")

    top, body = one(expression, "expression", {"calc", "cases"})
    if top == "calc":
        num(body, "expression.calc")
        return
    for index, case in enumerate(items(body, "expression.cases", 1)):
        path = f"expression.cases.{index}"
        found = obj(case, path)
        if found.keys() != {"when", "value"}:
            raise bad(path, "A case has when and value.", "rule_invalid")
        cond(found["when"], f"{path}.when")


def referenced(expression: Mapping[str, JsonValue]) -> frozenset[str]:
    """Every field key the expression reads (calc operands and condition fields, both sides)."""

    def walk(node: JsonValue) -> list[str]:
        if isinstance(node, list):
            return [key for part in node for key in walk(part)]
        if not isinstance(node, dict):
            return []
        keys: list[str] = []
        for name, value in node.items():
            if name in ("const", "value"):  # data, never a field
                continue
            if name == "field" and isinstance(value, str):
                keys.append(value)
            else:
                keys += walk(value)
        return keys

    return frozenset(walk(dict(expression)))


# ------------------------------------------------- types, currency, restriction (P3-P8)


def check_rule(
    expression: JsonValue,
    target: FieldDefinitionRead,
    fields: Mapping[str, FieldDefinitionRead],
) -> frozenset[str]:
    """P3-P8 on a shape-valid tree; returns referenced(). 422 on the first failure."""
    tree = cast(Node, expression)
    keys = referenced(tree)
    for key in sorted(keys):  # P3
        found = fields.get(key)
        if found is None or found.document_type != target.document_type or found.retired_at:
            raise bad(
                "expression", f"{key}: no open field of this document type.", "unknown_operand"
            )
    settings: set[str | None] = set()  # P5: fixed currency of each money thing, None = document's

    def num(node: Node, path: str) -> tuple[str, int]:
        """(kind, places a number result can carry)."""
        ((name, value),) = node.items()
        here = f"{path}.{name}"
        if name == "field":
            found = fields[cast(str, value)]
            if found.field_type not in ("number", "money"):
                raise bad(
                    here,
                    f"{found.key}: only number and money fields can be calculated.",
                    "type_mismatch",
                )
            if found.field_type == "money":
                settings.add(cast("str | None", found.validation.get("currency")))
                return "money", 0
            return "number", cast(int, found.validation.get("decimal_places", 0))
        if name == "const":
            if isinstance(value, dict):
                settings.add(cast(str, value["currency"]))
                return "money", 0
            return "number", len(cast(str, value).partition(".")[2])
        parts = [
            num(cast(Node, part), f"{here}.{i}")
            for i, part in enumerate(cast(list[JsonValue], value))
        ]
        kinds = [kind for kind, _ in parts]
        if name == "mul":
            if kinds.count("money") > 1:
                raise bad(here, "Money cannot be multiplied by money.", "type_mismatch")
            return ("money" if "money" in kinds else "number"), sum(p for _, p in parts)
        if len(set(kinds)) > 1:
            raise bad(
                here,
                "Add or subtract only numbers with numbers, or money with money.",
                "type_mismatch",
            )
        return kinds[0], max(p for _, p in parts)

    def side(found: FieldDefinitionRead, op: str, to: Node, path: str) -> None:
        if op == "has" and found.field_type != "multi_select":
            raise bad(
                path, f"{found.key}: has applies to multi-select fields only.", "type_mismatch"
            )
        if op in ("lt", "lte", "gt", "gte") and found.field_type not in ORDERED:
            raise bad(
                path,
                f"{found.key}: {op} applies to number, money, date, datetime.",
                "type_mismatch",
            )
        if op in ("eq", "ne") and found.field_type == "multi_select":
            raise bad(path, f"{found.key}: use has on a multi-select field.", "type_mismatch")
        if "field" in to:
            other = fields[cast(str, to["field"])]
            if other.field_type != found.field_type or op == "has":
                raise bad(
                    f"{path}.to.field",
                    f"{other.key}: not the same type as {found.key}.",
                    "type_mismatch",
                )
            if found.field_type == "money":
                settings.add(cast("str | None", other.validation.get("currency")))
            return
        const = to["const"]
        if op == "has":
            check_value("single_select", found.validation, const, f"{path}.to.const")
            return
        check_value(found.field_type, found.validation, const, f"{path}.to.const")
        if found.field_type == "money":
            settings.add(cast(str, cast(Node, const)["currency"]))

    def cond(node: Node, path: str) -> None:
        if "cmp" in node:
            found = fields[cast(str, node["field"])]
            if found.field_type == "money":
                settings.add(cast("str | None", found.validation.get("currency")))
            if "to" in node:
                side(found, cast(str, node["cmp"]), cast(Node, node["to"]), path)
            return
        ((name, value),) = node.items()
        for index, part in enumerate(value if isinstance(value, list) else [value]):
            cond(
                cast(Node, part),
                f"{path}.{name}" + (f".{index}" if isinstance(value, list) else ""),
            )

    top, body = next(iter(tree.items()))
    here = f"expression.{top}"
    places = 0
    if top == "calc":  # P4
        if target.field_type not in ("number", "money"):
            raise bad(here, "A calculated rule needs a number or money target.", "type_mismatch")
        kind, places = num(cast(Node, body), here)
        if kind != target.field_type:
            raise bad(
                here, f"The result is {kind}; {target.key} is {target.field_type}.", "type_mismatch"
            )
    else:
        for index, case in enumerate(cast(list[Node], body)):
            path = f"{here}.{index}"
            cond(cast(Node, case["when"]), f"{path}.when")
            check_value(target.field_type, target.validation, case["value"], f"{path}.value")
            if target.field_type == "money":  # a money value counts as a money constant
                settings.add(cast(str, cast(Node, case["value"])["currency"]))
    if target.field_type == "money":
        settings.add(cast("str | None", target.validation.get("currency")))
    if len(settings) > 1:  # P5
        raise bad(
            "expression",
            "Every money field and amount in a rule must share one currency setting: "
            "all with the same fixed currency, or all following the document's.",
            "currency_mix",
        )
    if top == "calc" and target.field_type == "number":  # P6
        allowed = cast(int, target.validation.get("decimal_places", 0))
        if places > allowed:
            raise bad(
                "expression",
                f"The rule can produce {places} decimal places; {target.key} keeps {allowed}.",
                "precision",
            )
    for key in sorted(keys):  # P7 (CUS-008): a rule never moves a restricted value outward
        operand = fields[key]
        if operand.sensitive and not target.sensitive:
            raise bad(
                "expression",
                f"{key}: it is sensitive and the target is not, so a rule cannot read it here.",
                "restricted_operand",
            )
        if (
            operand.read_permission is not None
            and operand.read_permission != target.read_permission
        ):
            raise bad(
                "expression",
                f"{key}: its read permission differs from the target's, so a rule cannot read it.",
                "restricted_operand",
            )
    for attribute, plain in (  # P8: a computed value has one source (D-49)
        ("required", not target.required),
        ("default_value", target.default_value is None),
        ("propagate_from", target.propagate_from is None),
    ):
        if not plain:
            error = bad(
                "expression",
                f"{target.key}: a rule-driven field cannot have {attribute}.",
                "target_not_plain",
            )
            assert error.checks is not None
            error.checks["attribute"] = attribute  # the definition hook names the field it broke
            raise error
    return keys


def check_acyclic(graph: Mapping[str, frozenset[str]], start: str) -> None:
    """graph: target key -> keys its active rule reads. 422 `rule_cycle` naming the path."""
    sorter: TopologicalSorter[str] = TopologicalSorter()
    for key in sorted(graph):
        sorter.add(key, *sorted(graph[key]))
    try:
        sorter.prepare()
    except CycleError as error:
        # graphlib lists each key before the key that reads it; the path reads the other way.
        ring = list(reversed(error.args[1]))[:-1]
        if start in ring:
            at = ring.index(start)
            ring = ring[at:] + ring[:at]
        path = " → ".join([*ring, ring[0]])
        failure = bad("expression", f"Rule cycle: {path}.", "rule_cycle")
        assert failure.checks is not None
        failure.checks["path"] = path
        raise failure from None


# ------------------------------------------------------------------- evaluation


def _norm(field_type: str, value: JsonValue) -> object:
    if field_type == "number":
        return Decimal(cast(str, value))
    if field_type == "money":
        money = cast(Node, value)
        return Decimal(cast(str, money["amount"])), money["currency"]
    if field_type == "date":
        return date.fromisoformat(cast(str, value))
    if field_type == "datetime":
        return parse_datetime(cast(str, value))
    if field_type == "reference":
        return UUID(cast(str, value))
    return value  # text, single_select, boolean: exact, no folding


class _Run:
    """One rule over one value map."""

    def __init__(self, values: Mapping[str, JsonValue], fields: Mapping[str, FieldDefinitionRead]):
        self.values = values
        self.fields = fields

    def num(self, node: Node) -> Decimal | Money | None:
        ((name, value),) = node.items()
        if name == "field":
            stored = self.values.get(cast(str, value))
            if stored is None:
                return None
            if isinstance(stored, dict):
                return Money(Decimal(cast(str, stored["amount"])), cast(str, stored["currency"]))
            return Decimal(cast(str, stored))
        if name == "const":
            if isinstance(value, dict):
                return Money(Decimal(cast(str, value["amount"])), cast(str, value["currency"]))
            return Decimal(cast(str, value))
        parts = [self.num(cast(Node, part)) for part in cast(list[JsonValue], value)]
        if any(part is None for part in parts):
            return None  # an empty operand is never read as zero
        ready = cast("list[Decimal | Money]", parts)
        if name == "mul":  # Money has no __rmul__: the money operand goes first
            ready.sort(key=lambda part: not isinstance(part, Money))
            product = ready[0]
            for factor in ready[1:]:
                product = product * cast(Decimal, factor)
            return product
        total = ready[0]
        for part in ready[1:]:
            total = total + part if name == "add" else total - part  # type: ignore[operator]
        return total

    def compare(self, node: Node) -> bool:
        key, op = cast(str, node["field"]), cast(str, node["cmp"])
        stored = self.values.get(key)
        if op in ("empty", "filled"):
            return (stored is None) == (op == "empty")
        to = cast(Node, node["to"])
        other = self.values.get(cast(str, to["field"])) if "field" in to else to["const"]
        if stored is None or other is None:
            return False  # an empty side compares false, `ne` included
        if op == "has":
            return other in cast(list[JsonValue], stored)
        field_type = self.fields[key].field_type
        left, right = _norm(field_type, stored), _norm(field_type, other)
        if field_type == "money":
            (left, left_currency), (right, right_currency) = (
                cast("tuple[Decimal, str]", left),
                cast("tuple[Decimal, str]", right),
            )
            if left_currency != right_currency:
                raise CurrencyMismatch(left_currency, right_currency)
        if op == "eq":
            return left == right
        if op == "ne":
            return left != right
        a, b = cast(Decimal, left), cast(Decimal, right)  # ordered types only (P4)
        return a < b if op == "lt" else a <= b if op == "lte" else a > b if op == "gt" else a >= b

    def cond(self, node: Node) -> bool:
        if "cmp" in node:
            return self.compare(node)
        ((name, value),) = node.items()
        if name == "not":
            return not self.cond(cast(Node, value))
        results = (self.cond(cast(Node, part)) for part in cast(list[JsonValue], value))
        return all(results) if name == "all" else any(results)


def _stored(
    rule: ActiveRule, run: _Run, target: FieldDefinitionRead, document_currency: str | None
) -> JsonValue | None:
    tree = rule.expression
    if "cases" in tree:
        for case in cast(list[Node], tree["cases"]):
            if run.cond(cast(Node, case["when"])):
                return case["value"]
        return None
    with localcontext(
        Context(prec=28, rounding=ROUND_HALF_UP, traps=[Inexact, InvalidOperation, Overflow])
    ):
        result = run.num(cast(Node, tree["calc"]))
        if result is None:
            return None
        if isinstance(result, Money):
            amount, currency = result.amount, result.currency
        else:
            places = cast(int, target.validation.get("decimal_places", 0))
            amount, currency = result.quantize(Decimal(1).scaleb(-places)), None  # never rounds
    if currency is not None:  # money: the one sanctioned rounding (D-48)
        wanted = cast("str | None", target.validation.get("currency")) or document_currency
        if wanted is None:
            raise bad(
                f"custom_fields.{target.key}",
                f"{target.key}: rule version {rule.version} needs a document currency.",
                "currency_required",
            )
        if currency != wanted:
            raise CurrencyMismatch(currency, wanted)
        with localcontext(Context(prec=28)):
            amount = quantize(amount, currency)
    text = format(amount.copy_abs() if amount == 0 else amount, "f")
    return {"amount": text, "currency": currency} if currency is not None else text


def evaluate(
    rules: Sequence[ActiveRule],
    values: Mapping[str, JsonValue],
    fields: Mapping[str, FieldDefinitionRead],
    document_currency: str | None,
) -> dict[str, JsonValue | None]:
    """Each rule's result in dependency order (None = empty). Pure: same inputs, same output."""
    by_target = {rule.target_key: rule for rule in rules}
    sorter = TopologicalSorter(
        {k: referenced(r.expression) & by_target.keys() for k, r in by_target.items()}
    )
    try:
        sorter.prepare()
    except CycleError as error:  # publish refuses cycles, so this is a bug
        raise RuntimeError("rule cycle reached the evaluator") from error
    current = dict(values)
    results: dict[str, JsonValue | None] = {}
    while sorter.is_active():
        ready = sorted(sorter.get_ready())
        for key in ready:
            rule = by_target[key]
            try:
                result = _stored(rule, _Run(current, fields), fields[key], document_currency)
            except CurrencyMismatch:
                raise bad(
                    f"custom_fields.{key}",
                    f"{key}: rule version {rule.version} mixes currencies.",
                    "rule_currency_mismatch",
                ) from None
            except ArithmeticError:
                raise bad(
                    f"custom_fields.{key}",
                    f"{key}: rule version {rule.version} cannot be computed exactly.",
                    "rule_precision",
                ) from None
            results[key] = result
            if result is None:
                current.pop(key, None)
            else:
                current[key] = result
        sorter.done(*ready)
    return results
