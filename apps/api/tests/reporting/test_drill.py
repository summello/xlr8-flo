"""RPT-002, PROJ-010 (E15-S04): organization to unit to project to document drill-down."""

import asyncio
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

import flo.kernel.authz
from flo.api.health import app
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.service import balance_query, entries_for_source
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.reporting import service
from tests.isolation.test_real_sessions import client, login
from tests.purchasing.test_changes import issued
from tests.reporting.test_row_authorization import (
    bu,
    granted,
    holder,
    on_project,
    organization_grant,
    summary,
    viewer,
)
from tests.reporting.test_row_authorization import world as world
from tests.reporting.test_summaries import active, post
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import org_svc
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import lines_db as lines_db

BUCKETS = ("allocated", "reserved", "committed", "actual")
DRILL = "/api/v1/reporting/drill"


@pytest.fixture
def tree(world):
    """E15-S03's world plus OU A1 (PA1), SAA under SA, PA2, and a deleted draft in BU-B."""
    w = world
    db = w.db
    w.a1 = org_svc(db).create_unit(
        OrgUnitCreate(code="A1", name="A1", kind="ou", parent_id=w.bu_a.id)
    )
    w.PA1 = active(db, w.a1)
    w.SAA = active(db, w.bu_a, parent=w.SA)
    w.PA2 = active(db, w.bu_a)
    w.GONEB = active(db, w.bu_b)
    for row, amount in ((w.PA1, "21"), (w.SAA, "23"), (w.PA2, "29"), (w.GONEB, "37")):
        post(db, row, amount=amount)
    sql(db, "UPDATE project SET status='deleted' WHERE id=%s RETURNING id", (w.GONEB.id,))
    return w


# -- helpers -----------------------------------------------------------------------------


def money(rows):
    return {
        r.currency: tuple(Decimal(getattr(r, b)) for b in (*BUCKETS, "available")) for r in rows
    }


def plus(*groups):
    sums: dict[str, tuple[Decimal, ...]] = {}
    for group in groups:
        for currency, values in group.items():
            held = sums.get(currency, (Decimal(0),) * len(values))
            sums[currency] = tuple(a + b for a, b in zip(held, values, strict=True))
    return sums


def own_balance(db, project, org=None):
    row = balance_query(db[0], Scope(org or db[1]), project.id)
    return {row.currency: tuple(Decimal(getattr(row, b)) for b in (*BUCKETS, "available"))}


def org_node(w, grant, cursor=None, size=50, org=None):
    return service.organization(w.db[0], Scope(org or w.db[1]), cursor, size, granted=grant)


def unit_node(w, grant, unit, cursor=None, size=50, org=None):
    return service.unit(w.db[0], Scope(org or w.db[1]), unit.id, cursor, size, granted=grant)


def project_node(w, grant, project, org=None):
    return service.project(w.db[0], Scope(org or w.db[1]), project.id, None, 50, granted=grant)


def document_page(db, grant, project_id, org=None, cursor=None, size=50):
    return service.documents(
        db[0],
        Scope(org or db[1]),
        project_id,
        cursor,
        size,
        granted=grant,
        requisitions=grant,
        purchase_orders=grant,
    )


def refused(call, code=ErrorCode.NOT_FOUND):
    with pytest.raises(ProblemError) as raised:
        call()
    assert raised.value.code == code
    return raised.value


def ids(rows):
    return [r.id for r in rows]


# -- levels and reconciliation ------------------------------------------------------------


def test_organization_rows_reconcile_to_the_budget_summary(tree):
    w = tree
    grant = organization_grant(w)
    node = org_node(w, grant)
    assert [r.code for r in node.rows] == sorted(r.code for r in node.rows)
    assert {w.bu_a.id, w.bu_b.id, w.a1.id} <= set(ids(node.rows))
    assert node.next_cursor is None and node.refresh == "live"
    deleted = own_balance_of_deleted(w)
    for row in node.rows:
        want = money(summary(w, grant, row.id).totals)
        if row.id == w.bu_b.id:
            want = without(want, deleted)
        assert money(row.totals) == want, row.code
    assert money(node.totals) == plus(*(money(r.totals) for r in node.rows))
    assert money(node.totals) == without(money(summary(w, grant).totals), deleted)


