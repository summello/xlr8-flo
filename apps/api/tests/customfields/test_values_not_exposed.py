"""No value may be read or written from outside customfields until E16-S03 (field permissions)."""

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "flo"
NAMES = {"set_values", "get_values", "find_documents"}
ALLOWED: set[str] = set()  # E16-S03 adds the first entry


def offenders(sources: dict[str, str]) -> list[str]:
    found = []
    for path, text in sources.items():
        if path.startswith("modules/customfields/") or path in ALLOWED:
            continue
        tree = ast.parse(text)
        imports_module = False
        uses = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            else:
                if isinstance(node, ast.Attribute):
                    uses.add(node.attr)
                continue
            for name in names:
                if "customfields" in name:
                    imports_module = True
                    uses.add(name.rsplit(".", 1)[-1])
        if imports_module and uses & (NAMES | {"values", "*"}):
            found.append(path)
    return sorted(found)


def test_no_other_module_or_route_reaches_custom_field_values():
    sources = {p.relative_to(SOURCE).as_posix(): p.read_text() for p in SOURCE.rglob("*.py")}
    assert "api/customfields.py" in sources
    assert offenders(sources) == []


def test_the_guard_catches_every_import_shape():
    planted = {
        "api/a.py": "from flo.modules.customfields.service import get_values",
        "api/b.py": "def f():\n    from flo.modules.customfields import values",
        "api/c.py": "from flo.modules.customfields import service\nservice.find_documents()",
        "modules/x/service.py": "import flo.modules.customfields.values",
        "api/ok.py": "from flo.modules.customfields.service import CustomFieldService",
        "api/other.py": "x.get_values()",
    }
    assert offenders(planted) == ["api/a.py", "api/b.py", "api/c.py", "modules/x/service.py"]
