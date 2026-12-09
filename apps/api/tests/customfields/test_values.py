"""Custom field values: validation, closed keys, counter, audit and concurrency (E16-S02)."""

from datetime import date
from uuid import uuid4

import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import FieldDefinitionPatch
from flo.modules.org.schemas import MasterCreate
from flo.modules.org.service import OrgService
from flo.modules.vendors.schemas import VendorCreate
from flo.modules.vendors.service import VendorService
from tests.org.test_bootstrap import settings

from .values_db import Db, Worker, other
from .values_db import db as db

OPTIONS = [{"code": "A", "label": "Alpha"}, {"code": "B", "label": "Beta"}]


def refused(problem, field=None, code=ErrorCode.VALIDATION_FAILED):
    class Check:
        def __enter__(self):
            self.raises = pytest.raises(ProblemError)
            self.info = self.raises.__enter__()

        def __exit__(self, *exc):
            handled = self.raises.__exit__(*exc)
            error = self.info.value
            assert (error.code, error.checks["problem"]) == (code, problem), error.detail
            if field:
                assert error.errors[0].field == f"custom_fields.{field}"
            return handled

    return Check()


def vendor(db: Db, org=None):
    actor = db.actor_b if org == db.org_b else db.actor
    return (
        VendorService(db.connection, db.scope(org), actor, settings(db.connection))
        .create(VendorCreate(trading_name="V", legal_name="V", availability="global"))
        .id
    )


def project(db: Db, org=None):
    org = org or db.org
    actor = db.actor_b if org == db.org_b else db.actor
    unit, id = uuid4(), uuid4()
    with tenant_transaction(db.connection, db.scope(org)):
        db.connection.execute("SET LOCAL session_replication_role = replica")
        db.connection.execute(
            "INSERT INTO project(id,org_id,bu_id,number,name,owner_id,department_code,"
            "ledger_account_code,currency,created_by) VALUES (%s,%s,%s,%s,'P',%s,'D','L','USD',%s)",
            (id, org, unit, f"PRJ-{id.hex[:8]}", actor, actor),
        )
    return id


def master(db: Db, org=None):
    org = org or db.org
    actor = db.actor_b if org == db.org_b else db.actor
    return (
        OrgService(db.connection, db.scope(org), actor)
        .create_master(
            "department",
            MasterCreate(code=uuid4().hex[:6], name="D", effective_from=date(2000, 1, 1)),
        )
        .id
    )


def test_every_type_round_trips_byte_identical(db):
    cases = {
        "t": ("text", {}, "Ünï ABC"),
        "n": ("number", {"decimal_places": 2}, "12.50"),
        "m": ("money", {"currency": "USD"}, {"amount": "1.50", "currency": "USD"}),
        "d": ("date", {}, "2026-02-28"),
        "dt": ("datetime", {}, "2026-02-28t10:00:00.5z"),
        "b": ("boolean", {}, False),
        "s": ("single_select", {"options": OPTIONS}, "A"),
        "ms": ("multi_select", {"options": OPTIONS}, ["B", "A"]),
        "r": ("reference", {"target": "vendor"}, str(vendor(db)).upper()),
    }
    for key, (field_type, rule, _) in cases.items():
        db.define(key, field_type, validation=rule, searchable=field_type != "datetime")
    db.patch(
        db.rows("SELECT id FROM custom_field_definition WHERE key = 'dt'")[0][0], searchable=True
    )
    document, values = uuid4(), {key: case[2] for key, case in cases.items()}
    assert db.set(document, values) == values
    assert db.get(document) == values


def test_money_without_a_fixed_currency_takes_the_documents_currency(db):
    db.define("price", "money", document_type="requisition")
    db.define("price", "money", document_type="vendor")
    document = uuid4()

    def write(amount, currency, **changes):
        value = {"price": {"amount": amount, "currency": currency}}
        arguments = {"document_type": "requisition", "document_currency": "JPY"} | changes
        return db.set(document, value, **arguments)

    assert write("10", "JPY") == {"price": {"amount": "10", "currency": "JPY"}}
    with refused("invalid_decimal", "price"):
        write("10.5", "JPY")
    with refused("currency_mismatch", "price"):
        write("10", "USD")
    with refused("currency_required", "price"):
        write("10", "USD", document_type="vendor", document_currency=None)


