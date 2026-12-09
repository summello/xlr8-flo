"""RPT-001/006, D-22: KPI values through the real routes and the service, real Postgres."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import httpx
import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from flo.api.reporting import router
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.models import LedgerType
from flo.modules.identity.models import AuthorizationTarget, ScopeType
from flo.modules.org.schemas import BaseCurrencyPut
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.reporting import service
from flo.modules.reporting.schemas import KpiScope
from tests.authz.conftest import ROOT, load_migration
from tests.authz.conftest import authorization_database as authorization_database
from tests.authz.test_effective_access import grant_permissions
from tests.authz.test_resolver import insert_identity, service_for
from tests.budget.test_allocation import allocation_db as allocation_db
from tests.budget.test_allocation import app as budget_app
from tests.budget.test_allocation import project
from tests.budget.test_balance_queries import seed as seed_fiscal_year
from tests.budget.test_post_entry import posting_db as posting_db
from tests.isolation.conftest import tenant_database as tenant_database
from tests.org.conftest import correlation as correlation
from tests.org.conftest import org_database as org_database
from tests.projects.conftest import project_db as project_db
from tests.projects.conftest import service as project_service
from tests.projects.conftest import unit

FX = load_migration(ROOT / "migrations/20261008_0028_fx.py", "reporting_fx")
CODES = (
    "budget.allocated",
    "budget.reserved",
    "budget.committed",
    "budget.actual",
    "budget.available",
    "budget.utilization",
)
ORG = KpiScope(kind="organization", id=None)
ALL = GrantedScopes(uuid4(), True, frozenset(), frozenset())


@pytest.fixture
def kpi_db(allocation_db):
    db = allocation_db
    FX.upgrade(db.connection)
    OrgService(db.connection, Scope(db.org_a), db.actor_id).set_base_currency(
        BaseCurrencyPut(currency="USD")
    )
    grant_permissions(db, db.actor_id, "report.view")
    try:
        yield db
    finally:
        FX.downgrade(db.connection)


def make(db, bu, currency="USD", parent=None, name="P"):
    row = project_service(db).create(
        ProjectCreate(
            bu_id=bu.id,
            name=name,
            department_code="D",
            ledger_account_code="L",
            parent_id=parent.id if parent else None,
        )
    )
    if currency != row.currency:  # D-22: a non-base project predates the rule
        with tenant_transaction(db.connection, Scope(db.org_a)):
            for table, key in (("project", "id"), ("project_balance", "project_id")):
                db.connection.execute(
                    f"UPDATE {table} SET currency=%s WHERE {key}=%s", (currency, row.id)
                )
        row = row.model_copy(update={"currency": currency})
    db.connection.execute("UPDATE project SET status='active' WHERE id=%s", (row.id,))
    return row


def balances(db, row, allocated, reserved="0", committed="0", actual="0"):
    with tenant_transaction(db.connection, Scope(db.org_a)):
        db.connection.execute(
            "UPDATE project_balance SET allocated=%s,reserved=%s,committed=%s,actual=%s "
            "WHERE project_id=%s",
            (allocated, reserved, committed, actual, row.id),
        )


def db_today(db):
    return db.connection.execute("SELECT (now() AT TIME ZONE 'UTC')::date").fetchone()[0]


def rates(db, day, **quotes):
    for quote, rate in quotes.items():
        db.connection.execute(
            "INSERT INTO fx_rate (base, quote, rate, effective_date, source, fetched_at) "
            "VALUES ('EUR', %s, %s, %s, 'ECB', now())",
            (quote, Decimal(rate), day),
        )


def evaluate(db, target=ORG, codes=CODES, **kwargs):
    return {
        v.code: v
        for v in service.values(
            db.connection, Scope(db.org_a), codes, target, granted=ALL, **kwargs
        )
    }


def amounts(result):
    return {code: v.value for code, v in result.items()}


def http(db, path, params=None, viewer=None):
    app = budget_app(db, viewer)
    app.include_router(router)

    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://testserver"
        ) as client:
            return await client.get("/api/v1/reporting/kpis" + path, params=params or {})

    return asyncio.run(send())


def test_definitions_list_every_rpt006_field_for_both_audiences(kpi_db):
    for params in ({}, {"audience": "executive"}, {"audience": "operational"}):
        response = http(kpi_db, "/", params)
        assert response.status_code == 200, response.text
        listed = response.json()
        assert [k["code"] for k in listed] == sorted(CODES)
        for kpi in listed:
            for field in ("name", "definition", "source", "calculation", "currency_basis"):
                assert kpi[field].strip()
            assert kpi["refresh"] == "live" and kpi["version"] == 1
            assert kpi["time_basis"]["organization"] == ["life"]
            assert "ytd" in kpi["time_basis"]["project"]
    assert http(kpi_db, "/", {"audience": "board"}).status_code == 422


def test_golden_table_converts_eur_excludes_abandoned_and_returns_the_rate(kpi_db):
    db = kpi_db
    bu = unit(db)
    usd = make(db, bu, name="Usd")
    sub = make(db, bu, parent=usd, name="Sub")
    eur = make(db, bu, "EUR", name="Eur")
    gone = make(db, bu, name="Gone")
    other_bu = make(db, unit(db, "OTHER"), name="Elsewhere")
    balances(db, usd, "1000", "100", "200", "300")
    balances(db, sub, "200.50", "10.25", "20", "5")
    balances(db, eur, "100.00", "10.10", "20.20", "30.30")
    balances(db, gone, "9999", "9999", "9999", "9999")
    balances(db, other_bu, "7", "1", "1", "1")
    db.connection.execute(
        "UPDATE project SET status='abandoned', source_requisition_id=gen_random_uuid() "
        "WHERE id=%s",
        (gone.id,),
    )
    today = db_today(db)
    rates(db, today, USD="1.10")
    result = evaluate(db, KpiScope(kind="unit", id=bu.id))
    assert amounts(result) == {
        "budget.allocated": "1310.5000",
        "budget.reserved": "121.3600",
        "budget.committed": "242.2200",
        "budget.actual": "338.3300",
        "budget.available": "608.5900",
        "budget.utilization": "0.54",
    }
    first = result["budget.allocated"]
    assert first.currency == "USD" and first.as_of == today and first.refresh == "live"
    assert [(f.from_currency, f.rate, f.effective_date, f.source) for f in first.fx] == [
        ("EUR", "1.10000000", today, "ECB")
    ]
    whole = evaluate(db)
    assert whole["budget.allocated"].value == "1317.5000"  # the other unit joins the organization


def test_a_euro_project_adds_one_point_one_times_its_amount_not_the_inverse(kpi_db):
    db = kpi_db
    eur = make(db, unit(db), "EUR")
    balances(db, eur, "100.00")
    rates(db, db_today(db), USD="1.10")
    assert evaluate(db, codes=["budget.allocated"])["budget.allocated"].value == "110.0000"


def test_rate_falls_back_to_the_latest_published_date_and_says_which(kpi_db):
    db = kpi_db
    balances(db, make(db, unit(db), "EUR"), "100.00")
    rates(db, db_today(db) - timedelta(days=3), USD="1.20")
    value = evaluate(db, codes=["budget.allocated"])["budget.allocated"]
    assert value.value == "120.0000"
    assert value.fx[0].effective_date == db_today(db) - timedelta(days=3)


def test_no_rate_at_all_for_a_euro_project_is_a_422(kpi_db):
    db = kpi_db
    balances(db, make(db, unit(db), "EUR"), "100.00")
    with pytest.raises(ProblemError) as caught:
        evaluate(db)
    assert caught.value.checks == {"problem": "fx_rate_missing"}


def test_base_currency_only_needs_no_rates(kpi_db):
    db = kpi_db
    balances(db, make(db, unit(db)), "100.00")
    value = evaluate(db, codes=["budget.allocated"])["budget.allocated"]
    assert (value.value, value.fx) == ("100.0000", [])


def test_available_is_derived_after_conversion_to_the_minor_unit(kpi_db):
    db = kpi_db
    balances(db, make(db, unit(db), "EUR"), "0.05", "0.02", "0.02", "0")
    rates(db, db_today(db), USD="1.10")
    result = amounts(evaluate(db))
    converted = [
        Decimal(result[f"budget.{b}"]) for b in ("allocated", "reserved", "committed", "actual")
    ]
    assert Decimal(result["budget.available"]) == converted[0] - sum(converted[1:])
    # Converting the 0.01 available directly would give 0.01; the identity says 0.02.
    assert result["budget.available"] == "0.0200"


def test_unset_base_currency_with_a_project_is_a_409(kpi_db):
    db = kpi_db
    make(db, unit(db))
    with tenant_transaction(db.connection, Scope(db.org_a)):
        db.connection.execute("UPDATE organization SET base_currency = NULL")
    with pytest.raises(ProblemError) as caught:
        evaluate(db)
    assert caught.value.checks == {"problem": "base_currency_unset"}
    assert http(db, "/budget.allocated/values").status_code == 409


def test_utilization_is_null_at_zero_allocated_and_a_ratio_otherwise(kpi_db):
    db = kpi_db
    row = make(db, unit(db))
    assert evaluate(db, codes=["budget.utilization"])["budget.utilization"].value is None
    balances(db, row, "100", "20", "20", "10")
    assert evaluate(db, codes=["budget.utilization"])["budget.utilization"].value == "0.50"


def test_project_ytd_in_an_april_fiscal_year_is_the_ledger_golden_figure(kpi_db):
    db = kpi_db
    row = project(db)
    seed_fiscal_year(db, row)
    response = http(
        db,
        "/budget.allocated/values",
        {"project_id": str(row.id), "period": "ytd", "as_of": "2026-08-26"},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["value"], body["currency"], body["fx"]) == ("250.0000", "USD", [])
    assert body["range"] == {"from": "2026-04-01", "to": "2026-08-26"}
    assert body["scope"] == {"kind": "project", "id": str(row.id)}
    refused = http(db, "/budget.allocated/values", {"period": "ytd"})
    assert refused.status_code == 422
    assert refused.json()["checks"]["problem"] == "unsupported_period"


def test_request_errors(kpi_db):
    db = kpi_db
    row = project(db)
    assert http(db, "/budget.nope/values").status_code == 404
    both = {"project_id": str(row.id), "unit_id": str(row.bu_id)}
    assert http(db, "/budget.allocated/values", both).status_code == 422


def test_project_scope_never_converts_a_foreign_currency_project(kpi_db):
    db = kpi_db
    eur = make(db, unit(db), "EUR")
    balances(db, eur, "100.00", "10")
    value = evaluate(db, KpiScope(kind="project", id=eur.id))["budget.available"]
    assert (value.value, value.currency, value.fx) == ("90.0000", "EUR", [])


def test_fifty_reads_during_concurrent_postings_never_tear(kpi_db):
    db = kpi_db
    row = project(db)
    db.connection.commit()
    dsn = make_conninfo(db.connection.info.dsn, password=db.connection.info.password)

    def writer():
        with psycopg.connect(dsn) as conn:
            for i in range(50):
                for kind in (LedgerType.ALLOCATION, LedgerType.RESERVATION):
                    from flo.kernel.logging import correlation_context
                    from flo.modules.budget.service import post_entry
                    from tests.budget.test_post_entry import payload

                    with correlation_context("kpi-writer"):
                        post_entry(
                            conn,
                            Scope(db.org_a),
                            **payload(
                                db,
                                row,
                                entry_type=kind,
                                amount=Decimal(1 if kind == LedgerType.RESERVATION else 2),
                            ),
                        )
                    conn.commit()

    def reader():
        with psycopg.connect(dsn) as conn:
            torn = 0
            for _ in range(50):
                r = {
                    v.code: v
                    for v in service.values(conn, Scope(db.org_a), CODES, ORG, granted=ALL)
                }
                a, res, com, act, avail = (
                    Decimal(r[f"budget.{b}"].value)
                    for b in ("allocated", "reserved", "committed", "actual", "available")
                )
                torn += avail != a - (res + com + act)
                conn.rollback()
            return torn

    with ThreadPoolExecutor(2) as pool:
        write, read = pool.submit(writer), pool.submit(reader)
        write.result(timeout=120)
        assert read.result(timeout=120) == 0


def test_authorization_by_role_and_scope(kpi_db):
    db = kpi_db
    bu = unit(db)
    row = make(db, bu)
    org_target = AuthorizationTarget.organization(db.org_a)
    viewer = insert_identity(db, "exec-viewer")
    with service_for(db, Scope(db.org_a), "seed-kpi-roles") as ident:
        roles = {str(c): r for c, r in ident.seed_baseline_roles().items()}
        ident.grant_role(viewer, roles["executive-viewer"].id, org_target)
        requestor = insert_identity(db, "kpi-requestor")
        ident.grant_role(requestor, roles["requestor"].id, AuthorizationTarget(ScopeType.BU, bu.id))
        stranger = insert_identity(db, "kpi-stranger")
        unit_viewer = insert_identity(db, "kpi-unit-viewer")
        ident.grant_role(
            unit_viewer, roles["executive-viewer"].id, AuthorizationTarget(ScopeType.BU, bu.id)
        )
        project_viewer = insert_identity(db, "kpi-project-viewer")
        ident.grant_role(
            project_viewer,
            roles["executive-viewer"].id,
            AuthorizationTarget(ScopeType.PROJECT, row.id),
        )
    paths = [
        ("/budget.allocated/values", {}),
        ("/budget.allocated/values", {"unit_id": str(bu.id)}),
        ("/budget.allocated/values", {"project_id": str(row.id)}),
    ]
    for path, params in paths:
        assert http(db, path, params, viewer).status_code == 200, params
    # D-55: any report.view grant, at any scope, reads the same definitions; none reads none.
    definitions = http(db, "/", None, viewer)
    assert definitions.status_code == 200
    for holder in (unit_viewer, project_viewer):
        response = http(db, "/", None, holder)
        assert response.status_code == 200, response.text
        assert response.json() == definitions.json()
    for holder in (requestor, stranger):
        assert http(db, "/", None, holder).status_code == 403
    for path, params in paths:
        assert http(db, path, params, requestor).status_code in (403, 404), params
    assert (
        http(db, "/budget.allocated/values", {"unit_id": str(bu.id)}, requestor).status_code == 403
    )
    assert (
        http(db, "/budget.allocated/values", {"project_id": str(row.id)}, stranger).status_code
        == 404
    )


def test_foreign_tenant_unit_and_project_are_404(kpi_db):
    db = kpi_db
    foreign_bu = unit(db, "FOREIGN", org=db.org_b)
    foreign = project_service(db, db.org_b).create(
        ProjectCreate(
            bu_id=foreign_bu.id,
            name="F",
            department_code="D",
            ledger_account_code="L",
            currency="USD",
        )
    )
    for params in ({"unit_id": str(foreign_bu.id)}, {"project_id": str(foreign.id)}):
        assert http(db, "/budget.allocated/values", params).status_code == 404, params
