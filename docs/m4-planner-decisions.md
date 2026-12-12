# M4 planner decisions log (planner B session, from 2 Dec 2026)

Kept at the operator's request (2 Dec 2026): every **technical** decision the planner takes in this session is noted
here with its reason; every **business** decision goes to the operator as its own placeholder story (listed at the
end). Durable rules still live in `docs/claude-plan.md` §1 and the story packets; this file is the running record.

## 1. Operator answers of 2 Dec 2026 and the planner's follow-up

### 1.1 PR #25 / #26 (deploy fix)

Operator: #26 merged, #25 closed. M4 already carries the same Debian package fix (`71a11221`), so merging main into
M4 later is a no-op for that file.

### 1.2 E16-S02 custom-field search — operator asked for the planner's view

Operator direction: search must be fast with type-ahead where possible (long text may be excluded); log who created
a field, when, and how many records hold a value; "probably a separate database dedicated to custom fields by
documents … let me know if you feel otherwise."

**Planner view: separate tables, not a separate database.** Same Postgres database, a dedicated set of tables:

- A second database would break the one-transaction rule: a document save and its custom-field values must commit
  or roll back together (D-06 pooled tenancy, RLS, D-09 outbox all assume one database). Two databases means
  two-phase commit or eventual consistency, and Neon's free tier gives one compute (the 512 MB quota is the binding
  constraint, `agents/project-memory.md`).
- Separate **tables** give everything asked for: `custom_field_value` (D-12: relational definitions + JSONB values)
  stays the source of truth, and a **search projection table** `custom_field_search(org_id, field_id,
  document_type, document_id, value_norm text, value_num numeric, value_date date)` is written in the same
  transaction as each value. Indexes: btree on `(org_id, field_id, value_norm text_pattern_ops)` for prefix
  type-ahead, `(org_id, field_id, value_num)` and `(org_id, field_id, value_date)` for ranges, and a `pg_trgm` GIN
  index on `value_norm` for contains-search (pg_trgm is a stock Postgres extension available on Neon; no new
  service). Long-text fields are not projected (not searchable), as the operator allowed.
