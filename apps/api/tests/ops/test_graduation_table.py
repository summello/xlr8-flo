"""E19-S06 P7: `graduation.py` is the plan's section 7 table; a drifting row fails here."""

from dataclasses import replace
from pathlib import Path

from flo.api.internal import QUOTA_POLICIES
from flo.modules.ops.graduation import GRADUATION_TRIGGERS

PLAN = Path(__file__).resolve().parents[4] / "docs" / "claude-plan.md"


def plan_rows():
    section = PLAN.read_text(encoding="utf-8").split("## 7. ", 1)[1].split("\n## 8. ", 1)[0]
    cells = [
        [cell.strip() for cell in line.strip().strip("|").split("|")]
        for line in section.splitlines()
        if line.startswith("|")
    ]
    # header and rule rows, then the business row this story does not model
    return [(label, action, cost) for label, _, action, cost in cells[2:] if "**" not in label]


def module_rows(triggers=GRADUATION_TRIGGERS):
    return [(t.label, t.action, t.cost) for t in triggers]


def test_the_module_is_the_plan_table():
    assert len(GRADUATION_TRIGGERS) == 9
    assert module_rows() == plan_rows()


def test_one_edited_cost_is_noticed():
    first, *rest = GRADUATION_TRIGGERS
    assert module_rows((replace(first, cost="$20/mo"), *rest)) != plan_rows()


def test_every_row_has_an_owner_and_names_a_measured_metric_or_none():
    assert {t.owner for t in GRADUATION_TRIGGERS} == {"Operator"}
    # E19-S10 P3: these are headroom metrics only, not graduation triggers
    headroom_only = {
        "cloud_run_vcpu_seconds",
        "cloud_run_memory_gib_seconds",
        "email_sends_month",
        "log_ingest_bytes",
    }
    # E18-S11: the headline triggers; the dashboard shows them as their own figures, not rows
    business = {"paying_customers", "monthly_active_users"}
    assert {t.metric for t in GRADUATION_TRIGGERS if t.metric} == set(
        QUOTA_POLICIES
    ) - headroom_only - business
    assert {t.id for t in GRADUATION_TRIGGERS if t.metric is None} == {
        "cold_start_complaints",
        "ci_minutes",
        "security_requirements",
    }