def own_balance_of_deleted(w):
    row = sql(
        w.db,
        "SELECT currency, allocated, reserved, committed, actual, available "
        "FROM project_balance WHERE project_id=%s",
        (w.GONEB.id,),
    )[0]
    assert row[1] != 0
    return {row[0]: tuple(row[1:])}


def without(values, deleted):
    """`values` minus the deleted draft; a currency only it held disappears."""
    negated = {c: tuple(-v for v in row) for c, row in deleted.items()}
    return {c: row for c, row in plus(values, negated).items() if any(row)}


def test_unit_node_lists_its_projects_and_child_units_apart(tree):
    w = tree
    grant = organization_grant(w)
    node = unit_node(w, grant, w.bu_a)
    assert sorted(ids(node.rows)) == sorted([w.PA.id, w.PA2.id])
    assert [r.number for r in node.rows] == sorted(r.number for r in node.rows)
    assert money(node.unit.totals) == plus(*(money(r.totals) for r in node.rows))
    assert money(node.unit.totals) == money(summary(w, grant, w.bu_a.id).totals)
    [a1] = node.units
    assert a1.id == w.a1.id and a1.parent_id == w.bu_a.id and a1.kind == "ou"
    assert money(a1.totals) == own_balance(w.db, w.PA1)
    under_a1 = unit_node(w, grant, w.a1)
    assert ids(under_a1.rows) == [w.PA1.id] and under_a1.units == []


def test_project_nodes_add_own_and_visible_sub_projects(tree):
    w = tree
    grant = organization_grant(w)
    node = project_node(w, grant, w.PA)
    sub = plus(own_balance(w.db, w.SA), own_balance(w.db, w.SAA))
    assert money(node.own) == own_balance(w.db, w.PA)
    assert ids(node.rows) == [w.SA.id] and money(node.rows[0].totals) == sub
    assert money(node.project.totals) == plus(money(node.own), sub)
    assert ids(project_node(w, grant, w.SA).rows) == [w.SAA.id]
    leaf = project_node(w, grant, w.SAA)
    assert leaf.rows == [] and leaf.own == leaf.project.totals


def test_paging_walks_every_row_with_stable_totals(tree):
    w = tree
    grant = organization_grant(w)
    whole = org_node(w, grant)
    rows, cursor = [], None
    while True:
        page = org_node(w, grant, cursor, 1)
        assert len(page.rows) == 1 and page.totals == whole.totals
        rows += page.rows
        cursor = page.next_cursor
        if cursor is None:
            break
    assert rows == whole.rows
    first = unit_node(w, grant, w.bu_a, None, 1)
    second = unit_node(w, grant, w.bu_a, first.next_cursor, 1)
    assert second.next_cursor is None
    assert first.rows + second.rows == unit_node(w, grant, w.bu_a).rows
    assert first.unit == second.unit
    for unit, cursor in ((w.bu_b, first.next_cursor), (w.bu_a, "x")):
        error = refused(
            lambda u=unit, c=cursor: unit_node(w, grant, u, c), ErrorCode.VALIDATION_FAILED
        )
        assert error.errors[0].field == "cursor"


# -- row authorization --------------------------------------------------------------------


def test_unit_holder_sees_only_its_unit(tree):
    w = tree
    grant = viewer(w, bu(w.bu_a))
    node = unit_node(w, grant, w.bu_a)
    assert sorted(ids(node.rows)) == sorted([w.PA.id, w.PA2.id])
    assert ids(node.units) == [w.a1.id]
    assert set(money(node.unit.totals)) == {"USD"}
    # A forged route bypass at organization level still filters rows and totals (D-24: A1 too).
    whole = org_node(w, grant)
    assert ids(whole.rows) == [w.bu_a.id, w.a1.id]
    assert money(whole.totals) == plus(*(money(r.totals) for r in whole.rows))
    assert set(money(whole.totals)) == {"USD"}


