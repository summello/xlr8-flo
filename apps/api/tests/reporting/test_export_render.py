"""E15-S08 renderers on constructed `ExportData`: no database."""

import inspect
import io
import re
import time
import zipfile
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from html.parser import HTMLParser
from uuid import uuid4

import pytest
from pypdf import PdfReader

from flo.modules.budget.service import SummaryCurrency
from flo.modules.customfields.service import ReportDimensionRead
from flo.modules.reporting import export, render
from flo.modules.reporting.kpis import REGISTRY
from flo.modules.reporting.schemas import (
    DrillOrganization,
    DrillProject,
    DrillUnit,
    DrillUnitNode,
    KpiFx,
    KpiRange,
    KpiScope,
    KpiValueRead,
    SummaryStatus,
    TimeBucket,
    TimeSeriesRead,
)
from tests.reporting.xlsx_support import sheets, table

AT = datetime(2026, 12, 7, 15, 34, tzinfo=UTC)
US = export.Marks(".", ",")
DE = export.Marks(",", ".")


def balance(amount="10.0000", currency="USD"):
    return SummaryCurrency(
        currency=currency,
        allocated=amount,
        reserved="0.0000",
        committed="0.0000",
        actual=amount,
        available="0.0000",
    )


def bucket(actual, day=date(2026, 4, 1)):
    return TimeBucket(
        starts_on=day,
        ends_on=day + timedelta(days=6),
        fiscal_year=2026,
        number=4,
        allocated="0.0000",
        reserved="0.0000",
        committed="0.0000",
        actual=actual,
        available="0.0000",
    )


def series(buckets, grain="month", fx=(), status="current", attempt="ok"):
    never = status == "never"
    return TimeSeriesRead(
        scope=KpiScope(kind="organization", id=None),
        grain=grain,
        period="fiscal_year",
        range=KpiRange.model_validate({"from": date(2026, 4, 1), "to": date(2027, 3, 31)}),
        as_of=date(2026, 12, 7),
        currency="USD",
        buckets=[] if never else list(buckets),
        fx=list(fx),
        summary=SummaryStatus(
            summary="ledger_day",
            status=status,
            as_of=None if never else AT,
            refreshed_at=None,
            last_attempt_at=None,
            last_attempt=None if never else attempt,
        ),
    )


def unit_row(name="Unit", totals=None):
    return DrillUnit(
        id=uuid4(),
        parent_id=None,
        code="U1",
        name=name,
        kind="bu",
        active=True,
        totals=[balance()] if totals is None else totals,
    )


def data(rows=None, totals=None, node=None, fx=(), marks=US, zone="UTC", **movement):
    value = [
        KpiValueRead(
            code=code,
            version=1,
            scope=KpiScope(kind="organization", id=None),
            period="life",
            range=None,
            as_of=date(2026, 12, 7),
            currency="USD",
            value="0.5000" if code == "budget.utilization" else "10.0000",
            fx=list(fx),
            refresh="live",
            refreshed_at=AT,
        )
        for code in REGISTRY
    ]
    node = node or DrillOrganization(
        totals=[balance()] if totals is None else totals,
        rows=[unit_row()] if rows is None else rows,
        next_cursor=None,
        refresh="live",
        refreshed_at=AT,
    )
    months = movement.pop("months", [bucket("60.0000"), bucket("40.0000", date(2026, 5, 1))])
    whole = movement.pop("whole", "100.0000")
    return export.ExportData(
        title="Executive Report",
        subject="Whole organisation",
        organization="Acme",
        generated_at=AT,
        zone=zone,
        view=export.ExportView("month", "fiscal_year", None, None),
        marks=marks,
        definitions=list(REGISTRY.values()),
        values=value,
        series=series(months, fx=fx, **movement),
        whole=series([bucket(whole)], grain="range", fx=fx, **movement),
        node=node,
    )


def pdf_text(report):
    pages = PdfReader(io.BytesIO(render.render_pdf(report))).pages
    return [page.extract_text() for page in pages]


class Page(HTMLParser):
    def __init__(self, content: bytes):
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []
        self.feed(content.decode())

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, text):
        self.text.append(text)


def squeeze(text):
    return re.sub(r"\s+", "", text)


def all_text(report):
    """Visible text of each format, whitespace removed (PDF wraps lines)."""
    book = sheets(render.render_xlsx(report))
    return {
        "html": squeeze("".join(Page(render.render_html(report)).text)),
        "pdf": squeeze("".join(pdf_text(report))),
        "xlsx": squeeze("".join(c for rows in book.values() for row in rows for c in row)),
    }


