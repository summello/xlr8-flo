"""D-22: a new project holds the organization's base currency, and only that."""

import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.projects.schemas import ProjectCreate, ProjectPatch
from flo.modules.projects.service import ProjectService, create_generated_project

from .conftest import body, settings, unit


def svc(db):
    return ProjectService(db.connection, Scope(db.org_a), db.actor_id, settings(db))


def counts(db):
    return [
        db.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        for table in ("project", "audit_log")
    ]


def refused(db, problem, call):
    before = counts(db)
    with pytest.raises(ProblemError) as caught:
        call()
    assert caught.value.checks == {"problem": problem}
    assert counts(db) == before  # nothing written, not even an audit row
    return caught.value


def test_currency_defaults_to_base_and_explicit_base_still_works(project_db):
    db = project_db
    bu = unit(db)
    plain = ProjectCreate(bu_id=bu.id, name="Plain", department_code="D", ledger_account_code="L")
    assert svc(db).create(plain).currency == "USD"
    assert svc(db).create(body(bu)).currency == "USD"


def test_non_base_currency_is_refused_before_anything_is_written(project_db):
    db = project_db
    bu = unit(db)
    mismatch = body(bu).model_copy(update={"currency": "EUR"})
    error = refused(db, "currency_not_base", lambda: svc(db).create(mismatch))
    assert error.code == ErrorCode.VALIDATION_FAILED
    assert [e.field for e in error.errors] == ["currency"]
    assert "USD" in error.detail


def test_unset_base_currency_is_a_409(project_db):
    db = project_db
    bu = unit(db)
    db.connection.execute("UPDATE organization SET base_currency=NULL WHERE id=%s", (db.org_a,))
    error = refused(db, "base_currency_unset", lambda: svc(db).create(body(bu)))
    assert error.code == ErrorCode.CONFLICT


def test_sub_project_under_a_non_base_main_project_is_refused_as_not_base(project_db):
    db = project_db
    bu = unit(db)
    main = svc(db).create(body(bu))
    db.connection.execute("UPDATE project SET currency='EUR' WHERE id=%s", (main.id,))
    child = body(bu, parent_id=main.id).model_copy(update={"currency": "EUR"})
    refused(db, "currency_not_base", lambda: svc(db).create(child))
    # Asking for the base currency passes the base rule and meets the old main-project check.
    same = body(bu, parent_id=main.id).model_copy(update={"currency": None})
    refused(db, "currency_mismatch", lambda: svc(db).create(same))


def test_existing_non_base_project_still_reads_and_patches(project_db):
    db = project_db
    bu = unit(db)
    old = svc(db).create(body(bu))
    db.connection.execute("UPDATE project SET currency='EUR' WHERE id=%s", (old.id,))
    assert svc(db).get(old.id).currency == "EUR"
    patched = svc(db).update(old.id, ProjectPatch(name="Renamed"), "1")
    assert patched.name == "Renamed" and patched.currency == "EUR"


def test_generated_project_request_applies_the_same_rule(project_db):
    db = project_db
    bu = unit(db)

    def generate(currency, parent_id=None):
        return create_generated_project(
            db.connection,
            Scope(db.org_a),
            settings=settings(db),
            actor_id=db.actor_id,
            parent_id=parent_id,
            bu_id=bu.id,
            name="Generated",
            description="d",
            department_code="D",
            ledger_account_code="L",
            currency=currency,
            owner_id=db.actor_id,
            planned_end=None,
            generated_by_requisition_id=None,
            reason="test",
        )

    refused(db, "currency_not_base", lambda: generate("EUR"))
    assert generate("USD").currency == "USD"
    # A generated sub-project follows its main project, base or not, and never mixes currencies.
    main = svc(db).create(body(bu))
    refused(db, "currency_mismatch", lambda: generate("EUR", main.id))
    db.connection.execute("UPDATE project SET currency='EUR' WHERE id=%s", (main.id,))
    assert generate("EUR", main.id).currency == "EUR"
