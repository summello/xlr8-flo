"""RPT-012, SEC-008 (E15-S03): report figures cover only the rows the reader may see."""

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

import flo.kernel.authz
from flo.api.health import app
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.service import balance_query, budget_summary
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.identity.resolver import AuthorizationResolver
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.reporting import service
from flo.modules.reporting.schemas import KpiScope
from tests.isolation.test_real_sessions import client, login
from tests.reporting.test_summaries import active, post, refresh
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import unit
from tests.requisitions.test_lifecycle import sql

ORG = KpiScope(kind="organization", id=None)
CODES = ["budget.allocated", "budget.reserved", "budget.actual", "budget.utilization"]
RATE = Decimal("1.10")  # EUR to USD
# (allocation, reservation, actual) per project, all distinct
POSTED = {
    "PA": ("1000", "100", "11"),
    "SA": ("300", "30", "7"),
    "PB": ("500", "50", "5"),
    "GONE": ("60", "6", "3"),
    "PX": ("8000", "800", "80"),
}
ALL_ORG_ROLES = (
    "organization-administrator",
    "project-administrator",
    "project-manager",
    "budget-finance-user",
    "auditor",
)


@pytest.fixture
def world(header_db):
    db = header_db
    bu_a, bu_b = unit(db, "A"), unit(db, "B")
    pa = active(db, bu_a)
    rows = {
        "PA": pa,
        "SA": active(db, bu_a, parent=pa),
        "PB": active(db, bu_b, currency="EUR"),
        "GONE": active(db, bu_a),
        "PX": active(db, unit(db, "X", org=db[2]), org=db[2]),
    }
    for name, row in rows.items():
        for kind, amount in zip(("allocation", "reservation", "actual"), POSTED[name], strict=True):
            post(db, row, kind, amount, org=db[2] if name == "PX" else None)
    sql(
        db,
        "UPDATE project SET status='abandoned', source_requisition_id=gen_random_uuid() "
        "WHERE id=%s RETURNING id",
        (rows["GONE"].id,),
    )
    db[0].execute(
        "INSERT INTO fx_rate (base, quote, rate, effective_date, source, fetched_at) "
        "VALUES ('EUR', 'USD', %s, CURRENT_DATE - 1, 'ECB', now())",
        (RATE,),
    )
    assert refresh(db) == "refreshed"
    assert refresh(db, org=db[2]) == "refreshed"
    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = {str(code): role for code, role in identity.seed_baseline_roles().items()}
    return SimpleNamespace(db=db, bu_a=bu_a, bu_b=bu_b, identity=identity, roles=roles, **rows)


def bu(row):
    return AuthorizationTarget(ScopeType.BU, row.id)


def on_project(row):
    return AuthorizationTarget(ScopeType.PROJECT, row.id)


def holder(w, role, target):
    user = uuid4()
    w.db[0].execute(
        "INSERT INTO identity (id, email, password_hash) VALUES (%s, %s, %s)",
        (user, f"{user}@example.test", "$argon2id$authz-test-placeholder"),
    )
    assignment = w.identity.grant_role(user, w.roles[role].id, target)
    return user, assignment


def granted(w, user, permission="report.view"):
    with tenant_transaction(w.db[0], Scope(w.db[1])):
        return AuthorizationResolver(w.db[0], Scope(w.db[1])).granted_scopes(user, permission)


def viewer(w, target, role="executive-viewer"):
    return granted(w, holder(w, role, target)[0])


def expected(*names, rate_pb=True):
    """Bucket sums in USD (allocated, reserved, actual) over the named projects."""
    sums = [Decimal(0)] * 3
    for name in names:
        factor = RATE if name == "PB" and rate_pb else Decimal(1)
        sums = [s + Decimal(a) * factor for s, a in zip(sums, POSTED[name], strict=True)]
    return tuple(format(s, ".4f") for s in sums)


def summary(w, grant, unit_id=None, org=None):
    return budget_summary(w.db[0], Scope(org or w.db[1]), unit_id, granted=grant)


def day_totals(w, grant, unit_id=None, start=None, end=None, org=None):
    return service.ledger_day_totals(
        w.db[0], Scope(org or w.db[1]), unit_id, start, end, granted=grant
    )


def kpis(w, grant, target=ORG, org=None):
    return {
        v.code: v
        for v in service.values(w.db[0], Scope(org or w.db[1]), CODES, target, granted=grant)
    }


