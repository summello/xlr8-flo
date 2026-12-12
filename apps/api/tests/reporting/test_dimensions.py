"""TAG-007, TAG-016 (E16-S10): reportable groups filter, break down and label every report."""

import asyncio
import io
from decimal import Decimal
from uuid import uuid4

import pytest
from pypdf import PdfReader

from flo.api.health import app
from flo.api.reporting import filtered_granted
from flo.kernel.audit import ActorKind, AuditActor
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields import service as customfields
from flo.modules.customfields.schemas import LabelGroupCreate, LabelTagCreate
from flo.modules.customfields.service import LabelService, set_tags
from flo.modules.identity.models import AuthorizationTarget
from flo.modules.reporting import render
from flo.modules.reporting.schemas import KpiScope
from tests.isolation.test_real_sessions import client, login
from tests.reporting.test_export import run
from tests.reporting.test_row_authorization import (
    POSTED,
    bu,
    expected,
    on_project,
    organization_grant,
)
from tests.reporting.test_row_authorization import world as world
from tests.reporting.test_summaries import active, post, refresh
from tests.reporting.xlsx_support import sheets, table
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db

API = "/api/v1/reporting"
EXPORT = f"{API}/export"
KPI = f"{API}/kpis/budget.allocated/values"
MINE_KPI = f"{API}/kpis/budget.allocated/mine"
BREAKDOWN = f"{API}/breakdown"
LIFE = {"grain": "range", "period": "life"}
AMOUNTS = ("allocated", "reserved", "committed", "actual", "available")


def make_group(w, name, tags=(), org=None, **changes):
    labels = LabelService(w.db[0], Scope(org or w.db[1]), w.db[3])
    body = {"name": name, "selection": "multi", "document_types": ["project"], "reportable": True}
    group = labels.create_group(LabelGroupCreate.model_validate(body | changes))
    made = {t: labels.create_tag(group.id, LabelTagCreate(name=t, swatch="blue")).id for t in tags}
    return group, made


def tag(w, project, group, *tags):
    set_tags(
        w.db[0],
        Scope(w.db[1]),
        AuditActor(ActorKind.USER, w.db[3]),
        "project",
        project.id,
        unit_id=project.bu_id,
        groups={group.id: list(tags)},
        permits=lambda _: True,
        final=False,
    )


@pytest.fixture
def labelled(world, monkeypatch):
    w = world
    monkeypatch.setitem(POSTED, "PC", ("70", "9", "2"))
    w.PC = active(w.db, w.bu_a)
    for kind, amount in zip(("allocation", "reservation", "actual"), POSTED["PC"], strict=True):
        post(w.db, w.PC, kind, amount)
    assert refresh(w.db) == "refreshed"
    w.funding, w.tags = make_group(w, "Funding Source", ("Grant", "Loan"))
    w.grant, w.loan = w.tags["Grant"], w.tags["Loan"]
    tag(w, w.PA, w.funding, w.grant, w.loan)
    tag(w, w.PB, w.funding, w.grant)
    tag(w, w.SA, w.funding, w.loan)
    return w


def org(w):
    return AuthorizationTarget.organization(w.db[1])


def sessions(w, *groups):
    """One login (MFA enrols once), then per (role, target, calls) hold exactly that role."""
    db = w.db

    async def reads():
        async with client(app) as browser:
            await login(browser)
            answers = []
            for role, target, calls in groups:
                with tenant_transaction(db[0], Scope(db[1])):
                    db[0].execute(
                        "DELETE FROM user_role WHERE user_id=%s AND org_id=%s", (db[3], db[1])
                    )
                w.identity.grant_role(db[3], w.roles[role].id, target)
                answers.append([await browser.get(path, params=q) for path, q in calls])
            return answers

    return asyncio.run(reads())


def get(w, calls, target=None, role="executive-viewer"):
    return sessions(w, (role, target or org(w), calls))[0]


def ok(responses):
    assert [r.status_code for r in responses] == [200] * len(responses), [r.text for r in responses]
    return [r.json() for r in responses]


def money(totals):
    return {t["currency"]: tuple(Decimal(t[a]) for a in AMOUNTS) for t in totals}


def plus(rows):
    sums: dict[str, tuple[Decimal, ...]] = {}
    for row in rows:
        for currency, values in money(row["totals"]).items():
            held = sums.get(currency, (Decimal(0),) * 5)
            sums[currency] = tuple(a + b for a, b in zip(held, values, strict=True))
    return sums


