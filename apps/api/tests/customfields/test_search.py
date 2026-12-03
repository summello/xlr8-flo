"""Search projection, `find_documents` and index use (E16-S02: CUS-009, D-12)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from psycopg import sql

from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import FieldFilter
from flo.modules.customfields.search import search_query

from .values_db import Db
from .values_db import db as db

OPTIONS = [{"code": "A", "label": "Alpha"}, {"code": "B", "label": "Beta"}]
REF = "0f8fad5b-d9cb-469f-a165-70867728950e"


def refused(call, problem, field=None):
    with pytest.raises(ProblemError) as caught:
        call()
    assert caught.value.checks["problem"] == problem, caught.value.detail
    if field:
        assert caught.value.errors[0].field == field


def projection(db: Db, field_id):
    return db.rows(
        "SELECT value_norm, value_num, value_ccy, value_date FROM custom_field_search"
        " WHERE field_id = %s",
        (field_id,),
    )


def test_each_projected_type_fills_its_column(db):
    cases = {
        "t": ("text", {}, "ＡｂＣ", ("abc", None, None, None)),
        "s": ("single_select", {"options": OPTIONS}, "A", ("a", None, None, None)),
        "b": ("boolean", {}, True, ("true", None, None, None)),
        "n": ("number", {"decimal_places": 1}, "12.5", (None, Decimal("12.5"), None, None)),
        "m": (
            "money",
            {"currency": "USD"},
            {"amount": "3.10", "currency": "USD"},
            (None, Decimal("3.10"), "USD", None),
        ),
        "d": ("date", {}, "2026-02-28", (None, None, None, date(2026, 2, 28))),
        "dt": (
            "datetime",
            {},
            "1970-01-01T01:00:00.000007+01:00",
            (None, Decimal(7), None, None),
        ),
    }
    ids = {
        key: db.define(key, kind, validation=rule, searchable=True).id
        for key, (kind, rule, _, _) in cases.items()
    }
    ms = db.define("ms", "multi_select", validation={"options": OPTIONS}, searchable=True)
    document = uuid4()
    db.set(document, {key: case[2] for key, case in cases.items()} | {"ms": ["A"]})
    for key, case in cases.items():
        assert projection(db, ids[key]) == [case[3]], key
    assert projection(db, ms.id) == []
    db.set(document, {"n": "13.5", "t": None})
    assert projection(db, ids["n"]) == [(None, Decimal("13.5"), None, None)]
    assert projection(db, ids["t"]) == []


def test_a_reference_is_projected_canonically(db):
    from .test_values import vendor

    target = vendor(db)
    field = db.define("r", "reference", validation={"target": "vendor"}, searchable=True)
    document = uuid4()
    db.set(document, {"r": str(target).upper()})
    assert projection(db, field.id) == [(str(target), None, None, None)]
    assert db.find({"key": "r", "eq": str(target).upper()}) == {document}


def test_searchable_lifecycle(db):
    field = db.define("n", "number")
    one, two = uuid4(), uuid4()
    db.set(one, {"n": "1"})
    db.set(two, {"n": "2"})
    search = lambda: db.find({"key": "n", "gte": "0"})  # noqa: E731
    db.patch(field.id, searchable=True)
    assert search() == {one, two}
    stored = db.rows("SELECT * FROM custom_field_value ORDER BY document_id")
    db.patch(field.id, searchable=False)
    assert projection(db, field.id) == []
    assert db.rows("SELECT * FROM custom_field_value ORDER BY document_id") == stored
    assert db.count(field.id) == 2
    refused(search, "not_searchable", "filters.n")
    db.patch(field.id, searchable=True)
    assert search() == {one, two}
    db.retire(field.id)
    assert len(projection(db, field.id)) == 2
    assert search() == {one, two}


def test_definition_rules(db):
    refused(
        lambda: db.define("long", searchable=True, validation={"max_length": 601}),
        "searchable_text_too_long",
        "searchable",
    )
    text = db.define("ok", searchable=True, validation={"max_length": 600})
    refused(
        lambda: db.patch(text.id, validation={"max_length": 601}),
        "searchable_text_too_long",
        "searchable",
    )
    refused(
        lambda: db.define("m", "money", searchable=True),
        "searchable_money_needs_currency",
        "searchable",
    )
    money = db.define("mm", "money", searchable=True, validation={"currency": "USD"})
    refused(
        lambda: db.patch(money.id, validation={}),
        "searchable_money_needs_currency",
        "searchable",
    )


def test_find_documents_matches_by_type(db):
    db.define("t", searchable=True)
    db.define("n", "number", validation={"decimal_places": 2}, searchable=True)
    m = db.define("m", "money", searchable=True, validation={"currency": "EUR"})
    db.define("b", "boolean", searchable=True)
    db.define("d", "date", searchable=True)
    db.define("dt", "datetime", searchable=True)
    s = db.define("s", "single_select", validation={"options": OPTIONS}, searchable=True)
    db.define("ms", "multi_select", validation={"options": OPTIONS}, searchable=True)
    db.define("plain")
    one, two = uuid4(), uuid4()
    db.set(
        one,
        {
            "t": "abcde",
            "n": "12.5",
            "m": {"amount": "10", "currency": "EUR"},
            "b": True,
            "d": "2026-01-10",
            "dt": "2026-01-01T12:00:00+02:00",
            "s": "A",
            "ms": ["A", "B"],
        },
    )
    db.set(
        two,
        {
            "t": "500",
            "n": "100",
            "m": {"amount": "20", "currency": "EUR"},
            "b": False,
            "d": "2026-02-10",
            "dt": "2026-01-01T11:00:00Z",
            "ms": ["B"],
        },
    )
    money = lambda amount, ccy="EUR": {"amount": amount, "currency": ccy}  # noqa: E731
    for wanted, expected in (
        ({"key": "t", "eq": "ABCDE"}, {one}),
        ({"key": "t", "eq": "ＡＢＣＤＥ"}, {one}),
        ({"key": "t", "prefix": "Ab"}, {one}),
        ({"key": "t", "prefix": "a_"}, set()),
        ({"key": "t", "prefix": "50%"}, set()),
        ({"key": "t", "contains": "BCD"}, {one}),
        ({"key": "n", "eq": "12.50"}, {one}),
        ({"key": "n", "gte": "13"}, {two}),
        ({"key": "n", "gte": "12.5", "lte": "99"}, {one}),
        ({"key": "m", "lte": money("10")}, {one}),
        ({"key": "m", "gte": money("11")}, {two}),
        ({"key": "m", "gte": money("0", "USD")}, set()),
        ({"key": "b", "eq": False}, {two}),
        ({"key": "d", "eq": "2026-01-10"}, {one}),
        ({"key": "d", "gte": "2026-02-01"}, {two}),
        ({"key": "dt", "lte": "2026-01-01T10:00:00Z"}, {one}),
        ({"key": "dt", "gte": "2026-01-01T12:30:00+02:00"}, {two}),
        ({"key": "s", "eq": "a"}, {one}),
        ({"key": "ms", "eq": "A"}, {one}),
        ({"key": "ms", "eq": "B"}, {one, two}),
    ):
        assert db.find(wanted) == expected, wanted
    assert db.find({"key": "ms", "eq": "B"}, {"key": "n", "gte": "50"}) == {two}
    assert db.find({"key": "n", "gte": "0"}, {"key": "n", "lte": "20"}) == {one}
    db.patch(
        s.id,
        validation={"options": [{"code": "A", "label": "Alpha", "retired": True}, OPTIONS[1]]},
    )
    assert db.find({"key": "s", "eq": "A"}) == {one}
    db.patch(m.id, searchable=False, validation={"currency": "USD"})
    db.patch(m.id, searchable=True)
    assert db.find({"key": "m", "eq": money("10")}) == {one}  # never reinterpreted

    refused(lambda: db.find({"key": "plain", "eq": "x"}), "not_searchable", "filters.plain")
    refused(lambda: db.find({"key": "nope", "eq": "x"}), "not_searchable", "filters.nope")
    refused(db.find, "invalid_filter")
    for wanted in (
        {"key": "t"},
        {"key": "t", "contains": "ab"},
        {"key": "t", "gte": "a"},
        {"key": "t", "prefix": ""},
        {"key": "t", "eq": "a\x00"},
        {"key": "t", "prefix": "a", "contains": "abc"},
        {"key": "n", "prefix": "1"},
        {"key": "n", "eq": "1", "gte": "0"},
        {"key": "n", "eq": 12},
        {"key": "n", "eq": "1e3"},
        {"key": "m", "eq": "10"},
        {"key": "m", "eq": money("1", "XYZ")},
        {"key": "b", "eq": "true"},
        {"key": "d", "eq": "20260110"},
        {"key": "d", "eq": "2026-02-30"},
        {"key": "dt", "eq": "2026-01-01T10:00:00"},
        {"key": "ms", "gte": "A"},
    ):
        refused(lambda wanted=wanted: db.find(wanted), "invalid_filter", f"filters.{wanted['key']}")


def test_find_documents_never_crosses_tenants(db):
    db.define("t", searchable=True)
    db.define("t", searchable=True, org=db.org_b)
    mine, theirs = uuid4(), uuid4()
    db.set(mine, {"t": "same"})
    db.set(theirs, {"t": "same"}, org=db.org_b)
    assert db.find({"key": "t", "eq": "same"}) == {mine}
    assert db.find({"key": "t", "eq": "same"}, org=db.org_b) == {theirs}


def plan(db: Db, wanted: dict) -> str:
    with tenant_transaction(db.connection, db.scope()):
        statement, params = search_query(
            db.connection, db.scope(), "project", [FieldFilter.model_validate(wanted)]
        )
        db.connection.execute("SET LOCAL enable_seqscan = off")
        rows = db.connection.execute(sql.SQL("EXPLAIN ") + statement, params).fetchall()
    return "\n".join(str(row[0]) for row in rows)


def test_every_search_shape_uses_its_index(db):
    assert db.rows("SELECT datcollate FROM pg_database WHERE datname = current_database()") != [
        ("C",)
    ]
    ids = {
        "t": db.define("t", searchable=True).id,
        "n": db.define("n", "number", searchable=True).id,
        "d": db.define("d", "date", searchable=True).id,
    }
    db.define("ms", "multi_select", validation={"options": OPTIONS}, searchable=True)
    with tenant_transaction(db.connection, db.scope()):
        db.connection.execute(
            "INSERT INTO custom_field_value (org_id, document_type, document_id, fields) "
            "SELECT %s, 'project', gen_random_uuid(), jsonb_build_object('ms', "
            "jsonb_build_array(CASE WHEN i %% 5000 = 0 THEN 'B' ELSE 'A' END)) "
            "FROM generate_series(1, 30000) i",
            (db.org,),
        )
        for key, column, expression in (
            ("t", "value_norm", "md5(document_id::text)"),
            ("n", "value_num", "('x' || substr(md5(document_id::text), 1, 6))::bit(24)::int"),
            ("d", "value_date", "date '2000-01-01' + (random() * 9000)::int"),
        ):
            db.connection.execute(
                f"INSERT INTO custom_field_search (org_id, field_id, document_type, document_id,"  # noqa: S608
                f" line_no, {column}) SELECT org_id, %s, document_type, document_id, line_no,"
                f" {expression.replace('%', '%%')} FROM custom_field_value",
                (ids[key],),
            )
    db.connection.execute("ANALYZE custom_field_value")
    db.connection.execute("ANALYZE custom_field_search")
    for wanted, index in (
        ({"key": "t", "prefix": "abcd"}, "custom_field_search_norm"),
        ({"key": "t", "contains": "abcdef"}, "custom_field_search_trgm"),
        ({"key": "n", "gte": "100", "lte": "2000"}, "custom_field_search_num"),
        ({"key": "d", "gte": "2001-01-01", "lte": "2001-01-05"}, "custom_field_search_date"),
        ({"key": "ms", "eq": "B"}, "custom_field_value_fields"),
    ):
        explained = plan(db, wanted)
        assert index in explained, f"{wanted}\n{explained}"
        if "prefix" in wanted:  # only text_pattern_ops gives LIKE an index range on this collation
            assert "~>=~" in explained, explained
