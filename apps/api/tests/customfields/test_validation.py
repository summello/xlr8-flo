"""Pure rules for definitions and values (E16-S01; no database)."""

from types import SimpleNamespace

import pytest

from flo.kernel.errors import ProblemError
from flo.modules.customfields.service import validate_value
from flo.modules.customfields.validation import check_options_kept, check_validation

OPTIONS = [
    {"code": "A", "label": "Alpha", "retired": False},
    {"code": "B", "label": "Beta", "retired": True},
]


def definition(field_type, **validation):
    return SimpleNamespace(field_type=field_type, validation=validation)


def refused(field_type, value, problem=None, **validation):
    with pytest.raises(ProblemError) as caught:
        validate_value(definition(field_type, **validation), value)
    assert caught.value.errors[0].field == "value"
    if problem:
        assert caught.value.checks == {"problem": problem}


@pytest.mark.parametrize(
    "field_type,validation,value",
    [
        ("text", {"max_length": 3}, "abc"),
        ("number", {"decimal_places": 2}, "12.34"),
        ("number", {"min": "0", "max": "5"}, "5"),
        ("money", {"currency": "KWD"}, {"amount": "1.234", "currency": "KWD"}),
        ("money", {}, {"amount": "-10", "currency": "USD"}),
        ("date", {}, "2026-02-28"),
        ("datetime", {}, "2026-02-28T10:00:00Z"),
        ("datetime", {}, "2026-02-28T10:00:00+05:30"),
        ("datetime", {}, "2026-02-28T10:00:00.123456z"),
        ("boolean", {}, False),
        ("single_select", {"options": OPTIONS}, "A"),
        ("multi_select", {"options": OPTIONS, "max_selected": 1}, ["A"]),
        ("reference", {"target": "vendor"}, "0f8fad5b-d9cb-469f-a165-70867728950e"),
    ],
)
def test_valid_values_pass_unchanged(field_type, validation, value):
    assert validate_value(definition(field_type, **validation), value) == value


@pytest.mark.parametrize(
    "field_type,validation,value",
    [
        ("text", {"min_length": 2}, "a"),
        ("text", {}, 5),
        ("number", {"decimal_places": 2}, "12.345"),
        ("number", {"decimal_places": 2}, 12.34),  # a JSON number is never a decimal
        ("number", {}, "1e2"),
        ("number", {}, "NaN"),
        ("number", {}, "١٢"),
        ("number", {}, "1\n"),
        ("number", {}, "123456789012345"),  # 15 whole digits do not fit NUMERIC(18,4)
        ("number", {"max": "5"}, "6"),
        ("money", {"currency": "JPY"}, {"amount": "10.5", "currency": "JPY"}),
        ("money", {"currency": "JPY"}, {"amount": "10", "currency": "USD"}),
        ("money", {"currency": "KWD"}, {"amount": "1.2345", "currency": "KWD"}),
        ("money", {}, {"amount": "1", "currency": "XYZ"}),
        ("money", {}, {"amount": "1", "currency": "USD", "extra": 1}),
        ("money", {}, {"amount": 1, "currency": "USD"}),
        ("money", {"min": "5"}, {"amount": "4", "currency": "USD"}),
        ("date", {}, "2026-02-30"),
        ("date", {}, "20260228"),
        ("datetime", {}, "2026-02-28T10:00:00"),
        ("datetime", {}, "2026-02-28"),
        ("datetime", {}, "2026-02-28T10:00:00+05:30:15"),
        ("datetime", {}, "2026-02-28T10:00:00+0530"),
        ("datetime", {}, "2026-02-28T10:00:00,5Z"),
        ("datetime", {}, "2026-02-28T10:00Z"),
        ("datetime", {}, "2026-02-28 10:00:00Z"),
        ("datetime", {}, "2026-02-28T25:00:00Z"),
        ("boolean", {}, "true"),
        ("single_select", {"options": OPTIONS}, "Z"),
        ("multi_select", {"options": OPTIONS, "max_selected": 1}, ["A", "A"]),
        ("multi_select", {"options": OPTIONS}, "A"),
        ("reference", {"target": "vendor"}, "not-a-uuid"),
    ],
)
def test_invalid_values_are_refused_on_value(field_type, validation, value):
    refused(field_type, value, **validation)


def test_a_retired_option_is_refused_for_new_values():
    refused("single_select", "B", "retired_option", options=OPTIONS)
    refused("multi_select", ["A", "B"], "retired_option", options=OPTIONS)


@pytest.mark.parametrize(
    "field_type,rule",
    [
        ("text", {"min_length": 5, "max_length": 2}),
        ("text", {"max_length": 0}),
        ("text", {"min_length": True}),
        ("text", {"nope": 1}),
        ("number", {"decimal_places": 5}),
        ("number", {"decimal_places": 1, "min": "0.25"}),
        ("number", {"min": 1}),
        ("number", {"min": "5", "max": "1"}),
        ("money", {"currency": "XYZ"}),
        ("money", {"currency": 5}),
        ("money", {"currency": "JPY", "min": "0.5"}),
        ("date", {"min": "x"}),
        ("single_select", {}),
        ("single_select", {"options": []}),
        ("single_select", {"options": [{"code": "a b", "label": "x"}]}),
        ("single_select", {"options": [{"code": "A", "label": "x"}, {"code": "A", "label": "y"}]}),
        ("single_select", {"options": [{"code": "A", "label": "x", "extra": 1}]}),
        ("single_select", {"options": OPTIONS, "max_selected": 1}),
        ("multi_select", {"options": OPTIONS, "max_selected": 201}),
        ("reference", {}),
        ("reference", {"target": "master:nope"}),
        ("reference", {"target": "rfq"}),
    ],
)
def test_bad_validation_objects_are_refused(field_type, rule):
    with pytest.raises(ProblemError) as caught:
        check_validation(field_type, rule)
    assert caught.value.errors[0].field.startswith("validation.")


def test_unknown_key_has_its_own_label():
    with pytest.raises(ProblemError) as caught:
        check_validation("date", {"min": "x"})
    assert caught.value.checks == {"problem": "unknown_validation_key"}
    assert caught.value.errors[0].field == "validation.min"


def test_good_validation_objects_normalize_options():
    rule = check_validation(
        "multi_select", {"options": [{"code": "A", "label": " Alpha "}], "max_selected": 1}
    )
    assert rule["options"] == [{"code": "A", "label": "Alpha", "retired": False}]
    check_validation("reference", {"target": "master:department"})
    check_validation("money", {"currency": "KWD", "min": "0.001"})


def test_an_option_code_can_be_retired_or_relabelled_never_dropped():
    before = {"options": OPTIONS}
    check_options_kept(
        before, {"options": [OPTIONS[0] | {"label": "New"}, OPTIONS[1]]}, "single_select"
    )
    with pytest.raises(ProblemError) as caught:
        check_options_kept(before, {"options": [OPTIONS[0]]}, "single_select")
    assert caught.value.checks == {"problem": "option_removed"} and "B" in caught.value.detail
