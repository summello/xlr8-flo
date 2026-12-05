from uuid import uuid4

import pytest
from psycopg.errors import CheckViolation, UniqueViolation

from flo.kernel.tenancy.guards import unprotected_tenant_tables
from tests.authz.conftest import ROOT, load_migration
from tests.notifications.conftest import (
    member,
    tx,
)

PATH = ROOT / "migrations/20261108_0092_notifications.py"


def insert(db, user, key="k", link="/x"):
    with tx(db):
        db[0].execute(
            "INSERT INTO notification"
            "(org_id,id,recipient_id,event,link,idempotency_key,in_app,email)"
            " VALUES (%s,%s,%s,'approval.outcome',%s,%s,true,false)",
            (db[1], uuid4(), user, link, key),
        )


def test_down_then_up_preserves_everything_else(header_db):
    migration = load_migration(PATH, "notifications-preserve")
    assert migration.down_revision == "20261108_0091"
    user = member(header_db, "a@example.test")
    insert(header_db, user)
    before = header_db[0].execute("SELECT * FROM identity ORDER BY id").fetchall()
    migration.downgrade(header_db[0])
    assert header_db[0].execute("SELECT to_regclass('notification')").fetchone() == (None,)
    assert header_db[0].execute("SELECT * FROM identity ORDER BY id").fetchall() == before
    migration.upgrade(header_db[0])
    with tx(header_db):
        assert header_db[0].execute("SELECT count(*) FROM notification").fetchone() == (0,)


def test_constraints_refuse_a_duplicate_key_and_an_off_site_link(header_db):
    user = member(header_db, "a@example.test")
    insert(header_db, user)
    with pytest.raises(UniqueViolation):
        insert(header_db, user)
    for link in ("https://x", "//x", "x"):
        with pytest.raises(CheckViolation):
            insert(header_db, user, key=link, link=link)


def test_rls_gate_passes_and_fails_when_a_policy_is_removed():
    source = load_migration(PATH, "notifications-rls").UPGRADE_SQL
    assert unprotected_tenant_tables(source) == []
    for table in ("notification", "notification_preference"):
        planted = source.replace(f"CREATE POLICY tenant_isolation ON {table}", "-- removed ")
        assert table in unprotected_tenant_tables(planted)
