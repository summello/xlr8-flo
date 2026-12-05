"""Override migrations: admin-only grant, exact removal on down, and the reason CHECK."""

from uuid import uuid4

import psycopg
import pytest

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import admin_id, create

PERMISSIONS = next(MIGRATIONS.glob("*_asset_permissions.py"))
REASON = next(MIGRATIONS.glob("*_assignment_override_reason.py"))
HOLDERS = (
    "SELECT r.code FROM role r JOIN role_permission p ON p.org_id=r.org_id AND p.role_id=r.id "
    "WHERE p.permission_code='asset.fifo_override' AND r.org_id=%s"
)


def test_grant_is_admin_only_down_is_exact_and_reason_is_checked(empty_database):  # noqa: F811
    perms = load_migration(PERMISSIONS, "asset-permissions")
    reason = load_migration(REASON, "override-reason")
    revisions = migrate.discover_migrations(MIGRATIONS)
    migrate.apply_migrations(
        [r for r in revisions if r.revision <= perms.down_revision], empty_database
    )
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("fifo-override-migration"),
    ):
        first = create(conn)
        second = create(conn, "SECOND", "second@example.test")
        scopes = [Scope(first.org_id), Scope(second.org_id)]

        def holders(scope):
            with tenant_transaction(conn, scope):
                return [r[0] for r in conn.execute(HOLDERS, (scope.org_id,)).fetchall()]

        total = "SELECT count(*) FROM role_permission"
        for scope in scopes:
            with tenant_transaction(conn, scope):
                # the bootstrap grants every code already in the table; start from none
                conn.execute(
                    "DELETE FROM role_permission WHERE permission_code='asset.fifo_override'"
                )
        conn.execute("DELETE FROM permission WHERE code='asset.fifo_override'")
        before = [count_in(conn, s, total) for s in scopes]
        perms.upgrade(conn)
        assert [holders(s) for s in scopes] == [["organization-administrator"]] * 2
        perms.downgrade(conn)
        assert [holders(s) for s in scopes] == [[], []]
        assert [count_in(conn, s, total) for s in scopes] == before
        assert (
            conn.execute(
                "SELECT count(*) FROM permission WHERE code='asset.fifo_override'"
            ).fetchone()[0]
            == 0
        )
        perms.upgrade(conn)
        reason.upgrade(conn)

        scope = scopes[1]
        actor = admin_id(conn, "second@example.test")
        bu = OrgService(conn, scope, actor).create_unit(
            OrgUnitCreate(code="BU", name="BU", kind="bu")
        )
        warehouse, bolt, movement = uuid4(), uuid4(), uuid4()
        with tenant_transaction(conn, scope):
            conn.execute(
                "INSERT INTO warehouse(id,org_id,unit_id,code,name,created_by)"
                " VALUES(%s,%s,%s,'W1','W1',%s)",
                (warehouse, second.org_id, bu.id, actor),
            )
            conn.execute(
                "INSERT INTO catalogue_item(id,org_id,bu_id,line_type,description,normalized,"
                "uom_code,last_unit_price,currency,last_event,last_event_at)"
                " VALUES(%s,%s,%s,'item','Bolt','bolt','EA',1,'USD','requested',now())",
                (bolt, second.org_id, bu.id),
            )
            conn.execute(
                "INSERT INTO stock_movement(id,org_id,warehouse_id,item_id,kind,quantity,"
                "reason,source_type,actor_id) "
                "VALUES(%s,%s,%s,%s,'assignment',-1,'Out','manual',%s)",
                (movement, second.org_id, warehouse, bolt, actor),
            )
        insert = (
            "INSERT INTO stock_assignment(org_id,movement_id,location_note,override_reason)"
            " VALUES(%s,%s,'Roof',%s)"
        )
        with (
            pytest.raises(psycopg.errors.CheckViolation),
            tenant_transaction(conn, scope),
        ):
            conn.execute(insert, (second.org_id, movement, "123456789"))
        with tenant_transaction(conn, scope):
            conn.execute(insert, (second.org_id, movement, "1234567890"))
        reason.downgrade(conn)
        reason.upgrade(conn)
        with tenant_transaction(conn, scope):  # the assignment survives down then up
            assert conn.execute("SELECT location_note FROM stock_assignment").fetchall() == [
                ("Roof",)
            ]


def count_in(conn, scope, sql):
    with tenant_transaction(conn, scope):
        return conn.execute(sql).fetchone()[0]