def test_whole_period_is_served_not_summed():
    report = data(whole="100.0100")
    page = render.render_html(report).decode()
    row = page[page.index('<th scope="row">Whole period</th>') :].split("</tr>")[0]
    assert ">100.01</td>" in row and 'data-value="100.0100"' in row
    text = squeeze("".join(pdf_text(report)))
    assert "Wholeperiod2026-04-012026-04-07USD——" in text
    assert "100.01" in text.split("Wholeperiod")[1].split("BusinessUnits")[0]
    last = table(sheets(render.render_xlsx(report))["Movement"], "Period")[-1]
    assert (last["Period"], last["Actual"]) == ("Whole period", "100.0100")


def test_totals_are_served_not_summed():
    report = data(totals=[balance("10.0100")])  # impossible in production; rows sum to 10.0000
    page = render.render_html(report).decode()
    row = page[page.index("Organisation total") :].split("</tr>")[0]
    assert ">10.01</td>" in row
    assert re.search(r"Organisation total\s*USD\s*10\.01", " ".join(pdf_text(report)))
    last = table(sheets(render.render_xlsx(report))["Business Units"], "Name")[-1]
    assert (last["Name"], last["Allocated"]) == ("Organisation total", "10.0100")


@pytest.mark.parametrize(
    ("status", "attempt", "sentence"),
    [
        ("current", "ok", "Movement over time: As of 2026-12-07 15:34 (UTC)."),
        ("stale", "ok", "Newer entries exist; an update is coming."),
        ("current", "failed", "The last refresh failed, so these figures are from that time."),
        ("never", "ok", "Figures appear after the first summary refresh."),
    ],
)
def test_context_header_in_every_format(status, attempt, sentence):
    fx = [KpiFx(from_currency="EUR", rate="1.1", effective_date=date(2026, 12, 4), source="ECB")]
    report = data(status=status, attempt=attempt, fx=fx)
    lines = render.context_lines(report)
    assert [label for label, _ in lines] == [
        "Report",
        "Organisation",
        "Scope",
        "Filters",
        "Generated",
        "Time zone",
        "Figures as of",
        "Currency",
    ]
    joined = dict(lines)
    assert joined["Filters"] == (
        "Grain: Month. Period: Fiscal year, 2026-04-01 to 2027-03-31. "
        "Every row of each table is included."
    )
    assert sentence in joined["Figures as of"]
    assert joined["Currency"].count("EUR amounts converted to USD at the ECB rate of") == 1
    assert "2026-12-04 (1.1)" in joined["Currency"]
    assert "periods may not add up exactly" in joined["Currency"]
    for fmt, text in all_text(report).items():
        for label, line in lines:
            assert squeeze(label) in text and squeeze(line) in text, (fmt, label)


def test_the_rounding_sentence_needs_a_converted_series():
    assert "may not add up" not in dict(render.context_lines(data()))["Currency"]


def test_every_pdf_page_has_its_number_and_headings():
    report = data(rows=[unit_row(f"Unit {n}") for n in range(400)])
    pages = pdf_text(report)
    assert len(pages) > 3
    for number, text in enumerate(pages, 1):
        assert text.rstrip().endswith(f"Executive Report · Page {number} of {len(pages)}")
        if "U1 Unit" in text:
            assert "Allocated" in text and "Available" in text and "Kind" in text, number


def test_formatting():
    assert render.money("-1234.5600", "USD", DE) == "(-1.234,56)"
    assert render.money("1234567.0040", "JPY", US) == "1,234,567"
    assert render.money("-0.0040", "USD", US) == "—"
    assert render.money("12.3455", "BHD", US) == "12.346"
    assert render.money("1.0000", None, US) == "—"
    assert render.percent("0.5000", US) == "50%"
    assert render.percent("0.1234", DE) == "12,3%"
    assert render.percent(None, US) == "No budget allocated"
    assert render.local_time(AT, "Asia/Kolkata") == "2026-12-07 21:04 (Asia/Kolkata)"
    page = render.render_html(
        data(totals=[balance("-1234.5600")], marks=DE, zone="Asia/Kolkata")
    ).decode()
    assert "(-1.234,56)" in page and "2026-12-07 21:04 (Asia/Kolkata)" in page


def test_pdf_never_cuts_a_date_kind_or_amount():
    wide = "-99999999999999.0000"
    child = DrillUnit(**{**unit_row(totals=[balance(wide)]).model_dump(), "kind": "ou"})
    text = "".join(pdf_text(data(rows=[child], months=[bucket("1.0000")])))
    for whole in ("Operating unit", "2026-04-01 2026-04-07", "(-99,999,999,999,999.00)"):
        assert whole in text, whole


