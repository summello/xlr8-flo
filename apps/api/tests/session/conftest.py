from __future__ import annotations

import importlib.util
import os
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import cast
from uuid import uuid4

import psycopg
import pytest

from flo.kernel.identity import IdentityId
from flo.kernel.session.store import SessionConnection

ROOT = Path(__file__).resolve().parents[4]
IDENTITY_MIGRATION = ROOT / "migrations" / "20260824_0002_identity.py"
SESSION_MIGRATION = ROOT / "migrations" / "20260825_0004_session.py"
MFA_MIGRATION = ROOT / "migrations" / "20260825_0011_mfa.py"
ACCESS_MIGRATION = ROOT / "migrations" / "20260825_0012_effective_access.py"


def load_migration(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


@dataclass(frozen=True, slots=True)
class SessionDatabase:
    connection: psycopg.Connection[tuple[object, ...]]
    session_connection: SessionConnection
    identity_id: IdentityId
    migration: ModuleType


@pytest.fixture
def session_database() -> Iterator[SessionDatabase]:
    configured_url = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    database_url = configured_url or "postgresql://flo:flo-local@127.0.0.1:5432/flo_test"
    database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        connection = psycopg.connect(database_url, autocommit=True)
    except psycopg.Error as exc:
        if configured_url:
            pytest.fail(f"configured Postgres is unavailable: {type(exc).__name__}")
        pytest.skip("local Postgres is unavailable; run the repository stack")
        raise

    identity_migration = load_migration(IDENTITY_MIGRATION, "session_test_identity")
    session_migration = load_migration(SESSION_MIGRATION, "session_test_migration")
    mfa_migration = load_migration(MFA_MIGRATION, "session_test_mfa")
    access_migration = load_migration(ACCESS_MIGRATION, "session_test_access")
    connection.execute("DROP TABLE IF EXISTS assistant_connection")
    connection.execute("DROP TABLE IF EXISTS login_attempt")
    connection.execute("DROP TABLE IF EXISTS user_role")
    connection.execute("DROP TABLE IF EXISTS role_permission")
    connection.execute("DROP TABLE IF EXISTS permission")
    connection.execute("DROP TABLE IF EXISTS role")
    connection.execute("DROP TABLE IF EXISTS mfa_security_event")
    connection.execute("DROP FUNCTION IF EXISTS reject_mfa_security_event_mutation()")
    connection.execute("DROP TABLE IF EXISTS mfa_totp_consumption")
    connection.execute("DROP TABLE IF EXISTS mfa_recovery_code")
    connection.execute("DROP TABLE IF EXISTS mfa_factor")
    connection.execute("DROP TABLE IF EXISTS session_security_event")
    connection.execute("DROP TABLE IF EXISTS auth_session")
    connection.execute("DROP FUNCTION IF EXISTS reject_session_security_event_mutation()")
    connection.execute("DROP TABLE IF EXISTS organization_code")
    connection.execute("DROP TABLE IF EXISTS identity_membership")
    connection.execute("DROP TABLE IF EXISTS identity")
    identity_migration.upgrade(connection)
    # authenticate() requires the session's tenant to still have a code row (E18-S01 P5).
    connection.execute("CREATE TABLE organization_code (code text PRIMARY KEY, org_id uuid)")
    connection.execute(
        "CREATE TABLE identity_membership (identity_id uuid PRIMARY KEY REFERENCES identity(id), "
        "org_id uuid NOT NULL)"
    )
    session_migration.upgrade(connection)
    connection.execute("ALTER TABLE auth_session ADD COLUMN org_id uuid")
    # Revoking sessions ends AI assistant connections (E30-S14); its migration needs `organization`.
    connection.execute(
        "CREATE TABLE assistant_connection (id uuid, identity_id uuid, org_id uuid, "
        "client_id text, connected_at timestamptz)"
    )
    mfa_migration.upgrade(connection)
    connection.execute("CREATE TABLE role (id uuid, org_id uuid, PRIMARY KEY (org_id, id))")
    connection.execute("CREATE TABLE permission (code text PRIMARY KEY)")
    connection.execute(
        "CREATE TABLE role_permission (org_id uuid, role_id uuid, permission_code text)"
    )
    connection.execute(
        "CREATE TABLE user_role ("
        "id uuid PRIMARY KEY, org_id uuid, user_id uuid, role_id uuid, "
        "scope_type text, scope_id uuid)"
    )
    access_migration.upgrade(connection)
    identity_id = IdentityId(uuid4())
    connection.execute(
        "INSERT INTO identity (id, email, password_hash) VALUES (%s, %s, %s)",
        (identity_id, "session@example.test", "$argon2id$session-test-placeholder"),
    )
    try:
        yield SessionDatabase(
            connection,
            cast(SessionConnection, connection),
            identity_id,
            mfa_migration,
        )
    finally:
        connection.execute("DROP TABLE IF EXISTS assistant_connection")
        connection.execute("DROP TABLE IF EXISTS login_attempt")
        connection.execute("DROP TABLE IF EXISTS user_role")
        connection.execute("DROP TABLE IF EXISTS role_permission")
        connection.execute("DROP TABLE IF EXISTS permission")
        connection.execute("DROP TABLE IF EXISTS role")
        connection.execute("DROP TABLE IF EXISTS mfa_security_event")
        connection.execute("DROP FUNCTION IF EXISTS reject_mfa_security_event_mutation()")
        connection.execute("DROP TABLE IF EXISTS mfa_totp_consumption")
        connection.execute("DROP TABLE IF EXISTS mfa_recovery_code")
        connection.execute("DROP TABLE IF EXISTS mfa_factor")
        connection.execute("DROP TABLE IF EXISTS session_security_event")
        connection.execute("DROP TABLE IF EXISTS auth_session")
        connection.execute("DROP FUNCTION IF EXISTS reject_session_security_event_mutation()")
        connection.execute("DROP TABLE IF EXISTS organization_code")
        connection.execute("DROP TABLE IF EXISTS identity_membership")
        connection.execute("DROP TABLE IF EXISTS identity")
        connection.close()
