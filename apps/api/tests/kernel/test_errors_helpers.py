from __future__ import annotations

import pytest

from flo.kernel.errors import ProblemError, expected_version, stale
from flo.modules.vendors import schemas as vendor_schemas


def test_stale_message_and_problem_are_stable() -> None:
    error = stale("vendor")
    assert error.detail == "The vendor changed. Reload it and retry your update."
    assert error.checks == {"problem": "stale_version"}


def test_expected_version_parses_and_rejects() -> None:
    assert expected_version('"7"', "vendor") == 7
    with pytest.raises(ProblemError) as missing:
        expected_version(None, "vendor")
    assert missing.value.checks == {"problem": "if_match_required"}
    with pytest.raises(ProblemError):
        expected_version("x", "vendor")


def test_vendors_schemas_still_reexports_the_helpers() -> None:
    assert vendor_schemas.stale is stale
    assert vendor_schemas.expected_version is expected_version
