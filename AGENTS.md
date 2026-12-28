# AGENTS.md — XLR8 FLO

Binding rules for every coding agent on this repository: **Claude Code (Opus, Sonnet)**, **Codex CLI**, **OpenCode CLI**, **OpenRouter (qwen-3-coder)**.

This file is read automatically by Codex CLI and OpenCode CLI. Claude Code reads it via `CLAUDE.md`. It is the single rulebook — if another document disagrees with this one, this one wins.

**Read before every task:** this file, `agents/project-memory.md`, and your story's design packet at `design/<STORY_ID>.md`. **Reviewers are the exception:** read only the packet `flo review` prints; it carries the design packet and the review rules.
Your packet is in your worktree at `design/<STORY_ID>.md` — packets are tracked, so it is there from the moment `flo start` creates the branch. Implement that packet exactly.

**Before any UI story, additionally:** `design-system/MASTER.md`, then `design-system/pages/<page>.md` if one exists for the page you are touching — the page file overrides the master where it says so.

**Authority for UI values, in this order — a lower one never overrides a higher one:**
1. `design-system/MASTER.md` and `apps/web/src/styles/tokens.css` — binding. Every colour, spacing, radius, duration, type size and component spec.
2. `design-system/pages/<page>.md` — overrides MASTER **only** where it registers an exception (E-1, E-2 ...) or states a value MASTER has no token for.
3. `design-system/canvas/` and `design-system/canvas-2/` (the second canvas, from 14 Oct 2026: Common Screens, Vendors and the pages not yet drawn) — drawings for layout, composition, copy and interaction **only**. Neither is ever a source of values. If a board or either copy of `xlr8flo.css` disagrees with 1 or 2 — a colour, a size, a duration, a radius, a token name — **ignore the canvas**; it was drawn before the change and is stale. Do not copy a value out of it, do not edit MASTER to match it, and do not reintroduce a value MASTER has since replaced. Record the stale board in `notes.followup` so the design session refreshes it. Where a page file says to port geometry from a board (the sign-in backdrop SVG), port the geometry only and use tokens for everything else.

---

## 0. Non-negotiables

1. **Never work outside a story.** Every change belongs to a story id in `agents/roadmap.yaml`. No story id, no commit.
2. **Never work outside your worktree.** `flo start` gave you a directory. Do not touch the parent repo or another agent's worktree.
3. **Never merge to `main`.** Only a milestone pull request reaches `main`, and only a human opens it.
4. **Never change a requirement.** If `docs/requirements.md` or `docs/claude-plan.md` is wrong, stop and report it in the task packet. Do not silently reinterpret it.
5. **Never invent scope.** Implement the design packet. Anything you think is missing goes in `notes.blocked` or `notes.followup`, not in the diff.
6. **Never add a dependency** without an entry in the PR body naming what it replaces and why stdlib or an existing dependency will not do.

---

## 1. Roles

| Agent | Authors | Reviews | Never |
|---|---|---|---|
| **Opus** (`claude-opus-5`, Claude Pro, account A) | The planner (one session, skill `xlr8flo-planner`): design packets, assignment, dispatch, arbitration patches, fixes for red milestone CI | **Gated stories**, in a fresh session (skill `xlr8flo-reviewer`); every epic checkpoint; whole-milestone diff before PR | Routine authoring — it is the scarcest capacity in the fleet |
| **Sonnet** (Claude Pro, accounts A and B) | Every story by default, one session per story (skill `xlr8flo-worker`), resumed for review rounds and red story CI | — | Submitting, merging or pushing — the planner does |
| **Codex** (two ChatGPT logins, 7 Nov 2026) | **codex-b** (`~/.codex-b`): overflow author, only when no Sonnet worker slot is free; M0 sole-author override; E23-S14..S18 takeover | **Every story**, on whichever login has more room, never the one that wrote it (operator, 27 Dec 2026; the slot and its files are named `codex-a`) (`gpt-5.6-sol`, medium effort, pinned on the command line) | Other non-overridden story authoring; codex-a never authors, so a codex-b story is reviewed from a different login |
| **OpenCode-nemotron** (OpenRouter, free) | — | — (0.0 findings per review) | Story authoring (operator, 23 Oct 2026) |
| **OpenCode-ox** (OpenRouter) | Fallback only; its endpoint has been withdrawn before | — | — |
| **Qwen** (OpenRouter, <$20/mo) | — | **Ungated stories**; release review of the milestone diff | Exceeding the monthly cap in `agents/agents.yaml` |
| **DeepSeek** (OpenRouter) | — | Release review — the milestone diff, not single stories | Authoring |

