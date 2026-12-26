"""`flo start` refuses a story whose packet has no passing pre-flight record (E23-S05).

The record is a hash of the packet as it stood when the pre-flight passed, so an amendment after
the pre-flight invalidates it. It proves a pass was filed for this text, not that the pre-flight
was good.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.gates.flo_loader import load_flo

F = load_flo()
SID = "E00-S01"
REPO = Path(__file__).resolve().parents[4]


class Reached(Exception):
    """cmd_start got past the pre-flight check and tried to touch git."""


@pytest.fixture
def runner(tmp_path, monkeypatch):
    (tmp_path / "design").mkdir()
    (tmp_path / "design" / f"{SID}.md").write_text("packet v1\n")
    story = {
        "id": SID,
        "t": "T",
        "k": "chore",
        "s": "S",
        "tags": [],
        "reqs": ["SUP-005"],
        "dep": [],
        "st": "todo",
    }
    roadmap = {
        "milestones": [{"id": "M9", "name": "x", "branch": "milestone/M9"}],
        "epics": [{"id": "E00", "milestone": "M9", "stories": [story]}],
    }

    def git(*args, **kwargs):
        raise Reached(args)

    monkeypatch.setattr(F, "ROOT", tmp_path)
    monkeypatch.setattr(F, "roadmap", lambda: roadmap)
    monkeypatch.setattr(
        F,
        "load_yaml",
        lambda path: {"agents": {"qwen": {}}, "policy": {"max_stories_in_flight": 6}},
    )
    monkeypatch.setattr(F, "git", git)
    return tmp_path


def file_preflight(verdict="pass", reviewer="qwen"):
    F.cmd_preflight([SID, "--reviewer", reviewer, "--verdict", verdict])


def test_start_is_refused_without_a_record(runner, capsys):
    with pytest.raises(SystemExit) as exc:
        F.cmd_start([SID])
    assert exc.value.code != 0
    assert "no pre-flight record" in capsys.readouterr().err


def test_start_proceeds_with_a_matching_pass(runner):
    file_preflight()
    with pytest.raises(Reached):  # past the check, into the first git call
        F.cmd_start([SID])


def test_an_edit_to_the_packet_after_pre_flight_refuses_the_start(runner, capsys):
    file_preflight()
    with (runner / "design" / f"{SID}.md").open("a") as fh:
        fh.write("an amendment\n")
    with pytest.raises(SystemExit):
        F.cmd_start([SID])
    assert "packet changed since pre-flight" in capsys.readouterr().err


def test_a_failed_pre_flight_does_not_unlock_the_start(runner, capsys):
    file_preflight(verdict="fail")
    with pytest.raises(SystemExit):
        F.cmd_start([SID])
    assert "not 'pass'" in capsys.readouterr().err


def test_a_record_for_another_story_is_refused(runner):
    file_preflight()
    other = "E00-S02"
    (runner / "design" / f"{other}.md").write_text("packet v1\n")
    src = runner / ".scratch" / f"{SID}.preflight.json"
    (runner / ".scratch" / f"{other}.preflight.json").write_text(src.read_text())
    assert F.preflight_state(other)[0] is None
    assert "another story" in F.preflight_state(other)[1]


def test_an_unknown_reviewer_writes_nothing(runner):
    with pytest.raises(SystemExit):
        F.cmd_preflight([SID, "--reviewer", "nobody", "--verdict", "pass"])
    assert not (runner / ".scratch" / f"{SID}.preflight.json").exists()


def test_a_bad_verdict_or_missing_reviewer_is_a_usage_error(runner):
    with pytest.raises(SystemExit):
        F.cmd_preflight([SID, "--reviewer", "qwen", "--verdict", "maybe"])
    with pytest.raises(SystemExit):
        F.cmd_preflight([SID, "--verdict", "pass"])


def test_facts_offers_only_stories_with_a_valid_record(runner, capsys):
    F.cmd_facts([])
    facts = json.loads(capsys.readouterr().out)
    assert facts["next"] == []
    assert facts["needs_preflight"] == [SID]
    file_preflight()
    capsys.readouterr()  # drop the confirmation line so only the JSON is parsed
    F.cmd_facts([])
    facts = json.loads(capsys.readouterr().out)
    assert facts["next"] == [SID]
    assert facts["needs_preflight"] == []


def test_a_blocked_packet_is_named_after_an_actionable_one(runner, monkeypatch, capsys):
    blocked = dict(F.roadmap()["epics"][0]["stories"][0], id="E00-S00")
    rm = F.roadmap()
    rm["epics"][0]["stories"].insert(0, blocked)
    (runner / "design" / "E00-S00.md").write_text("packet\n\n## Blocked (operator decides)\n")
    F.cmd_facts([])
    assert json.loads(capsys.readouterr().out)["needs_preflight"] == [SID, "E00-S00"]


def test_an_unscheduled_milestone_story_is_never_offered(runner, capsys):
    F.roadmap()["milestones"][0]["unscheduled"] = True
    F.cmd_facts([])
    facts = json.loads(capsys.readouterr().out)
    assert facts["needs_preflight"] == []
    assert facts["next"] == []


def test_a_released_story_of_an_unscheduled_milestone_is_offered_alone(runner, capsys):
    rm = F.roadmap()
    rm["milestones"][0]["unscheduled"] = True
    first = rm["epics"][0]["stories"][0]
    rm["epics"][0]["stories"].insert(0, dict(first, id="E00-S00"))
    (runner / "design" / "E00-S00.md").write_text("packet\n")
    first["released"] = True
    F.cmd_facts([])
    assert json.loads(capsys.readouterr().out)["needs_preflight"] == [SID]


def test_scratch_is_ignored_by_git():
    assert ".scratch/" in (REPO / ".gitignore").read_text().splitlines()


def _on(monkeypatch, head):
    monkeypatch.setattr(
        F, "git", lambda *a, **k: head if a[:2] == ("rev-parse", "--abbrev-ref") else ""
    )


def test_a_main_milestone_story_starts_from_the_checked_out_milestone(monkeypatch):
    """MT's branch is main, which takes no story merges; its stories ride the active milestone."""
    _on(monkeypatch, "milestone/M3-sellable")
    assert F.start_base({"id": "MT", "branch": "main"}, SID) == "milestone/M3-sellable"
    assert F.start_base({"id": "M9", "branch": "milestone/M9"}, SID) == "milestone/M9"


def test_a_main_milestone_story_refuses_to_start_off_a_milestone_branch(monkeypatch):
    _on(monkeypatch, "main")
    with pytest.raises(SystemExit):
        F.start_base({"id": "MT", "branch": "main"}, SID)
