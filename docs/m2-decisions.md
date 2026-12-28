# M2 decisions

Decisions the M2 packets build on. **Operator decisions** were answered by the operator on
10 Oct 2026 and close the matching open decision in `docs/requirements.md` §14. **Defaults to
confirm** were filled in by Opus where an answer left a value open; each is conservative and
named in the packet that uses it. Reverse one by editing the packet before its story starts.

## Operator decisions (10 Oct 2026)

| ID | Decision | Closes | Packets |
|---|---|---|---|
| D-M2-1 | **Rejection: the approver chooses on every reject**, between *return to Draft* (the requester may amend and resubmit; **the reservation is released**) and *reject permanently* (terminal `rejected`; the reservation is released). No workflow-level policy restricts the choice. **"Return for changes" (APR-013) is a separate action that keeps the reservation while the requester amends**; resubmit adjusts it under the lock (D-M2-15). | §14 #9 | E10-S06, E09-S05, E09-S07 |
| D-M2-2 | **Approval-group membership is live**: who may decide is evaluated when the decision is made, not when the task was created. | §14 #10 | E10-S04, E10-S05, E10-S06 |
| D-M2-3 | **Approval depth is configurable per organization between 1 and 50.** | §14 #11 | E10-S03 |
| D-M2-4 | **Conditions may route on amount in M2** (APR-005). The named "threshold band" administration feature stays Phase 2 (APR-010). Together with canvas `DECISIONS.md` 83 (accepted 9 Oct: "workflow conditions use the estimate only; department and risk wait for Phase 2"): the condition **engine** is generic (APR-005), but in M2 the requisition field catalogue exposes only `amount`, so a builder can only route on the estimate. Phase 2 widens the catalogue; the engine does not change. | §14 #19 | E10-S02, E10-S03, E10-S11 |
| D-M2-5 | **Superseded 14 Oct 2026 by D-M2-16, D-M2-18, D-M2-22.** **A standalone requisition's approval creates a new top-level project and allocates the approved amount to it as new budget**, then reserves it (REQ-004). An approver may instead assign an existing project, which then funds it like a project-linked requisition. Approval can therefore create budget; the final approver of a standalone requisition must hold `budget.allocate` on its BU/OU. | — | E09-S04, E09-S06 |
| D-M2-6 | **Requisition expiry is a per-organization setting, unset by default** (`requisition.expiry_days`, never expires). When set, an approved requisition with no RFQ started within that many days of approval expires and releases its reservation exactly once (REQ-013). | — | E09-S05, E09-S07 |
| D-M2-7 | **A requisition's currency is always its project's currency, which is the organization's base currency.** It is derived, never entered. Only supplier prices (RFQ bids and stored RFQ history, M3) may be in another currency. | §14 #8 (in part) | E09-S01, E09-S04, E09-S06 |
| D-M2-8 | **Attachments that pass allow-list, magic-byte and size checks are marked `basic_checks_passed` and are downloadable by authorized users; they are never shared externally** until full scanning exists (E19-S04, D-14). | — | E09-S10 |

## Operator decisions (14 Oct 2026) — budget governance

Recorded from the operator's answers to E09-S13's open points. Full text and the user guide: `design/E09-S13.md`.

| # | Decision | Story |
|---|---|---|
| D-M2-16 | No organisation pool: budget lives in pre-approved projects. The organisation-pool workflow is a future item (M7, E30-S01). | — |
| D-M2-17 | Regular requisitions select an existing main project; requisition-generated sub-projects cannot be selected (REQ-003). | built |
| D-M2-18 | Standalone requisitions are **Project Requests**: own document type and workflow, own UI name, created only with `project_request.create`; everyone else picks a budget source. | E09-S15 |
| D-M2-19 | An approved requisition's sub-project draws from its main project: main-to-sub transfer and the reservation on the sub-project, one transaction. | E09-S16 |
| D-M2-20 | Direct project creation (button, Excel) is role-gated, needs one or more sponsors, may be standalone or a child, goes through the project approval workflow, and posts on the project and its main project. | E22-S01 |
| D-M2-21 | With no published workflow, Project Requests, project creation with budget, and budget transfers, adjustments and allocations are refused. | E09-S17 |
| D-M2-22 | A Project Request's project exists only after full approval. Cancelled later: standalone project abandoned and kept out of budget totals (Abandoned group); sub-project abandoned with funds returned to the main project. | E09-S15, E09-S16 |
| D-M2-23 | Code, account and project changes by amendment are blocked; budget moves go through transfer and adjustment requests. Release-and-re-reserve is M7 (E30-S02). **26 Dec 2026 (E30-S02):** codes can now change by amendment (always through approval) and by substitution; the live remainder is released and reserved again under the new codes. Project changes stay blocked. | E09-S18 |
| D-M2-24 | Project Request creation is role-gated (Organization Administrator and Project Manager by default). | E09-S13 |
| D-M2-25 | Expired codes: the current approver substitutes to approve, or rejects without substituting; after approval, M3 sourcing and purchasing documents are blocked until a Project Manager substitutes; flagged wherever the project appears. | E09-S18 |
| D-M2-26 | A purchase order draws only against its immediate project (the sub-project). | M3 E13 |
| D-M2-27 | Every document can be soft-deleted while draft; a Bin view is M7 (E30-S03). | E22-S02 |
| D-M2-28 | One audit helper instead of twelve, behaviour-preserving. | E22-S03 |