**Sonnet authors, Codex reviews (13 Oct 2026, operator-approved).** `flo assign` computes it:

- Sonnet authors every non-overridden story; **codex-b** takes a story only as overflow (operator, 7 Nov 2026: when every Sonnet worker slot is busy; one live codex-b author at a time, never a gated tag). Sonnet runs on two Claude accounts, at most
  `max_workers_per_account` live workers each; when both are full a non-gated story overflows to
  codex-b, and a gated one waits. M0's explicit `sole_author: codex-b` milestone override remains
  authoritative. For E23-S14..S18 only, the Codex planner may take over after the assigned
  Sonnet actually exhausts capacity; record the substitution before authoring.
- Every story is reviewed by the first of `policy.ungated_reviewers` (codex-a, qwen, deepseek) that
  is not its author.
- A story tagged `money`, `auth`, `security`, `migration` or `concurrency`
  (`policy.opus_final_required_tags`) is **also** reviewed by Opus, in a fresh session that has
  never seen the author's or the planner's. Which account it runs on does not matter; headroom
  decides. An Opus blocker on a gated story is an escape against its Codex review.
- Opus reads each **epic's diff once** when the epic's last story merges (§2.5), with Codex.
- Release review is codex-a, on its own login (`gpt-6.3-astra`), then a fresh Opus 5.6 session on account B, on the
  milestone diff, before the PR leaves draft (operator, 23 Dec 2026: OpenRouter is not topped up;
  this replaces qwen and deepseek).

The 10 Oct 2026 arrangement (Opus alone on gated stories, qwen on the rest) is superseded.

What this trades: an ungated crud or ui story merges on a metered model's review, and Opus sees
it one train later. What it buys: Opus's capacity goes to the stories where a defect is a breach
or a wrong balance. A train-diff blocker on an ungated story is recorded as an escape against
that story's reviewer.

The 25 Aug 2026 arrangement (Opus alone on every story) is superseded; its reasoning about
cross-story drift still holds, which is why the train and milestone diffs are reviewed whole.

Assignment is computed, not chosen: `agents/scripts/flo assign <STORY_ID>`.

---

## 2. Workflow

### 2.1 As an author

```bash
flo start  E07-S03          # creates branch + worktree + task.json; prints the worktree path
cd ../xlr8flo-E07-S03
cat design/E07-S03.md        # your specification — implement exactly this
# ... implement ...
flo check --light            # lint, types, boundaries, web checks, secrets, and the tests your diff touches
                             # (the planner submits; hosted CI then runs the full suite on your branch)
```

Rules while authoring:

- Read the code the change touches **before** writing. Trace the real flow end to end. A small diff in the wrong place is a second bug.
- Reuse what exists. `kernel/` already has money, clock, errors, audit, idempotency, outbox, storage, email. Re-implementing one of those is an automatic rejection.
- Commit often inside your worktree with real messages. The branch is squashed on merge, so commit noise costs nothing and helps reviewers.
- **Run your own regression before submitting.** `flo check --light` must be green, and run any other test file your change could break: the full suite runs on GitHub after submit, and a red run there comes back to your session. Submitting red work wastes the reviewers' capacity, and two of the four agents are rate-limited.
- If you are blocked, write `notes.blocked` in `task.json` and stop. Do not guess at a financial rule, an authorization rule, or a state transition.

### 2.2 As a reviewer

```bash
flo review E07-S03           # prints the diff, the design packet, and the requirement IDs
```

You receive the diff, the design packet, and the cited requirement IDs. **You do not receive the author's rationale** — agreeing with reasoning you were shown is not review.

Write your verdict to `reviews/<STORY_ID>.<your-agent-id>.json`:

```json
{
  "story": "E07-S03",
  "reviewer": "opencode-ox",
  "verdict": "changes_requested",
  "ran_tests": true,
  "findings": [
    {
      "severity": "blocker",
      "file": "apps/api/src/flo/modules/budget/service.py",
      "line": 118,
      "requirement": "FIN-006",
      "problem": "Available balance is read before the FOR UPDATE lock is taken, so two concurrent reservations can both pass validation.",
      "fix": "Move the select().with_for_update() above the availability check and re-read inside the lock."
    }
  ]
}
```

