"""Report pages for fpdf: millimetre geometry, unshaped text measured per character.

Geometry is float because fpdf's is; it never carries an amount, which stays a formatted string.
Lives in the kernel so money modules keep the float ban (apps/api/scripts/check_money_floats.py).
"""

from collections.abc import Collection, Sequence

from fpdf import FPDF


class _CharWidths(dict[str, float]):
    def __init__(self, pdf: FPDF) -> None:
        super().__init__()
        self.pdf = pdf

    def __missing__(self, char: str) -> float:
        self[char] = width = self.pdf.get_string_width(char)
        return width


class Report(FPDF):
    """Landscape A4 with a centred "<title> · Page n of N" footer."""

    def __init__(self, title: str, font: str, line: float) -> None:
        super().__init__(unit="mm", format="A4", orientation="L")
        self.report = title
        self.report_font = font
        self.row = line
        self._widths = _CharWidths(self)

    def width(self, text: str) -> float:
        """Width at the current size: the font is unshaped, so characters simply add up."""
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
        self.set_font(self.report_font, "", 8)
        page = f" · Page {self.page_no()} of {{nb}}"
        title = self.fit(self.report, self.epw - self.width(page))
        self.cell(0, self.row, title + page, align="C")

    def headings(
        self, heads: Sequence[str], widths: Sequence[float], right: Collection[str]
    ) -> None:
        self.set_font(self.report_font, "", 8)
        for head, width in zip(heads, widths, strict=True):
            self.cell(width, self.row, head, border="B", align="R" if head in right else "L")
        self.ln(self.row)
