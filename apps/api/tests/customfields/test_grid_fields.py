"""E16-S12: the grid-eligible subset that list grids read and filter through."""

from uuid import uuid4

import pytest

from flo.kernel.errors import ProblemError
from flo.modules.customfields.schemas import FieldFilter
from flo.modules.customfields.service import filter_documents, grid_values

from .values_db import Db
from .values_db import db as db


def test_values_are_header_lines_of_eligible_keys(db: Db):
    db.define("shown", searchable=True)
    db.define("hidden", sensitive=True)
    document, empty = uuid4(), uuid4()
    db.set(document, {"shown": "x", "hidden": "y"})
    assert grid_values(db.connection, db.scope(), "project", [document, empty]) == {
        document: {"shown": "x"},
        empty: {},
    }
    assert grid_values(db.connection, db.scope(), "project", []) == {}
    assert grid_values(db.connection, db.scope(db.org_b), "project", [document]) == {document: {}}


def test_a_field_retired_after_a_value_was_stored_leaves_the_grid(db: Db):
    field = db.define("old", searchable=True)
    document = uuid4()
    db.set(document, {"old": "x"})
    wanted = [FieldFilter(key="old", eq="x")]
    assert filter_documents(db.connection, db.scope(), "project", wanted) == [document]
    db.retire(field.id)
    assert grid_values(db.connection, db.scope(), "project", [document]) == {document: {}}
    with pytest.raises(ProblemError) as caught:
        filter_documents(db.connection, db.scope(), "project", wanted)
    assert caught.value.checks == {"problem": "not_filterable"}
