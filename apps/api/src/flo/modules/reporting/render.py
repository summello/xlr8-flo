"""HTML, PDF and Excel from one `ExportData` (E15-S08).

No function here takes a connection (the `purchasing/pdf.py` rule), so a file can contain only
what the guarded reads returned. Every format draws the same sections from the same helpers.
"""

from __future__ import annotations

import html
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from importlib.resources import files
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from flo.kernel.money import quantize
from flo.kernel.xlsx import Cell, write_xlsx
from flo.modules.reporting.schemas import DrillOrganization, DrillUnit, DrillUnitNode

if TYPE_CHECKING:
    from flo.modules.budget.service import SummaryCurrency
    from flo.modules.reporting.export import ExportData, Marks
    from flo.modules.reporting.schemas import TimeBucket

_GRAINS = {
    "year": "Year",
    "quarter": "Quarter",
    "fiscal_period": "Fiscal period",
    "month": "Month",
    "week": "Week",
}
_PERIODS = {
    "mtd": "Month to date",
    "qtd": "Quarter to date",
    "ytd": "Year to date",
    "fiscal_year": "Fiscal year",
    "range": "Date range",
}
_AMOUNTS = ("allocated", "reserved", "committed", "actual", "available")
_AMOUNT_HEADS = tuple(name.title() for name in _AMOUNTS)
_UNIT_KINDS = {"bu": "Business unit", "ou": "Operating unit"}


@dataclass(frozen=True)
class Amount:
    """A served decimal string; formatted for reading, written exactly to Excel."""

    value: str | None
    currency: str | None
    ratio: bool = False


@dataclass(frozen=True)
class Section:
    title: str
    heads: tuple[str, ...] = ()  # empty: notes only
    rows: Sequence[tuple[str | Amount, ...]] = ()
    notes: tuple[str, ...] = field(default=())


def _grouped(number: Decimal, marks: Marks) -> str:
    """Digits of a non-negative Decimal with the reader's marks."""
    # ponytail: three-digit grouping only (no lakh grouping); Babel if a customer needs it.
    whole, _, fraction = format(number, "f").partition(".")
    grouped = f"{int(whole):,}".replace(",", marks.group)
    return f"{grouped}{marks.decimal}{fraction}" if fraction else grouped


def money(value: str, currency: str | None, marks: Marks) -> str:
    if currency is None:
        return "—"
    amount = quantize(Decimal(value), currency)
    if amount == 0:
        return "—"
    digits = _grouped(abs(amount), marks)
    return f"(-{digits})" if amount < 0 else digits