Rules while reviewing:

- **Run the tests.** `ran_tests: false` makes your verdict advisory only and does not count toward the reviewer floor. "The tests" means `flo check --light` once plus the test files a suspicion needs; the full suite is story CI's job, so cite its run instead of repeating it.
- One finding per problem. State the failure, not a preference.
- Severity: `blocker` (wrong, unsafe, or violates a cited requirement) · `major` (will break under a foreseeable condition) · `minor` (clarity, naming, dead code). Only `blocker` prevents merge.
- **Do not rewrite the code.** Review only. The author fixes.
- Check the requirement IDs the design cites are actually satisfied. A green test suite that tests the wrong thing is the most common agent failure mode.
- **For every gate, contract or guard in the diff, plant a violation and watch it fail.** A regex, an `.importlinter` contract or a CI step that reports green may enforce nothing — three M0 gates did. A gate you have not seen fail is not reviewed.
- Silence is not approval. Every review produces a file.
- **Review has a budget** (13 Oct 2026, after two Codex reviews spent ~21M tokens each and hit the
  cap without a verdict). Run `flo check --light` once and the test files a suspicion needs; the full
  suite is story CI's job. Gated stories: every plant the packet prescribes plus every gate the diff
  adds, and at most 2 exploratory plants; ungated: the diff's gates and at most 1. Two failed
  attempts to reproduce a suspicion and it is reported as unverified, never as a blocker. `flo
  review` prints the exact budget.

### 2.3 Rounds and arbitration

**The planner fixes review findings (operator, 23 Dec 2026).** When a reviewer requests changes on a
story, or its hosted CI is red, the planner's Opus session makes the fix in the story worktree and commits it; the Sonnet
author is not resumed. `agents/scripts/hold-round.sh` holds the story in `notes.blocked` until then.
The reviewers then review the new commit as usual, and the planner never reviews its own fix.

Maximum **3** fix↔review rounds. Opus reviews and, if it comes to it, arbitrates; `flo escalate <STORY_ID>` exists for a story where the author and Opus have deadlocked and the operator needs to see it. Opus's ruling is final and is recorded in the task packet.

### 2.3b You are measured

`flo done` writes one immutable record per story to `agents/scorecard.json`, and `flo score`
renders `agents/SCORECARD.md`. Both are committed with the story, and CI fails if the rendered
scorecard drifts.

As an **author** you are measured on clean-merge rate (one review round, no gate failure), mean
rounds to merge, and *escapes* — blockers Opus found at final review, meaning two reviewers approved
code that was wrong.

As a **reviewer** you are measured on test compliance, blocker precision (blockers upheld ÷ blockers
raised — crying wolf costs you), catch rate (escapes on stories you approved), and thoroughness,
which saturates at two findings per review because more than that is not better.

These numbers route work; they do not rank agents. A low author score on `money` and a high one on
`crud` is a signal to change `allowed_kinds` in `agents/agents.yaml`, not a verdict.

### 2.4 Gate and merge

**`main` accepts no direct push.** Stories squash-merge into their milestone branch; `main` advances
only by merging a milestone pull request, and that PR is proposed by Opus when the work is
sufficient — exit criteria met, full-diff review clean — never on a calendar. A `pre-push` hook in
`.githooks/` blocks the mistake; GitHub branch protection is the control that actually holds.


```bash
flo submit E07-S03           # light check, push story/<id>: hosted CI runs the full suite during review
flo gate E07-S03             # Definition of Done, machine-checked
flo done E07-S03             # squash-merge into the milestone branch, update roadmap; worktree kept
flo reap E07-S03             # drop the worktree once the story's CI is green
```

**One light gate, the full suite on hosted CI (13 Oct 2026, operator-approved).** The story gate
runs `flo check --light` once (a green tree is cached, so `submit` and `done` on the same tree do
not repeat it). The full pytest, e2e and axe suites run on GitHub against the submitted commit
while the reviewers work — the repository is public, so those minutes are unmetered.

