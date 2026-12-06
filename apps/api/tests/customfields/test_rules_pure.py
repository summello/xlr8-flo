"""rules.py is pure (CUS-006): the evaluator can never read a clock, a database or a file."""

import ast
from pathlib import Path

from flo.modules.customfields import rules

ALLOWED = {
    "decimal", "graphlib", "datetime", "uuid", "collections.abc", "typing", "pydantic",
    "flo.kernel.money", "flo.modules.customfields.schemas",
    "flo.modules.customfields.validation",
}  # fmt: skip
FORBIDDEN = {"now", "today", "random", "uuid4", "eval", "exec", "compile", "open", "print"}


def audit(source: str) -> list[str]:
    """Every import outside the allow-list and every forbidden call in `source`."""
    problems = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            problems += [f"import {a.name}" for a in node.names if a.name not in ALLOWED]
        elif isinstance(node, ast.ImportFrom) and node.module not in ALLOWED:
            problems.append(f"from {node.module}")
        elif isinstance(node, ast.Call):
            function = node.func
            name = function.id if isinstance(function, ast.Name) else getattr(function, "attr", "")
            if name in FORBIDDEN:
                problems.append(f"call {name}")
    return problems


def test_rules_module_imports_and_calls_only_what_is_pure():
    assert audit(Path(rules.__file__).read_text()) == []


def test_the_audit_catches_a_planted_violation():
    for planted in (
        "import psycopg",
        "from datetime import datetime\nx = datetime.now()",
        "eval('1')",
    ):
        assert audit(planted) != []
