"""Count migrations: admin-only grant, exact removal on down, and the table's down and up."""

import psycopg

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import create

PERMISSIONS = next(MIGRATIONS.glob("*_stock_permissions.py"))
COUNTS = next(MIGRATIONS.glob("*_stock_counts.py"))
CODE = "stock.adjust.approve"
HOLDERS = (
    "SELECT r.code FROM role r JOIN role_permission p ON p.org_id=r.org_id AND p.role_id=r.id "
    f"WHERE p.permission_code='{CODE}' AND r.org_id=%s"
)


def test_grant_is_admin_only_down_is_exact_and_the_table_comes_back(empty_database):  # noqa: F811
    perms = load_migration(PERMISSIONS, "stock-permissions")
    counts = load_migration(COUNTS, "stock-counts")
    revisions = migrate.discover_migrations(MIGRATIONS)
    migrate.apply_migrations(
        [r for r in revisions if r.revision <= perms.down_revision], empty_database
    )
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("stock-count-migration"),
    ):
        scopes = [
            Scope(create(conn).org_id),
            Scope(create(conn, "SECOND", "second@example.test").org_id),
        ]

        def read(scope, sql, *args):
            with tenant_transaction(conn, scope):
                return [r[0] for r in conn.execute(sql, args).fetchall()]

        def grants():
            return [read(s, "SELECT count(*) FROM role_permission") for s in scopes]

        for scope in scopes:  # the bootstrap grants every code already in the table
            read(scope, f"DELETE FROM role_permission WHERE permission_code='{CODE}' RETURNING 1")
        conn.execute("DELETE FROM permission WHERE code=%s", (CODE,))
        before = grants()
        perms.upgrade(conn)
        assert [read(s, HOLDERS, s.org_id) for s in scopes] == [["organization-administrator"]] * 2
        perms.downgrade(conn)
        assert grants() == before
        assert conn.execute("SELECT 1 FROM permission WHERE code=%s", (CODE,)).fetchone() is None
        perms.upgrade(conn)
        exists = "SELECT to_regclass('stock_count') IS NOT NULL"
        counts.upgrade(conn)
        assert conn.execute(exists).fetchone() == (True,)
        counts.downgrade(conn)
        assert conn.execute(exists).fetchone() == (False,)
        counts.upgrade(conn)
        assert conn.execute(
            "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class "
            "WHERE relname='stock_count'"
        ).fetchone() == (True,)