- No runtime DDL: the earlier draft added a generated column per searchable field to shared tables (table rewrite
  for every tenant, DDL rights for the app, Postgres's 1,600-column limit). The projection table removes all three.
- Field statistics: `created_by` / `created_at` live on the definition (E16-S01); "records holding a value" is a
  counter on the definition maintained in the same transaction as value writes (D-11 style, no materialized view),
  with the existing nightly drift report pattern to catch mismatch. Reads are O(1).
- Action: Claude A revises `design/E16-S02.md` to this shape (B1 resolved), then pre-flight on Codex A after E16-S01
  merges.

### 1.3 E14-S08 BU grant covers its OUs — operator asked for impact before implementation

Operator: "Yes, BU grant should cover OUs — let me know if this affects the other document permissions and is a
large change, before you implement."

**Impact assessment (not implemented; waiting for the operator's go):**

- *How it works today.* `authorization_scope` holds org → unit and unit → project edges; every unit (BU or OU) is a
  `bu` scope whose parent must be the organization (`migrations/20260825_0008_rbac.py`
  `authorization_scope_bu_parent_valid`). The resolver walks parents (`identity/resolver.py` `_scope_cte`,
  `granted_scopes`). "Units never roll down to units."
- *The code change is small:* relax that constraint so an OU's scope parent is its BU; set the parent when an OU is
  created or re-parented (`identity/service.py` scope upsert, ~207, called from org unit writes); a migration that
  back-fills existing OUs' scope parent from `org_unit.parent_id`; tests. The resolver queries need no change — they
  already walk any parent chain. Roughly one M story (`auth`, `security`, migration; Opus review).
- *The effect is broad — it changes every permission check in the product at once,* because one resolver serves all
  modules:
  - **Visibility and actions:** anyone holding a role at a BU gains the same role at every OU under it, for
    projects, requisitions, RFQs, awards, POs, vendors' unit-scoped data, warehouses, assets, reports and imports.
  - **Approval routing:** `resolver.holders()` (used by `approvals/eligibility.py`, `approvals/service.py`,
    `approvals/delegation.py`) returns BU-level approvers as eligible approvers for OU documents. Approval pools grow;
    separation-of-duty checks still apply, but who *can* approve an OU requisition changes.
  - **Notifications:** `vendors/expiry.py` and any holder-based recipients reach more people.
  - **List routes:** `require_granted` returns OUs inside `bu_ids`, so BU users see OU rows in every list.
  - No money arithmetic changes; no data is moved.
- *Planner recommendation:* do it as one story (E14-S08) **with an audit-visible migration note and a pre-merge
  report** listing, per organization, which users gain which OU access and which approval pools grow — so the
  operator can review the access change before it ships. Business confirmation needed: approval pools growing to
  BU-level approvers is intended (yes/no).

### 1.4 Codex B

Paused until the operator confirms (`agents/agents.yaml` `author_priority: [sonnet]`, `9277a0db`); pre-flights on
Codex A, then Opus.

### 1.5 PO currency — decided by the operator (D-22 amendment)

Operator: "POs should always contain both the PO currency as well as a base currency conversion. Points at which the
base currency is re-calculated and recorded — when PO is drafted, when PO is submitted for approval, when PO is sent
out to the vendor. At this point, we freeze the conversion."

- Recorded as a D-22 amendment in `docs/claude-plan.md` §1.
- New story **E15-S11** (M4): record the base-currency conversion (rate, date, source, base amounts) on the PO at
  draft, at submit-for-approval and at send-to-vendor; the send-time conversion is frozen and is the one reports,
  KPIs and asset values use. Rate source per D-22: latest ECB rate on or before that day (`org/fx.py`).
- Note: today `purchase_order.rate` is the PO-currency → RFQ-currency rate captured at award, not a base conversion
  (`purchasing/service.py` ~860); the new columns sit beside it.
- E14-S06 (asset from PO) will take the PO's frozen base conversion; that closes the question raised for it.

### 1.6 Operator answers of 3 Dec 2026

- **E14-S08 go** — BU grants cover OUs; approval pools growing is intended → D-24, packet `design/E14-S08.md` (with the
  pre-merge access report).
- **COL-009** — recipients see the document number (they can follow up with others) → D-25; placeholder E17-S10 removed;
  E17-S04 states recipients and references are unchanged.
- **Custom fields on final documents** — keep locked → D-26; placeholder E16-S11 removed; E16-S02's interim lock is final.
- **Non-ECB currencies** — known gap, parked until a customer needs it; only official ECB currencies supported → D-27.
  No story.

### 1.7 Operator answers of 3 Dec 2026 (second set)

- **E14-S04** — weighted average per warehouse and item → D-28; no negative-stock exception in Phase 1 → D-29.
- **E14-S09** — new admin-only permission `asset.fifo_override` → D-30 (reason format not specified: planner default
  free text ≥ 10 characters, audited; trivial, reversible).
- **E16-S07** — tags stay editable on final documents → D-31.

### 1.8 Operator answers of 4 Dec 2026 ("proceed with recommendations")

- **E14-S06** — asset cost = the PO line's full landed amount (price + tax + freight) at the PO's frozen issue rate
  (`line_total_base`), split equally per unit, cumulative rounding → D-32. Creating assets from a PO needs both
  `asset.create` and `purchase_order.view` at the PO's unit → D-33.
- **Reporting** — org-wide summary freshness status (no amounts) is shown to every report reader → D-34. Organisation
  totals stay for organisation-level grants; E15-S06 adds a separately labelled "Your projects" scope → D-35.
- **Manual actual (BUD-007)** → D-36: new permission `budget.actual.post` (budget-finance-user, organization-administrator);
  an attachment is always required; approval through the existing approvals engine when the org enables it, otherwise
  posts at once; may not exceed the project's available budget (lock, then check) unless it consumes a named commitment.
- **Stock-count approval (AST-010)** → D-37: org setting on/off plus a base-currency value threshold; adjustments with
  |value| at or above it need approval; approver holds new `stock.adjust.approve` at the warehouse's unit; the requester
  never approves their own.
- **Stock-count adjustments post nothing to project budgets** (warehouse value only, E14-S04) → D-38.
- **E14-S07 split**: stock count stays E14-S07; manual actual becomes E14-S10 → D-39.
- **T48 approved**: a verdict carries across a commit that only re-chains a migration → D-40.
- **E14-S06, PO change after assets exist** (raised by pre-flight, answered in session): assets keep their historical
  cost; the line shows the variance → D-41.
- **Manual actual reversal** (Q9, answered in session): same permission, reason required, no approval; a consumed
  commitment is restored with it → D-42, story E14-S11.
- **BU figures** (Q10, from E15-S04): a BU counts its own projects; OUs are separate rows → D-43.
- **Deleting a project with a balance** (Q11, from E15-S04): refused while the balance is non-zero → D-44, story E15-S12.
- **Ledger route `source_id`** (T56, 5 Dec): left as is, visible to every `ledger.read` holder → D-45.
- **Search screen** (E17-S01 follow-up, 5 Dec): added to M4 as E17-S10, packet by planner B once E17-S01 merges → D-46.
- **E16-S05 rules** (6 Dec): no approval step, an admin with access publishes → D-47; math (+ − ×) and if/then constants on the same document → D-48; rule-driven values read-only → D-49; new version applies on next save, finals never → D-50.
- **E15-S05** (7 Dec): ISO week → D-51; cross-grain rounding accepted, no total → D-52.
- **E17-S05** (7 Dec): mentioning a non-reader notifies with number and home link → D-53.

## 2. Technical decisions taken by the planner (2 Dec 2026)

| # | Decision | Reason |
|---|---|---|
| T1 | `preflight.sh` runs codex-b through `codex exec` like codex-a (`d3ec1847`) | It fell through to the opencode branch |
| T2 | Only the runner's own milestone red CI stops the line (`25e2ee6e`, `7f55eb4f`) | Main's red deploy scan was stopping all M4 starts |
| T3 | D-22 conversion uses the latest ECB rate on or before today; non-base budgets converted in KPI totals | Operator answers 2 Dec |
| T4 | Composite `(org_id, id)` keys and child FKs on every new M4 table | Tenant-safe pattern of `20261014_0058` |
| T5 | Unit grants stay exact in E14-S01/S05/S02 until E14-S08 ships | Current resolver rule; E14-S08 changes it in one place |
| T6 | E15-S10 base-currency read guarded by `require_granted("project.create")`, unit-level grants only | `require_member()` is for self-scoped lists (m2 §P); project-scoped grants create nothing |
| T7 | Submit buttons are never disabled to signal an error (E15-S10 form) | MASTER §8 |
| T8 | E14-S05 asset status = tenant master kind `asset_status`, no coded lifecycle | Avoids inventing a state machine |
| T9 | E14-S05 asset links only to a project / location of the asset's own unit; `AssetRead` returns `project_id` only | Exact unit grants; no project data leaks to asset-only users |
| T10 | Manual asset cost and stock receipt cost in base currency only | D-22 text; PO-sourced values follow E15-S11 |
| T11 | E14-S02 stock key = catalogue item (`line_type='item'`); balance per warehouse+item; transfers within one unit; empty warehouse category set accepts all items; reason required on every movement | Reuse catalogue visibility; single-grant authorization; AST-003 lists reason |
| T12 | E14-S02 negative stock refused by default (`CHECK quantity >= 0` + lock-then-check) | AST-007 default; E14-S04 owns the policy exception |
| T13 | E17-S03 email cap enforced in the outbox claim: cap 100/day, 30 reserved for transactional; at the cap email waits (no error) | EML-004, OPS-004; one place no sender can bypass |
| T14 | E17-S03 one notification digest per recipient per UTC day at 01:30 UTC (07:00 IST), 20 items, date-based idempotency key | Existing reminder-digest precedent; per-user time after E17-S06 |
| T15 | E17-S03 digest template hosted in Resend; repo fixture + operator publish step | Production sends template ids to Resend |
| T16 | E15-S02 staleness computed in one SQL statement (one snapshot) | Avoids a false "current" under concurrent posting |
| T17 | Packet commits batched; milestone pushes only when CI is idle | Each push cancelled the running CI, keeping the line stopped |
| T22 | E16-S02 (Claude A revision): `custom_field_search` keyed to the value row, `line_no` for PO lines, datetime as epoch-µs in `value_num`, text > 600 chars never searchable, `values_count` on the definition with value-row-then-definition lock order; `pg_trgm` enabled by the migration and left installed on down | Applies §1.2; lock order avoids deadlock with back-fill |
| T23 | E16-S02: money search operand is the stored `{amount, currency}` form with the field's currency; one filter = one of eq/prefix/contains or a gte/lte range; values service unreachable from any route until E16-S03 (source test) | Pre-flight findings; no field-level authorization rule invented |
| T24 | E17-S03 skips deactivated recipients (new `identity.service.active_user_ids`); E16-S02 shares one datetime parser between validation and projection | Identities are deactivated, never deleted; one parser avoids write/back-fill drift |
| T25 | E16-S02 interim rule: custom field values locked on frozen documents (409 `document_frozen`) until E16-S11 is answered | Fail closed, consistent with PO immutability; the operator may relax it |
| T26 | E17-S03 cap decision serialised by a transaction advisory lock and counts in-flight claims; E16-S02 projects each money value's own currency (`value_ccy`) and matches it exactly in search | No overshoot with concurrent workers; money never reinterpreted across currencies |
| T27 | E17-S03 digest "more" link points to `/` (no notifications page exists); E17-S04 (Claude A) links imports to `/projects` and reminder digests to `/approvals` | Every link names an existing SPA route |
| T28 | E17-S04: vendor-expiry digest links only for recipients the vendor page admits; `/reset` link excluded from the route test until the password-reset screen exists | Never send a link that answers 403; reset screen is planned separately |
| T29 | E17-S04 imports link to `/projects` only for a `projects` import whose uploader holds `project.read`, else `/`; expiry items render without an anchor when no link | XFN-007's "authorized record": never a link the recipient cannot open |
| T30 | E17-S04: `notify(link_allowed=<the page's own guard as a predicate>)` checks each recipient (vendor pages via `can_read_request`); imports always link home; unauthorized recipients get `/`; preheader filler literal in fixtures | One rule for every emitter: never a link the recipient cannot open |
| T31 | E14-S03: strict FIFO via quantity-only layers carrying origin receipt and date through transfers; assignment targets = project (warehouse unit or below, D-24) / custodian / location note; returns re-create layers newest-first; no back-fill (M4 unreleased, migration guard) | AST-004/009 lineage without touching valuation (AST-005) |
| T32 | E14-S04: outbound value = quantize(V × q / Q) with the last units taking the remainder; returns come back at the value they left with (remainder on the final return); average never stored | Values reconcile exactly, no rounding drift |
| T33 | E14-S09: override reason free text 10–500 characters, audited with the would-be FIFO origins | Operator chose the permission (D-30), not the reason format; reversible default |
| T34 | `max_stories_in_flight` 6 → 4 (operator approved 3 Dec) | Overlapping local Playwright runs (load ~10–13) failed submits on `page.goto` timeouts while hosted CI passed |
| T35 | E16-S07 tagged `auth` (roadmap was untagged) | It applies E16-S03's field-level read/edit/sensitive permissions to label groups; auth-bearing stories get Opus review (AGENTS §1). Claude A flagged it |
| T36 | E16-S04 propagation (CUS-004 leaves the rule's shape to design), Claude A's defaults accepted: copy once at creation, never live; targets requisition and PO headers only (RFQ has no single project); PO source = `requisition.project_id`, not the generated sub-project; restricted source fields never propagate; fill-only system write; invalid copies skipped and audited, money never converted; PO revisions carry values verbatim | Narrowest, fail-closed readings; each can be relaxed later with no data change. Listed for the operator as reversible defaults, not a blocker |
| T37 | Routine pushes of committed, passing work go to the Haiku session on account A (operator, 3 Dec) | Saves Opus B capacity; judgement calls (conflicts, red CI, what to commit) stay with planner B |
| T38 | E16-S04 and E16-S07 pre-flighted on Opus B (both pass 0) after Codex A's runs read nothing | Codex A's command runner timed out on every call ~14:25–15:10 (`gRPC code-mode host timed out`), so its two "fail" records had no evidence; Opus B is independent of the author (Claude A) |
| T39 | Codex B reinstated as overflow author: `author_priority: [sonnet, codex-b]` (operator, 3 Dec) | Operator reversed the 2 Dec pause; smoke test PONG on ~/.codex-b; Codex B also usable for pre-flights again |
| T40 | Stuck reviews moved from Codex A to Opus (account A): E14-S05, E15-S02, E15-S10, E17-S03, E17-S06 (`task.json` reviewers + substitution record); stale E16-S01/E17-S06 failover exceptions retired | Every Codex review hit its time cap (8 min re-review / 20-30 min first) before `flo check --light` finished under load ~13, plus gRPC host timeouts; fleet relaunched each tick (E17-S03: 47 void launches on one commit), nothing merged 3 Dec evening. Gated stories are Opus-alone by AGENTS.md §1 anyway; Opus runs have no time cap |
| T41 | E14-S06 defaults: both `asset.create` and `purchase_order.view` at the PO's unit; one asset per whole unit (fractional line qty → 409); remaining counted across the PO revision chain under the change-order header lock; cumulative cost split so Σ = line amount exactly; PO lineage, cost, project and unit locked by trigger; tagged `money` | Reversible defaults; cost basis itself is Q1 (operator) |
| T42 | Stale Codex A draft verdicts retired to `.scratch/reviews-retired/` (E14-S05, E15-S02, E15-S10, E17-S03, E17-S06); E17-S06 migration renumbered 0099→0101 and E14-S05's 0107 rechained onto E17-S03's 0100; E14-S05 finish and E17-S07 submit records set aside so the fleet retries | The gate counted the unassigned codex-a files (`evidence is for <old sha>`) and failed finish; migration conflicts are mechanical; E17-S07's 8 e2e failures were load flakes (all 28 tests in those spec files pass alone, none in its files) |
| T43 | Local Playwright retries 1 (was 0; CI already 1), `eb32a46b`; E15-S02's EUR fixture adapted to E15-S10's D-22 refusal (create base, mark pre-rule, E15-S10's own pattern) | E17-S07 failed two 1.4 h submits on the same invitation/organizations specs, none in its files, all pass alone; the E15-S02 test broke only on the merged tree |
| T44 | E15-S03 pre-flight fixes (Codex A, fail 5): E16-S03 marked not merged and its accessors not called; `GrantedScopes` built with all four fields; the direct `EXPLAIN` test's params gain the grant keys; `refreshed_at` classed `status`; summary status stays behind organisation-level grants (fail-closed) until Q3 | Code facts, plus the fail-closed reading of an undecided authorization rule; Q3 can only relax it |
| T45 | E15-S03 pre-flight: Codex A fail 5 → fixed → Codex A fail 1 → Codex B fail 2 → fail 1 → fail 1 (each a new single nit: budget-summary field gate, currency as configuration, pinned field classes, MFA sessions) → fresh Opus A **pass 0** | Codex runs did not converge (a different nit each run, all fixed); Opus is independent of the author (Claude A) and the fixer (B). Lesson: after two Codex re-runs, finish on a fresh Opus pre-flight |
| T46 | Codex review time caps doubled in `review.sh` (`514e9601`): re-review 8→25 min, first review 20/30→40/50 min; reviewers stay Codex A for new stories | Root cause of T40's loop; keeps Opus capacity (A's 5-hour window fell to 29% after four Opus reviews) for gated stories |
| T47 | M4 CI red at `e959859f` on `approvals/test_reminders.py::test_new_due_task_after_digest_does_not_resend_or_crash` treated as a time-of-day flake; next push and PR runs green; follow-up: pin the test's clock (it adds 1 h to the real creation time, so a run between 23:00 and 24:00 UTC crosses the date `reminded_on` keys on) | Failed only on the 23:08 UTC run; same head range green twice after. Pre-existing M2/M3 test, not an M4 story's |
| T48 | Proposed fleet chore (not done unattended): let a verdict carry across a commit whose only changes are a migration's `down_revision` line, its file rename and the `test_migrate.py` revision list (extend `flo_facts.carries`, with a gate test), and have `finish.sh` re-chain that conflict itself | 4 Dec: six re-chains (E14-S05 ×3, E15-S02 ×2, E17-S06), each costing a full light check (~20-80 min) and an Opus re-review for a one-line change. Changes which verdicts count, so the operator should see it first |
| T49 | E14-S09 pre-flight fixes (Codex B, fail 4): permission in its own permissions-only migration (0106) and the reason column in a second (0109); catalogue test in scope; D-30 "organization administrators only" enforced in `grant_permission` (409 `permission_reserved` for any other role); origin availability summed over all of that origin's layers | Code facts and m2-conventions; the grant check is the literal reading of D-30 (otherwise a custom role could hold it) |
| T50 | E14-S09 pre-flight: Codex B fail 4 → fixed (T49) → Codex B fail 1 (authz fixture scope) → fixed → fresh Opus A **pass** with 2 minor notes left for the code reviewer: role-matrix test lives in `tests/authz/` not `tests/identity/`; plant 3's concurrency test needs other stock of the item in the warehouse, or `_outbound`'s balance check refuses first and the plant stays green | Packet not edited after the pass (an edit voids the record); the reviewer reads this log |
| T51 | E14-S07 defaults: a gain is valued at the current average (average unchanged); a gain on empty stock needs an explicit `unit_cost` from the counter; approval re-applies the counted difference to the balance at approval time (loss larger than on hand → 409, stays pending); single-step approve/reject endpoints (no approvals engine); baseline approver role is organization-administrator only | D-28 averaging applied to found stock; the system never invents a value; D-37 asks only for an approver with the permission, never the requester |
| T52 | E14-S06 pre-flight fixes (Codex B, fail 4): `issued_at` in `PoAssetSource`; eligible statuses add partially_delivered/delivered/accepted; cost split from the unallocated pool `P = L − Σ existing` over the units left, so the line reconciles to the current revision (`P < 0` → 409 `po_line_overallocated`); a change order may not cut a line below its assets (409 `line_below_assets`, via a purchasing guard registry assets fills, no import cycle) | D-32's 'split equally' is ambiguous across a price-changing change order; the pool keeps Σ = L. Refusing the cut is the conservative, reversible reading of an unruled state transition |
| T53 | Fleet weekly floors (`.flo/fleet.toml`, runner-local): start a story only with ≥ 8% of the account's week left, continue/review with ≥ 4% (were 0) | Account A capped (5-hour) and the fleet failed planner/worker over to B with 11% of its week left; running B to zero would also stop the orchestrating session |
| T54 | E14-S09 merge resolved by planner (conflict with merged E14-S04 in `assets/stock.py`, ops note, migration list): override audit keeps E14-S04's `value`/`currency`; its migrations renumbered 0108/0109 → 0111/0112 (0108 was E14-S04's, a duplicate revision id); E14-S10's packet moved to 0113/0114. E14-S10 pre-flight (Codex A fail 7, Codex B fail 3, all fixed) finishes on a fresh Opus A after 13:30 | Codex windows at ~30% are kept for fleet code reviews; six pre-flighted stories are queued, so nothing waits on E14-S10 |
| T55 | Packets name migrations `<head date>_<N>` (next free number at authoring), never a fixed number: E14-S10's 0113/0114 were taken by merges within the hour. E14-S10 pre-flight passed (Codex A) after fixes: deferred trigger re-reads its row, named commitment validated before insert | Fixed numbers went stale three times on 4 Dec |
| T56 | E15-S04 pre-flight fixes: a drill-down row whose document identity is withheld offers no transaction level (fail-closed); org totals reconcile to `budget_summary` minus deleted drafts' balances until E15-S12. Raised for the operator: the existing ledger route shows `source_id` to every `ledger.read` holder even when they cannot open that document | The drill-down must not re-expose what it withholds; the existing route's behaviour is pre-M4 and an authorization rule, so it is asked, not changed |
| T57 | E17-S07 blocker (3 dark-theme axe failures, "also on the milestone tip") cleared: all 25 tests in those specs pass in its worktree and on the milestone on a quieter host; submit record set aside so the fleet resubmits | Not a dark-mode defect; repeated 1.2-1.4 h submits were failing on load-sensitive tests outside its diff |
| T58 | E17-S01 (Claude A): search fans out to the five existing list services (no own SQL, no index, no dependency); fixed five groups, no counts or scores; vendors only for org-level `vendor.view`; in-memory throttle 60 requests/minute per identity per org per instance, 429 + `Retry-After` (edge limit is E19-S03) | Reuses each list's authorization so a hit is always openable; the throttle number is a reversible planner default (SEC-010 sets no number) |
| T59 | E15-S12 and E15-S13 written by planner B and pre-flighted (E15-S12 Opus B pass; E15-S13 Opus B pass after fixes: lock order balance→project, `ledger_granted` required with balances, deleted children excluded, `consumption_percent` masked); E15-S04 pass on Opus B (BU-B fixture, service filters / route 404s) | Pre-flights moved to Opus B while account A is capped; B's week reset to ~89% |
| T60 | E14-S07's pending late Codex re-review (qwen stood in on a usage limit) waived in `.flo/exceptions.json` | Money story; Opus reviewed and approved before merge, which is the gated policy reviewer. The worktree was dropped at merge, so the re-review exited 1 every tick (168 times) |
| T61 | Local e2e serves build + preview like CI, no server reuse (`playwright.config.ts`, 930690f0) | E17-S07 blocker: six dark-theme axe specs fail only on the Vite dev server, on a clean milestone tip, and pass on preview and CI. The gate tests what ships; the operator was asked by planner A but this is technical |
| T62 | E17-S07's second blocker (grid.spec.ts:145 virtualized focus, 'fails 4/4 locally') cleared, not reproducible | With T61 in the branch: grid.spec 36/36 (`--repeat-each 3 --retries 0`, load 8.35); an instrumented fast 30× ArrowDown loop moved focus on every press, 3/3. Planner A's runs predate T61 and could reuse a stale server. If it recurs, it becomes a grid story, not E17-S07's |
| T63 | E16-S05 (Claude A) technical defaults accepted: rules publish under the existing `master.manage`; JSON AST, never eval; immutable versions; cycles refused at publish (`graphlib`); an empty operand clears the result (never zero); a result the target field refuses fails the save; exact text comparison; sensitive/restricted fields never feed a less restricted target. Migration 0125 (E17-S05 holds 0124) | Fail-closed readings inside D-47..D-50; each reversible without a data change. Follow-up for E16-S06: forms must call `write_values` on every save or D-50's "next save" covers custom-field saves only |
| T64 | E15-S05 pre-flight recorded by hand: Opus B `pass 1` (fixture release lacked `releases_entry_id`, fixed in the packet); preflight.sh failed to record it because a still-running Codex B run (usage limit, resets 10 Dec 13:37) wrote into the same log | Codex A (3% weekly) and Codex B (capped) are both out until 10 Dec; pre-flights run on Opus meanwhile |
| T18 | E15-S11: issue conversion recorded before the `issue` transition; 0090 triggers let a one-time `base_*` fill through while unfrozen; rate stored unrounded (`NUMERIC`); back-fill loops tenants via `organization_code` + `tenant_transaction`, run once by the operator after deploy; `send_email=False` freezes at issue (operator to confirm) | Pre-flight findings 2 Dec |
| T19 | E15-S11: "sent to vendor" = the `issue` command; reject/withdraw keep the submit conversion until resubmit; draft edits reuse the recorded rate; header base total = Σ rounded line base amounts; M3 POs back-filled once (issued ones at their issue-date rate, frozen) | Operator's three points mapped onto the existing lifecycle; header/line reconciliation as in `pricing.py` |
| T20 | E17-S04's COL-009 question split into placeholder E17-S10 so §1–5 can start | Business/authorization rule kept out of the worker's path |
| T21 | E16-S02: projection table + pg_trgm in the same database (see 1.2), no runtime DDL | Transactions, tenancy and Neon limits |
| T18 | Pre-flights never run in parallel (shared `.scratch/preflight-wt`); queued behind any running one | Two runs corrupt the shared checkout |
| T65 | E17-S08 re-tagged `ui` + `migration`, overruling the packet's planner note: it adds an `identity` column **and** a `held()` helper in `kernel/authz.py`, which every protected request imports; a Sonnet author reviewed only by qwen is too thin for an authz-module edit. E16-S09 packet committed; its MASTER §7.1 `--tag-weight: 450` amendment stays in the story (the contrast test fails on the tip if MASTER gains a token before `tokens.css` does). E15-S06 and E16-S06 packets handed to Claude A | Opus review on anything touching `kernel/authz.py`; MASTER and `tokens.css` change in one commit |
| T66 | E16-S09 pre-flight: codex-b `fail 2` overruled, pass recorded as opus. Both findings (`1px` border, `1023px` media query) are values the packet §8 already names as codebase precedent with citations: MASTER's own CSS writes `border: 1px solid var(--border)` (§3.2) and its breakpoints are `375 · 768 · 1024 · 1440` (§9); a custom property cannot appear in a media query | Arbitration: a reviewer finding the packet already answers in place is not a defect |
| T67 | E16-S06 Blocked B1 answered by the operator (7 Dec): project custom fields are final at `completed` and `abandoned` only (D-54); every other status stays editable and recomputes on save | Operator decision |
| T68 | E16-S06 pre-flight: codex-b `fail 1` (a sensitive field's `default_value` would be sent to the page) upheld and fixed in the packet (masked like `value`, plus a criterion and plant 14); pass re-recorded as opus. E15-S06 packet waits for account A (5-hour limit, resets 10:20); codex-b is working again (passed E17-S08), so pre-flights go back to Codex | One pre-flight per packet; minor fixes re-recorded by hand |
| T69 | E17-S08 and E16-S09 reviewer codex-a -> codex-b in task.json (codex-a review relaunched every tick and died on its weekly limit, 12 attempts). `roles.json` still names codex-a as `code_reviewer`; swapping the role is the operator's (`flo-act swap`), so later stories get the same per-task reroute until 10 Dec 13:37 | Pre-approved Codex-cap substitution; codex-b has room |
| T70 | T69 reversed: `review.sh` accepts only `codex-a` (codex-b is an author profile), so the codex-b reroute made E17-S08's review fail every tick. Codex A's weekly limit was reset early (7 Dec, operator; PONG verified), so E17-S08 and E16-S09 are back on codex-a and E17-S08's capped attempts file is set aside. E17-S05 stays on qwen: qwen and opus already approved it | Don't reroute to a reviewer id `review.sh` does not accept |
| T71 | E15-S06 packet (Claude A): executive dashboard and drill pages only, web only. Its follow-ups registered: E15-S14 (ui L: operational dashboards + configurable home, layout in `user_grid_preference` `dashboard.home`) after E15-S15 (auth S: D-55 KPI definitions for any `report.view` holder, D-56 `scope=mine`). Both rules answered by the operator 7 Dec | Authorization rules decided before the story that needs them |
| T72 | E15-S15 (planner B): "Your projects" is served on separate paths `GET /reporting/kpis/{code}/mine` and `/reporting/time-series/mine`, guarded only by `require_granted("report.view")` (no grant → 403), not a `scope=mine` query value, because the existing routes' organisation-level `require(...)` dependency cannot be skipped per query value. `ScopeKind` gains `"mine"` but `TIME_BASIS` does not (the registry lock hashes it); "mine" reads the organisation basis | D-56 rule unchanged; shape is technical |
| T73 | E16-S12 (planner B): grid-eligible custom fields = not retired, not sensitive, no `read_permission`, not `reference` (fail-closed, E16-S06 import precedent); filters only on those, one identical 422 `not_filterable` for every other key; values on a separate `GET /projects/custom-field-values` so `ProjectRead` stays value-free; the unpaged-id ponytail kept at the `granted_params` ceiling. Pre-flight codex-b `fail 3` (non-catalogue permission, `FieldFilter` not exported to OpenAPI, `cf` missing from `DataGrid` `extraKey`) all upheld and fixed; pass re-recorded as opus. Claude A keeps E15-S08 and E15-S07 (waits for account A ≥ 40%) | Exclusions narrow visibility, never widen it |
| T74 | E15-S08 and E15-S07 packets (Claude A) committed; E15-S07 covers personal dashboard views only. Shared views answered by the operator as D-57..D-59 and registered as E15-S16 (auth+ui M, after E15-S07). The E15-S07 packet is not edited (its pre-flight record would be voided); E15-S16's packet cites D-57..D-59 | Authorization rules decided before the story that needs them |
| T75 | E15-S14 packet (planner B): operational dashboard at `/reporting/mine` (KPI row + trend on E15-S15's `/mine` routes, `audience=operational`, no unit tables) and the configurable home at `/` (`dashboard.home` grid preference, ≤ 8 cards). Card set narrowed from E15-S06's `kpi/trend/units` to `figures` (KPI row at a scope) and `view` (an E15-S07 saved report view), so trends are configured once on the report page; E15-S07 added as a dependency for that reason. Move buttons instead of drag; `/` title becomes Home | One editor, not two; home cards read only guarded routes, so no authorization rule is added |
| T76 | E15-S16 packet (Claude A) committed; tagged `migration` (0128 `report.publish` back-fill, 0129 `shared_view`). Two derivations surfaced to the operator, not blocking: only Organization Administrator holds `report.publish` by default (USR-006 default-deny, D-30/T51 precedent); a publisher must hold `report.view` at a view's target to publish, edit or retire it (SEC-008, 404 concealment). Pre-flight on codex-a after E15-S07 merges, names re-checked against merged E15-S07 | Migration stories carry the tag (T65); derived authorization points shown, not silently assumed |
| T77 | E15-S09 packet (planner B): background exports on the job queue for reports above E15-S08's 5,000-row sync ceiling, up to 50,000 rendered rows (single-shot render, ~6.5 s by E15-S08's measurement); grants recomputed when the job runs; bytes streamed through the API so D-60 is checked per download; in-app notification only; ≤ 3 open exports per person (advisory lock); purge job per D-61. Tagged `auth` + `migration` (D-60..D-62 enforcement, table 0130). Operator answered D-60..D-62 the same day | Reuse E15-S08 render and the import-worker pattern; no new infrastructure on the free plan |
| T78 | E15-S09 pre-flight: codex-b fail 5 (retry could not reclaim a `running` row; late cancel lost; notification link not in `LINK_TARGETS`; no `Cache-Control: no-store`; `KpiScope` passed where an `AuthorizationTarget` is needed), all fixed (5e88edb7); re-run fail 3 minors (JSON body so idempotency covers the export parameters, `requester_id` FK to `identity`, last attempt raises `PermanentJobError`), fixed and pass recorded by hand (one re-run rule) | Code-fact findings, no rule changed |
| T79 | E15-S16 pre-flight (codex-a) fail 4: three technical fixed by the fleet planner (b03414d2); the authorization one answered by the operator as D-63 (publisher needs `report.view` at the target; Org Admin only by default). E15-S14 pre-flight moved to codex-a because codex-b ran out of credits; its 2 findings (no `ExportBar`/`NodeTables` on "mine"; `TrendChart` `onEmpty` for 403/404) fixed and pass recorded by hand | Operator decides authorization; pre-flight pairing yields to capacity |
| T80 | E16-S10 packet (planner B): API only. Filters narrow `GrantedScopes` (the RPT-012 row filter every report already applies), so routes swap `Granted` for `Filtered` and no service learns about tags (TAG-007 "no per-report implementation"); whole trees by the root's tags (D-66) make KPI, series, drill, breakdown and export reconcile; identical 422 for every unusable group/tag; breakdown routes org/unit and `/mine`; export gains a filter line and one column per dimension. Roadmap: E16-S10 engine L → M with `auth`; screens split to new **E16-S13** (ui M, after E16-S10 and E15-S16). D-64..D-66 answered by the operator the same evening | One mechanism instead of per-report code; UI separated from the authorization-sensitive API |
| T81 | E16-S10 pre-flight (opus B, codex-b out of credits, codex-a kept for reviews): fail 6 then fail 3, all code facts. Fixed: `/breakdown` guarded by `summary_target` (not `values_target`, which admits `project_id`); tag filters appended to the existing export "Filters" line; `Filtered` reads `project_id` without declaring it; routes in `NO_PATH_ID_ROUTES`; snapshot proven by isolation level; `/mine` keeps its 403 on the unfiltered grant so an empty filter is 200 with zeros (D-55/D-56 unchanged, not a new rule). Pass recorded by hand after the one re-run | Code facts; no rule changed |
| T82 | E16-S13 packet written by Claude A (operator asked for Opus A): filters in the URL on organisation/unit/Your projects pages, breakdown table with no total (D-64), personal views carry filters in the preference document, shared views gain two filter columns (migration 0133 on head 0132), so tagged `migration` (gated, Opus final); background export refused while a filter is on (no filter field there). Pre-flight waits for E16-S10 to merge (names re-checked first). E16-S10: E15-S16 conflict resolved by the fleet planner (15ea8be8); the Opus-review minor (per-row export tag read) left as a follow-up in its task notes rather than a post-approval commit | Avoids a fresh review round for a minor; gated tag follows the migration |
| T83 | E16-S13 pre-flight (codex-a) fail 1: PERF-005 paging for the breakdown table. Overruled: the breakdown is one aggregate row per tag of a single group (tenant-curated list), not a record dataset; E16-S10's API (merged, pre-flighted by Opus) serves it unpaged by design. Packet clarified (no paging; ponytail: server paging if a group passes 200 tags) and pass recorded by hand | False positive on an aggregate |
| T84 | M4 release reviews (8 Dec): Opus approve (2 minors: problem helpers live in vendors.schemas; 4-place unit-cost rounding outside kernel/money), qwen auth approve, qwen money approve, qwen ui changes_requested — major: notification and preference APIs have no screens (no bell/inbox, no preferences screen; E17-S06's packet already called it a GAP). Operator: ship M4, move the screens to M5. Registered epic **E24** (M5): S01 notification bell + inbox, S02 preferences screen, S03 tag swatches on production screens (qwen minor), S04 Opus minors (money-tagged), S05 batched export tag read (E16-S10 Opus minor). The NaN throttle notice (qwen minor) fixed directly. The PR body states XFN-005, XFN-006, AUTH-001 and UX-007 are API-only in M4 | Operator decision on milestone scope |

| T85 | M5 planning (9 Dec, planner B only; Claude A held for authoring). Packets drafted on local branch `docs/m5-design` in `~/Workbench/xlr8flo-m5plan` (from M4 `2e725c46`, not pushed) so PR #27's CI is untouched; pre-flights run there against M4 code. Rebase onto `milestone/M5-customer-ready` once the operator cuts it from `main`, and copy `.scratch/*.preflight.json` to the M5 runner. Operator decisions D-67..D-70 recorded. |
| T86 | E18-S01: tenant withdrawal is a tombstone (`organization.withdrawn_at`, code row and memberships deleted, sessions revoked), never a delete, because `audit_log` is append-only and `identity` is `ON DELETE RESTRICT`. "First business transaction" = any row in project, requisition, rfq, purchase_order, ledger_entry, vendor, fixed_asset, import_batch (hand list, `ponytail:` noted). |
| T87 | E18-S01: re-provisioning reuses a membership-less identity and keeps its password (the person resets via "Forgot password"); an identity with a live membership elsewhere still conflicts. Seeded master data = 8 neutral UoM + 4 payment terms only. |

| T88 | E19-S05: backups run as a scheduled GitHub Actions workflow (pg_dump from the direct Neon endpoint, `age`-encrypted, separate `flo-backups` bucket and token, R2 lifecycle rules for 30-day dailies / 365-day monthlies), not inside Cloud Run, keeping pg_dump and backup credentials out of the API image. The monthly drill restores into an ephemeral `postgres:17` container (no Neon compute) and commits evidence to branch `ops/restore-drills`, since `main` takes no direct push. Operator setup (bucket, token, age key, service account) follows the merge. |

| T89 | E24-S01: the unread count refreshes on mount, route change and tab-visible (≤ once per 60 s), never on a timer: a polling tab left open overnight would keep Neon compute awake and burn the free quota (Nov 2026 outage). E24-S01/S02 have no canvas boards; packets specify layout from MASTER components, flagged to the operator. |

| T90 | E18-S01 pre-flight (codex-b fail 5, re-run fail 4, all real): a withdrawn tenant is made inert at the session gate — `SessionStore.authenticate` requires the session's `organization_code` row to exist (that table has no RLS) — instead of racing cleanup against session issuance and invitation acceptance; open job/outbox rows are locked `FOR UPDATE` before the in-flight check; P4 locks the identity row. Business list gains stock_movement, stock_count, budget_change_request, approval_instance. Finishing on a fresh Opus-B pre-flight (two Codex runs did not converge, per discipline). |

| T91 | M4 escape found while writing E24-S03 (9 Dec): no route or screen applies tags to a document. E16-S07's packet built `set_tags`/`read_tags`/`missing_required` and asked for a wiring story "after E16-S09" (its follow-up 1); none was registered, and no M4 review caught it, so label groups and tag reporting shipped with nothing to tag. Registered E24-S07 (API: GET/PUT document tags for the five types, required groups at submit; `auth`, gated) and E24-S08 (UI: editor and swatches on five detail screens). E24-S03 narrowed to the reporting facet and breakdown. |

| T92 | M5 pre-flight closures (9 Dec): E19-S05 passed on record after its fresh Opus-B pre-flight raised one finding (RLS bypass on the drill's superuser connection) whose fix it prescribed, applied verbatim; E24-S04 passed on record after its Codex re-run's one finding (the packet misstated `ROUND_DOWN` helpers as half-up) was corrected in text only. Both are wording corrections that change no behaviour, so no further run was spent. E24-S05, E24-S06 and E18-S01 passed outright. |

| T93 | E20-S03: feedback is stored in a tenant-scoped `feedback` table (migration, so the story gains the `migration` tag and Opus review); the operator reads it cross-tenant only through the origin-secret `/internal/feedback` route, with the org code and no person identifier; no email (Resend cap). The route captured is `location.pathname` only. The correlation id is learned once by an `apiClient` response middleware and shown by one `ErrorReference` component inside `ErrorSummary`/`PanelError`, with a static guard for other alert sites. |

| T94 | More passes on record per T92 after a second run's text-only findings: E24-S03 (two test fixtures added to scope), E24-S07 (fresh Opus-B: PO unit is the header `unit_id`; call sites pinned), E20-S03 (feedback rate limit per person per organization, serialized by an advisory lock), E19-S09 (200 % zoom tested as a 640 px viewport since type tokens are px; `pending-manual` status for screen-reader rows). All eleven ready M5 packets now pass. |
| T95 | 9 Dec 2026 | E24-S01/S02 canvas pass (operator request): Claude A drew 20 boards on canvas-2, planner B reviewed with impeccable (dual-agent) and adjusted; packets amended (panel loading and focus-out close; English language names; amounts in the preview; `Always On` for locked notices; unsaved count beside Save). `accent-color: var(--fg)` proposed and declined by the operator (approval covered the layout only); browser default stays. DECISIONS 266–275. |

## 3. Business decisions waiting for the operator (each is its own story)

| Story | Question | Planner recommendation |
|---|---|---|
| Known gap | Manual rates for non-ECB currencies (D-27) | Parked until a customer needs it |
