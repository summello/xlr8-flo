"""RPT-006: every KPI is documented and its wording is governed by the lock file."""

import json
from dataclasses import replace
from pathlib import Path

from flo.modules.reporting import kpis

LOCK = Path(__file__).with_name("kpi_registry.lock.json")
TEXT_FIELDS = ("name", "definition", "source", "calculation", "currency_basis")


def violations(registry, locked):
    problems = []
    for code, entry in locked.items():
        kpi = registry.get(code)
        if kpi is None:
            problems.append(f"{code} disappeared")
        elif kpi.version < entry["version"]:
            problems.append(f"{code} version went down")
        elif kpi.version == entry["version"] and kpis.fingerprint(kpi) != entry["sha256"]:
            problems.append(f"{code} changed without a version bump")
    for code, kpi in registry.items():
        problems += [f"{code}.{f} is empty" for f in TEXT_FIELDS if not getattr(kpi, f).strip()]
    return problems


def test_registry_matches_the_lock_file():
    assert violations(kpis.REGISTRY, json.loads(LOCK.read_text())) == []
    assert sorted(kpis.REGISTRY) == [
        "budget.actual",
        "budget.allocated",
        "budget.available",
        "budget.committed",
        "budget.reserved",
        "budget.utilization",
    ]


def test_every_kpi_is_for_both_audiences_and_carries_the_d22_sentence():
    for kpi in kpis.REGISTRY.values():
        assert kpi.audiences == {"executive", "operational"}
        assert "latest ECB rate published on or before today" in kpi.currency_basis


def test_plant_changed_text_without_a_version_bump_fails():
    locked = json.loads(LOCK.read_text())
    edited = replace(kpis.REGISTRY["budget.committed"], definition="Something else entirely.")
    assert violations({**kpis.REGISTRY, edited.code: edited}, locked) == [
        "budget.committed changed without a version bump"
    ]
    bumped = replace(edited, version=2)
    assert violations({**kpis.REGISTRY, bumped.code: bumped}, locked) == []


def test_plant_removed_code_and_empty_text_fail():
    locked = json.loads(LOCK.read_text())
    without = {c: k for c, k in kpis.REGISTRY.items() if c != "budget.actual"}
    assert violations(without, locked) == ["budget.actual disappeared"]
    blank = replace(kpis.REGISTRY["budget.actual"], definition=" ")
    assert "budget.actual.definition is empty" in violations(
        {**kpis.REGISTRY, blank.code: blank}, locked
    )