def test_totals_never_count_an_unlisted_unit(tree):
    """A project grant under a unit the caller may not open adds nothing to the totals."""
    w = tree
    user = holder(w, "executive-viewer", bu(w.a1))[0]
    w.identity.grant_role(user, w.roles["executive-viewer"].id, on_project(w.PB))
    node = org_node(w, granted(w, user))
    assert ids(node.rows) == [w.a1.id]
    assert money(node.totals) == own_balance(w.db, w.PA1)


def test_roll_down_false_hides_the_edge_and_what_is_below_it(tree):
    w = tree
    user = holder(w, "project-manager", on_project(w.PA))[0]
    assert ids(project_node(w, granted(w, user), w.PA).rows) == [w.SA.id]
    w.identity.register_scope(
        ScopeType.PROJECT, w.SA.id, ScopeType.PROJECT, w.PA.id, roll_down=False
    )
    node = project_node(w, granted(w, user), w.PA)
    assert node.rows == [] and node.project.totals == node.own
    # From the unit, the recursion stops at the same edge.
    [listed] = unit_node(w, granted(w, user), w.bu_a).rows
    assert money(listed.totals) == own_balance(w.db, w.PA)
    # A separate grant further down is not counted under PA, and opens on its own.
    w.identity.grant_role(user, w.roles["project-manager"].id, on_project(w.SAA))
    node = project_node(w, granted(w, user), w.PA)
    assert node.rows == [] and node.project.totals == node.own
    [listed] = unit_node(w, granted(w, user), w.bu_a).rows
    assert money(listed.totals) == own_balance(w.db, w.PA)
    assert money(project_node(w, granted(w, user), w.SAA).own) == own_balance(w.db, w.SAA)


def test_service_filters_even_below_the_target(tree):
    w = tree
    below = viewer(w, on_project(w.SA))
    node = unit_node(w, below, w.bu_a)
    assert (node.rows, node.units, node.unit.totals) == ([], [], [])
    refused(lambda: project_node(w, below, w.PA))
    refused(lambda: document_page(w.db, below, w.PA.id))
    assert project_node(w, below, w.SA).project.id == w.SA.id


def test_a_project_holder_sees_no_child_unit(tree):
    w = tree
    node = unit_node(w, viewer(w, on_project(w.PA)), w.bu_a)
    assert node.units == [] and ids(node.rows) == [w.PA.id]


def test_revocation_applies_at_the_next_read(tree):
    w = tree
    user, assignment = holder(w, "executive-viewer", bu(w.bu_a))
    assert unit_node(w, granted(w, user), w.bu_a).rows
    assert w.identity.revoke_role(assignment.id)
    node = unit_node(w, granted(w, user), w.bu_a)
    assert node.rows == [] and node.unit.totals == []


def test_a_forged_grant_never_crosses_the_tenant(tree):
    w = tree
    forged = organization_grant(w)
    node = org_node(w, forged, org=w.db[2])
    [x] = node.rows
    assert x.code == "X" and money(node.totals) == own_balance(w.db, w.PX, org=w.db[2])
    refused(lambda: unit_node(w, forged, w.bu_a, org=w.db[2]))
    refused(lambda: project_node(w, forged, w.PA, org=w.db[2]))
    refused(lambda: document_page(w.db, forged, w.PA.id, org=w.db[2]))


# -- routes -------------------------------------------------------------------------------


