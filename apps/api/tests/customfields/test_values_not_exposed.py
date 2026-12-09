"""Raw value access (get_values, set_values, find_documents) stays inside customfields.

Consumers use read_values / write_values / export_values, which enforce field permissions, or
the system paths propagate / copy_values.
"""

import ast
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2] / "src" / "flo"
NAMES = {"set_values", "get_values", "find_documents"}
ALLOWED: set[str] = set()


def offenders(sources: dict[str, str]) -> list[str]:
    found = []
    for path, text in sources.items():
        if path.startswith("modules/customfields/") or path in ALLOWED:
            continue
        tree = ast.parse(text)
        imports_module = False
        imported = set()
        attributes = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [f"{node.module}.{alias.name}" for alias in node.names]
            else:
                if isinstance(node, ast.Attribute):
                    attributes.add(node.attr)
                continue
            for name in names:
                if "customfields" in name:
                    imports_module = True
                    imported.add(name.rsplit(".", 1)[-1])
        # `values` and `*` count as imports only: `some_dict.values()` is not a value access.
        if imports_module and (imported & (NAMES | {"values", "*"}) or attributes & NAMES):
            found.append(path)
    return sorted(found)


def test_no_other_module_or_route_reaches_custom_field_values():
    sources = {p.relative_to(SOURCE).as_posix(): p.read_text() for p in SOURCE.rglob("*.py")}
    assert "api/customfields.py" in sources
    assert ALLOWED == set()  # consumers use the permission-checked or grid-eligible paths
    assert offenders(sources) == []


def test_the_guard_catches_every_import_shape():
    planted = {
        "api/a.py": "from flo.modules.customfields.service import get_values",
        "api/b.py": "def f():\n    from flo.modules.customfields import values",
        "api/c.py": "from flo.modules.customfields import service\nservice.find_documents()",
        "modules/x/service.py": "import flo.modules.customfields.values",
        "api/ok.py": "from flo.modules.customfields.service import CustomFieldService",
        "api/other.py": "x.get_values()",
        "api/d.py": "from flo.modules.customfields.service import "
        "read_values, write_values, export_values\nx = {}.values()",
        "api/e.py": "from flo.modules.customfields.service import propagate\nx = {}.values()",
    }
    assert offenders(planted) == ["api/a.py", "api/b.py", "api/c.py", "modules/x/service.py"]
