"""Pure rules behind `flo facts` and `flo round`: what each in-flight story's files say about it.

`flo facts` prints these facts as JSON for the user-scoped fleet supervisor (~/.claude/fleet), which
decides the next step for each story. The supervisor knows nothing about this repository; this
module is where the repository's conventions (logs ending in `exit N`, pidfiles, verdict files,
round files) are read. No I/O here: callers pass text and file names in.
"""

from __future__ import annotations

import re

# An author run that stopped on the account's usage window, or lost the network, is resumed later;
# it did not fail. The two recover differently (a window waits for its reset, a lost connection
# retries on a short backoff), so they are told apart. Matched on the log's last lines only: this
# product has rate-limiting stories, and an author's report about them must not read as limited.
LIMIT = re.compile(
    r"hit your (?:session |usage |weekly |\d+-hour )?limit|usage limit reached|session limit",
    re.IGNORECASE,
)
NETWORK = re.compile(r"ENOTFOUND|ECONNRESET", re.IGNORECASE)
EXIT = re.compile(r"^exit (\d+)\s*$", re.MULTILINE)
ROUND = re.compile(r"\.round(\d+)\.md$")

APPROVE = {"approve", "approved", "lgtm"}
CHANGES = {"changes_requested", "changes-requested", "request_changes", "changes requested",
           "reject", "rejected"}


def author_result(log: str | None) -> str:
    """none (never ran) | running (no exit line yet) | ok | limit | network | failed."""
    if log is None:
        return "none"
    codes = EXIT.findall(log)
    if not codes:
        return "running"
    if codes[-1] == "0":
        return "ok"
    tail = log[-600:]
    return "limit" if LIMIT.search(tail) else "network" if NETWORK.search(tail) else "failed"


def verdict_state(review: dict | None, reviewed_sha: str | None, submitted_sha: str | None,
                  attempts: int = 0, capped: bool = False) -> str:
    """approve | changes | stale (reviewed an earlier commit) | missing | malformed.

    A void result (changes requested with nothing itemised, or no verdict after the reviewer was
    stopped at its time cap; E22-S02 round 3) is "missing" on the first attempt, so the reviewer is
    retried once; the second is "malformed" and asks the operator. `attempts` counts launches of
    this reviewer on the submitted sha (review.sh appends one line per launch), so a new sha
    starts again."""
    if review is None:
        return "malformed" if capped and attempts >= 2 else "missing"
    if not submitted_sha or reviewed_sha != submitted_sha:
        return "stale"
    v = str(review.get("verdict") or "").strip().lower()
    if v in APPROVE:
        if capped and review.get("ran_tests") is not True:
            # the cap's draft approval: the gate never counts it, so finish would loop (E14-S05)
            return "malformed" if attempts >= 2 else "missing"
        return "approve"
    if v in CHANGES:
        if review.get("findings"):
            return "changes"
        return "malformed" if attempts >= 2 else "missing"
    return "malformed"


def evidence_commit(review: dict, carried: list[dict]) -> str | None:
    """The commit a verdict's evidence block vouches for, following `flo facts` carries (E23-S16).
    None when the verdict has no evidence block."""
    block = review.get("evidence")
    seen = block.get("commit") if isinstance(block, dict) else None
    for c in carried:
        if seen and c.get("reviewer") == review.get("reviewer") and c.get("carried_from") == seen:
            seen = c.get("carried_to")
    return seen


def leftover(review: dict, launched: str, carried: list[dict]) -> bool:
    """A verdict file whose evidence names an earlier commit than the reviewer's last launch: that run
    wrote nothing (it died at startup or at the cap), so the file is not its verdict. Read as an
    approval it sends the fleet to finish, and the gate refuses on every tick (E14-S05, 3 Dec)."""
    ev = evidence_commit(review, carried)
    return ev is not None and ev != launched


GENERATED = "apps/web/src/api/generated/"


def carryable(paths: list[str]) -> bool:
    """A verdict survives a delta that is empty or only the regenerated API client (E23-S16).
    Any other path (app, test, migration, workflow, tooling) makes it stale."""
    return all(p.startswith(GENERATED) for p in paths)


REV = re.compile(r"\d{8}_\d{4}")
MIGRATION_LIST = "apps/api/tests/kernel/test_migrate.py"


def rechain_only(diff: str, story_paths: set[str]) -> bool:
    """D-40 (operator, 4 Dec 2026): a verdict also survives a delta that only re-chains a migration.

    `diff` is `git diff -M` from the reviewed commit to the submitted one; only the files in
    `story_paths` (what the story's own commits changed since the review) are judged, so the
    milestone's files that a merge brought in are ignored. Within those files every removed line
    must come back as an added line once each revision id (`20261203_0107`) is masked: a renamed
    migration, its `revision`/`down_revision`, and the id or file name in a test or ops note.
    Bare `"<revision>",` lines in `test_migrate.py`'s list are skipped on both sides (other lanes'
    migrations arrive there; the chain itself is that test's own assertion).
    Anything else, including a pure addition or deletion, is a real change."""
    judged, removed, added, file = False, [], [], None
    for line in diff.split("\n"):
        if line.startswith("diff --git "):
            file = line.rsplit(" b/", 1)[-1]
            continue
        if file not in story_paths or line.startswith(("--- ", "+++ ")):
            continue
        if not line.startswith(("-", "+")):
            continue
        judged = True
        text = REV.sub("REV", line[1:])
        if file == MIGRATION_LIST and text.strip() == '"REV",':
            continue  # list order and membership are test_migrate.py's own assertion
        (removed if line[0] == "-" else added).append(text)
    return judged and sorted(removed) == sorted(added)


