"""AUD-006: a custom field value never reaches a logger; this module has none."""

import ast
from pathlib import Path

MODULE = Path(__file__).resolve().parents[2] / "src" / "flo" / "modules" / "customfields"


def logs(text: str) -> bool:
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or "", *(alias.name for alias in node.names)]
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "print":
                return True
            continue
        else:
            continue
        if any("logging" in name.split(".") for name in names):
            return True
    return False


def test_customfields_never_logs():
    files = sorted(MODULE.rglob("*.py"))
    assert MODULE / "values.py" in files
    assert [f.name for f in files if logs(f.read_text())] == []


def test_the_gate_catches_every_shape():
    for planted in (
        "import logging",
        "from logging import getLogger",
        "from flo.kernel import logging",
        "from flo.kernel.logging import x",
        "def f(v):\n    print(v)",
    ):
        assert logs(planted), planted
    assert not logs("x = {}\nlog = x.values()")
