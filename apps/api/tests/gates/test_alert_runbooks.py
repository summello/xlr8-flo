"""E20-S05: every alert has a runbook and says so; the operator docs name only things that exist."""

from __future__ import annotations

import ast
import re
import shutil
from pathlib import Path

import pytest

from flo.modules.ops.monitors import MONITORS

ROOT = Path(__file__).resolve().parents[4]
SOURCE = ROOT / "apps/api/src/flo"
DOCS = ROOT / "docs/ops"

NOT_ALERTS = {"notification_digests": "informational count logged at INFO"}
NOT_OPERATOR_COMMANDS = {"flo.modules.reporting.kpis": "developer tool: rewrites the KPI lock file"}
# Sites that build the name at run time; their names come from MONITORS and `_monitor("…"` calls.
FORMAT_SITES = {"modules/ops/monitors.py": 1, "modules/reporting/background.py": 1}
# Alerts that log under another key than business_monitor / quota.*.
OTHER_ALERTS = {"quota_collection_failed": "quota collection failed"}
NAME = re.compile(
    r'business_monitor=(\w+)|"business_monitor":\s*"(\w+)"|_monitor\(\s*"(\w+)"|'
    r'"(quota\.[a-z_]+)[ "]'
)
# A path in the text, or a module's RUNBOOK constant, whose own path is checked below.
LINK = re.compile(r"runbook=(docs/ops/[\w.-]+\.md)|\bRUNBOOK\b")
RUNBOOK = re.compile(r'^RUNBOOK = "([^"]*)"$', re.M)
LABELS = ("**Severity:**", "**Owner:**", "**Means:**", "**Check:**", "**Do:**")
LOG_METHODS = {"debug", "info", "warning", "error", "critical", "exception"}


def alert_names(source: Path) -> set[str]:
    names = {name for name, _, _ in MONITORS}
    for path in source.rglob("*.py"):
        text = path.read_text()
        names.update(next(filter(None, found)) for found in NAME.findall(text))
        names.update(name for name, marker in OTHER_ALERTS.items() if marker in text)
    return names - NOT_ALERTS.keys()


def format_sites(source: Path) -> dict[str, int]:
    counts = {
        path.relative_to(source).as_posix(): len(
            re.findall(r"business_monitor=[%{]", path.read_text())
        )
        for path in source.rglob("*.py")
    }
    return {path: count for path, count in counts.items() if count}


def unlinked_log_sites(source: Path) -> list[str]:
    """Alert log calls that do not carry a runbook link to a file that exists."""
    bad = []
    markers = ("business_monitor", '"quota.', *OTHER_ALERTS.values())
    for path in source.rglob("*.py"):
        text = path.read_text()
        for function in ast.walk(ast.parse(text)):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            fields = "".join(
                ast.get_source_segment(text, node) or ""
                for node in ast.walk(function)
                if isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "fields" for t in node.targets)
            )
            for call in ast.walk(function):
                if not (
                    isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr in LOG_METHODS
                ):
                    continue
                segment = ast.get_source_segment(text, call) or ""
                if re.search(r"\bfields\b", segment):
                    segment += fields
                if not any(marker in segment for marker in markers):
                    continue
                if any(f"business_monitor={name}" in segment for name in NOT_ALERTS):
                    continue
                link = LINK.search(segment)
                if link is None or (link[1] and not (ROOT / link[1]).is_file()):
                    bad.append(f"{path.name}:{call.lineno}")
    return list(dict.fromkeys(bad))  # a nested function is walked once per enclosing function


def problems(source: Path, docs: Path) -> list[str]:
    sections: dict[str, str] = {}
    for page in docs.glob("*.md"):
        for block in re.split(r"^## ", page.read_text(), flags=re.M)[1:]:
            title, _, body = block.partition("\n")
            sections[title.strip()] = body
    found = []
    for name in sorted(alert_names(source)):
        section = sections.get(name)
        if section is None:
            found.append(f"{name}: no runbook section")
            continue
        found.extend(f"{name}: no {label}" for label in LABELS if label not in section)
        severity = re.search(r"\*\*Severity:\*\* (error|warning)\b", section)
        if "**Severity:**" in section and not severity:
            found.append(f"{name}: severity is not error or warning")
    if format_sites(source) != FORMAT_SITES:
        found.append(f"format sites changed: {format_sites(source)}")
    found.extend(f"{site}: alert log has no runbook link" for site in unlinked_log_sites(source))
    found.extend(
        f"{path.name}: RUNBOOK names no file"
        for path in source.rglob("*.py")
        for page in RUNBOOK.findall(path.read_text())
        if not (ROOT / page).is_file()
    )
    return found