def allocated(*names):
    return expected(*names)[0]


def by_name(body):
    return {r["name"]: r for r in body["rows"]}


def test_dimensions_list_only_visible_reportable_project_groups(labelled):
    w = labelled
    make_group(w, "Hidden", reportable=False)
    gone, _ = make_group(w, "Gone")
    LabelService(w.db[0], Scope(w.db[1]), w.db[3]).retire_group(gone.id, '"1"')
    make_group(w, "Vendors", document_types=["vendor"])
    make_group(w, "Beta", unit_id=w.bu_b.id)
    LabelService(w.db[0], Scope(w.db[1]), w.db[3]).retire_tag(w.funding.id, w.loan, '"1"')
    call = [(f"{API}/dimensions", {})]
    holders, unit_holder, requestor = sessions(
        w,
        ("executive-viewer", org(w), call + [(BREAKDOWN, {"group_id": str(w.funding.id)})]),
        ("executive-viewer", bu(w.bu_a), call),
        ("requestor", bu(w.bu_a), call),
    )
    everything, breakdown = ok(holders)
    assert [g["name"] for g in everything] == ["Beta", "Funding Source"]
    [mine] = ok(unit_holder)
    assert [g["name"] for g in mine] == ["Funding Source"]
    assert [(t["name"], t["retired"]) for t in mine[0]["tags"]] == [
        ("Grant", False),
        ("Loan", True),
    ]
    assert requestor[0].status_code == 403
    assert all(t["swatch"] for t in everything[1]["tags"])
    # a retired tag still held by a root keeps its row, flagged
    assert by_name(breakdown)["Loan"]["retired"] is True


def test_a_filter_takes_whole_trees_by_their_root(labelled):
    w = labelled
    region, regions = make_group(w, "Region", ("North", "South"))
    tag(w, w.PA, region, regions["North"])
    tag(w, w.PB, region, regions["South"])
    queries = [
        {"tag": str(w.grant)},
        {"tag": str(w.loan)},
        {"no_value": str(w.funding.id)},
        {"tag": [str(w.grant), str(regions["North"])]},  # AND across groups
        {"tag": [str(regions["North"]), str(regions["South"])]},  # OR within one
    ]
    values = [body["value"] for body in ok(get(w, [(KPI, q) for q in queries]))]
    assert values == [
        allocated("PA", "SA", "PB"),
        allocated("PA", "SA"),
        allocated("PC"),
        allocated("PA", "SA"),
        allocated("PA", "SA", "PB"),
    ]


@pytest.mark.parametrize(("name", "trees"), [("Loan", ("PA", "SA")), ("Grant", ("PA", "SA", "PB"))])
def test_filtered_reports_reconcile(labelled, name, trees):
    w = labelled
    picked = {"tag": str(w.tags[name])}
    *reads, file = get(
        w,
        [
            (f"{API}/drill", picked),
            (BREAKDOWN, {"group_id": str(w.funding.id)} | picked),
            (KPI, picked),
            (f"{API}/time-series", LIFE | picked),
            (f"{API}/drill/units/{w.bu_a.id}", picked),
            (EXPORT, picked | {"unit_id": str(w.bu_a.id), "format": "xlsx"}),
        ],
    )
    drill, breakdown, kpi, series, unit = ok(reads)
    # the organisation drill still lists every unit (P2)
    assert {r["id"] for r in drill["rows"]} == {str(w.bu_a.id), str(w.bu_b.id)}
    assert plus(drill["rows"]) == money(by_name(breakdown)[name]["totals"])
    assert kpi["value"] == allocated(*trees)
    [bucket] = series["buckets"]
    assert tuple(bucket[b] for b in ("allocated", "reserved", "actual")) == expected(*trees)
    assert [r["number"] for r in unit["rows"]] == [w.PA.number]
    rows = table(sheets(file.content)["Projects"], "Name")
    [total] = [r for r in rows if r["Name"] == "Business unit total"]
    assert {total["Currency"]: tuple(Decimal(total[a.title()]) for a in AMOUNTS)} == money(
        unit["unit"]["totals"]
    )
    if name == "Loan":  # one currency: the export's table is the breakdown row
        assert money(unit["unit"]["totals"]) == money(by_name(breakdown)[name]["totals"])


