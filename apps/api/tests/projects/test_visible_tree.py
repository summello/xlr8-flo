"""SEC-008, RPT-012 (E15-S13): children, tree and roll-up cover only visible sub-projects."""

import asyncio
import inspect
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.aggregate import aggregate_balance
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.org.schemas import SettingPut
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService
from tests.authz.conftest import ROOT, load_migration
from tests.authz.conftest import authorization_database as authorization_database
from tests.authz.test_resolver import insert_identity, service_for
from tests.budget.test_allocation import allocation_db as allocation_db
from tests.budget.test_allocation import app
from tests.budget.test_post_entry import posting_db as posting_db
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database
from tests.projects.conftest import body, service, unit
from tests.projects.conftest import project_db as project_db

SOFT_DELETE = load_migration(ROOT / "migrations/20261022_0075_soft_delete.py", "visible_delete")
BIN = load_migration(ROOT / "migrations/20261226_0158_bin.py", "visible_bin")
AMOUNTS = {"PA": 1, "SA": 10, "SAA": 100, "SB": 1000, "SBB": 10000}


def everything(db, org=None):
    return GrantedScopes(db.actor_id, True, frozenset(), frozenset())


@pytest.fixture
def world(allocation_db):
    db = allocation_db
    bu = unit(db, "BUA")
    svc = service(db)
    rows = {"PA": svc.create(body(bu))}
    for name, parent in (("SA", "PA"), ("SAA", "SA"), ("SB", "PA"), ("SBB", "SB")):
        rows[name] = svc.create(body(bu, parent_id=rows[parent].id))
    with service_for(db, Scope(db.org_a), "split-edge") as identity:
        identity.register_scope(
            ScopeType.PROJECT, rows["SB"].id, ScopeType.PROJECT, rows["PA"].id, roll_down=False
        )
    for name, amount in AMOUNTS.items():
        db.connection.execute(
            "UPDATE project_balance SET allocated=%s WHERE project_id=%s", (amount, rows[name].id)
        )
    return SimpleNamespace(db=db, bu=bu, **rows)


def reader(w, *grants):
    """A user holding each (permission, row-or-None-for-organization) pair."""
    user = insert_identity(w.db, "tree-reader")
    for permission, row in grants:
        with service_for(w.db, Scope(w.db.org_a), uuid4().hex) as identity:
            role = identity.create_role(
                "tree-" + uuid4().hex.translate(str.maketrans("0123456789", "abcdefghij")), "Tree"
            )
            identity.grant_permission(role.id, permission)
            if row is None:
                target = AuthorizationTarget.organization(w.db.org_a)
            elif row is w.bu:
                target = AuthorizationTarget(ScopeType.BU, row.id)
            else:
                target = AuthorizationTarget(ScopeType.PROJECT, row.id)
            identity.grant_role(user, role.id, target)
    return user


def at_pa(w):
    return reader(w, ("project.read", w.PA), ("ledger.read", w.PA))


def get(w, viewer, path):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app(w.db, viewer)), base_url="https://testserver"
        ) as client:
            return await client.get(f"/api/v1/projects/{path}")

    return asyncio.run(send())


def ok(w, viewer, path):
    response = get(w, viewer, path)
    assert response.status_code == 200, response.text
    return response.json()


def flatten(node):
    yield node
    for child in node["children"]:
        yield from flatten(child)


def tree_ids(w, viewer, root):
    return {n["id"] for n in flatten(ok(w, viewer, f"{root.id}/tree")["tree"])}


def ids(*rows):
    return {str(r.id) for r in rows}


def test_children_lists_only_visible_sub_projects(world):
    w = world
    assert {r["id"] for r in ok(w, at_pa(w), f"{w.PA.id}/children")["rows"]} == ids(w.SA)
    assert {r["id"] for r in ok(w, w.db.actor_id, f"{w.PA.id}/children")["rows"]} == ids(w.SA, w.SB)


def test_children_paging_returns_exactly_the_visible_ones(world):
    w = world
    svc = service(w.db)
    extra = [svc.create(body(w.bu, parent_id=w.PA.id)) for _ in range(3)]
    for row in extra[:1]:
        with service_for(w.db, Scope(w.db.org_a), "hide") as identity:
            identity.register_scope(
                ScopeType.PROJECT, row.id, ScopeType.PROJECT, w.PA.id, roll_down=False
            )
    viewer, seen, cursor = at_pa(w), [], ""
    while True:
        page = ok(w, viewer, f"{w.PA.id}/children?page_size=1{cursor}")
        seen += [r["id"] for r in page["rows"]]
        if page["next_cursor"] is None:
            break
        cursor = f"&cursor={page['next_cursor']}"
    assert len(seen) == 3 and set(seen) == ids(w.SA, *extra[1:])


def test_tree_stops_at_a_hidden_child(world):
    w = world
    viewer = at_pa(w)
    assert tree_ids(w, viewer, w.PA) == ids(w.PA, w.SA, w.SAA)
    separate = reader(w, ("project.read", w.PA), ("project.read", w.SBB))
    assert tree_ids(w, separate, w.PA) == ids(w.PA, w.SA, w.SAA)
    assert tree_ids(w, separate, w.SBB) == ids(w.SBB)
    assert tree_ids(w, w.db.actor_id, w.PA) == ids(w.PA, w.SA, w.SAA, w.SB, w.SBB)