@pytest.mark.parametrize("target", ["vendor", "project", "master:department"])
def test_a_reference_must_exist_in_this_organization(db, target):
    make = {"vendor": vendor, "project": project, "master:department": master}[target]
    db.define("ref", "reference", validation={"target": target})
    mine, theirs = make(db), make(db, db.org_b)
    assert db.set(uuid4(), {"ref": str(mine)}) == {"ref": str(mine)}
    for missing in (uuid4(), theirs):
        with refused("unknown_reference", "ref"):
            db.set(uuid4(), {"ref": str(missing)})


@pytest.mark.parametrize("closed", ["retired", "expired"])
def test_a_closed_key_is_kept_searchable_and_never_changed(db, closed):
    old = db.define("old", searchable=True, effective_to="2026-12-31")
    db.define("new")
    document = uuid4()
    db.set(document, {"old": "keep"})
    on = date(2026, 6, 1)
    if closed == "retired":
        db.retire(old.id)
    else:
        on = date(2027, 1, 1)
    for value in ("changed", None):
        with refused("field_closed", "old"):
            db.set(document, {"old": value}, on=on)
    assert db.set(document, {"new": "x"}, on=on) == {"old": "keep", "new": "x"}
    assert db.get(document) == {"old": "keep", "new": "x"}
    assert db.find({"key": "old", "eq": "keep"}) == {document}
    assert db.count(old.id) == 1


def test_unknown_key_and_invalid_values_name_the_key_never_the_value(db):
    db.define("s", "single_select", validation={"options": OPTIONS})
    db.define("t")
    with refused("unknown_field", "nope"):
        db.set(uuid4(), {"nope": "x"})
    for key, value, problem in (
        ("s", "SECRETCODE", "unknown_option"),
        ("t", "SECRET\x00CODE", "text"),
    ):
        with pytest.raises(ProblemError) as caught:
            db.set(uuid4(), {key: value})
        assert caught.value.checks["problem"] == problem
        assert caught.value.errors[0].field == f"custom_fields.{key}"
        assert "SECRET" not in (caught.value.detail or "") + caught.value.errors[0].message


def test_defaults_and_required(db):
    default = db.define("d", default_value="dflt")
    must = db.define("must", required=True)
    with refused("required", "must"):
        db.set(uuid4(), {}, creating=True)
    assert db.count(default.id) == 0
    assert db.set(uuid4(), {"must": "x"}, creating=True) == {"must": "x", "d": "dflt"}
    assert (db.count(default.id), db.count(must.id)) == (1, 1)
    old = uuid4()  # written before `must` was required of it
    assert db.set(old, {"d": "y"}) == {"d": "y"}
    with refused("required", "must"):
        db.set(old, {"must": None})


def test_frozen_documents_refuse_every_write(db):
    field = db.define("t", searchable=True)
    document = uuid4()
    db.set(document, {"t": "x"})
    with refused("document_frozen", code=ErrorCode.CONFLICT):
        db.set(document, {"t": "y"}, frozen=True)
    with refused("document_frozen", code=ErrorCode.CONFLICT):
        db.set(uuid4(), {"t": "y"}, frozen=True)
    assert db.get(document) == {"t": "x"}
    assert db.count(field.id) == 1
    assert db.rows("SELECT count(*) FROM custom_field_value") == [(1,)]


def test_a_caller_bug_is_a_value_error(db):
    for document_type, line_no in (("invoice", 0), ("project", 1), ("purchase_order_line", 0)):
        with pytest.raises(ValueError):
            db.set(uuid4(), {}, document_type=document_type, line_no=line_no)


def state(db: Db):
    return (
        db.rows("SELECT * FROM custom_field_value ORDER BY document_id"),
        db.rows("SELECT * FROM custom_field_search ORDER BY document_id, field_id"),
        db.rows("SELECT id, values_count FROM custom_field_definition ORDER BY id"),
        db.rows("SELECT count(*) FROM audit_log"),
    )


def test_one_invalid_key_leaves_everything_as_it_was(db):
    db.define("a", searchable=True)
    db.define("b", "number", searchable=True)
    document = uuid4()
    db.set(document, {"a": "x"})
    before = state(db)
    with refused("invalid_decimal", "b"):
        db.set(document, {"a": "changed", "b": "oops"})
    with refused("invalid_decimal", "b"):
        db.set(uuid4(), {"a": "new", "b": "oops"})
    assert state(db) == before


