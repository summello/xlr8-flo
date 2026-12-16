"""The rules `flo facts` and `flo round` read a story's files by (agents/scripts/flo_facts.py).

The fleet supervisor (~/.claude/fleet) acts on these facts with no other knowledge of the
repository, so a wrong reading here starts the wrong step: a limited author marked failed waits
for the operator instead of resuming, and a verdict on an old commit read as fresh merges code
nobody reviewed.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[4] / "agents" / "scripts"
spec = importlib.util.spec_from_file_location("flo_facts", SCRIPTS / "flo_facts.py")
assert spec is not None and spec.loader is not None
F = importlib.util.module_from_spec(spec)
sys.modules["flo_facts"] = F
spec.loader.exec_module(F)


@pytest.mark.parametrize(
    ("log", "result"),
    [
        (None, "none"),
        ("working on it", "running"),
        ("done\nexit 0\n", "ok"),
        ("boom\nexit 1\n", "failed"),
        ("You've hit your session limit · resets 7:30pm\nexit 1\n", "limit"),
        ("You've hit your 5-hour limit · resets 4:50am (Asia/Calcutta)\nexit 1\n", "limit"),
        ("getaddrinfo ENOTFOUND api.anthropic.com\nexit 1\n", "network"),
        ("read ECONNRESET\nexit 1\n", "network"),
        # a network error far up the log is history, like any other
        ("ECONNRESET\n" + "x" * 700 + "\nexit 1\n", "failed"),
        # this product has rate-limiting stories: an author reporting on one is not limited
        ("Added the edge rate limit for login; usage limit docs updated.\nexit 0\n", "ok"),
        ("FAILED: the rate limit header is missing; usage limit not enforced\nexit 1\n", "failed"),
        # only the last lines count: an old limit message far up the log is history
        ("You've hit your session limit\n" + "x" * 700 + "\nexit 1\n", "failed"),
        ("first run\nexit 1\nresumed\nexit 0\n", "ok"),
    ],
)
def test_author_result(log: str | None, result: str) -> None:
    assert F.author_result(log) == result


@pytest.mark.parametrize(
    ("review", "reviewed", "submitted", "state"),
    [
        (None, None, "s1", "missing"),
        ({"verdict": "approve"}, "s1", "s1", "approve"),
        ({"verdict": "approved"}, "s1", "s1", "approve"),
        (
            {"verdict": "changes_requested", "findings": [{"severity": "major"}]},
            "s1",
            "s1",
            "changes",
        ),
        # nothing itemised sends the author nothing to fix: a reviewer that stopped at its cap with
        # a draft (E22-S02 round 3). The first is retried (missing); a second asks the operator
        # (see test_a_void_verdict_is_retried_once_per_commit_then_asks_the_operator).
        ({"verdict": "changes_requested", "findings": []}, "s1", "s1", "missing"),
        ({"verdict": "changes_requested"}, "s1", "s1", "missing"),
        # staleness is judged first: an empty verdict on an earlier commit is still stale
        ({"verdict": "changes_requested", "findings": []}, "s0", "s1", "stale"),
        # a verdict on an earlier commit is stale even when it approved
        ({"verdict": "approve"}, "s0", "s1", "stale"),
        ({"verdict": "approve"}, None, "s1", "stale"),
        ({"verdict": "approve"}, "s1", None, "stale"),
        ({"verdict": "lgtm!"}, "s1", "s1", "malformed"),
    ],
)
def test_verdict_state(
    review: dict | None, reviewed: str | None, submitted: str | None, state: str
) -> None:
    assert F.verdict_state(review, reviewed, submitted) == state


def test_rounds_done_counts_only_this_storys_round_files() -> None:
    names = [
        "E1-S1.round1.md",
        "E1-S1.round2.md",
        "E1-S10.round5.md",
        "E1-S1.rechain.md",
        "E1-S1.log",
    ]
    assert F.rounds_done(names, "E1-S1") == 2
    assert F.rounds_done(names, "E1-S10") == 5
    assert F.rounds_done(names, "E2-S1") == 0


def test_round_file_sends_changes_requested_findings_most_severe_first() -> None:
    verdicts = {
        "codex": {
            "verdict": "changes_requested",
            "findings": [
                {"severity": "minor", "file": "a.py", "line": 3, "problem": "naming"},
                {
                    "severity": "blocker",
                    "file": "b.py",
                    "line": 9,
                    "requirement": "FIN-006",
                    "problem": "no lock",
                    "fix": "lock first",
                },
            ],
        },
        "opus": {
            "verdict": "approve",
            "findings": [
                {"severity": "major", "file": "c.py", "problem": "approver's note"},
            ],
        },
    }
    text = F.round_file("E1-S1", 2, verdicts)
    assert text.startswith("REVIEW ROUND 2 for E1-S1.")
    body = text.split("\n\n", 1)[1]
    assert body.index("no lock") < body.index("naming")
    assert "(blocker, FIN-006, codex) b.py:9: no lock" in body and "Fix: lock first" in body
    assert "approver's note" not in text
    assert "No submit, push or merge." in text


def test_ci_red_counts_only_a_marker_naming_the_submitted_commit() -> None:
    marker = "story/E1-S1 abc123 run 9 failure\nFAILED test_x\n"
    assert F.ci_red(marker, "abc123")
    # re-submitted: the old run's marker is stale until the new run completes
    assert not F.ci_red(marker, "def456")
    assert not F.ci_red(None, "abc123")
    assert not F.ci_red(marker, None)
    # a sha appearing only in the log body does not count
    assert not F.ci_red("story/E1-S1 abc123 run 9 failure\ndef456\n", "def456")


def test_open_blockers_skip_only_what_arbitration_dismissed() -> None:
    reviews = [
        {
            "findings": [
                {"severity": "blocker", "problem": "real"},
                {"severity": "blocker", "problem": "ruled out", "arbitration": "dismissed"},
                {"severity": "major", "problem": "not a blocker"},
            ]
        },
        {"findings": [{"severity": "blocker", "problem": "upheld", "arbitration": "upheld"}]},
    ]
    assert [f["problem"] for f in F.open_blockers(reviews)] == ["real", "upheld"]


def test_a_void_verdict_is_retried_once_per_commit_then_asks_the_operator() -> None:
    void = {"verdict": "changes_requested", "findings": []}
    assert F.verdict_state(void, "s1", "s1", attempts=1) == "missing"
    assert F.verdict_state(void, "s1", "s1", attempts=2) == "malformed"
    # a reviewer stopped at its cap with no file at all counts the same way
    assert F.verdict_state(None, None, "s1", attempts=1, capped=True) == "missing"
    assert F.verdict_state(None, None, "s1", attempts=2, capped=True) == "malformed"
    # never launched or still running: missing however often it was tried
    assert F.verdict_state(None, None, "s1", attempts=5) == "missing"
    # a usable verdict is untouched by the counter
    assert F.verdict_state({"verdict": "approve"}, "s1", "s1", attempts=3) == "approve"
    # a draft approval left at the time cap without tests is void, not an approval
    draft = {"verdict": "approve", "ran_tests": False}
    assert F.verdict_state(draft, "s1", "s1", attempts=1, capped=True) == "missing"
    assert F.verdict_state(draft, "s1", "s1", attempts=2, capped=True) == "malformed"
    tested = {**draft, "ran_tests": True}
    assert F.verdict_state(tested, "s1", "s1", attempts=1, capped=True) == "approve"


def test_a_delta_carries_only_when_empty_or_all_generated_client() -> None:
    assert F.carryable([])
    assert F.carryable(["apps/web/src/api/generated/types.ts", "apps/web/src/api/generated/a/b.ts"])
    assert not F.carryable(["apps/web/src/api/generated/types.ts", "apps/api/src/flo/x.py"])
    assert not F.carryable(["apps/web/src/api/generatedx.ts"])


RECHAIN = """diff --git a/migrations/20261203_0104_x.py b/migrations/20261203_0110_x.py
similarity index 98%
rename from migrations/20261203_0104_x.py
rename to migrations/20261203_0110_x.py
--- a/migrations/20261203_0104_x.py
+++ b/migrations/20261203_0110_x.py
@@ -4,3 +4,3 @@
-revision = "20261203_0104"
-down_revision = "20261203_0103"
+revision = "20261203_0110"
+down_revision = "20261203_0108"
diff --git a/apps/api/tests/kernel/test_migrate.py b/apps/api/tests/kernel/test_migrate.py
--- a/apps/api/tests/kernel/test_migrate.py
+++ b/apps/api/tests/kernel/test_migrate.py
@@ -200,3 +200,5 @@
         "20261203_0103",