def test_tree_balances_follow_the_ledger_grant(world):
    w = world
    viewer = reader(w, ("project.read", w.bu), ("ledger.read", w.PA))
    nodes = {n["id"]: n for n in flatten(ok(w, viewer, f"{w.PA.id}/tree?include=balances")["tree"])}
    assert set(nodes) == ids(w.PA, w.SA, w.SAA, w.SB, w.SBB)
    for row in (w.SB, w.SBB):
        assert nodes[str(row.id)]["balance"] is None
        assert nodes[str(row.id)]["consumption_percent"] is None
    for name in ("PA", "SA", "SAA"):
        node = nodes[str(getattr(w, name).id)]
        assert node["balance"]["allocated"] == f"{AMOUNTS[name]}.0000"
        assert node["consumption_percent"] == "0.0"


@pytest.mark.parametrize("mode", ["roll_up", "roll_down"])
def test_aggregate_covers_only_the_visible_tree(world, mode):
    w = world
    OrgService(w.db.connection, Scope(w.db.org_a), w.db.actor_id).set_setting(
        "funding_mode", SettingPut(unit_id=w.bu.id, value=mode)
    )
    for viewer, descendants, count in (
        (at_pa(w), 110, 3),
        # D2: a separately granted grandchild under a hidden child is not counted.
        (reader(w, ("ledger.read", w.PA), ("ledger.read", w.SBB)), 110, 3),
        (reader(w, ("ledger.read", None)), 11110, 5),
    ):
        result = ok(w, viewer, f"{w.PA.id}/balance/aggregate")
        assert result["mode"] == mode and result["node_count"] == count
        total = result["totals"][0]
        assert total["descendants"]["allocated"] == f"{descendants}.0000"
        expected = descendants + 1 if mode == "roll_up" else 1
        assert total["total"]["allocated"] == f"{expected}.0000"


def test_aggregate_does_not_count_a_deleted_child(world):
    w = world
    SOFT_DELETE.upgrade(w.db.connection)
    BIN.upgrade(w.db.connection)
    try:
        gone = service(w.db).create(body(w.bu, parent_id=w.PA.id))
        viewer = reader(w, ("ledger.read", None))
        assert ok(w, viewer, f"{w.PA.id}/balance/aggregate")["node_count"] == 6
        service(w.db).delete(gone.id)
        assert ok(w, viewer, f"{w.PA.id}/balance/aggregate")["node_count"] == 5
    finally:
        w.db.connection.execute("UPDATE project SET status='draft' WHERE status='deleted'")
        BIN.downgrade(w.db.connection)
        SOFT_DELETE.downgrade(w.db.connection)


def pa_only(w):
    return GrantedScopes(w.db.actor_id, False, frozenset(), frozenset({w.PA.id, w.SA.id, w.SAA.id}))


def test_services_narrow_without_the_route_guard(world):
    w = world
    svc = service(w.db)
    grant = pa_only(w)
    assert [r.id for r in svc.children(w.PA.id, granted=grant).rows] == [w.SA.id]
    tree = svc.tree(w.PA.id, balances=True, granted=grant, ledger_granted=grant).tree
    assert [c.id for c in tree.children] == [w.SA.id]
    total = aggregate_balance(w.db.connection, Scope(w.db.org_a), w.PA.id, granted=grant)
    assert total.node_count == 3 and total.totals[0].descendants.allocated == "110.0000"


def test_grants_are_required_and_balances_fail_closed(world):
    for call, name in (
        (ProjectService.children, "granted"),
        (ProjectService.tree, "granted"),
        (ProjectService.tree, "ledger_granted"),
        (aggregate_balance, "granted"),
    ):
        parameter = inspect.signature(call).parameters[name]
        assert parameter.default is inspect.Parameter.empty
        assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    w = world
    with pytest.raises(ValueError, match="ledger_granted"):
        service(w.db).tree(w.PA.id, balances=True, granted=everything(w.db), ledger_granted=None)


@pytest.mark.parametrize(
    "permissions,statuses",
    [
        ((), (404, 404, 404, 404)),
        (("master.read",), (403, 403, 403, 403)),
        (("project.read",), (200, 200, 403, 403)),
        (("ledger.read",), (403, 403, 403, 200)),
        (("project.read", "ledger.read"), (200, 200, 200, 200)),
    ],
)
def test_authorization_per_role(world, permissions, statuses):
    w = world
    viewer = reader(w, *((p, w.PA) for p in permissions))
    paths = ("children", "tree", "tree?include=balances", "balance/aggregate")
    assert tuple(get(w, viewer, f"{w.PA.id}/{p}").status_code for p in paths) == statuses


def test_forged_organization_grant_stays_in_its_tenant(world):
    """TEN-010."""
    w = world
    db = w.db
    foreign = service(db, db.org_b)
    bu = unit(db, "BUB", org=db.org_b)
    root = foreign.create(body(bu))
    child = foreign.create(body(bu, parent_id=root.id))
    forged = everything(db)
    assert [r.id for r in foreign.children(root.id, granted=forged).rows] == [child.id]
    tree = foreign.tree(root.id, balances=True, granted=forged, ledger_granted=forged).tree
    assert [c.id for c in tree.children] == [child.id]
    scope = Scope(db.org_b)
    assert aggregate_balance(db.connection, scope, root.id, granted=forged).node_count == 2
    for call in (
        lambda: foreign.children(w.PA.id, granted=forged),
        lambda: foreign.tree(w.PA.id, granted=forged, ledger_granted=None),
        lambda: aggregate_balance(db.connection, scope, w.PA.id, granted=forged),
    ):
        with tenant_transaction(db.connection, scope), pytest.raises(ProblemError) as error:
            call()
        assert error.value.code == ErrorCode.NOT_FOUND
