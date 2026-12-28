"""Every module under ``flo.kernel`` imports on its own, so no test depends on import order."""

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

import flo

ROOT = Path(flo.__file__).parent


@pytest.fixture(autouse=True)
def fresh_throttle_windows() -> None:
    """Override the root fixture: it imports ``flo``, so a cycle would error before we list it."""


def _failure(module: str) -> str | None:
    run = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, timeout=300
    )
    return f"{module}: {run.stderr.strip().splitlines()[-1]}" if run.returncode else None


def test_every_module_imports_in_a_fresh_interpreter() -> None:
    # Read from disk: walking packages would import them here and could hide a cycle.
    modules = [
        ".".join(path.relative_to(ROOT.parent).with_suffix("").parts).removesuffix(".__init__")
        # ponytail: kernel only, because all of ``flo`` (about 310 interpreters) runs well past
        # 60 seconds; widen to ROOT.rglob when module imports get cheap or CI shards this test.
        for path in (ROOT / "kernel").rglob("*.py")
    ]
    assert "flo.kernel.session.store" in modules
    with ThreadPoolExecutor(max_workers=os.cpu_count()) as pool:
        failures = sorted(filter(None, pool.map(_failure, modules)))
    assert not failures, "\n".join(failures)
