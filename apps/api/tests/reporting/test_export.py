"""RPT-007, RPT-009, RPT-010, IMP-010 (E15-S08): exports through the real app and Postgres."""

import asyncio
import re
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.kernel.throttle import EXPORTS
from flo.modules.identity.models import AuthorizationTarget
from flo.modules.org.schemas import OrgUnitCreate
from flo.modules.reporting import export, render, service
from flo.modules.reporting.schemas import KpiScope
from tests.isolation.test_real_sessions import client, headers, login
from tests.reporting.test_drill import as_role, route_reads
from tests.reporting.test_drill import tree as tree
from tests.reporting.test_row_authorization import bu, on_project, organization_grant
from tests.reporting.test_row_authorization import world as world
from tests.reporting.test_summaries import active, post, refresh
from tests.reporting.xlsx_support import sheets, table
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_header import org_svc, unit
from tests.requisitions.test_lifecycle import sql
from tests.security.throttle_support import assert_refused, controlled

EXPORT = "/api/v1/reporting/export"
API = "/api/v1/reporting"
AMOUNTS = ("allocated", "reserved", "committed", "actual", "available")
WINDOW = {"period": "range", "from": "2026-01-01", "to": "2026-12-31"}
ORG = KpiScope(kind="organization", id=None)


def run(w, target=ORG, fmt="xlsx", zone="UTC", marks=(".", ","), grant=None, **view):
    return service.export_report(
        w.db[0],
        Scope(w.db[1]),
        w.db[3],
        target,
        service.ExportView(
            view.get("grain", "month"), view.get("period", "fiscal_year"), None, None
        ),
        fmt,
        zone,
        service.Marks(*marks),
        granted=grant or organization_grant(w),
    )


def audits(db):
    return sql(
        db,
        "SELECT count(*) FROM audit_log WHERE action = 'report.export' AND org_id = %s",
        (db[1],),
    )[0][0]


def too_large(call):
    with pytest.raises(Exception) as caught:
        call()
    assert caught.value.checks == {"problem": "export_too_large"}


def org_admin(w):
    return ("organization-administrator", AuthorizationTarget.organization(w.db[1]))


def amounts(row):
    return tuple(Decimal(row[a.title()]) for a in AMOUNTS)


def total(rows):
    sums: dict[str, tuple[Decimal, ...]] = {}
    for row in rows:
        if row["Currency"]:
            held = sums.get(row["Currency"], (Decimal(0),) * 5)
            sums[row["Currency"]] = tuple(a + b for a, b in zip(held, amounts(row), strict=True))
    return sums


def served(totals):
    return {t["currency"]: tuple(Decimal(t[a]) for a in AMOUNTS) for t in totals}


def expected_rows(name, totals):
    if not totals:
        return [(name, "", tuple("" for _ in AMOUNTS))]
    return [(name, t["currency"], tuple(t[a] for a in AMOUNTS)) for t in totals]


def exported_rows(rows):
    # "No budget yet" sits in the Allocated column of a node with no currency.
    return [
        (
            r["Name"],
            r["Currency"],
            tuple("" if r[a.title()] == "No budget yet" else r[a.title()] for a in AMOUNTS),
        )
        for r in rows
    ]