def by_currency(rows):
    return {r.currency: (r.allocated, r.reserved, r.actual) for r in rows}


def kpi_sums(result):
    return tuple(result[f"budget.{b}"].value for b in ("allocated", "reserved", "actual"))


def assert_sees(w, grant, *names, org=None):
    """All three reads return exactly the named projects' figures."""
    want = {}
    if usd := [n for n in names if n != "PB"]:
        want["USD"] = expected(*usd)
    if "PB" in names:
        want["EUR"] = expected("PB", rate_pb=False)
    assert by_currency(summary(w, grant, org=org).totals) == want
    assert by_currency(day_totals(w, grant, org=org).totals) == want
    result = kpis(w, grant, org=org)
    assert kpi_sums(result) == expected(*names)
    fx = result["budget.allocated"].fx
    assert [f.from_currency for f in fx] == (["EUR"] if "PB" in names else [])


def organization_grant(w):
    return GrantedScopes(w.db[3], True, frozenset(), frozenset())


# Rows


def test_organization_holder_sees_every_row(world):
    w = world
    grant = viewer(w, AuthorizationTarget.organization(w.db[1]))
    assert_sees(w, grant, "PA", "SA", "PB")
    everything = organization_grant(w)
    assert summary(w, grant) == summary(w, everything)
    assert day_totals(w, grant) == day_totals(w, everything)
    assert by_currency(summary(w, grant).abandoned) == {"USD": expected("GONE")}


def test_unit_holder_sees_its_projects_and_no_trace_of_the_others(world):
    w = world
    grant = viewer(w, bu(w.bu_a))
    assert_sees(w, grant, "PA", "SA")
    assert by_currency(summary(w, grant).abandoned) == {"USD": expected("GONE")}
    # The unit filter intersects with the grant.
    assert summary(w, grant, w.bu_b.id).totals == []
    assert day_totals(w, grant, w.bu_b.id).totals == []
    allocated, reserved, actual = (Decimal(v) for v in expected("PA", "SA"))
    ratio = kpis(w, grant)["budget.utilization"].value
    assert ratio == format((reserved + actual) / allocated, ".2f")


def test_project_holder_follows_roll_down(world):
    w = world
    user = holder(w, "executive-viewer", on_project(w.PA))[0]
    assert_sees(w, granted(w, user), "PA", "SA")
    w.identity.register_scope(
        ScopeType.PROJECT, w.SA.id, ScopeType.PROJECT, w.PA.id, roll_down=False
    )
    assert_sees(w, granted(w, user), "PA")
    assert summary(w, granted(w, user)).abandoned == []


def test_sub_project_holder_sees_only_it(world):
    w = world
    grant = viewer(w, on_project(w.SA))
    assert_sees(w, grant, "SA")
    with pytest.raises(ProblemError) as refused:
        kpis(w, grant, KpiScope(kind="project", id=w.PA.id))
    assert refused.value.code == ErrorCode.NOT_FOUND
    own = kpis(w, grant, KpiScope(kind="project", id=w.SA.id))
    assert kpi_sums(own) == expected("SA")


def test_no_grant_reads_like_an_empty_organization(world):
    w = world
    grant = viewer(w, bu(w.bu_a), "requestor")
    assert not grant
    read = summary(w, grant)
    assert (read.totals, read.abandoned) == ([], [])
    assert day_totals(w, grant).totals == []
    result = kpis(w, grant)
    assert kpi_sums(result) == ("0.0000",) * 3
    assert result["budget.utilization"].value is None
    assert result["budget.allocated"].fx == []


def test_range_equals_the_balance_queries_of_the_visible_projects(world):
    w = world
    start, end = date(2026, 4, 1), date(2026, 6, 30)
    for row in (w.PA, w.SA, w.PB):
        post(w.db, row, amount="9999", day=date(2026, 7, 1))
    assert refresh(w.db) == "refreshed"
    want = sum(
        Decimal(balance_query(w.db[0], Scope(w.db[1]), r.id, "range", None, start, end).allocated)
        for r in (w.PA, w.SA)
    )
    [row] = day_totals(w, viewer(w, bu(w.bu_a)), None, start, end).totals
    assert (row.currency, row.allocated) == ("USD", format(want, ".4f"))


