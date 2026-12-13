"""E18-S02 migration: up, down, up with the other outbox scopes preserved."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation

from tests.identity.test_reset import MIGRATION_DIRECTORY, _load_migration
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.signup_support import count, rows
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import create

COLUMNS = "id, org_id, identity_id, expires_at, idempotency_key"


def test_down_and_up_preserve_tenant_and_identity_rows(bootstrap_db):
    conn: psycopg.Connection = bootstrap_db
    [path] = MIGRATION_DIRECTORY.glob("*_self_serve_signup.py")
    migration = _load_migration(path, "signup_migration")
    org = create(conn)
    identity = conn.execute("SELECT id FROM identity").fetchone()[0]
    now = datetime.now(UTC)
    insert = (
        "INSERT INTO outbox (id, org_id, identity_id, signup_id, topic, payload, "
        "idempotency_key, correlation_id, expires_at) "
        "VALUES (%s, %s, %s, %s, 'email', '{}', %s, 'c', %s)"
    )
    conn.execute(insert, (uuid4(), org.org_id, None, None, "tenant", None))
    conn.execute(insert, (uuid4(), None, identity, None, "identity", now + timedelta(days=1)))
    before = rows(conn, f"SELECT {COLUMNS} FROM outbox ORDER BY idempotency_key")

    request = uuid4()
    conn.execute(
        "INSERT INTO signup_request (id, email, full_name, company, password_hash, token_hash, "
        "terms_version, accepted_at, created_at, last_sent_at, expires_at) "
        "VALUES (%s, 'a@acme.example', 'A', 'C', 'h', repeat('a', 64), 'v', %s, %s, %s, %s)",
        (request, now, now, now, now + timedelta(days=1)),
    )
    # a signup row has exactly one scope and must expire
    for org_id, signup_id, expires in (
        (org.org_id, request, None),
        (None, request, None),
        (None, None, None),
    ):
        with pytest.raises(CheckViolation):
            conn.execute(insert, (uuid4(), org_id, None, signup_id, "bad", expires))
    conn.execute(insert, (uuid4(), None, None, request, "signup", now + timedelta(days=1)))

    migration.downgrade(conn)
    assert conn.execute("SELECT to_regclass('signup_request')").fetchone() == (None,)
    assert rows(conn, f"SELECT {COLUMNS} FROM outbox ORDER BY idempotency_key") == before
    migration.upgrade(conn)
    assert rows(conn, f"SELECT {COLUMNS} FROM outbox ORDER BY idempotency_key") == before
    assert count(conn, "signup_request") == 0