def test_breakdown_rows_overlap_and_have_no_total(labelled):
    w = labelled
    single, picks = make_group(w, "Tier", ("One",), selection="single")
    tag(w, w.PA, single, picks["One"])
    body, tier = ok(get(w, [(BREAKDOWN, {"group_id": str(g.id)}) for g in (w.funding, single)]))
    assert [(r["name"], r["trees"]) for r in body["rows"]] == [
        ("Grant", 2),
        ("Loan", 1),
        ("(No value)", 1),
    ]
    assert body["rows"][-1]["tag_id"] is None
    # E24-S03: a tag row carries its stored swatch; "(No value)" carries none
    dimension = {t["id"]: t["swatch"] for t in body["group"]["tags"]}
    assert [r["swatch"] for r in body["rows"][:-1]] == [
        dimension[r["tag_id"]] for r in body["rows"][:-1]
    ]
    assert body["rows"][-1]["swatch"] is None
    assert (body["overlapping"], tier["overlapping"]) == (True, False)
    assert "total" not in body and "totals" not in body
    assert money(by_name(body)["(No value)"]["totals"])["USD"][0] == Decimal(allocated("PC"))


def test_unit_and_project_holders_stay_inside_their_grant(labelled):
    w = labelled
    group = {"group_id": str(w.funding.id)}
    picked = {"tag": str(w.grant)}
    responses, project, requestor = sessions(
        w,
        (
            "executive-viewer",
            bu(w.bu_a),
            [
                (BREAKDOWN, group),
                (BREAKDOWN, group | {"unit_id": str(w.bu_a.id)}),
                (f"{BREAKDOWN}/mine", group),
                (MINE_KPI, picked),
                (KPI, picked | {"unit_id": str(w.bu_a.id)}),
                (KPI, picked | {"unit_id": str(w.bu_b.id)}),
            ],
        ),
        (
            "executive-viewer",
            on_project(w.PA),
            [(BREAKDOWN, group | {"project_id": str(w.PA.id)})],
        ),
        (
            "requestor",
            bu(w.bu_a),
            [
                (BREAKDOWN, group),
                (f"{BREAKDOWN}/mine", group),
                (f"{BREAKDOWN}/mine", group | picked),
                (MINE_KPI, picked),
                (f"{API}/dimensions", {}),
            ],
        ),
    )
    assert responses[0].status_code == 403
    assert responses[5].status_code == 404
    unit, mine, kpi, scoped = ok(responses[1:5])
    for body in (unit, mine):
        assert [(r["name"], r["trees"]) for r in body["rows"]] == [
            ("Grant", 1),
            ("Loan", 1),
            ("(No value)", 1),
        ]
        assert set(money(by_name(body)["Grant"]["totals"])) == {"USD"}  # never PB's EUR
    assert kpi["value"] == scoped["value"] == allocated("PA", "SA")

    assert project[0].status_code == 403
    assert [r.status_code for r in requestor] == [403] * 5, [r.text for r in requestor]


def test_every_unusable_label_gets_the_same_refusal(labelled):
    w = labelled
    _, foreign = make_group(w, "Theirs", ("X",), org=w.db[2])
    _, plain = make_group(w, "Plain", ("X",), reportable=False)
    gone, retired = make_group(w, "Gone", ("X",))
    LabelService(w.db[0], Scope(w.db[1]), w.db[3]).retire_group(gone.id, '"1"')
    beta, hidden = make_group(w, "Beta", ("X",), unit_id=w.bu_b.id)
    ids = [uuid4(), foreign["X"], plain["X"], retired["X"], hidden["X"]]
    calls = [(MINE_KPI, {"tag": str(i)}) for i in ids]
    calls += [
        (MINE_KPI, {"no_value": str(beta.id)}),
        (f"{BREAKDOWN}/mine", {"group_id": str(beta.id)}),
    ]
    responses = get(w, calls, bu(w.bu_a))
    assert [r.status_code for r in responses] == [422] * len(calls)
    assert {(r.json()["detail"], r.json()["checks"]["problem"]) for r in responses} == {
        ("Filter on a reporting dimension you can see.", "not_reportable")
    }


def test_filter_limits_and_project_targets(labelled):
    w = labelled
    project = {"project_id": str(w.PA.id), "tag": str(w.grant)}
    responses = get(
        w,
        [
            (KPI, project),
            (f"{API}/time-series", LIFE | project),
            (EXPORT, project | {"format": "html"}),
            (KPI, {"tag": [str(w.grant)] * 11}),
            (KPI, {"no_value": [str(w.funding.id)] * 6}),
        ],
    )
    assert [(r.status_code, r.json()["checks"]["problem"]) for r in responses] == [
        (422, "filter_not_applicable")
    ] * 3 + [(422, "too_many_filters")] * 2


