"""E19-S02: the ASVS 5.0 L2 self-assessment stays complete and evidenced."""

import collections
import csv
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[4]
CSV = (ROOT / "docs/security/asvs-5.0.0.csv").read_text(encoding="utf-8-sig")
DOCUMENT = (ROOT / "docs/security/asvs-l2.md").read_text(encoding="utf-8")

STATUSES = ("pass", "fail", "n/a", "planned")
SEVERITIES = ("critical", "high", "medium", "low")
OWNERS = ("E19-S03", "E19-S04", "operator")
ROW = re.compile(
    r"^\| (V\d+\.\d+\.\d+) \| [123] \| ([^|]+) \| ([^|]+) \| ([^|]+) \| (.*) \|$", re.M
)


def problems(requirements: str, document: str, root: Path = ROOT) -> list[str]:
    lines = [line for line in requirements.splitlines() if not line.startswith("#")]
    wanted = [row["req_id"] for row in csv.DictReader(lines) if row["L"] in {"1", "2"}]
    rows = ROW.findall(document)
    seen = collections.Counter(row[0] for row in rows)
    found = [f"{i}: appears {seen[i]} times" for i in wanted if seen[i] != 1]
    found += [f"{i}: not a Level 1 or 2 id" for i in seen if i not in wanted]

    for ident, status, severity, owner, evidence in rows:
        if status not in STATUSES:
            found.append(f"{ident}: unknown status {status}")
        if status in {"fail", "planned"} and severity not in SEVERITIES:
            found.append(f"{ident}: {status} needs a severity")
        if status == "fail" and severity in {"critical", "high"}:
            found.append(f"{ident}: open {severity} finding")
        if status == "planned" and owner not in OWNERS:
            found.append(f"{ident}: planned needs an owner")
        if not evidence.strip():
            found.append(f"{ident}: no evidence or reason")
        if status != "pass":
            continue
        cited = re.findall(r"`([^`]+)`", evidence)
        if not cited:
            found.append(f"{ident}: pass cites nothing")
        for citation in cited:
            name, _, test = citation.partition("::")
            path = root / name
            if not path.is_file():
                found.append(f"{ident}: missing path {name}")
            elif test and f"def {test}(" not in path.read_text(encoding="utf-8"):
                found.append(f"{ident}: missing test {citation}")

    summary = document.partition("## Requirements")[0]
    counts = collections.Counter(row[1] for row in rows)
    found += [
        f"summary: {status} is not {counts[status]}"
        for status in STATUSES
        if f"| {status} | {counts[status]} |" not in summary
    ]
    found += [
        f"summary: {ident} is {status} and not listed"
        for ident, status, *_ in rows
        if status in {"fail", "planned"} and not re.search(rf"{re.escape(ident)}\b", summary)
    ]
    return found


def test_the_assessment_is_complete_and_evidenced():
    assert problems(CSV, DOCUMENT) == []


def first(status: str) -> str:
    return next(m.group(0) for m in ROW.finditer(DOCUMENT) if m.group(2) == status)


@pytest.mark.parametrize(
    "status,edit,message",
    [
        ("pass", lambda row: "", "appears 0 times"),
        ("pass", lambda row: f"{row}\n{row}", "appears 2 times"),
        ("pass", lambda row: re.sub(r"`[^`]+`", "`apps/nowhere.py`", row), "missing path"),
        ("pass", lambda row: row[:-2] + " `apps/api/pyproject.toml::test_x` |", "missing test"),
        ("fail", lambda row: re.sub(r"\| (medium|low) \|", "| high |", row), "open high finding"),
        ("fail", lambda row: row.replace("| fail |", "| done |"), "unknown status"),
        ("planned", lambda row: re.sub(r"E19-S0\d|operator", "-", row), "needs an owner"),
    ],
)
def test_the_gate_bites(status, edit, message):
    row = first(status)
    planted = DOCUMENT.replace(row, edit(row))
    assert any(message in problem for problem in problems(CSV, planted)), message


@pytest.mark.parametrize(
    "area",
    [
        "Authentication",
        "Authorization",
        "Multi-tenancy and scope",
        "Financial business logic",
        "Imports",
        "Uploads",
        "Integrations",
        "Administrative functions",
    ],
)
def test_every_sec_002_area_has_a_threat_model_with_a_rated_threat(area):
    models = (ROOT / "docs/security/threat-models.md").read_text(encoding="utf-8")
    section = re.search(rf"^## {area}$(.*?)(?=^## |\Z)", models, re.M | re.S)
    assert section, area
    assert re.search(r"^\| [STRIDE/]+: .*\| (low|medium|high) \|$", section.group(1), re.M)
