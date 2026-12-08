"""Minimal stdlib OOXML writer: text cells are always inline strings, never formulas."""

import io
import re
import zipfile
from collections.abc import Sequence
from decimal import Decimal
from xml.etree import ElementTree as ET

XLSX_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
type Cell = str | Decimal | None

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE = "http://schemas.openxmlformats.org/package/2006"
_ILLEGAL = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


def _column(index: int) -> str:
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def _worksheet(rows: Sequence[Sequence[Cell]]) -> bytes:
    sheet = ET.Element(f"{{{_MAIN}}}worksheet")
    data = ET.SubElement(sheet, f"{{{_MAIN}}}sheetData")
    for number, values in enumerate(rows, 1):
        row = ET.SubElement(data, f"{{{_MAIN}}}row", r=str(number))
        for index, value in enumerate(values, 1):
            if value is None:
                continue
            cell = ET.SubElement(row, f"{{{_MAIN}}}c", r=f"{_column(index)}{number}")
            if isinstance(value, Decimal):
                ET.SubElement(cell, f"{{{_MAIN}}}v").text = format(value, "f")
            else:
                cell.set("t", "inlineStr")
                inline = ET.SubElement(cell, f"{{{_MAIN}}}is")
                ET.SubElement(inline, f"{{{_MAIN}}}t").text = _ILLEGAL.sub("", value)
    return ET.tostring(sheet)


def write_xlsx(
    sheets: Sequence[tuple[str, Sequence[Sequence[Cell]]]], *, description: str
) -> bytes:
    """One workbook; sheet names are code constants."""
    numbers = range(1, len(sheets) + 1)
    overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType='
        '"application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for n in numbers
    )
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            f'<Types xmlns="{_PACKAGE}/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType='
            '"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            f"{overrides}"
            '<Override PartName="/docProps/core.xml" '
            'ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{_PACKAGE}/relationships">'
            f'<Relationship Id="r1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/>'
            f'<Relationship Id="r2" Type="{_PACKAGE}/relationships/metadata/core-properties" '
            'Target="docProps/core.xml"/></Relationships>',
        )
        workbook = ET.Element(f"{{{_MAIN}}}workbook")
        listed = ET.SubElement(workbook, f"{{{_MAIN}}}sheets")
        for n, (name, _) in zip(numbers, sheets, strict=True):
            ET.SubElement(
                listed,
                f"{{{_MAIN}}}sheet",
                {"name": name, "sheetId": str(n), f"{{{_REL}}}id": f"r{n}"},
            )
        archive.writestr("xl/workbook.xml", ET.tostring(workbook))
        archive.writestr(
            "xl/_rels/workbook.xml.rels",
            f'<Relationships xmlns="{_PACKAGE}/relationships">'
            + "".join(
                f'<Relationship Id="r{n}" Type="{_REL}/worksheet" '
                f'Target="worksheets/sheet{n}.xml"/>'
                for n in numbers
            )
            + "</Relationships>",
        )
        for n, (_, rows) in zip(numbers, sheets, strict=True):
            archive.writestr(f"xl/worksheets/sheet{n}.xml", _worksheet(rows))
        core = ET.Element(f"{{{_PACKAGE}/metadata/core-properties}}coreProperties")
        ET.SubElement(core, "{http://purl.org/dc/elements/1.1/}description").text = description
        archive.writestr("docProps/core.xml", ET.tostring(core))
    return output.getvalue()