def test_revocation_applies_at_the_next_read_without_a_refresh(world):
    w = world
    user, assignment = holder(w, "executive-viewer", bu(w.bu_a))
    assert_sees(w, granted(w, user), "PA", "SA")
    assert w.identity.revoke_role(assignment.id)
    assert_sees(w, granted(w, user))
    assert service.summary_status(w.db[0], Scope(w.db[1])).status == "current"


# TEN-010


def test_a_forged_grant_never_crosses_the_tenant(world):
    w = world
    forged = GrantedScopes(w.db[3], False, frozenset(), frozenset({w.PA.id}))
    assert_sees(w, forged, org=w.db[2])
    assert_sees(w, organization_grant(w), "PX", org=w.db[2])


# Routes


def route_reads(w, role, target):
    """Give the MFA-verified admin exactly one role, then read the six routes."""
    db = w.db

    async def reads():
        async with client(app) as browser:
            await login(browser)
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                )
            w.identity.grant_role(db[3], w.roles[role].id, target)
            kpi = "/api/v1/reporting/kpis/budget.allocated/values"
            budget = "/api/v1/budget/summary"
            return [
                await browser.get(path, params=params)
                for path, params in (
                    (kpi, {"unit_id": str(w.bu_a.id)}),
                    (kpi, {"unit_id": str(w.bu_b.id)}),
                    (kpi, {}),
                    (kpi, {"project_id": str(w.PB.id)}),
                    (budget, {"unit_id": str(w.bu_a.id)}),
                    (budget, {}),
                )
            ]

    return asyncio.run(reads())


@pytest.mark.parametrize(
    ("role", "statuses"),
    [(role, (200, 404, 403, 404, 200, 403)) for role in ALL_ORG_ROLES]
    + [("executive-viewer", (200, 404, 403, 404, 403, 403))]
    + [("purchasing-user", (403, 404, 403, 404, 200, 403))]
    + [
        (role, (403, 404, 403, 404, 403, 403))
        for role in (
            "requestor",
            "approver",
            "sourcing-specialist",
            "vendor-manager",
            "warehouse-asset-user",
        )
    ],
)
def test_route_matrix_for_a_role_at_one_unit(world, role, statuses):
    w = world
    responses = route_reads(w, role, bu(w.bu_a))
    assert tuple(r.status_code for r in responses) == statuses, [r.text for r in responses]
    if statuses[0] == 200:
        assert responses[0].json()["value"] == expected("PA", "SA")[0]
    if statuses[4] == 200:
        assert by_currency_json(responses[4]) == {"USD": expected("PA", "SA")[0]}


def by_currency_json(response):
    return {r["currency"]: r["allocated"] for r in response.json()["totals"]}


@pytest.mark.parametrize("role", [*ALL_ORG_ROLES, "executive-viewer"])
def test_organization_grant_reads_the_organization_kpi(world, role):
    w = world
    response = route_reads(w, role, AuthorizationTarget.organization(w.db[1]))[2]
    assert response.status_code == 200, response.text
    assert response.json()["value"] == expected("PA", "SA", "PB")[0]


@pytest.mark.parametrize(("role", "read"), [("executive-viewer", 2), ("purchasing-user", 5)])
def test_rows_are_filtered_even_if_the_target_guard_passes(world, monkeypatch, role, read):
    w = world
    monkeypatch.setattr(flo.kernel.authz, "_decide", lambda *_: None)
    response = route_reads(w, role, bu(w.bu_a))[read]
    assert response.status_code == 200, response.text
    if read == 2:
        assert response.json()["value"] == expected("PA", "SA")[0]
    else:
        assert by_currency_json(response) == {"USD": expected("PA", "SA")[0]}


def test_summary_status_is_not_served_below_organization_level(world):
    w = world
    db = w.db

    async def read():
        async with client(app) as browser:
            await login(browser)
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                )
            w.identity.grant_role(db[3], w.roles["executive-viewer"].id, bu(w.bu_a))
            return await browser.get("/api/v1/reporting/summaries")

    assert asyncio.run(read()).status_code == 403


# "Your projects" (D-56)

MINE = {"kind": "mine", "id": None}
VALUES = "/api/v1/reporting/kpis/{}/mine"
SERIES = "/api/v1/reporting/time-series"
LIFE = {"grain": "range", "period": "life"}
MINE_VALUES = [(VALUES.format(f"budget.{b}"), {}) for b in ("allocated", "reserved", "actual")]


