"""Structural guards of the search module (E17-S01)."""

import re
from pathlib import Path
from uuid import uuid4

from flo.kernel.authz import GrantedScopes
from flo.kernel.tenancy.context import Scope
from flo.modules.search.schemas import SearchGrants, SearchGroup, SearchHit, SearchResult
from flo.modules.search.service import SearchService
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import project

MODULE = Path(__file__).resolve().parents[2] / "src/flo/modules/search"
IMPORTS = re.compile(r"^\s*from [\w.]+ import\b", re.MULTILINE)


def offenders(pattern):
    files = sorted(MODULE.rglob("*.py"))
    assert files
    return [f.name for f in files if re.search(pattern, IMPORTS.sub("", f.read_text()), re.I)]


def test_search_owns_no_sql():
    # Python's own `from x import` lines are removed first; any other FROM is a query.
    assert offenders(r"\bSELECT\b|execute\(|\bFROM |tenant_transaction") == []


def test_search_reads_no_field_guarded_source():
    assert offenders(r"sensitive|tax_id|bank|custom_field|read_values|export_values") == []


def test_hit_fields_are_fixed():
    assert set(SearchHit.model_fields) == {"id", "number", "label", "status"}
    assert set(SearchGroup.model_fields) == {"type", "hits", "more"}
    assert set(SearchResult.model_fields) == {"q", "groups"}


def test_projects_are_never_unscoped(header_db):
    db = header_db
    row = project(db)
    user = uuid4()
    none = GrantedScopes(user, False, frozenset(), frozenset())
    result = SearchService(db[0], Scope(db[1]), user).search(
        row.number, 5, SearchGrants(none, none, none, none, none)
    )
    assert result.groups[0].type == "project" and result.groups[0].hits == []
