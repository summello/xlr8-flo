"""E14-S08 (D-24): a unit grant covers every unit beneath it, never up or sideways."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from flo.kernel import migrate
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals import engine
from flo.modules.approvals.models import WorkflowRepository
from flo.modules.identity.service import (
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
)
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.org.service import OrgService
from tests.approvals.test_workflow_definitions import workflow_db as workflow_db
from tests.authz.conftest import load_migration
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url, create

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "rolldown_report.py"
PERMISSION = "project.read"
MIGRATION = "20261203_0113"


def test_migration_reparents_units_and_down_restores_them(empty_database):
    revisions = migrate.discover_migrations(MIGRATIONS)
    migration = next(r for r in revisions if r.revision == MIGRATION)
    migrate.apply_migrations([r for r in revisions if r.revision < MIGRATION], empty_database)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        org = create(conn).org_id
        other = create(conn, "SECOND", "second@example.test").org_id
        ids = {name: uuid4() for name in ("a", "a1", "a1a", "b")}
        parents = {"a": None, "a1": "a", "a1a": "a1", "b": None}
        for name, parent in parents.items():
            conn.execute(
                "INSERT INTO org_unit(id,org_id,parent_id,code,name,kind) "
                "VALUES (%s,%s,%s,%s,%s,%s)",
                (ids[name], org, ids.get(parent), name, name, "ou" if parent else "bu"),
            )
        # A stray row of another org with the same scope id must never follow this org's unit.
        for owner, name in [(org, n) for n in ids] + [(other, "a1")]:
            conn.execute(
                "INSERT INTO authorization_scope VALUES (%s,'bu',%s,'org',%s,true)",
                (owner, ids[name], owner),
            )

        def parent_of(name, owner=org):
            return conn.execute(
                "SELECT parent_scope_type, parent_scope_id FROM authorization_scope "
                "WHERE org_id=%s AND scope_type='bu' AND scope_id=%s",
                (owner, ids[name]),
            ).fetchone()

        def refuses_project_parent():
            with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
                conn.execute(
                    "INSERT INTO authorization_scope VALUES (%s,'bu',%s,'project',%s,true)",
                    (org, uuid4(), uuid4()),
                )

        refuses_project_parent()
        for _ in range(2):  # up, down, up
            migration.upgrade(conn)
            assert parent_of("a") == ("org", org)
            assert parent_of("a1") == ("bu", ids["a"])
            assert parent_of("a1a") == ("bu", ids["a1"])
            assert parent_of("b") == ("org", org)
            assert parent_of("a1", other) == ("org", other)
            refuses_project_parent()
            migration.downgrade(conn)
            assert all(parent_of(name) == ("org", org) for name in ids)
            refuses_project_parent()
        migration.upgrade(conn)
        assert parent_of("a1a") == ("bu", ids["a1"])


@pytest.fixture
def tree(workflow_db):
    """org > A > A1 > A1a, A > A2, org > B; one project under each unit; users granted at units."""
    conn, org, foreign_org, actor = workflow_db
    scope = Scope(org)
    units = OrgService(conn, scope, actor)

    def unit(code, parent=None):
        return units.create_unit(
            OrgUnitCreate(code=code, name=code, parent_id=parent, kind="ou" if parent else "bu")
        ).id

    ids = {"A": unit("A")}
    ids["A1"] = unit("A1", ids["A"])
    ids["A1a"] = unit("A1a", ids["A1"])
    ids["A2"] = unit("A2", ids["A"])
    ids["B"] = unit("B")
    auth = IdentityAuthorizationService(conn, scope, actor)
    reader = auth.create_role("unit-reader", "Unit reader")
    for permission in (PERMISSION, "requisition.approve"):
        auth.grant_permission(reader.id, permission)
    bystander = auth.create_role("bystander", "Bystander")
    projects = {name: uuid4() for name in ids}
    for name, project in projects.items():
        auth.register_scope(ScopeType.PROJECT, project, ScopeType.BU, ids[name])

    def user(label, where, role=reader):
        identity = IdentityId(uuid4())
        conn.execute(
            "INSERT INTO identity(id,email,password_hash) VALUES(%s,%s,%s)",
            (identity, f"{label}@example.test", "$argon2id$test-placeholder"),
        )
        auth.grant_role(identity, role.id, AuthorizationTarget(ScopeType.BU, ids[where]))
        return identity

    users = {
        "a": user("at-a", "A"),
        "a1": user("at-a1", "A1"),
        "b": user("at-b", "B"),
        "bystander": user("bystander", "A", bystander),
    }
    return conn, org, foreign_org, actor, ids, projects, users, unit


def checked(conn, org, user, kind, target):
    scope = Scope(org)
    with tenant_transaction(conn, scope):
        decision = AuthorizationResolver(conn, scope).check(
            user, PERMISSION, AuthorizationTarget(kind, target)
        )
    return decision.scope_matched, decision.allowed


def granted(conn, org, user):
    scope = Scope(org)
    with tenant_transaction(conn, scope):
        return AuthorizationResolver(conn, scope).granted_scopes(user, PERMISSION)


def test_grant_covers_units_beneath_and_never_up_or_sideways(tree):
    conn, org, _, _, ids, projects, users, _ = tree

    def on(user, name):
        return checked(conn, org, users[user], ScopeType.PROJECT, projects[name])

    for name in ("A", "A1", "A1a", "A2"):
        assert on("a", name) == (True, True), name
    assert on("a", "B") == (False, False)
    assert on("a1", "A1a") == (True, True)
    for name in ("A", "A2", "B"):
        assert on("a1", name) == (False, False), name
    assert on("b", "A1") == (False, False)
    assert on("bystander", "A1a") == (True, False)  # scope match without the permission: 403

    at_a = granted(conn, org, users["a"])
    assert at_a.bu_ids == {ids[n] for n in ("A", "A1", "A1a", "A2")}
    assert at_a.project_ids == {projects[n] for n in ("A", "A1", "A1a", "A2")}
    at_a1 = granted(conn, org, users["a1"])
    assert at_a1.bu_ids == {ids["A1"], ids["A1a"]}
    assert at_a1.project_ids == {projects["A1"], projects["A1a"]}


def test_holders_include_parent_unit_grants_and_new_units_are_covered_at_once(tree):
    conn, org, _, _, ids, _, users, unit = tree
    scope = Scope(org)

    def holders(name):
        with tenant_transaction(conn, scope):
            return set(
                AuthorizationResolver(conn, scope).holders(
                    "requisition.approve", AuthorizationTarget(ScopeType.BU, ids[name])
                )
            )

    assert {users["a"], users["a1"]} <= holders("A1")
    assert users["a"] not in holders("B")

    ids["A1b"] = unit("A1b", ids["A1"])
    assert checked(conn, org, users["a"], ScopeType.BU, ids["A1b"]) == (True, True)
    assert ids["A1b"] in granted(conn, org, users["a"]).bu_ids


def test_project_resolves_to_its_own_unit_not_an_ancestor(tree):
    conn, org, _, _, ids, projects, _, _ = tree
    scope = Scope(org)
    with tenant_transaction(conn, scope):
        found = engine._business_unit(
            WorkflowRepository(conn, scope),
            AuthorizationTarget(ScopeType.PROJECT, projects["A1a"]),
        )
    assert found == ids["A1a"]


def test_a_unit_is_never_reparented(tree):
    conn, org, _, actor, ids, _, _, _ = tree
    auth = IdentityAuthorizationService(conn, Scope(org), actor)
    with pytest.raises(ValueError, match="set once"):  # A under its own child: a cycle
        auth.register_scope(ScopeType.BU, ids["A"], ScopeType.BU, ids["A1"])
    with pytest.raises(ValueError, match="set once"):
        auth.register_scope(ScopeType.BU, ids["A1"], ScopeType.ORG, org)
    auth.register_scope(ScopeType.BU, ids["A1"], ScopeType.BU, ids["A"])  # unchanged: accepted


def test_no_grant_crosses_organizations(tree):
    conn, org, foreign_org, actor, ids, _, users, _ = tree
    foreign = OrgService(conn, Scope(foreign_org), actor)
    parent = foreign.create_unit(OrgUnitCreate(code="A", name="A", kind="bu")).id
    child = foreign.create_unit(OrgUnitCreate(code="A1", name="A1", kind="ou", parent_id=parent)).id
    for target in (parent, child):
        assert checked(conn, foreign_org, users["a"], ScopeType.BU, target) == (False, False)
        assert checked(conn, org, users["a"], ScopeType.BU, target) == (False, False)
    assert not granted(conn, foreign_org, users["a"])
    assert not {parent, child} & granted(conn, org, users["a"]).bu_ids
    with pytest.raises(LookupError):  # a foreign unit is never a parent
        IdentityAuthorizationService(conn, Scope(org), actor).register_scope(
            ScopeType.BU, uuid4(), ScopeType.BU, parent
        )
    with pytest.raises(ValueError, match="session organization"):
        IdentityAuthorizationService(conn, Scope(org), actor).register_scope(
            ScopeType.BU, uuid4(), ScopeType.PROJECT, ids["A"]
        )


class Spy:
    def __init__(self, conn):
        self.conn, self.statements = conn, []

    def execute(self, query, params=None):
        self.statements.append(str(query))
        return self.conn.execute(query, params)

    def transaction(self):
        return self.conn.transaction()


def test_access_report_lists_exactly_the_new_access_and_writes_nothing(tree, monkeypatch, capsys):
    conn, org, _, actor, ids, _, users, _ = tree
    script = load_migration(SCRIPT, "rolldown_report")
    auth = IdentityAuthorizationService(conn, Scope(org), actor)
    reader = conn.execute(
        "SELECT id FROM role WHERE org_id=%s AND code='unit-reader'", (org,)
    ).fetchone()[0]
    # Already held directly on A2: the rule adds nothing there.
    auth.grant_role(users["a"], reader, AuthorizationTarget(ScopeType.BU, ids["A2"]))
    # A grant that starts tomorrow does not make A1a "already held".
    auth.grant_role(
        users["a"],
        reader,
        AuthorizationTarget(ScopeType.BU, ids["A1a"]),
        effective_from=datetime(2999, 1, 1, tzinfo=UTC),
    )
    # A parent-unit grant that has not started yet grants nothing new today.
    pending = IdentityId(uuid4())
    conn.execute(
        "INSERT INTO identity(id,email,password_hash) VALUES(%s,%s,%s)",
        (pending, "pending@example.test", "$argon2id$test-placeholder"),
    )
    auth.grant_role(
        pending,
        reader,
        AuthorizationTarget(ScopeType.BU, ids["A"]),
        effective_from=datetime(2999, 1, 1, tzinfo=UTC),
    )
    spy = Spy(conn)
    rows = script.report(spy)
    assert {(r[1], r[3], r[4], r[5]) for r in rows} == {
        ("at-a@example.test", "unit-reader", "A", "A1"),
        ("at-a@example.test", "unit-reader", "A", "A1A"),
        ("at-a1@example.test", "unit-reader", "A1", "A1A"),
        ("bystander@example.test", "bystander", "A", "A1"),
        ("bystander@example.test", "bystander", "A", "A1A"),
        ("bystander@example.test", "bystander", "A", "A2"),
    }
    assert len(rows) == 6
    by_role = {r[3]: (r[7], r[8]) for r in rows}
    assert by_role["unit-reader"] == ("project.read requisition.approve", "requisition.approve")
    assert by_role["bystander"] == ("", "")
    assert spy.statements
    assert all(
        ("SELECT " in s or "SET LOCAL app.org_id" in s)
        and not any(word in s for word in ("INSERT ", "UPDATE ", "DELETE "))
        for s in spy.statements
    ), spy.statements

    # The operator entry point: same rows as CSV, on a read-only connection.
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    assert script.main() == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0] == ",".join(script.HEADER)
    assert len(out) == 7