-        "20261203_0104",
+        "20261203_0107",
+        "20261203_0108",
+        "20261203_0110",
diff --git a/apps/api/tests/authz/test_x.py b/apps/api/tests/authz/test_x.py
--- a/apps/api/tests/authz/test_x.py
+++ b/apps/api/tests/authz/test_x.py
@@ -35 +35 @@
-MIGRATION = "20261203_0104"
+MIGRATION = "20261203_0110"
diff --git a/apps/api/src/flo/modules/other/service.py b/apps/api/src/flo/modules/other/service.py
--- a/apps/api/src/flo/modules/other/service.py
+++ b/apps/api/src/flo/modules/other/service.py
@@ -1 +1 @@
-old = 1
+new = 2
"""
STORY = {
    "migrations/20261203_0110_x.py",
    "apps/api/tests/kernel/test_migrate.py",
    "apps/api/tests/authz/test_x.py",
}


def test_a_migration_rechain_carries_and_nothing_else_does() -> None:
    # D-40: rename, revision lines, ids in tests; the milestone's own file is not judged
    assert F.rechain_only(RECHAIN, STORY)
    # plant: a code line in a story file
    code = RECHAIN.replace('+MIGRATION = "20261203_0110"', "+MIGRATION = other()")
    assert not F.rechain_only(code, STORY)
    # plant: the milestone's changed file counted as the story's
    assert not F.rechain_only(RECHAIN, STORY | {"apps/api/src/flo/modules/other/service.py"})
    # plant: a pure addition in a story file
    same = '+MIGRATION = "20261203_0110"'
    extra = RECHAIN.replace(same, same + "\n+DROP = True")
    assert not F.rechain_only(extra, STORY)
    # nothing judged is not a carry by this rule (carryable() covers the empty delta)
    assert not F.rechain_only(RECHAIN, set())


def test_red_jobs_read_the_job_prefix_not_the_step_text() -> None:
    marker = (
        "story/E1 sha run 1 failure\n"
        "jobs: backend\n"
        "frontend-static\tRun tests\tbackend failed here\n"
        "Backend\tpytest\tFAILED\n"
        "an untabbed line mentioning e2e\n"
    )
    assert F.red_jobs(marker) == ["backend", "frontend-static"]
    assert F.red_jobs(None) == [] and F.red_jobs("header only") == []


def test_only_an_approval_is_carried_over_a_non_story_delta() -> None:
    assert F.carries({"verdict": "approve"}, "s1")
    # carried as fresh, a changes verdict would start a round for findings already fixed
    changes = {"verdict": "changes_requested", "findings": [{"severity": "major"}]}
    assert not F.carries(changes, "s1")
    assert not F.carries({"verdict": "changes_requested", "findings": []}, "s1")
    assert not F.carries({"verdict": "lgtm!"}, "s1")


def test_only_the_runners_own_milestone_stops_the_line() -> None:
    ms = [
        {"id": "M3", "branch": "milestone/M3-sellable"},
        {"id": "M4", "branch": "milestone/M4-phase1-complete"},
        {"id": "MT", "branch": "main"},
    ]
    head = "milestone/M4-phase1-complete"
    # main red after a milestone PR (failed deploy scan) and an old M3 red do not stop M4
    assert F.line_stopped(ms, {"MT", "M3"}, head) == []
    assert F.line_stopped(ms, {"MT", "M4"}, head) == ["M4"]
    assert F.line_stopped(ms, set(), head) == []


def test_a_verdict_from_an_earlier_commit_is_a_leftover_unless_carried() -> None:
    # E14-S05: codex-a approved f04, was relaunched on bee, died before writing; facts read approve
    review = {"reviewer": "codex-a", "verdict": "approve", "evidence": {"commit": "f04"}}
    assert F.leftover(review, "bee", [])
    assert not F.leftover(review, "f04", [])
    carried = [{"reviewer": "codex-a", "carried_from": "f04", "carried_to": "bee"}]
    assert not F.leftover(review, "bee", carried)
    assert F.leftover(review, "bee", [{**carried[0], "reviewer": "opus"}])
    assert not F.leftover({"verdict": "approve"}, "bee", [])  # no evidence block: not judged here


@pytest.mark.parametrize(
    ("verdicts", "asks"),
    [
        ({"codex-a": "approve", "opus": "approve"}, True),
        # the code_reviewer role moved to Opus: the assigned Codex slot stays empty (E18-S06)
        ({"codex-a": "missing", "opus": "approve"}, True),
        ({"codex-a": "approve", "opus": "missing"}, False),
        ({"codex-a": "changes", "opus": "approve"}, False),
        ({"codex-a": "stale", "opus": "approve"}, False),
        ({"codex-a": "missing", "opus": "stale"}, False),
        ({}, False),
    ],
)
def test_story_ci_is_asked_once_the_opus_final_approves(
    verdicts: dict[str, str], asks: bool
) -> None:
    assert F.ci_decides(verdicts) is asks