def test_an_empty_filter_result_is_zero_not_a_refusal(labelled):
    w = labelled
    _, unused = make_group(w, "Other", ("Nobody",))
    picked = {"tag": str(unused["Nobody"])}
    kpi, series, breakdown = ok(
        get(
            w,
            [
                (MINE_KPI, picked),
                (f"{API}/time-series/mine", LIFE | picked),
                (f"{BREAKDOWN}/mine", {"group_id": str(w.funding.id)} | picked),
            ],
            on_project(w.PA),
        )
    )
    assert kpi["value"] == "0.0000"
    assert {b["allocated"] for b in series["buckets"]} <= {"0.0000"}
    assert breakdown["rows"] == []


def test_no_filter_leaves_the_grant_untouched(labelled):
    grant = organization_grant(labelled)
    assert filtered_granted(None, None, grant) is grant  # type: ignore[arg-type]


def test_exports_list_the_filter_and_a_column_per_dimension(labelled):
    w = labelled
    unit = {"unit_id": str(w.bu_a.id), "tag": str(w.grant)}
    responses = get(
        w,
        [(EXPORT, unit | {"format": f}) for f in ("xlsx", "html", "pdf")]
        + [
            (EXPORT, {"project_id": str(w.PA.id), "format": "xlsx"}),
            (EXPORT, {"format": "xlsx"}),
        ],
    )
    assert [r.status_code for r in responses] == [200] * 5, [r.text for r in responses]
    xlsx, html, pdf, project, organization = responses
    book = sheets(xlsx.content)
    suffix = "; Funding Source: Grant"
    filters = dict(row[:2] for row in book["Context"])["Filters"]
    assert filters.endswith(f"included.{suffix}")
    assert suffix in html.text
    text = "".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf.content)).pages)
    assert "FundingSource:Grant" in "".join(text.split())
    rows = {r["Name"]: r for r in table(book["Projects"], "Name")}
    assert rows[f"{w.PA.number} {w.PA.name}"]["Funding Source"] == "Grant; Loan"
    assert f"{w.PC.number} {w.PC.name}" not in rows
    assert "Grant; Loan" in html.text and "Grant; Loan" in text

    sub = {r["Name"]: r for r in table(sheets(project.content)["Sub-Projects"], "Name")}
    assert sub[f"{w.SA.number} {w.SA.name}"]["Funding Source"] == "Loan"
    plain = sheets(organization.content)
    assert "Funding Source" not in plain["Business Units"][1]
    assert dict(row[:2] for row in plain["Context"])["Filters"].endswith("table is included.")


def test_row_tags_are_read_in_the_export_snapshot(labelled, monkeypatch):
    w = labelled
    seen = []
    original = customfields.export_tags_many

    def spy(connection, *args):
        seen.append(connection.execute("SHOW transaction_isolation").fetchone()[0])
        return original(connection, *args)

    monkeypatch.setattr(customfields, "export_tags_many", spy)
    monkeypatch.setattr(render, "render_html", lambda _: b"")
    run(w, KpiScope(kind="unit", id=w.bu_a.id), fmt="html")
    assert seen == ["repeatable read"]  # one batched read for every row, in the snapshot


def test_labels_never_cross_the_tenant(labelled):
    w = labelled
    theirs, foreign = make_group(w, "Theirs", ("X",), org=w.db[2])
    group = {"group_id": str(w.funding.id)}
    responses = get(
        w,
        [
            (f"{API}/dimensions", {}),
            (BREAKDOWN, group),
            (f"{BREAKDOWN}/mine", group),
            (BREAKDOWN, {"group_id": str(theirs.id)}),
            (f"{BREAKDOWN}/mine", {"group_id": str(theirs.id)}),
            (BREAKDOWN, group | {"tag": str(foreign["X"])}),
            (BREAKDOWN, group | {"unit_id": str(w.PX.bu_id)}),
        ],
    )
    dimensions, *breakdowns = ok(responses[:3])
    assert [g["name"] for g in dimensions] == ["Funding Source"]
    for body in breakdowns:
        # PX's 8000 is in no row
        assert sum(v[0] for r in body["rows"] for v in money(r["totals"]).values()) < 8000
    assert [r.status_code for r in responses[3:]] == [422, 422, 422, 404]