def reads_as(w, role, target, calls, after_login=lambda: None):
    """Give the MFA-verified admin exactly one role (or none), then GET each (path, params)."""
    db = w.db

    async def reads():
        async with client(app) as browser:
            await login(browser)
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                )
            if role is not None:
                w.identity.grant_role(db[3], w.roles[role].id, target)
            after_login()
            return [await browser.get(path, params=params) for path, params in calls]

    return asyncio.run(reads())


def mine_values(responses):
    assert [r.status_code for r in responses] == [200] * 3, [r.text for r in responses]
    assert [r.json()["scope"] for r in responses] == [MINE] * 3
    return tuple(r.json()["value"] for r in responses)


def bucket_sums(response):
    assert response.status_code == 200, response.text
    assert response.json()["scope"] == MINE
    [bucket] = response.json()["buckets"]
    return tuple(bucket[b] for b in ("allocated", "reserved", "actual"))


@pytest.mark.parametrize(
    ("target", "names"),
    [
        (lambda w: bu(w.bu_a), ("PA", "SA")),
        (lambda w: on_project(w.SA), ("SA",)),
        (lambda w: AuthorizationTarget.organization(w.db[1]), ("PA", "SA", "PB")),
    ],
    ids=["unit", "sub-project", "organization"],
)
def test_my_scope_covers_exactly_the_grant(world, target, names):
    w = world
    other = {"unit_id": str(w.bu_b.id)}  # not a parameter of these routes: ignored
    calls = MINE_VALUES + [(path, other) for path, _ in MINE_VALUES]
    calls += [(f"{SERIES}/mine", LIFE | other)]
    responses = reads_as(w, "executive-viewer", target(w), calls)
    assert mine_values(responses[:3]) == expected(*names)
    assert mine_values(responses[3:6]) == expected(*names)
    assert bucket_sums(responses[6]) == expected(*names)


def test_my_series_equals_the_organization_series_for_an_organization_holder(world):
    w = world
    ytd = {"grain": "range", "period": "ytd"}
    calls = [(f"{SERIES}/mine", ytd), (SERIES, ytd)]
    target = AuthorizationTarget.organization(w.db[1])
    mine, organization = reads_as(w, "executive-viewer", target, calls)
    assert mine.status_code == organization.status_code == 200, mine.text
    assert mine.json() == organization.json() | {"scope": MINE}


def test_my_scope_refusals_and_unchanged_organization_guards(world):
    w = world
    calls = [
        (VALUES.format("budget.nope"), {}),
        (VALUES.format("budget.allocated"), {"period": "ytd"}),
        ("/api/v1/reporting/kpis/budget.allocated/values", {}),
        (SERIES, LIFE),
    ]
    unknown, ytd, values, series = reads_as(w, "executive-viewer", bu(w.bu_a), calls)
    assert unknown.status_code == 404
    assert ytd.status_code == 422, ytd.text
    assert ytd.json()["checks"]["problem"] == "unsupported_period"
    assert (values.status_code, series.status_code) == (403, 403)  # D-35


@pytest.mark.parametrize("role", ["requestor", None])
def test_my_scope_needs_a_report_view_grant(world, role):
    calls = [MINE_VALUES[0], (f"{SERIES}/mine", LIFE)]
    responses = reads_as(world, role, bu(world.bu_a), calls)
    assert [r.status_code for r in responses] == [403, 403], [r.text for r in responses]


def test_my_scope_stays_in_the_session_tenant(world):
    w = world

    def grant_in_the_other_organization():
        other = IdentityAuthorizationService(w.db[0], Scope(w.db[2]), w.db[3])
        roles = {str(code): role for code, role in other.seed_baseline_roles().items()}
        target = AuthorizationTarget(ScopeType.BU, w.PX.bu_id)
        other.grant_role(w.db[3], roles["executive-viewer"].id, target)

    calls = MINE_VALUES + [(f"{SERIES}/mine", LIFE)]
    responses = reads_as(w, "executive-viewer", bu(w.bu_a), calls, grant_in_the_other_organization)
    assert mine_values(responses[:3]) == expected("PA", "SA")
    assert bucket_sums(responses[3]) == expected("PA", "SA")