@pytest.mark.parametrize("kind", ["organization", "unit", "project"])
def test_the_export_reconciles_to_the_dashboard(tree, kind):
    w = tree
    assert refresh(w.db) == "refreshed"
    params = {
        "organization": {},
        "unit": {"unit_id": str(w.bu_a.id)},
        "project": {"project_id": str(w.PA.id)},
    }[kind]
    drill = {
        "organization": f"{API}/drill",
        "unit": f"{API}/drill/units/{w.bu_a.id}",
        "project": f"{API}/drill/projects/{w.PA.id}",
    }[kind]
    codes = [f"budget.{a}" for a in (*AMOUNTS, "utilization")]

    async def reads():
        async with client(app) as browser:
            await login(browser)
            file = await browser.get(
                EXPORT, params=params | WINDOW | {"format": "xlsx", "grain": "month"}
            )
            assert file.status_code == 200, file.text
            values = [
                (await browser.get(f"{API}/kpis/{code}/values", params=params)).json()
                for code in codes
            ]
            series = [
                (
                    await browser.get(
                        f"{API}/time-series", params=params | WINDOW | {"grain": grain}
                    )
                ).json()
                for grain in ("month", "range")
            ]
            pages, cursor = [], None
            while True:
                query = {"page_size": 1} | ({"cursor": cursor} if cursor else {})
                page = (await browser.get(drill, params=query)).json()
                pages.append(page)
                cursor = page["next_cursor"]
                if cursor is None:
                    return file, values, series, pages

    file, values, (monthly, whole), pages = asyncio.run(reads())
    book = sheets(file.content)

    figures = table(book["Key Figures"], "Figure")
    assert [r["Value"] for r in figures] == [v["value"] for v in values]
    assert [r["Unit"] for r in figures] == [v["currency"] for v in values[:-1]] + ["ratio"]

    movement = table(book["Movement"], "Period")
    assert [(r["Starts"], r["Ends"], *(r[a.title()] for a in AMOUNTS)) for r in movement] == [
        (b["starts_on"], b["ends_on"], *(b[a] for a in AMOUNTS))
        for b in monthly["buckets"] + whole["buckets"]
    ]
    assert movement[-1]["Period"] == "Whole period" and len(whole["buckets"]) == 1

    first = pages[0]
    listed = [row for page in pages for row in page["rows"]]
    if kind == "organization":
        sheet, label, totals = "Business Units", "Organisation total", first["totals"]
        names = [
            f"{r['code']} {r['name']}" + ("" if r["active"] else " (inactive)") for r in listed
        ]
    elif kind == "unit":
        sheet, label, totals = "Projects", "Business unit total", first["unit"]["totals"]
        names = [f"{r['number']} {r['name']}" for r in listed]
        children = table(book["Child Units"], "Name")
        assert exported_rows(children) == [
            row
            for u in first["units"]
            for row in expected_rows(f"{u['code']} {u['name']}", u["totals"])
        ]
    else:
        sheet, label, totals = "Sub-Projects", "Project total", first["project"]["totals"]
        names = [f"{r['number']} {r['name']}" for r in listed]
    rows = table(book[sheet], "Name")
    body = [r for r in rows if r["Name"] != label]
    assert rows[len(body) :] == [r for r in rows if r["Name"] == label]  # totals come last
    assert exported_rows(body) == [
        row
        for name, r in zip(names, listed, strict=True)
        for row in expected_rows(name, r["totals"])
    ]
    if kind == "project":
        own = table(book["This Project"], "Name")
        name = f"{first['project']['number']} {first['project']['name']}"
        assert exported_rows(own) == expected_rows(name, first["own"])
        body += own
    assert total(body) == total(rows[len(rows) - len(totals) :]) == served(totals)


def test_a_single_currency_organization_figure_is_the_table_total(header_db):
    w = _plain(header_db)
    for amount in ("100", "250.5"):
        post(w.db, active(w.db, unit(w.db, f"U{amount[:1]}")), amount=amount)
    book = sheets(run(w).data)
    allocated = table(book["Key Figures"], "Figure")[0]
    [totals] = [
        r for r in table(book["Business Units"], "Name") if r["Name"] == "Organisation total"
    ]
    assert (allocated["Figure"], allocated["Value"]) == ("Allocated", totals["Allocated"])
    assert totals["Allocated"] == "350.5000"


def _plain(db):
    from types import SimpleNamespace

    from flo.modules.identity.service import IdentityAuthorizationService

    identity = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    roles = {str(code): role for code, role in identity.seed_baseline_roles().items()}
    return SimpleNamespace(db=db, identity=identity, roles=roles)


def test_one_snapshot(tree, monkeypatch):
    w = tree
    seen = {}

    def capture(data):
        seen["data"] = data
        seen["isolation"] = w.db[0].execute("SHOW transaction_isolation").fetchone()[0]
        return b""

    monkeypatch.setattr(render, "render_html", capture)
    run(w, fmt="html")
    data = seen["data"]
    assert seen["isolation"] == "repeatable read"
    assert {v.refreshed_at for v in data.values} == {data.node.refreshed_at} == {data.generated_at}