`flo done` refuses unless: `flo gate` is green, the reviewer floor in `policy.min_reviewers`
is met with `ran_tests: true` and `verdict: approve`, and — for gated stories — Opus's final
review is recorded **and** the story's CI run is green on the submitted commit with no story
commits since. An ungated story merges without waiting for its CI; `flo ci-watch` (one pass on
every fleet supervisor tick) marks a red run, and the supervisor resumes the author's session with
the failing log (`agents/scripts/fix.sh`). The fix lands on the milestone branch as `<STORY>: fix CI ...`. What
this trades: an ungated defect the light gate misses reaches the milestone branch, found by its
own story CI within the hour, and stops the line like any red milestone run.

**The milestone PR opens as a draft when the milestone's first story merges** (10 Oct 2026,
operator-approved). Opus pushes the milestone branch and opens a **draft** PR to `main` titled
`<MILESTONE> — <name> (partial, N/total)`. Every later story merge is pushed to the same branch,
so CI runs on every merge, against the merge with `main`, where the required checks show.

- **Red CI on the milestone branch stops the line.** No further story merges until it is green.
  Opus fixes a small breakage directly as a `fix:` maintenance commit (the author is already on
  the next train); anything that needs a design decision becomes a story. A red check nobody
  looked at is how E05-S14's mobile layout shift sat red on M1 through eight pushes.
- The draft PR body is the milestone's running record: stories done and open, exit-criteria
  evidence, new dependencies, `ponytail:` markers, follow-ups. Refresh it on each push.
- **The PR never leaves draft on its own momentum.** It leaves draft only when the exit criteria
  are met, the release reviews below are clean, and Opus's milestone review is recorded. Only
  the operator merges it: merging deploys and migrates production.

**Before the milestone pull request leaves draft**, the whole milestone diff goes to
`policy.release_reviewers` for an independent second and third pass, after Opus's own
milestone review. Their verdicts live in `reviews/<MILESTONE>.<agent>.json` and an open
`blocker` there stops the PR exactly as it would stop a story.

### 2.5 Parallel trains

Up to `policy.max_stories_in_flight` stories run at once, on independent dependency chains
(different epics, or stories with no edge between them). The helpers in `agents/scripts/` drive
them from the parent repo:

```bash
agents/scripts/begin.sh  E09-S01        # flo start, installs, launch the assigned author
agents/scripts/submit.sh E09-S01        # merge the milestone in, light check, push story/<id>
agents/scripts/review.sh E09-S01 codex  # every story; gated ones also get a fresh Opus session
agents/scripts/finish.sh E09-S01        # gate + done + push; one finish at a time (lock)
agents/scripts/fix.sh    E09-S01        # resume the author's session with the red log (after flo ci-watch)
```

**The fleet supervisor runs these steps itself (21 Oct 2026, operator-approved).** A user-scoped
supervisor (`~/.claude/fleet/fleet.py`, configured by `agents/fleet.toml`) runs one tick every five
minutes under launchd: it reads `flo facts`, starts each in-flight story's next step in the order
above, runs a review round from the verdicts (`flo round`), starts the next story when there is
room, and gates every step on the Claude and Codex limits. It never merges to `main`, never picks a
model and never answers a blocked question; those, arbitration after three rounds and red
milestone CI go to the operator and the planner. It is installed paused, and while it is active
the manual runners (`story-run`, `review-run`, `ship`, `codex-run`) refuse to run.

- **One planner.** Exactly one session assigns, dispatches and finishes (`xlr8flo-planner`); a
  second would race on `flo assign`, `roadmap.yaml` and the finish lock. The Opus session on the
  other account reviews, and takes over as planner only when the first is capped.
- **Every session names its role on its first line** (`ROLE xlr8flo-worker E09-S01 account B`);
  `task.json` `sessions` records role, account and session id, and mission-control's drill-down
  shows them. Resuming needs the same account and the same worktree path.

- **Every worktree has its own test database** (`flo db url`); `flo check` recreates it before
  pytest, so parallel gates never collide. Never point a run at the shared `flo_test`.
- **The gate runs on the merged result.** `submit.sh` and `finish.sh` merge the current milestone
  branch into the story branch before the check, so a story is gated against every
  lane that merged before it. A conflict stops the finish and lists the files. Two lanes that each
  passed alone broke M1 together on 10 Oct (a renamed import and a new required field). A
  regenerated API client on both lanes is the usual conflict: regenerate it on the merged tree.
- **Migrations chain linearly** and the runner refuses two heads. When two lanes both add a
  migration, the second to merge rebases its first revision's `down_revision` onto the new head
  and re-runs `python -m flo.kernel.migrate --check` before `finish.sh`.