def test_a_null_figure_of_either_unit_says_no_budget_in_every_format():
    report = data()
    nulls = [value.model_copy(update={"value": None}) for value in report.values]
    report = export.ExportData(**{**report.__dict__, "values": nulls})
    assert render.render_html(report).decode().count(">No budget allocated</td>") == len(nulls)
    assert "".join(pdf_text(report)).count("No budget allocated") == len(nulls)
    figures = table(sheets(render.render_xlsx(report))["Key Figures"], "Figure")
    assert [(r["Value"], r["Unit"]) for r in figures] == [("", "No budget allocated")] * len(nulls)


def test_names_are_inert():
    hostile = "<script>alert(1)</script>"
    formula = '=HYPERLINK("http://x","y")'
    node = DrillUnitNode(
        unit=unit_row(hostile),
        units=[unit_row(hostile)],
        rows=[
            DrillProject(id=uuid4(), number="P1", name=formula, status="active", totals=[]),
        ],
        next_cursor=None,
        refresh="live",
        refreshed_at=AT,
    )
    report = data(node=node)
    report = export.ExportData(**{**report.__dict__, "title": hostile, "subject": hostile})
    page = render.render_html(report).decode()
    assert "&lt;script&gt;" in page and "<script" not in page
    workbook = render.render_xlsx(report)
    with zipfile.ZipFile(io.BytesIO(workbook)) as archive:
        parts = {n: archive.read(n).decode() for n in archive.namelist()}
    assert not any(re.search(r"<(\w+:)?f[ />]", text) for text in parts.values())
    holder = next(t for t in parts.values() if "HYPERLINK" in t)
    cell = re.search(r"<(?:\w+:)?c (?:(?!</(?:\w+:)?c>).)*?HYPERLINK", holder)[0]
    assert 't="inlineStr"' in cell
    assert any(r[0] == f"P1 {formula}" for r in sheets(workbook)["Projects"] if r)


def test_html_structure():
    report = data()
    page = Page(render.render_html(report))
    names = [tag for tag, _ in page.tags]
    assert names.count("h1") == 1
    assert names.count("table") == names.count("caption") > 3
    assert all(attrs.get("scope") for tag, attrs in page.tags if tag == "th")
    assert "script" not in names and "img" not in names
    assert not any({"src", "href"} & set(attrs) for _, attrs in page.tags)
    source = render.render_html(report).decode()
    style = source.split("<style>")[1].split("</style>")[0]
    assert style and not re.search(r"[0-9#]", style)


def test_a_never_refreshed_summary_has_no_movement_table():
    report = data(status="never")
    assert "Movement Over Time</caption>" not in render.render_html(report).decode()
    assert sheets(render.render_xlsx(report))["Movement"] == [
        ["Figures appear after the first summary refresh."]
    ]


@pytest.mark.parametrize("name", ["render_html", "render_pdf", "render_xlsx"])
def test_no_connection_in_render(name):
    assert list(inspect.signature(getattr(render, name)).parameters) == ["data"]


@pytest.mark.parametrize("name", ["render_html", "render_pdf", "render_xlsx"])
def test_within_budget_at_the_ceiling(name):
    weeks = [bucket("1.0000", date(2007, 1, 1) + timedelta(weeks=n)) for n in range(1045)]
    report = data(
        rows=[unit_row(f"A business unit with a fairly long name {n}") for n in range(5000)],
        months=weeks,
    )
    started = time.process_time()  # its own work, not a busy machine's queue
    assert getattr(render, name)(report)
    assert time.process_time() - started < 3


def test_filters_extend_the_filter_line_and_dimensions_add_columns():
    group = ReportDimensionRead(id=uuid4(), name="Funding Source", selection="multi", tags=[])
    row = DrillProject(id=uuid4(), number="P-1", name="Alpha", status="active", totals=[balance()])
    node = DrillUnitNode(
        unit=unit_row(),
        units=[],
        rows=[row],
        next_cursor=None,
        refresh="live",
        refreshed_at=AT,
    )
    report = replace(
        data(node=node),
        filters=["Funding Source: Grant"],
        dimensions=[group],
        row_tags={row.id: {group.id: ["=Grant", "Loan"]}},
    )
    assert dict(render.context_lines(report))["Filters"].endswith(
        "included.; Funding Source: Grant"
    )
    book = sheets(render.render_xlsx(report))
    first, total = table(book["Projects"], "Name")
    assert (first["Funding Source"], total["Funding Source"]) == ("=Grant; Loan", "")
    assert "Funding Source" not in book["Child Units"][-1]
    for fmt, text in all_text(report).items():
        assert squeeze("=Grant; Loan") in text, fmt