def percent(value: str | None, marks: Marks) -> str:
    if value is None:
        return "No budget allocated"
    number = (Decimal(value) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    digits = _grouped(abs(number), marks).removesuffix(f"{marks.decimal}0")
    return f"{'-' if number < 0 else ''}{digits}%"


def local_time(at: datetime, zone: str) -> str:
    return f"{at.astimezone(ZoneInfo(zone)):%Y-%m-%d %H:%M} ({zone})"


def bucket_label(grain: str, bucket: TimeBucket) -> str:
    if grain == "year":
        return f"FY{bucket.fiscal_year}"
    if grain == "quarter":
        return f"FY{bucket.fiscal_year} Q{bucket.number}"
    if grain == "fiscal_period":
        return f"FY{bucket.fiscal_year} P{bucket.number}"
    if grain == "month":
        assert bucket.starts_on is not None
        return f"{bucket.starts_on:%Y-%m}"
    if grain == "week":
        return f"Week {bucket.number}"
    return "Whole period"


def freshness(data: ExportData) -> str:
    """The four strings of the dashboard's `freshness()`."""
    summary = data.series.summary
    if summary.status == "never" or summary.as_of is None:
        return "Figures appear after the first summary refresh."
    as_of = f"As of {local_time(summary.as_of, data.zone)}."
    if summary.last_attempt == "failed":
        return f"{as_of} The last refresh failed, so these figures are from that time."
    if summary.status == "stale":
        return f"{as_of} Newer entries exist; an update is coming."
    return as_of


def _currency_context(data: ExportData) -> str:
    currency = data.values[0].currency
    if data.series.scope.kind == "project":
        return f"Amounts in {currency}, the project's currency."
    sentences = [
        f"Key figures and movement in {currency}."
        if currency
        else "Key figures and movement have no currency yet."
    ]
    rates = [fx for value in data.values for fx in value.fx] + list(data.series.fx)
    sentences += dict.fromkeys(
        f"{fx.from_currency} amounts converted to {currency} at the ECB rate of "
        f"{fx.effective_date.isoformat()} ({fx.rate})."
        for fx in rates
    )
    if data.series.fx:
        sentences.append(
            "Each period is converted and rounded on its own, so periods may not add up exactly "
            "to the whole period."
        )
    sentences.append("Table amounts are by currency, not converted.")
    return " ".join(sentences)


def context_lines(data: ExportData) -> list[tuple[str, str]]:
    window = data.series.range
    assert window.start is not None and window.end is not None
    return [
        ("Report", data.title),
        ("Organisation", data.organization),
        ("Scope", data.subject),
        (
            "Filters",
            f"Grain: {_GRAINS[data.view.grain]}. Period: {_PERIODS[data.view.period]}, "
            f"{window.start.isoformat()} to {window.end.isoformat()}. "
            "Every row of each table is included.",
        ),
        ("Generated", local_time(data.generated_at, data.zone)),
        ("Time zone", f"{data.zone}. Dates are calendar days; times are shown in this zone."),
        (
            "Figures as of",
            "Key figures and tables are live at the generation time. "
            f"Movement over time: {freshness(data)}",
        ),
        ("Currency", _currency_context(data)),
    ]


def _balances(
    name: str, totals: Sequence[SummaryCurrency], kind: str | None = None
) -> list[tuple[str | Amount, ...]]:
    lead = (name,) if kind is None else (name, kind)
    if not totals:
        return [(*lead, "", "No budget yet", "", "", "", "")]
    return [
        (*lead, t.currency, *(Amount(getattr(t, a), t.currency) for a in _AMOUNTS)) for t in totals
    ]


def _total_rows(
    label: str, totals: Sequence[SummaryCurrency], kind: str | None = None
) -> list[tuple[str | Amount, ...]]:
    """Always the served totals, never a sum computed here."""
    return _balances(label, totals, kind) if totals else []


def _units(units: Sequence[DrillUnit]) -> list[tuple[str | Amount, ...]]:
    return [
        row
        for u in units
        for row in _balances(
            f"{u.code} {u.name}" + ("" if u.active else " (inactive)"),
            u.totals,
            _UNIT_KINDS[u.kind],
        )
    ]


def _tables(data: ExportData) -> list[Section]:
    node = data.node
    heads = ("Name", "Currency", *_AMOUNT_HEADS)
    unit_heads = ("Name", "Kind", "Currency", *_AMOUNT_HEADS)
    if isinstance(node, DrillOrganization):
        return [
            Section(
                "Business Units",
                unit_heads,
                _units(node.rows) + _total_rows("Organisation total", node.totals, ""),
                ("Each business unit counts its own projects. Operating units are separate rows.",),
            )
        ]
    projects = [r for p in node.rows for r in _balances(f"{p.number} {p.name}", p.totals)]
    if isinstance(node, DrillUnitNode):
        return [
            Section(
                "Projects",
                heads,
                projects + _total_rows("Business unit total", node.unit.totals),
            ),
            Section(
                "Child Units",
                unit_heads,
                _units(node.units),
                ("Child units are reported on their own and are not part of this unit's figures.",),
            ),
        ]
    own = _balances(f"{node.project.number} {node.project.name}", node.own)
    return [
        Section("This Project", heads, own),
        Section(
            "Sub-Projects",
            heads,
            projects + _total_rows("Project total", node.project.totals),
        ),
    ]


def _movement(data: ExportData) -> Section:
    series = data.series
    if series.summary.status == "never":
        return Section("Movement Over Time", notes=(freshness(data),))
    currency = series.currency

    def row(label: str, bucket: TimeBucket) -> tuple[str | Amount, ...]:
        return (
            label,
            bucket.starts_on.isoformat() if bucket.starts_on else "",
            bucket.ends_on.isoformat(),
            currency or "",
            *(Amount(getattr(bucket, a), currency) for a in _AMOUNTS),
        )

    note = (
        "This project's own movements. Sub-projects are listed below and reported on their own "
        "pages."
    )
    return Section(
        "Movement Over Time",
        ("Period", "Starts", "Ends", "Currency", *_AMOUNT_HEADS),
        [row(bucket_label(series.grain, b), b) for b in series.buckets]
        + [row("Whole period", b) for b in data.whole.buckets],
        (note,) if series.scope.kind == "project" else (),
    )


def sections(data: ExportData) -> list[Section]:
    served = {value.code: value for value in data.values}
    figures: list[tuple[str | Amount, ...]] = []
    for kpi in data.definitions:
        value = served[kpi.code]
        ratio = kpi.unit == "percent"
        figures.append(
            (
                kpi.name,
                Amount(value.value, value.currency, ratio),
                "" if ratio else value.currency or "",
            )
        )
    return [
        Section("Key Figures", ("Figure", "Value", "Currency"), figures),
        Section(
            "About These Figures",
            ("Name", "Definition", "Calculation", "Source", "Currency basis", "Refresh"),
            [
                (k.name, k.definition, k.calculation, k.source, k.currency_basis, k.refresh)
                for k in data.definitions
            ],
        ),
        _movement(data),
        *_tables(data),
    ]


def _shown(cell: Amount, marks: Marks) -> str:
    if cell.ratio or cell.value is None:
        return percent(cell.value, marks)  # a null figure of either unit: "No budget allocated"
    return money(cell.value, cell.currency, marks)


# -- HTML ---------------------------------------------------------------------------------

# Keywords only: a file cannot load tokens.css, so it carries no colour or size value.
_STYLE = (
    "body{font-family:system-ui,sans-serif}table{border-collapse:collapse}"
    "th,td{text-align:start;vertical-align:top}"
    ".amount{text-align:end;font-variant-numeric:tabular-nums;white-space:nowrap}"
    "caption{text-align:start;font-weight:bold}@media print{thead{display:table-header-group}}"
)


def _e(text: str) -> str:
    return html.escape(text, quote=True)


def _td(cell: str | Amount, marks: Marks) -> str:
    if isinstance(cell, str):
        return f"<td>{_e(cell)}</td>"
    return (
        f'<td class="amount" data-value="{_e(cell.value or "")}" '
        f'data-currency="{_e(cell.currency or "")}">{_e(_shown(cell, marks))}</td>'
    )


def render_html(data: ExportData) -> bytes:
    out = [
        '<!doctype html><html lang="en"><head><meta charset="utf-8">',
        f"<title>{_e(data.title)}</title><style>{_STYLE}</style></head><body>",
        f"<h1>{_e(data.title)}</h1><dl>",
        *(f"<dt>{_e(label)}</dt><dd>{_e(text)}</dd>" for label, text in context_lines(data)),
        "</dl>",
    ]
    for section in sections(data):
        out.append(f"<section><h2>{_e(section.title)}</h2>")
        out += [f"<p>{_e(note)}</p>" for note in section.notes]
        if section.heads:
            heads = "".join(f'<th scope="col">{_e(h)}</th>' for h in section.heads)
            out.append(
                f"<table><caption>{_e(section.title)}</caption>"
                f"<thead><tr>{heads}</tr></thead><tbody>"
            )
            for first, *rest in section.rows:
                assert isinstance(first, str)
                cells = "".join(_td(cell, data.marks) for cell in rest)
                out.append(f'<tr><th scope="row">{_e(first)}</th>{cells}</tr>')
            out.append("</tbody></table>")
        out.append("</section>")
    out.append("</body></html>")
    return "".join(out).encode()


# -- PDF ----------------------------------------------------------------------------------

# Geometry copied from purchasing/pdf.py (A4, margins 15, line 4.5); landscape for five amounts.
_FONT = "NotoSans"
_LINE = 4.5
_NAME = 52.0
_NARROW = 16.0  # currency
_KIND = 22.0  # "Operating unit" does not fit the currency width
_DATE = 18.0
_PERIOD = 20.0


class _CharWidths(dict[str, float]):
    def __init__(self, pdf: FPDF) -> None:
        super().__init__()
        self.pdf = pdf

    def __missing__(self, char: str) -> float:
        self[char] = width = self.pdf.get_string_width(char)
        return width


class _Report(FPDF):
    def __init__(self, title: str) -> None:
        super().__init__(unit="mm", format="A4", orientation="L")
        self.report = title
        self._widths = _CharWidths(self)

    def width(self, text: str) -> float:
        """Width at the table size (8 pt): the font is unshaped, so characters simply add up."""
        return sum(map(self._widths.__getitem__, text))

    def fit(self, text: str, width: float) -> str:
        text = " ".join(text.split())
        room = width - 2 * self.c_margin
        if self.width(text) <= room:
            return text
        used = self._widths["…"]
        for end, char in enumerate(text):
            used += self._widths[char]
            if used > room:
                return text[:end] + "…"
        return text

    def footer(self) -> None:
        self.set_y(-15)
        self.set_font(_FONT, "", 8)
        page = f" · Page {self.page_no()} of {{nb}}"
        title = self.fit(self.report, self.epw - self.width(page))
        self.cell(0, _LINE, title + page, align="C")


def _widths(heads: tuple[str, ...], epw: float) -> list[float]:
    if heads[0] == "Figure":
        return [_NAME, (epw - _NAME - _NARROW) / 5, _NARROW]
    known = {
        "Name": _NAME,
        "Period": _PERIOD,
        "Starts": _DATE,
        "Ends": _DATE,
        "Currency": _NARROW,
        "Kind": _KIND,
    }
    share = (epw - sum(known.get(h, 0.0) for h in heads)) / len(_AMOUNT_HEADS)
    return [known.get(h, share) for h in heads]


def _block(pdf: FPDF, size: int, text: str) -> None:
    pdf.set_font(_FONT, "", size)
    pdf.multi_cell(0, size * 0.5, text, new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _headings(pdf: FPDF, heads: tuple[str, ...], widths: Sequence[float]) -> None:
    pdf.set_font(_FONT, "", 8)
    for head, width in zip(heads, widths, strict=True):
        align = "R" if head in (*_AMOUNT_HEADS, "Value") else "L"
        pdf.cell(width, _LINE, head, border="B", align=align)
    pdf.ln(_LINE)


def _about(pdf: FPDF, section: Section) -> None:
    for name, *texts in section.rows:
        body = "\n".join(f"{h}: {t}" for h, t in zip(section.heads[1:], texts, strict=True))
        pdf.set_font(_FONT, "", 8)
        height = pdf.multi_cell(pdf.epw - _NAME, _LINE, body, dry_run=True, output="HEIGHT")
        assert isinstance(height, float)
        if pdf.will_page_break(height):
            pdf.add_page()
        assert isinstance(name, str)
        pdf.cell(_NAME, _LINE, name)
        pdf.multi_cell(pdf.epw - _NAME, _LINE, body, new_x=XPos.LMARGIN, new_y=YPos.NEXT)


def _grid(pdf: _Report, section: Section, marks: Marks) -> None:
    widths = _widths(section.heads, pdf.epw)
    _headings(pdf, section.heads, widths)
    # ponytail: rows are placed with text(), a fifth of cell()'s cost and a tenth of the table
    # helper's (5,000 rows in about a second); E15-S09 owns anything larger.
    for row in section.rows:
        if pdf.will_page_break(_LINE):
            pdf.add_page()
            _headings(pdf, section.heads, widths)
        x, baseline = pdf.l_margin, pdf.y + 0.5 * _LINE + 0.3 * pdf.font_size
        for cell, width in zip(row, widths, strict=True):
            if isinstance(cell, Amount) or cell == "No budget yet":
                # right-aligned and never cut
                text = _shown(cell, marks) if isinstance(cell, Amount) else cell
                pdf.text(x + width - pdf.c_margin - pdf.width(text), baseline, text)
            elif cell:
                pdf.text(x + pdf.c_margin, baseline, pdf.fit(cell, width))
            x += width
        pdf.set_y(pdf.y + _LINE)


def render_pdf(data: ExportData) -> bytes:
    pdf = _Report(data.title)
    pdf.alias_nb_pages()
    pdf.set_creation_date(data.generated_at)
    pdf.set_title(data.title)
    pdf.set_producer("XLR8 FLO report")
    # ponytail: font shared with purchasing by resource path; move both to kernel/data when a
    # third renderer needs it.
    pdf.add_font(
        _FONT, "", str(files("flo.modules.purchasing").joinpath("fonts/NotoSans-Regular.ttf"))
    )
    pdf.set_margins(15, 15, 15)
    pdf.set_auto_page_break(True, 15)
    pdf.add_page()
    _block(pdf, 18, data.title)
    for label, text in context_lines(data):
        _block(pdf, 10, f"{label}: {text}")
    for section in sections(data):
        pdf.ln(4)
        if pdf.will_page_break(6 * _LINE):  # keep a heading with its first rows
            pdf.add_page()
        _block(pdf, 11, section.title)
        for note in section.notes:
            _block(pdf, 8, note)
        if section.title == "About These Figures":
            _about(pdf, section)
        elif section.heads:
            _grid(pdf, section, data.marks)
    return bytes(pdf.output())


# -- Excel --------------------------------------------------------------------------------


def _sheet_cell(cell: str | Amount) -> Cell:
    if isinstance(cell, str):
        return cell
    # ponytail: Excel displays 15 significant digits; the file holds the served digits exactly.
    return None if cell.value is None else Decimal(cell.value)


def render_xlsx(data: ExportData) -> bytes:
    sheets: list[tuple[str, list[list[Cell]]]] = [
        ("Context", [[label, text] for label, text in context_lines(data)])
    ]
    for section in sections(data):
        rows: list[list[Cell]] = [[note] for note in section.notes]
        heads = section.heads
        body = [[_sheet_cell(cell) for cell in row] for row in section.rows]
        if section.title == "Key Figures":
            heads = ("Figure", "Value", "Unit")
            for row, shown in zip(body, section.rows, strict=True):
                figure = shown[1]
                assert isinstance(figure, Amount)
                if figure.value is None:
                    row[2] = "No budget allocated"
                elif figure.ratio:
                    row[2] = "ratio"
        if heads:
            rows += [list(heads), *body]
        name = "Movement" if section.title == "Movement Over Time" else section.title
        sheets.append((name, rows))
    return write_xlsx(sheets, description=data.title)