def carries(review: dict, reviewed_sha: str) -> bool:
    """Only an approval is carried over a non-story delta. A carried `changes` verdict would read as
    fresh and start another round for findings the author just fixed (a regenerated client loop)."""
    return verdict_state(review, reviewed_sha, reviewed_sha) == "approve"


def ci_decides(verdicts: dict[str, str]) -> bool:
    """Whether a gated story waits only on its own CI: Opus approved and nobody asked for changes.
    An assigned reviewer may stay "missing": when the code_reviewer role moves to Opus, its one review
    fills both slots (the supervisor's remap_reviewers). Requiring every slot left E18-S06 and E19-S01
    with no CI answer, approved and never merged (16 Dec 2026). The supervisor still asks for a
    missing review first when the role is held by someone else."""
    return verdicts.get("opus") == "approve" and set(verdicts.values()) <= {"approve", "missing"}


def red_jobs(marker: str | None) -> list[str]:
    """Failing job names in a .ci-red marker: the tab-separated prefix `gh run view --log-failed`
    puts on each line (job, step, text). The first line is the header, and step text is ignored."""
    if not marker:
        return []
    rows = marker.split("\n")[1:]
    jobs = {r.split("\t", 1)[0].strip().lower() for r in rows if "\t" in r}
    jobs |= {j.strip().lower() for r in rows if r.startswith("jobs: ") for j in r[6:].split(",")}
    return sorted(j for j in jobs if j)


def ci_red(marker: str | None, submitted_sha: str | None) -> bool:
    """A .ci-red marker counts only for the commit it names (its first line). A re-submit leaves the
    old marker until the new run completes, and reading it as red resumes the author to fix a run
    that the milestone merge in that re-submit may already have fixed."""
    return bool(marker and submitted_sha and submitted_sha in marker.split("\n", 1)[0])


def line_stopped(milestones: list[dict], red: set[str], head: str) -> list[str]:
    """Milestones whose red CI stops this runner's line: only the one whose branch the runner has
    checked out (AGENTS.md 2.4, red on the milestone branch stops merges into it). A red `main`
    (MT, or a failed production deploy after a milestone PR) stopped every M4 start on 2 Dec."""
    return [m["id"] for m in milestones if m["id"] in red and m["branch"] == head]


def open_blockers(reviews: list[dict]) -> list[dict]:
    """Blocker findings still open: every blocker except those Opus dismissed in arbitration
    (`"arbitration": "dismissed"`, AGENTS.md §2.3; the scorecard counts them against the reviewer)."""
    return [f for r in reviews for f in r.get("findings", [])
            if f.get("severity") == "blocker" and f.get("arbitration") != "dismissed"]


def rounds_done(names: list[str], sid: str) -> int:
    """Highest round number among .scratch/<sid>.roundN.md files."""
    nums = [int(m.group(1)) for n in names if n.startswith(f"{sid}.") and (m := ROUND.search(n))]
    return max(nums, default=0)


FINDING_LINE = re.compile(r"^\d+\. \(", re.MULTILINE)


def is_void_round(text: str) -> bool:
    """A round file with no numbered finding: round_file() writes exactly that for an empty list."""
    return not FINDING_LINE.search(text)


def void_rounds(texts: list[str]) -> int:
    """Round files that sent the author nothing to fix. Not charged as rounds."""
    return sum(1 for t in texts if is_void_round(t))


SEVERITY = {"blocker": 0, "major": 1, "minor": 2}


def round_file(sid: str, n: int, verdicts: dict[str, dict]) -> str:
    """The findings a round sends back to the author's session, most severe first."""
    rows = []
    for who, review in sorted(verdicts.items()):
        if str(review.get("verdict") or "").strip().lower() not in CHANGES:
            continue
        for f in review.get("findings") or []:
            rows.append((SEVERITY.get(str(f.get("severity")), 3), who, f))
    rows.sort(key=lambda r: (r[0], r[1]))
    lines = [
        f"REVIEW ROUND {n} for {sid}. Fix every blocker and major below in this worktree;",
        "fix a minor when it is cheap. For a finding you dispute, say why in your report instead",
        "of changing the code. Then re-run `flo check --light` and the touched test files, update",
        f'traceability, and commit with messages starting "{sid}:". No submit, push or merge.',
        "",
    ]
    for i, (_, who, f) in enumerate(rows, 1):
        where = f"{f.get('file', '?')}:{f.get('line', '?')}"
        req = f", {f['requirement']}" if f.get("requirement") else ""
        problem = f.get("problem", "").strip()
        lines.append(f"{i}. ({f.get('severity', '?')}{req}, {who}) {where}: {problem}")
        if f.get("fix"):
            lines.append(f"   Fix: {str(f['fix']).strip()}")
    if not rows:
        lines.append("(The reviewers requested changes without itemised findings: "
                     "read their verdict files' summaries.)")
    return "\n".join(lines) + "\n"
