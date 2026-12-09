"""Pure rules for a definition's `validation` object and for values (no database)."""

import re
from datetime import date, datetime
from decimal import Decimal
from typing import Protocol, cast
from uuid import UUID

import psycopg
from pydantic import JsonValue

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.money import currency_exponent
from flo.kernel.tenancy.context import Scope
from flo.modules.org.service import OrgService, known_kind, validate_currency

DECIMAL = re.compile(r"-?[0-9]+(\.[0-9]+)?")
OPTION_CODE = re.compile(r"[A-Z0-9_]{1,40}")
DATETIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?([Zz]|[+-][0-9]{2}:[0-9]{2})"
)
OPTION_KEYS = {"code", "label", "retired"}
KEYS: dict[str, set[str]] = {
    "text": {"min_length", "max_length"},
    "number": {"decimal_places", "min", "max"},
    "money": {"currency", "min", "max"},
    "date": set(),
    "datetime": set(),
    "boolean": set(),
    "single_select": {"options"},
    "multi_select": {"options", "max_selected"},
    "reference": {"target"},
}


class Defined(Protocol):
    @property
    def field_type(self) -> str: ...
    @property
    def validation(self) -> dict[str, JsonValue]: ...


def bad(field: str, message: str, problem: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": problem},
    )


def check_unit(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, unit_id: UUID | None
) -> None:
    """A definition's unit, re-checked on every write: it may have been deactivated."""
    if unit_id is None:
        return
    try:
        unit = OrgService(connection, scope).get_unit(unit_id)
    except ProblemError as error:
        if error.code is not ErrorCode.NOT_FOUND:
            raise
        raise bad(
            "unit_id", "Unknown unit. Choose a unit of this organization.", "unknown_unit"
        ) from None
    if not unit.active:
        raise bad("unit_id", "This unit is inactive. Choose an active unit.", "inactive_unit")


def visible(row: dict[str, object], granted: GrantedScopes | None) -> bool:
    """Whether a `master.read` grant shows a definition scoped to `row["unit_id"]`."""
    if granted is None or granted.org_wide or row["unit_id"] is None:
        return granted is None or bool(granted)
    return row["unit_id"] in granted.bu_ids


def _int(rule: dict[str, JsonValue], key: str, low: int, high: int, default: int) -> int:
    value = rule.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise bad(f"validation.{key}", f"{key} must be a whole number from {low} to {high}.", key)
    return value


def _decimal(value: object, field: str, places: int) -> Decimal:
    """A decimal string of at most `places` places and 14 integer digits; never rounded."""
    if not isinstance(value, str) or DECIMAL.fullmatch(value) is None:
        raise bad(field, 'Use a decimal string such as "12.34".', "invalid_decimal")
    whole, _, fraction = value.lstrip("-").partition(".")
    if len(whole) > 14 or len(fraction) > places:
        raise bad(field, f"At most 14 whole digits and {places} decimal places.", "invalid_decimal")
    return Decimal(value)


def _bounds(rule: dict[str, JsonValue], places: int) -> None:
    low = _decimal(rule["min"], "validation.min", places) if "min" in rule else None
    high = _decimal(rule["max"], "validation.max", places) if "max" in rule else None
    if low is not None and high is not None and low > high:
        raise bad("validation.min", "min must not exceed max.", "bounds")