## Defaults to confirm (Opus, 10 Oct 2026)

| ID | Default | Why | Packets |
|---|---|---|---|
| D-M2-9 | **Live-membership rule (APR-018 requires it written down):** an `all` step completes when every *current* member has approved — a member removed before completing no longer counts, a member added before completion must also approve; an `any` step completes on the first approval by a current member; a `quorum(n)` step counts approvals from current members only, and an approval by someone who has since left the group no longer counts. Every decision records the group's membership at that moment. | D-M2-2 chose live membership; this is the consistent rule it needs | E10-S05, E10-S06 |
| D-M2-10 | **Default approval depth 10** (D-M2-3 gave the range, not the default). | Generous for capital chains, blocks runaway definitions | E10-S03 |
| D-M2-11 | **Workflows apply per document type at organization scope, with an optional BU/OU override** (the nearest scope wins, as D-M1-1 does for settings). No document type has a workflow until one is published; with none, the document's own "no approval applies" rule holds (PROJ-002: a project activates automatically). | Mirrors settings precedence | E10-S01, E10-S13 |
| D-M2-12 | **A requisition-generated sub-project is created under the requisition's project, at depth + 1**; submission (REQ-011) blocks a requisition whose project is already at the 5-level limit (E06-S02), so approval can never fail on depth. | Approval must not fail after the money is checked | E09-S04, E09-S06 |
| D-M2-13 | **Material fields of a requisition** (APR-015) are the operator-accepted fixed list from canvas `DECISIONS.md` 79 (9 Oct 2026): **amount (the estimate), project, ledger account, catalogue item, line count**. Not configurable per workflow; the builder has no setting for it. A change to any of them after approval requires resubmission; anything else is a non-material edit. | Operator decision, transcribed (it replaced an Opus default) | E09-S08, E10-S07 |
| D-M2-14 | **Delegation periods are instants** (`starts_at`, `ends_at`), converted by the browser from the user's chosen dates to the start of the first day and the end of the last day in the browser's time zone. Organizations have no time zone until user preferences (E17-S06). | The page spec says "inclusive, in the organization's time zone", which does not exist yet | E10-S08, E10-S10 |
| D-M2-15 | **Reserve at submit (operator, 10 Oct 2026, confirmed directly).** A **project-linked** requisition reserves its estimate **when it is submitted**: submit locks the project's funding row, validates (REQ-011's funds check is therefore authoritative, under the lock), reserves and starts the approval instance in one transaction. Approval keeps that reservation and generates the sub-project. REQ-002 is read as "approval confirms the reservation made at submit and generates the sub-project". Withdraw from pending, reject (either mode) and cancel release it exactly once; "return for changes" keeps it; resubmit releases the round's remainder and reserves the new total under the same lock. Two concurrent submissions against funds for one: exactly one succeeds (ACC-001). **A standalone requisition still reserves only at approval** (D-M2-5). Recorded as D-21 in `docs/claude-plan.md` §1. | Operator decision (it replaced the reserve-at-approval reading) | E09-S04, E09-S05, E09-S06, E09-S07, E09-S08, E10-S10, E10-S11 |
| D-M2-16 | **People are shown by email in M2** (convention Q). The `identity` table has no name column; `invitation.full_name` is captured at acceptance but never copied to the identity. Approver pickers, requesters, "on behalf of", decision trails and explanations show the email, and search filters match an email prefix. Storing a profile name (and copying the invitation's) is an operator follow-up. **Amended 21 Oct 2026 (canvas DECISIONS 232): people are shown by display name with the email secondary; E22-S07 (storage), E22-S09 (UI).** | Pre-flight finding (E10-S04): the packets assumed a `full_name` that does not exist | E10-S04, E10-S08, E10-S09, E10-S10, E09-S09, E09-S11, E09-S12 |

## Canvas decisions this pass transcribes or overrides

The design canvas (`design-system/canvas/DECISIONS.md`) records operator-accepted decisions from
9 Oct 2026. Where one bears on M2 behaviour it binds the packets (78 withdraw until sourcing starts,
79 material-change list, 80 revoking a delegation returns undecided tasks to the owner, 81 no
re-delegation, 82 duplicate approval only per step with an explicit tick, 83 estimate-only
conditions). Where a page spec or board disagrees with a **later** operator decision or with a
requirement, the later decision wins and the board is stale (AGENTS.md, "Authority for UI values"),
recorded as a `notes.followup` in the story that meets it:

- **Membership:** `approval-inbox.md` §2.4 and `approval-workflow-builder.md` §3 say *snapshot*; D-M2-2 (10 Oct) says *live*.
- **Depth:** `approval-workflow-builder.md` §4 says a fixed 25; D-M2-3 says 1..50, default 10.
- **API paths** in the page specs (`/approval-workflows/{id}/publish`, `/approvals/tasks/{id}/decision`) are illustrative; the packets' routes are authoritative.
- **Reservation timing — resolved by the operator (D-M2-15):** the boards that show a reservation at submission (`requisition-create.md`, `requisitions.md`, the inbox withdraw dialog, the builder Start node) are **current**, not stale.

## Follow-ups raised by these decisions

**Operator items raised by the E09 packets** (each also sits in its packet's `notes.followup`):

- **E09-S06, who may assign a standalone request to an existing project** (REQ-004, "an authorized approver"): the packet reads it as the final approver holding `requisition.approve` on the **assigned project's** scope. Confirm or correct.
- **MASTER §2.3's requisition status map lacks `rejected`, `withdrawn` and `expired`.** E09-S11 maps rejected and expired to the danger tone and withdrawn to neutral, pending a MASTER amendment.
- ~~M1 gap: no baseline role holds `project.read` or `master.read`~~ **Closed 21 Oct 2026 (canvas DECISIONS 217): every baseline role reads projects and master data in its scope; E22-S06, migration 0066.** (E09-S03 still serves the requisition form's options through its own lookups endpoint.)
- **No UI story owns the resubmit diff and amendment screens** (canvas boards `RequisitionResubmit*`, `design-system/canvas/STORY-NOTES.md` §3 item 3). E09-S08 is engine-only; E09-S11 ships the returned banner, Edit and Resubmit, and the withdraw dialog. A new UI story is needed before M2's exit.
- **Autosave:** E09-S11 keeps the explicit Save draft button as drawn, with UX-003 guarding navigation; there is no autosave.

- **D-M2-7 versus M1:** `ProjectCreate.currency` (E06-S01) accepts any currency, so a project can exist in a currency other than the organization's base currency. D-M2-7 says projects carry the organization currency. M2 does not change M1: a requisition simply takes its project's currency. The operator should decide whether project creation should be restricted to the base currency; that is a separate story.
- **D-M2-5 versus canvas `DECISIONS.md` 99 (operator: "an allocation draws on the organization's available budget; there is no separate unallocated pool"):** a standalone requisition's approval allocates its amount to a new top-level project through `budget.service.allocate` in Direct mode, which today has no organization-pool check, so it creates budget. Either 99 needs an organization-level budget pool that Direct allocations draw from (a new story), or D-M2-5 stands as an explicit exception. **Operator to decide**; E09-S06 records it in `notes.followup` and implements D-M2-5 as written meanwhile. **Operator, 13 Oct 2026:** D-M2-5 stands as an explicit exception for now. The operator will write the requirements for standalone funding, and for who may assign a standalone request to an existing project, after reviewing the budget spine; both land as E09-S13 before the M2 PR. E09-S13 also re-checks `department_code` and `ledger_account_code` at final approval (E09-S06 copies them from submit unchecked, so a code retired in between reaches the generated project), because the same codes flow on to the resulting purchase orders.