def test_every_row_not_one_page(header_db):
    w = _plain(header_db)
    big = unit(w.db, "BIG")
    for _ in range(51):
        active(w.db, big)
    book = sheets(run(w, KpiScope(kind="unit", id=big.id)).data)
    assert (
        len([r for r in table(book["Projects"], "Name") if r["Name"] != "Business unit total"])
        == 51
    )


def test_ceiling_refuses_without_an_audit_row(tree, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 2)
    too_large(lambda: run(tree))
    assert audits(tree.db) == 0


def test_ceiling_counts_rendered_rows_per_currency(header_db, monkeypatch):
    w = _plain(header_db)
    for code in ("A", "B"):
        holder = unit(w.db, code)
        for currency in ("USD", "EUR"):
            post(w.db, active(w.db, holder, currency=currency))
    sql(
        w.db,
        "INSERT INTO fx_rate (base, quote, rate, effective_date, source, fetched_at) "
        "VALUES ('EUR', 'USD', 1.1, CURRENT_DATE - 1, 'ECB', now()) RETURNING rate",
    )
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 3)
    too_large(lambda: run(w))  # two drill rows, four rendered rows, one page
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 4)
    assert run(w).data


def test_ceiling_counts_child_units(header_db, monkeypatch):
    w = _plain(header_db)
    top = unit(w.db, "TOP")
    holders = [top, top]
    holders += [
        org_svc(w.db).create_unit(OrgUnitCreate(code=c, name=c, kind="ou", parent_id=top.id))
        for c in ("C1", "C2")
    ]
    for holder in holders:
        post(w.db, active(w.db, holder))
    target = KpiScope(kind="unit", id=top.id)
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 3)
    too_large(lambda: run(w, target))
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 4)
    assert run(w, target).data


def get(**params):
    return (EXPORT, {"format": "html"} | {k: str(v) for k, v in params.items()})


def test_organization_export_needs_an_organization_grant(tree):
    w = tree
    [allowed] = route_reads(
        w, "executive-viewer", AuthorizationTarget.organization(w.db[1]), [get()]
    )
    assert allowed.status_code == 200, allowed.text


def test_authorization_outcomes(tree):
    w = tree
    paths = [
        get(),
        get(unit_id=w.bu_a.id),
        get(unit_id=w.bu_b.id),
        get(unit_id=uuid4()),
        get(unit_id=w.PX.bu_id),
        get(project_id=w.PX.id),
        get(project_id=w.PB.id),
        get(project_id=uuid4()),
    ]
    org, covered, *hidden = route_reads(w, "executive-viewer", bu(w.bu_a), paths)
    assert (org.status_code, covered.status_code) == (403, 200), covered.text
    assert [r.status_code for r in hidden] == [404] * 6

    def body(response):
        return {k: v for k, v in response.json().items() if k not in {"correlation_id", "instance"}}

    assert all(body(r) == body(hidden[0]) for r in hidden)


def test_a_grant_without_report_view_is_403(tree):
    w = tree
    [response] = route_reads(w, "requestor", bu(w.bu_a), [get(unit_id=w.bu_a.id)])
    assert response.status_code == 403, response.text


def test_a_unit_holder_exports_only_the_rows_the_drill_lists(tree):
    w = tree
    drill, file = route_reads(
        w,
        "executive-viewer",
        bu(w.bu_a),
        [
            (f"{API}/drill/units/{w.bu_a.id}", {}),
            (EXPORT, {"format": "xlsx", "unit_id": str(w.bu_a.id)}),
        ],
    )
    rows = table(sheets(file.content)["Projects"], "Name")
    assert {r["Name"] for r in rows} - {"Business unit total"} == {
        f"{r['number']} {r['name']}" for r in drill.json()["rows"]
    }


def test_a_project_holder_cannot_export_another_project(tree):
    w = tree
    [response] = route_reads(w, "executive-viewer", on_project(w.SA), [get(project_id=w.PA.id)])
    assert response.status_code == 404, response.text


