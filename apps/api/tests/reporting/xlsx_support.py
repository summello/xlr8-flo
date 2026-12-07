"""Read a workbook written by `kernel/xlsx.py` back into sheets of cell texts."""

import io
import re
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def sheets(data: bytes) -> dict[str, list[list[str]]]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = [
            s.get("name") for s in ET.fromstring(archive.read("xl/workbook.xml")).iter(NS + "sheet")
        ]
        out: dict[str, list[list[str]]] = {}
        for number, name in enumerate(names, 1):
            rows = []
            for row in ET.fromstring(archive.read(f"xl/worksheets/sheet{number}.xml")).iter(
                NS + "row"
            ):
                cells: dict[int, str] = {}
                for cell in row.findall(NS + "c"):
                    index = 0
                    for char in re.match("[A-Z]+", cell.get("r"))[0]:
                        index = index * 26 + ord(char) - 64
                    cells[index] = cell.findtext(NS + "v") or "".join(
                        t.text or "" for t in cell.iter(NS + "t")
                    )
                rows.append([cells.get(i, "") for i in range(1, max(cells, default=0) + 1)])
            out[name] = rows
        return out


def table(rows: list[list[str]], first: str) -> list[dict[str, str]]:
    """The rows under the header row that starts with `first`, keyed by heading."""
    start = next(i for i, row in enumerate(rows) if row and row[0] == first)
    heads = rows[start]
    return [
        dict(zip(heads, row + [""] * (len(heads) - len(row)), strict=True))
        for row in rows[start + 1 :]
    ]
