"""E15-S08: the stdlib OOXML writer moved to the kernel, now with numeric cells."""

import io
import zipfile
from decimal import Decimal
from xml.etree import ElementTree as ET

from flo.kernel.xlsx import write_xlsx

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def test_sheets_numbers_strings_and_gaps():
    data = write_xlsx(
        [("One", [["=1+1", Decimal("-1234.5600"), None, "x\x0by"]]), ("Two", [])],
        description="check",
    )
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        parts = {name: ET.fromstring(archive.read(name)) for name in archive.namelist()}
    cells = {c.get("r"): c for c in parts["xl/worksheets/sheet1.xml"].iter(NS + "c")}
    assert set(cells) == {"A1", "B1", "D1"}
    assert cells["A1"].get("t") == "inlineStr" and cells["A1"].find(NS + "f") is None
    assert cells["B1"].get("t") is None and cells["B1"].findtext(NS + "v") == "-1234.5600"
    assert "".join(cells["D1"].itertext()) == "xy"
    assert "xl/worksheets/sheet2.xml" in parts
    overrides = [e.get("PartName") for e in parts["[Content_Types].xml"]]
    assert [p for p in overrides if p and "worksheets" in p] == [
        "/xl/worksheets/sheet1.xml",
        "/xl/worksheets/sheet2.xml",
    ]
    assert [s.get("name") for s in parts["xl/workbook.xml"].iter(NS + "sheet")] == ["One", "Two"]