def test_every_alert_has_a_runbook_and_links_to_it() -> None:
    assert problems(SOURCE, DOCS) == []
    assert {"stuck_approvals", "report_export_stuck", "quota.alert"} <= alert_names(SOURCE)


@pytest.mark.parametrize(
    ("file", "old", "new", "expected"),
    [
        ("src/modules/new.py", "", '"business_monitor=made_up"\n', "made_up: no runbook section"),
        ("src/modules/new.py", "", '"business_monitor=%s"\n', "format sites changed"),
        ("docs/email.md", "## email_cap_reached", "## gone", "email_cap_reached: no runbook"),
        ("docs/email.md", "**Check:**", "Check:", "email_cap_reached: no **Check:**"),
        (
            "src/modules/new.py",
            "",
            'def f():\n    log.error("business_monitor=email_cap_reached")\n',
            "new.py:2: alert log has no runbook link",
        ),
        (
            "src/modules/ops/quota.py",
            '"runbook": RUNBOOK,',
            "",
            "quota.py:1",
        ),
        (
            "src/modules/ops/quota.py",
            "free-tier-headroom.md",
            "gone.md",
            "quota.py: RUNBOOK names no file",
        ),
    ],
)
def test_gate_fails_on_a_planted_violation(
    tmp_path: Path, file: str, old: str, new: str, expected: str
) -> None:
    source, docs = tmp_path / "src", tmp_path / "docs"
    shutil.copytree(SOURCE, source, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(DOCS, docs, ignore=shutil.ignore_patterns("restore-drills"))
    target = tmp_path / file
    if old:
        target.write_text(target.read_text().replace(old, new))
    else:
        target.write_text(new)
    assert any(expected in problem for problem in problems(source, docs))


def guarded_modules() -> set[str]:
    return {
        ".".join(("flo", *path.relative_to(SOURCE).with_suffix("").parts))
        for path in SOURCE.rglob("*.py")
        if re.search(r'^if __name__ == "__main__":', path.read_text(), flags=re.M)
    }


def test_operator_commands_match_the_source() -> None:
    listed = set(re.findall(r"`python -m (flo[\w.]*)", (DOCS / "README.md").read_text()))
    assert listed - guarded_modules() == set()
    assert guarded_modules() - listed - NOT_OPERATOR_COMMANDS.keys() == set()


def unknown_screen_paths(guide: str) -> list[str]:
    web = ROOT / "apps/web/src/routes"
    static = set(re.findall(r'"(/[^"]*)"', (web / "route-paths.ts").read_text()))
    root = (web / "__root.tsx").read_text()
    auth = re.search(r"const AUTH_PATHS[^\n]*", root)
    assert auth is not None
    static.update(re.findall(r'"(/[^"]*)"', auth[0]))
    dynamic = [
        re.compile(pattern.replace(r"\/", "/"))
        for pattern in re.findall(r"const \w+_PATH = /(.+)/;", root)
    ]
    sample = "0" * 36
    return [
        path
        for path in re.findall(r"`(/[^`]*)`", guide)
        if path not in static and not any(p.match(path.replace("{id}", sample)) for p in dynamic)
    ]


def test_admin_guide_names_only_real_screens() -> None:
    guide = (ROOT / "docs/admin-guide.md").read_text()
    assert len(re.findall(r"`/[^`]*`", guide)) > 20
    assert unknown_screen_paths(guide) == []
    assert unknown_screen_paths("`/nowhere` and `/projects/{id}/nope`") == [
        "/nowhere",
        "/projects/{id}/nope",
    ]