def test_foreign_tenant_is_404(tree):
    w = tree
    responses = as_role(
        w.db,
        w.roles,
        w.identity,
        [org_admin(w)],
        [get(project_id=w.PX.id), get(unit_id=w.PX.bu_id)],
    )
    assert [r.status_code for r in responses] == [404, 404], [r.text for r in responses]


def test_one_export_writes_one_audit_row_without_figures(tree):
    w = tree
    [response] = as_role(
        w.db, w.roles, w.identity, [org_admin(w)], [get(unit_id=w.bu_a.id, grain="quarter")]
    )
    assert response.status_code == 200, response.text
    [(actor, target, target_type, after)] = sql(
        w.db,
        "SELECT actor_id, target_id, target_type, after FROM audit_log "
        "WHERE action = 'report.export' AND org_id = %s",
        (w.db[1],),
    )
    assert (actor, target, target_type) == (w.db[3], w.bu_a.id, "report")
    assert set(after) == {"format", "scope", "grain", "period", "from", "to", "rows"}
    assert after["format"] == "html" and after["scope"] == "unit" and after["rows"] > 0
    recorded = str(after)
    for secret in ("USD", "EUR", "1000", "Project", w.bu_a.name + "'"):
        assert secret not in recorded


@pytest.mark.parametrize(
    ("params", "field"),
    [
        ({"time_zone": "Mars/Base"}, "time_zone"),
        ({"decimal_mark": ",", "group_mark": ","}, "group_mark"),
        ({"grain": "range"}, "grain"),
        ({"period": "life"}, "period"),
        ({"period": "range", "from": "2026-05-02", "to": "2026-05-01"}, "range"),
        ({"format": "csv"}, "format"),
        ({"group_mark": "x"}, "group_mark"),
    ],
)
def test_validation_names_the_field(tree, params, field):
    w = tree
    [response] = as_role(w.db, w.roles, w.identity, [org_admin(w)], [get(**params)])
    assert response.status_code == 422, response.text
    assert field in str(response.json()["errors"]), response.text
    assert audits(w.db) == 0


def test_unset_base_currency_passes_through(tree):
    w = tree
    with tenant_transaction(w.db[0], Scope(w.db[1])):
        w.db[0].execute("UPDATE organization SET base_currency = NULL")
    [response] = as_role(w.db, w.roles, w.identity, [org_admin(w)], [get()])
    assert response.status_code == 409, response.text
    assert response.json()["checks"] == {"problem": "base_currency_unset"}
    assert audits(w.db) == 0


@pytest.mark.parametrize(
    ("fmt", "media"),
    [
        ("html", "text/html"),
        ("pdf", "application/pdf"),
        ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ],
)
def test_headers(tree, fmt, media):
    w = tree
    [response] = as_role(
        w.db, w.roles, w.identity, [org_admin(w)], [get(format=fmt, group_mark="")]
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(media)
    assert response.headers["cache-control"] == "no-store"
    match = re.fullmatch(
        r'attachment; filename="([a-z0-9.-]+)"', response.headers["content-disposition"]
    )
    assert match
    assert re.fullmatch(rf"xlr8flo-organization-report-\d{{4}}-\d\d-\d\d\.{fmt}", match[1])
    assert date.fromisoformat(match[1].split("report-")[1][:10])


def test_sync_and_background_exports_share_one_window(tree, monkeypatch):
    w = tree
    now = controlled(monkeypatch, EXPORTS, 2)
    w.identity.grant_role(w.db[3], w.roles["organization-administrator"].id, org_admin(w)[1])
    params = {"format": "html"}

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            queue = f"{API}/exports"
            assert (await browser.get(EXPORT, params=params)).status_code == 200
            queued = await browser.post(queue, json=params, headers=headers(browser, "first"))
            assert queued.status_code == 202, queued.text
            assert_refused(await browser.get(EXPORT, params=params))
            assert_refused(
                await browser.post(queue, json=params, headers=headers(browser, "again"))
            )
            assert list(EXPORTS.windows) == [str(w.db[3])]
            now[0] += 60
            retry = await browser.post(queue, json=params, headers=headers(browser, "again"))
            assert retry.status_code == 202, retry.text  # the refusal claimed no key

    asyncio.run(scenario())
