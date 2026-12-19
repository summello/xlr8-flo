from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation

from flo.kernel.tenancy.guards import unprotected_tenant_tables
from tests.authz.conftest import ROOT, load_migration
from tests.notifications.conftest import bootstrap_db as bootstrap_db
from tests.notifications.conftest import empty_database as empty_database
from tests.notifications.conftest import header_db as header_db
from tests.notifications.conftest import member, tx

PATH = ROOT / "migrations/20261209_0135_feedback.py"


def insert(db, user, route="/p", correlation_id=None, message="m"):
    with tx(db):
        db[0].execute(
            "INSERT INTO feedback(id,org_id,identity_id,route,correlation_id,message)"
            " VALUES (%s,%s,%s,%s,%s,%s)",
            (uuid4(), db[1], user, route, correlation_id, message),
        )


def test_down_then_up_preserves_everything_else(header_db):
    migration = load_migration(PATH, "feedback-preserve")
    user = member(header_db, "a@example.test")
    before = header_db[0].execute("SELECT * FROM identity ORDER BY id").fetchall()
    insert(header_db, user)
    migration.downgrade(header_db[0])
    assert header_db[0].execute("SELECT to_regclass('feedback')").fetchone() == (None,)
    assert header_db[0].execute("SELECT * FROM identity ORDER BY id").fetchall() == before
    migration.upgrade(header_db[0])
    with tx(header_db):
        assert header_db[0].execute("SELECT count(*) FROM feedback").fetchone() == (0,)


def test_constraints_refuse_a_query_string_route_and_a_bad_correlation_id(header_db):
    user = member(header_db, "a@example.test")
    insert(header_db, user)
    for kwargs in ({"route": "x"}, {"route": ""}, {"correlation_id": "a b"}, {"message": ""}):
        with pytest.raises(CheckViolation):
            insert(header_db, user, **kwargs)


def test_rls_gate_passes_and_fails_when_the_policy_is_removed():
    source = load_migration(PATH, "feedback-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(source) == []
    planted = source.replace("CREATE POLICY tenant_isolation ON feedback", "-- removed ")
    assert "feedback" in unprotected_tenant_tables(planted)
