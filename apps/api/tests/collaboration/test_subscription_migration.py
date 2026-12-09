"""document_subscription: down then up keeps other data, one row per follower, RLS on."""

import pytest
from psycopg.errors import UniqueViolation

from flo.kernel.tenancy.guards import unprotected_tenant_tables
from tests.authz.conftest import ROOT, load_migration
from tests.notifications.conftest import tx

PATH = ROOT / "migrations/20261203_0127_document_subscriptions.py"


def test_down_then_up_preserves_notes_and_identities(collaboration_db):
    db, _, req, _, _ = collaboration_db
    migration = load_migration(PATH, "subscriptions-preserve")
    db[0].execute(
        "INSERT INTO note(id,org_id,document_type,document_id,author_id,body,visibility) "
        "VALUES(gen_random_uuid(),%s,'requisition',%s,%s,'kept','internal')",
        (db[1], req.id, db[3]),
    )
    notes = db[0].execute("SELECT id,body FROM note ORDER BY id").fetchall()
    identities = db[0].execute("SELECT id FROM identity ORDER BY id").fetchall()
    migration.downgrade(db[0])
    assert db[0].execute("SELECT to_regclass('document_subscription')").fetchone() == (None,)
    assert db[0].execute("SELECT id,body FROM note ORDER BY id").fetchall() == notes
    assert db[0].execute("SELECT id FROM identity ORDER BY id").fetchall() == identities
    migration.upgrade(db[0])


def test_duplicate_follow_is_refused(collaboration_db):
    db, _, req, _, _ = collaboration_db
    sql = (
        "INSERT INTO document_subscription(org_id,user_id,document_type,document_id) "
        "VALUES(%s,%s,'requisition',%s)"
    )
    with tx(db):
        db[0].execute(sql, (db[1], db[3], req.id))
    with pytest.raises(UniqueViolation), tx(db):
        db[0].execute(sql, (db[1], db[3], req.id))


def test_rls_gate_fails_when_the_policy_is_removed():
    source = load_migration(PATH, "subscriptions-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(source) == []
    planted = source.replace("CREATE POLICY tenant_isolation ON document_subscription", "-- gone ")
    assert "document_subscription" in unprotected_tenant_tables(planted)
