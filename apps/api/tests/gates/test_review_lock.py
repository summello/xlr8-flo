"""review.sh takes a per-story lock so two reviewers never share one worktree (E23-S14)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[4] / "agents" / "scripts"


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    (root / "agents" / "scripts").mkdir(parents=True)
    for name in ("review.sh", "env.sh"):
        shutil.copy(SCRIPTS / name, root / "agents" / "scripts" / name)
    (root / ".scratch").mkdir()
    (tmp_path / "repo-S1" / "reviews").mkdir(parents=True)
    return root


def run(repo, reviewer="codex"):
    return subprocess.run(
        ["sh", str(repo / "agents" / "scripts" / "review.sh"), "S1", reviewer],
        capture_output=True,
        text=True,
        check=False,
    )


def test_a_live_holder_blocks_a_second_review_and_nothing_is_moved(repo):
    holder = subprocess.Popen(["sleep", "30"])
    try:
        lock = repo / ".scratch" / "S1.review.lock"
        lock.mkdir()
        (lock / "pid").write_text(str(holder.pid))
        verdict = repo.parent / "repo-S1" / "reviews" / "S1.opus.json"
        verdict.write_text("{}")
        done = run(repo)
        assert done.returncode == 75
        assert f"review of S1 already running (pid {holder.pid})" in done.stderr
        assert verdict.exists()
    finally:
        holder.kill()
        holder.wait()


def test_a_dead_holder_is_reclaimed_and_a_killed_reviewers_verdicts_come_back(repo):
    dead = subprocess.Popen(["true"])
    dead.wait()
    lock = repo / ".scratch" / "S1.review.lock"
    lock.mkdir()
    (lock / "pid").write_text(str(dead.pid))
    aside = repo / ".scratch" / "S1.aside.codex"
    aside.mkdir()
    (aside / "S1.opus.json").write_text("{}")
    done = run(repo)  # stops later (no flo checkout here), but only after the lock and the restore
    assert done.returncode != 75
    assert (repo.parent / "repo-S1" / "reviews" / "S1.opus.json").exists()
    assert not aside.exists()
    assert not lock.exists()  # a launch that never started releases its lock


@pytest.mark.parametrize(("gated", "reviewers"), [(False, ["opus"]), (True, ["codex-a"])])
def test_an_opus_stand_in_becomes_the_reviewer_of_an_ungated_story(repo, gated, reviewers):
    task = repo.parent / "repo-S1" / "task.json"
    task.write_text(json.dumps({"opus_final": gated, "reviewers": ["codex-a"]}))
    run(repo, "opus")  # stops later: no flo checkout here
    packet = json.loads(task.read_text())
    assert packet["reviewers"] == reviewers
    assert [s["to"] for s in packet.get("substitutions", [])] == ([] if gated else ["opus"])


def codex(five, week):
    return {"five": {"leftPct": five}, "week": {"leftPct": week}}


@pytest.mark.parametrize(
    ("author", "limits", "login"),
    [
        ("sonnet", {"codex-a": codex(20, 66), "codex-b": codex(100, 34)}, "codex-b"),
        ("sonnet", {"codex-a": codex(80, 66), "codex-b": codex(80, 34)}, "codex-a"),
        ("sonnet", {"codex-a": codex(30, 66), "codex-b": codex(100, 5)}, "codex-a"),  # week spent
        ("sonnet", {"codex-a": codex(5, 66), "codex-b": codex(10, 34)}, "codex-a"),  # neither
        ("sonnet", None, "codex-a"),  # limits unreadable
        ("codex-b", {"codex-a": codex(5, 66), "codex-b": codex(100, 90)}, "codex-a"),
        ("codex-a", {"codex-a": codex(100, 90), "codex-b": codex(5, 5)}, "codex-b"),
    ],
)
def test_a_codex_review_runs_on_the_login_with_room_and_never_the_authors(
    tmp_path, author, limits, login
):
    """27 Dec 2026, operator: both Codex logins review."""
    reading = tmp_path / "limits.json"
    reading.write_text(json.dumps({"codex": limits}) if limits else "not json")
    done = subprocess.run(
        ["sh", "-c", f'. "{SCRIPTS}/env.sh"; codex_pick "$1"', "sh", author],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "FLO_LIMITS_CMD": f"cat {reading}"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert done.stdout.strip() == login