def as_role(db, roles, identity, grants, paths):
    """Give the MFA-verified admin exactly the given grants, then GET the paths."""

    async def reads():
        async with client(app) as browser:
            await login(browser)
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                )
            for role, target in grants:
                identity.grant_role(db[3], roles[role].id, target)
            return [await browser.get(path, params=params) for path, params in paths]

    return asyncio.run(reads())


def route_reads(w, role, target, paths):
    return as_role(w.db, w.roles, w.identity, [(role, target)], paths)


def matrix_paths(w):
    return [
        (DRILL, {}),
        (f"{DRILL}/units/{w.bu_a.id}", {}),
        (f"{DRILL}/units/{w.bu_b.id}", {}),
        (f"{DRILL}/projects/{w.PA.id}", {}),
        (f"{DRILL}/projects/{w.PB.id}", {}),
        (f"{DRILL}/projects/{w.PA.id}/documents", {}),
        (f"/api/v1/projects/{w.PA.id}/ledger", {"source_type": "system"}),
    ]


REPORT_AND_LEDGER = (403, 200, 404, 200, 404, 200, 200)


@pytest.mark.parametrize(
    ("role", "statuses"),
    [
        (role, REPORT_AND_LEDGER)
        for role in (
            "organization-administrator",
            "project-administrator",
            "project-manager",
            "budget-finance-user",
            "auditor",
        )
    ]
    + [("executive-viewer", (403, 200, 404, 200, 404, 200, 403))]
    + [("purchasing-user", (403, 403, 404, 403, 404, 403, 200))]
    + [
        (role, (403, 403, 404, 403, 404, 403, 403))
        for role in (
            "requestor",
            "approver",
            "sourcing-specialist",
            "vendor-manager",
            "warehouse-asset-user",
        )
    ],
)
def test_route_matrix_for_a_role_at_one_unit(tree, role, statuses):
    w = tree
    responses = route_reads(w, role, bu(w.bu_a), matrix_paths(w))
    assert tuple(r.status_code for r in responses) == statuses, [r.text for r in responses]
    if statuses[1] != 200:
        return
    grant = granted(w, w.db[3])
    for response, model in (
        (responses[1], unit_node(w, grant, w.bu_a)),
        (responses[3], project_node(w, grant, w.PA)),
        (responses[5], document_page(w.db, grant, w.PA.id)),
    ):
        got, want = response.json(), model.model_dump(mode="json")
        for body in (got, want):
            body.pop("refreshed_at")
            # Document identity depends on the other two permissions; tested per role below.
            if "project_id" in body:
                body["rows"] = [{**r, "document_id": None, "number": None} for r in body["rows"]]
        assert got == want


@pytest.mark.parametrize(
    "role",
    [
        "organization-administrator",
        "project-administrator",
        "project-manager",
        "budget-finance-user",
        "auditor",
        "executive-viewer",
    ],
)
def test_organization_grant_opens_the_organization_node(tree, role):
    w = tree
    [response] = route_reads(w, role, AuthorizationTarget.organization(w.db[1]), [(DRILL, {})])
    assert response.status_code == 200, response.text
    assert {str(u) for u in (w.bu_a.id, w.bu_b.id, w.a1.id)} <= {
        r["id"] for r in response.json()["rows"]
    }


def test_unit_holder_opens_its_child_unit(tree):
    w = tree
    opened, parent = route_reads(
        w,
        "executive-viewer",
        bu(w.bu_a),
        [(f"{DRILL}/units/{w.a1.id}", {}), (f"{DRILL}/units/{w.bu_a.id}", {})],
    )
    assert opened.status_code == 200, opened.text
    assert [r["id"] for r in opened.json()["rows"]] == [str(w.PA1.id)]
    assert [u["id"] for u in parent.json()["units"]] == [str(w.a1.id)]


def test_revoked_caller_gets_404_from_the_route(tree):
    w = tree
    [response] = as_role(w.db, w.roles, w.identity, [], [(f"{DRILL}/units/{w.bu_a.id}", {})])
    assert response.status_code == 404, response.text