def test_audit_names_changed_keys_only_and_a_no_op_writes_nothing(db):
    db.define("a")
    db.define("b")
    document = uuid4()
    query = "SELECT before, after FROM audit_log WHERE action = 'custom_field.values_set'"
    db.set(document, {"b": "DistinctiveValue", "a": "OtherValue"})
    assert db.rows(query) == [(None, {"changed": ["a", "b"], "line_no": 0})]
    assert "DistinctiveValue" not in str(db.rows(query))
    xmin = db.rows("SELECT xmin::text FROM custom_field_value")
    db.set(document, {"a": "OtherValue"})
    assert len(db.rows(query)) == 1
    assert db.rows("SELECT xmin::text FROM custom_field_value") == xmin


def test_values_count_follows_presence_per_document_type(db):
    mine = db.define("a")
    theirs = db.define("a", document_type="vendor")
    documents = [uuid4() for _ in range(3)]

    def holds(expected):
        counted = db.rows(
            "SELECT count(*) FROM custom_field_value WHERE document_type = 'project'"
            " AND fields ? 'a'"
        )[0][0]
        assert db.count(mine.id) == counted == expected

    for document in documents:
        db.set(document, {"a": "x"})
    holds(3)
    db.set(documents[0], {"a": "y"})
    holds(3)
    db.set(documents[0], {"a": None})
    holds(2)
    db.set(uuid4(), {"a": "x"}, document_type="vendor")
    holds(2)
    assert db.count(theirs.id) == 1
    assert db.service().get(mine.id).version == mine.version
    patch = FieldDefinitionPatch.model_validate({"label": "Renamed"})
    db.service().update(mine.id, patch, f'"{mine.version}"')  # counting kept the version


def test_another_tenants_document_reads_empty(db):
    db.define("a")
    document = uuid4()
    db.set(document, {"a": "x"})
    assert db.get(document, org=db.org_b) == {}


def test_two_first_writes_to_one_document_keep_both_keys(db):
    db.define("a")
    db.define("b")
    document = uuid4()
    with other(db) as first, first.transaction():
        db.set(document, {"a": "1"}, connection=first)
        second = Worker(db, lambda c: db.set(document, {"b": "2"}, connection=c))
        second.start()
        second.join(1)
    second.finish()
    assert db.get(document) == {"a": "1", "b": "2"}


def test_a_writer_holds_the_value_row_from_read_to_commit(db):
    """The first writer is paused between reading the row and updating it."""
    a = db.define("a")
    db.define("b")
    db.define("c")
    document = uuid4()
    db.set(document, {"c": "0"})
    first = Worker(db, lambda c: db.set(document, {"a": "1"}, connection=c))
    second = Worker(db, lambda c: db.set(document, {"b": "2"}, connection=c))
    with other(db) as holder, holder.transaction():
        holder.execute("SELECT 1 FROM custom_field_definition WHERE id = %s FOR UPDATE", (a.id,))
        first.start()
        first.join(1)
        second.start()
        second.join(1)
    first.finish()
    second.finish()
    assert db.get(document) == {"a": "1", "b": "2", "c": "0"}


def test_concurrent_writers_of_one_field_count_both(db):
    a = db.define("a")
    one, two = uuid4(), uuid4()
    with other(db) as first, first.transaction():
        db.set(one, {"a": "1"}, connection=first)
        second = Worker(db, lambda c: db.set(two, {"a": "2"}, connection=c))
        second.start()
        second.join(1)
        assert second.is_alive()
    second.finish()
    assert db.count(a.id) == 2
    assert db.rows("SELECT count(*) FROM custom_field_value WHERE fields ? 'a'") == [(2,)]


@pytest.mark.parametrize("seeded", [False, True], ids=["new-value", "changed-value"])
def test_a_searchable_flip_waits_for_a_running_write(db, seeded):
    # `changed-value` moves no counter, so only the definition lock makes the PATCH wait.
    n = db.define("n", "number")
    document = uuid4()
    if seeded:
        db.set(document, {"n": "1"})
    with other(db) as first, first.transaction():
        db.set(document, {"n": "2"}, connection=first)
        flip = Worker(db, lambda c: db.patch(n.id, connection=c, searchable=True))
        flip.start()
        flip.join(1)
        assert flip.is_alive()
    flip.finish()
    assert db.find({"key": "n", "eq": "2"}) == {document}