- An **epic checkpoint** follows the merge of an epic's last story: milestone CI green, then Codex
  and a fresh Opus session review the epic's combined diff, with emphasis on what per-story review
  cannot see: drift between the stories, duplicated helpers, and the ungated stories nobody else
  at Opus's level has read. The milestone keeps one PR to `main`; merging it deploys.

---

## 3. Coding rules

### 3.1 Money — the rules that must never bend

- `Decimal` end to end. **`float` is banned** in `budget/`, `purchasing/`, `sourcing/`, `requisitions/` and is enforced by lint, not by review.
- `NUMERIC(18,4)` in Postgres. Every amount column has a currency column beside it.
- Rounding goes through `kernel/money.py`. Never `round()`, never `//`, never `%` on money.
- `ledger_entry`, `audit_log`, `stock_movement`, `approval_decision` are **append-only**. Database triggers enforce it. Corrections are reversal rows.
- Every budget-consuming command: `SELECT … FOR UPDATE` on the funding row **before** validating availability, ledger insert and balance update in one transaction.
- Every state-changing `POST` accepts `Idempotency-Key` and routes through the kernel middleware.
- Every external effect (email, webhook, API call) goes through the outbox. Never send from a request handler.

### 3.2 Tenancy and authorization

- `org_id` resolves from the session. Never from a URL, body or header.
- Every query goes through a scoped repository. An unscoped query does not type-check — do not add an escape hatch.
- Authorization is server-side on every protected operation. Hiding a UI control is not authorization.
- Access to another tenant's record returns **404**, never 403.
- Every new endpoint gets a test in the TEN-010 isolation suite.

### 3.3 Backend

- Routers parse, authorize, call one module service, serialize. **No business logic in `api/`.** A money conditional in a router is a rejection.
- A module imports another module's `service` and `schemas` only. Never its `models`, `repo` or `db`. `import-linter` enforces this in CI.
- Errors are RFC 9457 problem details from `kernel/errors.py`. Never leak a stack trace, query, path or internal hostname (SEC-011).
- Every migration is reversible and tested against a seeded database. Destructive migrations require an explicit `# irreversible:` comment and Opus review.
- Type hints everywhere; `mypy --strict` on `kernel/` and `modules/`.

### 3.4 Frontend

**`design-system/MASTER.md` is binding.** Tokens, type scale, density, motion curves, component specs and the UI definition of done all live there. Do not invent a colour, a spacing value, a duration, or a radius — if the token you need is missing, say so in `notes.blocked` rather than hardcoding one. A value copied from `design-system/canvas/` instead of a token is a rejection (see "Authority for UI values" above).

- Every interaction is keyboard-reachable with visible focus. Drag-and-drop always ships its non-drag equivalent **in the same story** (A11Y-003, APR-002).
- Colour never carries meaning alone (A11Y-004). Status needs an icon or text too.
- Money: tabular figures, right-aligned, currency code visible, negatives in parentheses **and** signed **and** coloured.
- Icons are Phosphor, one weight. No emoji in the interface, ever.
- Contrast is measured in both themes, not assumed from light mode.
- Every chart ships an accessible data table (A11Y-009, RPT-013).
- Forms: programmatic labels, field-level errors, an error summary, and input preserved after a validation failure (A11Y-006).
- API types are **generated** from OpenAPI. Hand-writing a request or response type is a rejection.
- Grids are virtualized and server-filtered. Never load a full dataset into the browser (PERF-005).
- Respect `prefers-reduced-motion`. Transitions ≤ 300 ms.

### 3.5 Tests

Every story leaves behind the smallest runnable check that fails if the logic breaks.

| Story kind | Required |
|---|---|
| `money`, `concurrency` | Unit tests on the calculation **and** a real-Postgres concurrency test |
| `auth`, `security` | Authorization test per role, plus a TEN-010 isolation case |
| `workflow` | State-machine test covering every valid and invalid transition |
| `ui` | Playwright happy path + `@axe-core/playwright` on the new route + a keyboard-only path + the `design-system/MASTER.md` §8 checklist |
| `migration` | Up, down, and a data-preservation assertion |
| `crud`, `chore` | Unit or integration test on the non-trivial branch |

No test frameworks beyond `pytest`, `vitest` and `playwright`. No fixtures nobody reads. A trivial one-liner needs no test.