def test_rows_are_filtered_even_if_the_target_guard_passes(tree, monkeypatch):
    w = tree
    monkeypatch.setattr(flo.kernel.authz, "_decide", lambda *_: None)
    [node] = route_reads(w, "executive-viewer", bu(w.bu_a), [(DRILL, {})])
    assert node.status_code == 200, node.text
    assert {r["id"] for r in node.json()["rows"]} == {str(w.bu_a.id), str(w.a1.id)}


def test_a_hidden_project_is_404_even_if_the_target_guard_passes(tree, monkeypatch):
    w = tree
    monkeypatch.setattr(flo.kernel.authz, "_decide", lambda *_: None)
    paths = [(f"{DRILL}/projects/{w.PA.id}", {}), (f"{DRILL}/projects/{w.PA.id}/documents", {})]
    responses = route_reads(w, "executive-viewer", on_project(w.SA), paths)
    assert [r.status_code for r in responses] == [404, 404], [r.text for r in responses]


def test_foreign_tenant_routes_are_404(tree):
    w = tree
    responses = route_reads(
        w,
        "organization-administrator",
        AuthorizationTarget.organization(w.db[1]),
        [
            (f"{DRILL}/units/{w.PX.bu_id}", {}),
            (f"{DRILL}/projects/{w.PX.id}", {}),
            (f"{DRILL}/projects/{w.PX.id}/documents", {}),
            (f"/api/v1/projects/{w.PX.id}/ledger", {"source_type": "system"}),
        ],
    )
    assert [r.status_code for r in responses] == [404] * 4, [r.text for r in responses]


# -- documents ----------------------------------------------------------------------------


@pytest.fixture
def bought(lifecycle_db):
    """A reserved requisition with an issued, committed purchase order."""
    db, _ = lifecycle_db
    po, row = issued(db)
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = {str(code): role for code, role in identity.seed_baseline_roles().items()}
    projects = [
        r[0]
        for r in sql(
            db,
            "SELECT DISTINCT project_id FROM ledger_entry WHERE org_id=%s ORDER BY 1",
            (db[1],),
        )
    ]
    sourced = {
        kind: set(
            r[0]
            for r in sql(
                db,
                "SELECT DISTINCT project_id FROM ledger_entry WHERE source_type=%s",
                (kind,),
            )
        )
        for kind in ("requisition", "purchase_order")
    }
    assert sourced["requisition"] and sourced["purchase_order"]
    return db, po, row, identity, roles, projects, sourced


def sums_by_bucket(rows):
    return {b: sum((Decimal(r[b]) for r in rows), Decimal(0)) for b in BUCKETS}


def test_document_rows_reconcile_and_name_their_documents(bought):
    db, po, row, _, _, projects, sourced = bought
    grant = GrantedScopes(db[3], True, frozenset(), frozenset())
    seen = set()
    for project_id in projects:
        page = document_page(db, grant, project_id)
        rows = [r.model_dump() for r in page.rows]
        own = balance_query(db[0], Scope(db[1]), project_id)
        assert sums_by_bucket(rows) == {b: Decimal(getattr(own, b)) for b in BUCKETS}
        for r in page.rows:
            if r.source_type not in ("requisition", "purchase_order"):
                assert (r.document_id, r.number) == (None, None)
                continue
            source = row.id if r.source_type == "requisition" else po.id
            number = row.number if r.source_type == "requisition" else po.number
            assert (r.document_id, r.number) == (source, number)
            posted = entries_for_source(db[0], Scope(db[1]), r.source_type, source)
            for bucket in BUCKETS:
                assert Decimal(getattr(r, bucket)) == sum(
                    (
                        Decimal(e.amount)
                        for e in posted
                        if e.project_id == project_id and e.bucket == bucket
                    ),
                    Decimal(0),
                )
            seen.add(r.source_type)
        walked, cursor = [], None
        while True:
            part = document_page(db, grant, project_id, cursor=cursor, size=1)
            walked += part.rows
            cursor = part.next_cursor
            if cursor is None:
                break
        assert walked == page.rows
    assert seen == {"requisition", "purchase_order"}


