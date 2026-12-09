"""E15-S03: the row predicate every reporting aggregate carries."""

from uuid import UUID

import pytest

from flo.kernel.authz import GrantedScopes, granted_params, granted_rows


def test_predicate_for_a_column_reference():
    assert granted_rows("p.id") == ("(%(granted_all)s OR p.id = ANY(%(granted_projects)s::uuid[]))")
    assert "project_id = ANY" in granted_rows("project_id")


@pytest.mark.parametrize("column", ["p.id; DROP", "p.id OR true", "", "p.id\n"])
def test_anything_but_a_column_reference_is_refused(column):
    with pytest.raises(ValueError):
        granted_rows(column)


def test_params_carry_the_grant_and_nothing_else():
    user, one = UUID(int=1), UUID(int=2)
    assert granted_params(GrantedScopes(user, False, frozenset({user}), frozenset({one}))) == {
        "granted_all": False,
        "granted_projects": [one],
    }