### 3.6 Simplicity

Before writing code, in order: does this need to exist · is it already in `kernel/` or another module · does the standard library do it · does Postgres or the browser do it natively · does an installed dependency do it · can it be one line. Stop at the first that holds.

Deliberate shortcuts get a `ponytail:` comment naming the ceiling and the upgrade path:

```python
# ponytail: recomputes all balances for the org; switch to per-project incremental if this exceeds 2s
```

---

## 4. Definition of Done

`flo gate` checks all of it. A story is done when:

1. Every acceptance criterion in the design packet is implemented, and every requirement ID it cites is satisfied.
2. Authorization, audit, accessibility and error behaviour are covered — not deferred.
3. `flo check --light` is green (`ruff`, `mypy --strict`, `import-linter`, `eslint`, `tsc`, `vitest`, `gitleaks`, the story's own tests), and the story's hosted CI (`pytest`, `playwright`, `axe` in full) is green — before merge for a gated story, watched after merge for the rest.
4. Migrations are reversible and tested.
5. Logs, metrics and business monitors exist where the story adds a failure mode.
6. Field help and tooltips are updated (XFN-008); operator docs updated in the same commit (SUP-005).
7. No open `blocker` finding, and no unaccepted critical/high security finding.
8. Requirement→test traceability is recorded in the task packet.
9. `agents/roadmap.yaml` status is updated and §5 of `docs/claude-plan.md` is regenerated (`flo roadmap`).
10. Any gate, contract or guard the story adds or edits ships a test that plants a real
    violation and proves the gate fails on it. A gate nobody has seen fail is not a gate.

---

## 5. Commit and PR format

Every commit on a milestone branch is either a **story commit** or a **maintenance commit**.
Story work always carries its story id; CI, tooling, docs and the agent harness legitimately
belong to no story and use a conventional-commit type (`ci:`, `fix:`, `build:`, `chore:`, `docs:`, each
with an optional `(scope)`). CI enforces exactly these two shapes — anything else fails the PR.

Commit (one per story after squash):

```
E07-S03: reserve budget on requisition approval

Reserves the approved amount against the parent project inside the same
transaction as the requisition transition. Locks project_balance FOR UPDATE
before validating availability.

Requirements: FIN-006, BUD-005, REQ-002, ACC-001
Author: opencode | Reviewers: codex, qwen | Opus final: approved
```

Milestone pull request body:

```
## M1 — Budget spine
Stories: E05-S01 … E08-S06 (26)
Requirements closed: ORG-001…012, PROJ-001…021, BUD-001…013, IMP-001…012
Exit criteria: <each, with evidence link>
New dependencies: <name — what it replaces — why>
Deferred: <ponytail: markers introduced, with upgrade triggers>
Opus milestone review: <verdict>
```

---

## 6. Environment

```bash
flo up            # local stack: Postgres 17, SeaweedFS (R2 stand-in), Mailpit — no cloud account (OPS-007)
flo check         # everything CI runs, locally
flo status        # roadmap state, budgets, in-flight stories
flo budget        # per-agent spend and remaining capacity
flo board --watch # refresh .flo/status.json and board.html from git (Mission Control does this too)
```

Delivery status is derived from git refs and worktrees, never from one checkout's `roadmap.yaml`;
`docs/ops/delivery-status.md` has the six story states and what refreshes them. Authors do not
render the board: it is refreshed outside coding tasks.

### Secrets

Secrets live in the macOS keychain, never in the environment, never in a file, never in a prompt.

```bash
export OPENROUTER_API_KEY="$(security find-generic-password -a "$USER" -s OPENROUTER_API_KEY -w)"
```

Read it into a variable at the point of use and let it go out of scope. Do **not** export it into a
long-lived shell: anything that dumps the environment — a crash log, a process listing, a debug
print, an agent inspecting `env` — leaks it verbatim.

Never run against Neon, R2 or Resend from a worktree. Never print a secret. Never commit `.env`.
Never paste a key into a task packet, a review file, or a commit message.

---

## 7. When you are stuck

Stop and write `notes.blocked` in `task.json`. Do not guess at:

- a financial rule, rounding behaviour, or the meaning of an amount
- a state transition or who may perform it
- an authorization or separation-of-duty rule
- anything `docs/requirements.md` marks as an open decision

Guessing at these produces code that looks right and is wrong, which is the most expensive failure mode available to you.
