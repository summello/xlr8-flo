"""E16-S06: an import cell becomes the typed value check_value expects."""

import pytest

from flo.modules.customfields.validation import cell_value


class Field:
    def __init__(self, field_type, validation=None):
        self.field_type = field_type
        self.validation = validation or {}


@pytest.mark.parametrize(
    ("field", "cell", "currency", "expected"),
    [
        (Field("text"), "  hi ", None, "hi"),
        (Field("number"), " 1.50", None, "1.50"),
        (Field("date"), "2026-12-01", None, "2026-12-01"),
        (Field("boolean"), "true", None, True),
        (Field("boolean"), " FALSE ", None, False),
        (Field("boolean"), "yes", None, "yes"),
        (Field("multi_select"), "A; B", None, ["A", "B"]),
        (Field("multi_select"), " ;A;; B ;", None, ["A", "B"]),
        (Field("multi_select"), "", None, []),
        (Field("single_select"), " A ", None, "A"),
        (Field("money"), "1250.00", "EUR", {"amount": "1250.00", "currency": "EUR"}),
        (Field("money", {"currency": "GBP"}), "5", "EUR", {"amount": "5", "currency": "GBP"}),
        (Field("money"), "5", None, {"amount": "5", "currency": ""}),
    ],
)
def test_cell_value(field, cell, currency, expected):
    assert cell_value(field, cell, currency) == expected