def _options(rule: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    options = rule.get("options")
    if not isinstance(options, list) or not 1 <= len(options) <= 200:
        raise bad("validation.options", "Give 1 to 200 options.", "options")
    clean: list[dict[str, JsonValue]] = []
    for option in options:
        if not isinstance(option, dict) or not {"code", "label"} <= option.keys() <= OPTION_KEYS:
            raise bad("validation.options", "Each option has code, label, retired.", "options")
        code, label, retired = option["code"], option["label"], option.get("retired", False)
        if (
            not isinstance(code, str)
            or OPTION_CODE.fullmatch(code) is None
            or not isinstance(label, str)
            or not 1 <= len(label.strip()) <= 120
            or not isinstance(retired, bool)
        ):
            raise bad("validation.options", f"Option {code!r} is not valid.", "options")
        clean.append({"code": code, "label": label.strip(), "retired": retired})
    if len({option["code"] for option in clean}) != len(clean):
        raise bad("validation.options", "Option codes must be unique.", "options")
    return clean


def check_validation(field_type: str, rule: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """Validate the `validation` object for a type; return it normalized."""
    for key in rule:
        if key not in KEYS[field_type]:
            raise bad(
                f"validation.{key}",
                f"{key} is not a validation key for {field_type}.",
                "unknown_validation_key",
            )
    result = dict(rule)
    if field_type == "text":
        if _int(rule, "min_length", 0, 2000, 0) > _int(rule, "max_length", 1, 2000, 200):
            raise bad("validation.min_length", "min_length must not exceed max_length.", "bounds")
    elif field_type == "number":
        _bounds(rule, _int(rule, "decimal_places", 0, 4, 0))
    elif field_type == "money":
        places = 4
        if "currency" in rule:
            currency = rule["currency"]
            validate_currency(currency if isinstance(currency, str) else "", "validation.currency")
            places = currency_exponent(str(currency))
        _bounds(rule, places)
    elif field_type in ("single_select", "multi_select"):
        result["options"] = list(_options(rule))
        if field_type == "multi_select":
            _int(rule, "max_selected", 1, 200, 200)
    elif field_type == "reference":
        target = rule.get("target")
        if not isinstance(target, str):
            raise bad("validation.target", "Choose vendor, project or master:<kind>.", "target")
        if target.startswith("master:"):
            try:
                known_kind(target[7:])
            except ProblemError:
                raise bad("validation.target", "Unknown master kind.", "unknown_kind") from None
        elif target not in ("vendor", "project"):
            raise bad("validation.target", "Choose vendor, project or master:<kind>.", "target")
    return result


def _stored(rule: dict[str, JsonValue]) -> list[dict[str, JsonValue]]:
    return cast(list[dict[str, JsonValue]], rule["options"])


def check_options_kept(
    before: dict[str, JsonValue], after: dict[str, JsonValue], field_type: str
) -> None:
    """History points at option codes, so a code may be retired or relabelled, never dropped."""
    if field_type not in ("single_select", "multi_select"):
        return
    kept = {option["code"] for option in _stored(after)}
    for option in _stored(before):
        if option["code"] not in kept:
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=f"Option {option['code']} cannot be removed. Retire it instead.",
                errors=(ProblemFieldError(field="validation.options", message="Option removed."),),
                checks={"problem": "option_removed"},
            )


def _selected(rule: dict[str, JsonValue], code: object, field: str) -> None:
    for option in _stored(rule):
        if option["code"] == code:
            if option["retired"]:
                raise bad(field, f"Option {code} is retired.", "retired_option")
            return
    raise bad(field, f"{code!r} is not an option.", "unknown_option")


def parse_datetime(value: str) -> datetime:
    """The one normalisation of a stored datetime string (validation and search share it)."""
    return datetime.fromisoformat(value.removesuffix("z") + "Z" if value[-1:] == "z" else value)


def check_value(
    field_type: str, rule: dict[str, JsonValue], value: JsonValue, field: str
) -> JsonValue:
    """Return the value unchanged if valid, else a 422 on `field`."""
    if field_type == "text":
        low, high = _int(rule, "min_length", 0, 2000, 0), _int(rule, "max_length", 1, 2000, 200)
        if not isinstance(value, str) or not low <= len(value) <= high:
            raise bad(field, f"Enter text of {low} to {high} characters.", "text")
    elif field_type == "number":
        number = _decimal(value, field, _int(rule, "decimal_places", 0, 4, 0))
        _within(rule, number, field)
    elif field_type == "money":
        if not isinstance(value, dict) or value.keys() != {"amount", "currency"}:
            raise bad(field, "Give an amount and a currency.", "money")
        currency = value["currency"]
        validate_currency(currency if isinstance(currency, str) else "", field)
        if "currency" in rule and rule["currency"] != currency:
            raise bad(field, f"Currency must be {rule['currency']}.", "currency_mismatch")
        _within(rule, _decimal(value["amount"], field, currency_exponent(str(currency))), field)
    elif field_type == "date":
        if not isinstance(value, str) or re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) is None:
            raise bad(field, "Use a date as YYYY-MM-DD.", "date")
        try:
            date.fromisoformat(value)
        except ValueError:
            raise bad(field, "This is not a real date.", "date") from None
    elif field_type == "datetime":
        if not isinstance(value, str) or DATETIME.fullmatch(value) is None:
            raise bad(field, "Use a date and time with an offset.", "datetime")
        try:
            instant = parse_datetime(value)
        except ValueError:
            raise bad(field, "This is not a real date and time.", "datetime") from None
        if instant.tzinfo is None:
            raise bad(field, "Include a UTC offset.", "datetime")
    elif field_type == "boolean":
        if not isinstance(value, bool):
            raise bad(field, "Use true or false.", "boolean")
    elif field_type == "single_select":
        _selected(rule, value, field)
    elif field_type == "multi_select":
        if (
            not isinstance(value, list)
            or len(set(map(str, value))) != len(value)
            or len(value) > _int(rule, "max_selected", 1, 200, 200)
        ):
            raise bad(field, "Choose distinct options within the limit.", "multi_select")
        for code in value:
            _selected(rule, code, field)
    elif field_type == "reference":
        if not isinstance(value, str):
            raise bad(field, "Use the id of the referenced record.", "reference")
        try:
            UUID(value)
        except ValueError:
            raise bad(field, "This is not a record id.", "reference") from None
    return value


def _within(rule: dict[str, JsonValue], amount: Decimal, field: str) -> None:
    for key, test in (("min", amount.__lt__), ("max", amount.__gt__)):
        if key in rule and test(Decimal(str(rule[key]))):
            raise bad(field, f"Value is outside the {key} bound.", "bounds")


def validate_value(definition: Defined, value: JsonValue) -> JsonValue:
    """Return the value if valid for the definition, else a 422 on `value`."""
    return check_value(definition.field_type, definition.validation, value, "value")


def cell_value(definition: Defined, cell: str, document_currency: str | None) -> JsonValue:
    """An import cell as the typed value `check_value` expects; a bad cell stays bad text."""
    text = cell.strip()
    match definition.field_type:
        case "boolean":
            return {"true": True, "false": False}.get(text.lower(), text)
        case "multi_select":
            return [code for part in text.split(";") if (code := part.strip())]
        case "money":
            currency = definition.validation.get("currency") or document_currency or ""
            return {"amount": text, "currency": currency}
    return text
