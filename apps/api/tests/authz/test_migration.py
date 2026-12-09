from __future__ import annotations

from typing import cast

from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.models import PERMISSION_CODES
from flo.modules.identity.service import IdentityAuthorizationService

from .conftest import AuthorizationDatabase


def test_migration_uses_assigned_chain_and_seeds_every_permission_by_name(
    authorization_database: AuthorizationDatabase,
) -> None:
    database = authorization_database
    assert database.migration.revision == "20260825_0008"
    assert database.migration.down_revision == "20260825_0007"
    stored = {
        cast(str, row[0])
        for row in database.connection.execute("SELECT code FROM permission").fetchall()
    }
    # Later migrations add the rest of the catalogue; the equality over a full chain is asserted
    # in test_baseline_grants.py.
    catalogue = {str(permission) for permission in PERMISSION_CODES}
    assert stored - {"project.view", "project.edit"} <= catalogue  # retired by 0053
    assert "admin.access.read" in stored and "workflow.manage" in stored


def test_migration_has_rls_on_every_tenant_table(
    authorization_database: AuthorizationDatabase,
) -> None:
    rows = authorization_database.connection.execute(
        """
        SELECT class.relname, class.relrowsecurity, class.relforcerowsecurity
          FROM pg_class AS class
          JOIN pg_namespace AS namespace ON namespace.oid = class.relnamespace
         WHERE namespace.nspname = 'public'
           AND class.relname IN (
               'role', 'role_permission', 'authorization_scope', 'user_role'
           )
         ORDER BY class.relname
        """
    ).fetchall()
    assert rows == [
        ("authorization_scope", True, True),
        ("role", True, True),
        ("role_permission", True, True),
        ("user_role", True, True),
    ]


def test_migration_downgrade_preserves_identity_and_audit_data(
    authorization_database: AuthorizationDatabase,
) -> None:
    database = authorization_database
    identity_before = database.connection.execute("SELECT count(*) FROM identity").fetchone()
    database.migration.downgrade(database.connection)
    assert (
        database.connection.execute("SELECT count(*) FROM identity").fetchone() == identity_before
    )
    assert database.connection.execute("SELECT to_regclass('public.audit_log')").fetchone() == (
        "audit_log",
    )
    for table in ("permission", "role", "role_permission", "authorization_scope", "user_role"):
        assert database.connection.execute(
            "SELECT to_regclass(%s)", (f"public.{table}",)
        ).fetchone() == (None,)


def test_workflow_permission_migration_is_applied_independently(authorization_database):
    from .conftest import ROOT, load_migration

    migration = load_migration(
        ROOT / "migrations/20261009_0038_workflow_permissions.py", "authz_permissions_roundtrip"
    )
    conn = authorization_database.connection
    migration.downgrade(conn)
    assert conn.execute("SELECT code FROM permission WHERE code LIKE 'workflow.%'").fetchall() == []
    migration.upgrade(conn)
    assert {
        row[0]
        for row in conn.execute(
            "SELECT code FROM permission WHERE code LIKE 'workflow.%'"
        ).fetchall()
    } == {"workflow.read", "workflow.manage"}


def test_approval_permission_migration_grants_delegate_and_admin_by_role(authorization_database):
    from .conftest import ROOT, load_migration

    migration = load_migration(
        ROOT / "migrations/20261009_0047_approval_permissions.py", "authz_approval_roundtrip"
    )
    conn = authorization_database.connection
    migration.downgrade(conn)
    assert conn.execute("SELECT code FROM permission WHERE code LIKE 'approval.%'").fetchall() == []
    migration.upgrade(conn)
    assert {
        row[0]
        for row in conn.execute(
            "SELECT code FROM permission WHERE code LIKE 'approval.%'"
        ).fetchall()
    } == {"approval.delegate", "approval.admin"}


def test_manual_actual_permission_migration_round_trips(authorization_database):
    from .conftest import ROOT, load_migration

    migration = load_migration(
        ROOT / "migrations/20261203_0117_manual_actual_permissions.py", "authz_actual_roundtrip"
    )
    conn = authorization_database.connection
    query = "SELECT code FROM permission WHERE code='budget.actual.post'"
    migration.downgrade(conn)
    assert conn.execute(query).fetchall() == []
    migration.upgrade(conn)
    assert conn.execute(query).fetchall() == [("budget.actual.post",)]


def test_report_publish_permission_migration_round_trips(authorization_database):
    from .conftest import ROOT, load_migration

    migration = load_migration(
        ROOT / "migrations/20261203_0131_report_publish_permission.py", "authz_publish_roundtrip"
    )
    db = authorization_database
    conn = db.connection
    with correlation_context("report-publish-migration"):
        for org in (db.org_a, db.org_b):
            IdentityAuthorizationService(
                db.service_connection, Scope(org), db.actor_id
            ).seed_baseline_roles()

    def holders():
        found = []
        for org in (db.org_a, db.org_b):
            with tenant_transaction(conn, Scope(org)):
                found += conn.execute(
                    "SELECT r.org_id, r.code FROM role_permission rp "
                    "JOIN role r ON r.org_id=rp.org_id AND r.id=rp.role_id "
                    "WHERE rp.permission_code='report.publish' AND r.org_id=%s",
                    (org,),
                ).fetchall()
        return sorted(found)

    expected = sorted((org, "organization-administrator") for org in (db.org_a, db.org_b))
    permission = "SELECT code FROM permission WHERE code='report.publish'"
    migration.downgrade(conn)
    assert holders() == []
    assert conn.execute(permission).fetchall() == []
    migration.upgrade(conn)
    assert holders() == expected
    assert conn.execute(permission).fetchall() == [("report.publish",)]