def unit_of(db, po):
    return sql(db, "SELECT unit_id FROM purchase_order WHERE id=%s", (po.id,))[0][0]


# (requisition identified, PO identified); None: the documents route is 403.
DOCUMENT_TABLE = {
    "organization-administrator": (True, True),
    "auditor": (True, True),
    "project-manager": (True, False),
    "project-administrator": (False, False),
    "budget-finance-user": (False, False),
    "executive-viewer": (False, False),
    "requestor": None,
    "approver": None,
    "sourcing-specialist": None,
    "purchasing-user": None,
    "vendor-manager": None,
    "warehouse-asset-user": None,
}


def check_documents(bought, role, target, identified, projects):
    db, po, row, identity, roles, _, _ = bought
    responses = as_role(
        db,
        roles,
        identity,
        [(role, target)],
        [(f"{DRILL}/projects/{p}/documents", {}) for p in projects],
    )
    if identified is None:
        assert [r.status_code for r in responses] == [403] * len(projects)
        return
    found = set()
    for project_id, response in zip(projects, responses, strict=True):
        assert response.status_code == 200, response.text
        rows = response.json()["rows"]
        own = balance_query(db[0], Scope(db[1]), project_id)
        assert sums_by_bucket(rows) == {b: Decimal(getattr(own, b)) for b in BUCKETS}
        for r in rows:
            kind = r["source_type"]
            if kind not in ("requisition", "purchase_order"):
                continue
            source, number, shown = (
                (row.id, row.number, identified[0])
                if kind == "requisition"
                else (po.id, po.number, identified[1])
            )
            assert (r["document_id"], r["number"]) == (
                (str(source), number) if shown else (None, None)
            ), (role, kind)
            found.add(kind)
    assert found


@pytest.mark.parametrize("role", sorted(DOCUMENT_TABLE))
def test_document_identity_per_role_at_the_unit(bought, role):
    db, po, row, _, _, projects, _ = bought
    unit_id: UUID = unit_of(db, po)
    assert row.bu_id == unit_id
    check_documents(
        bought, role, AuthorizationTarget(ScopeType.BU, unit_id), DOCUMENT_TABLE[role], projects
    )


def test_project_manager_at_the_requisition_project_never_sees_the_po(bought):
    db, _, row, _, _, _, sourced = bought
    assert row.project_id is not None
    [project_id] = [
        r[0] for r in sql(db, "SELECT project_id FROM requisition WHERE id=%s", (row.id,))
    ]
    assert project_id in sourced["requisition"]
    check_documents(
        bought,
        "project-manager",
        AuthorizationTarget(ScopeType.PROJECT, project_id),
        (True, False),
        [project_id],
    )


def test_ledger_source_filters(bought):
    db, po, _, identity, roles, _, sourced = bought
    [project_id] = sourced["purchase_order"]
    path = f"/api/v1/projects/{project_id}/ledger"
    one, system, other, everything, bad = as_role(
        db,
        roles,
        identity,
        [("auditor", AuthorizationTarget.organization(db[1]))],
        [
            (path, {"source_type": "purchase_order", "source_id": str(po.id)}),
            (path, {"source_type": "system"}),
            (path, {"source_id": str(uuid4())}),
            (path, {}),
            (path, {"source_type": "nope"}),
        ],
    )
    posted = {
        e.id
        for e in entries_for_source(db[0], Scope(db[1]), "purchase_order", po.id)
        if e.project_id == project_id
    }
    assert posted and {e["id"] for e in one.json()["entries"]} == posted
    assert not posted & {e["id"] for e in system.json()["entries"]}
    assert other.json()["entries"] == []
    assert len(everything.json()["entries"]) > len(posted)
    assert bad.status_code == 422
