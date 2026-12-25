# M7 planner decisions log (from 25 Dec 2026)

The operator is away and asked on 25 Dec 2026: "keep going with claude a, b and codex a, b - run autonomously, record decisions
undertaken, don't wait on me". Every decision taken without them is listed here with its reason, newest last, so it can be
reviewed or reversed. The operator's own decisions stay in `docs/claude-plan.md` §1 (D-74 to D-76 are theirs).

Not done under this grant: merging to `main`, changing production, creating accounts, secrets or cloud resources, spending money.

| # | Date | Decision | Why | How to undo |
|---|---|---|---|---|
| 1 | 25 Dec | Batch 1 is E30-S11, S12, S13, S16, S17 and S18, in the order S12, S18, S16, S11, S17, S13 as their pre-flights pass. | Agreed order of batches; the small or passed ones first. | Reorder |
| 2 | 25 Dec | The planner (Opus) writes batch 1. Codex reviews every story and a fresh Opus session every gated one. | These stories fix review findings, which the operator gave to the planner on 23 Dec, not to Sonnet. | Release a story to Sonnet |
| 3 | 25 Dec | M7 stays `unscheduled: true`. A story starts only when it carries `released: true` in the roadmap (small change to `flo facts`, with a test). | One story at a time, after its pre-flight passes. | Remove the key |
| 4 | 25 Dec | S11: a line split over RFQs is rounded on the running total, so its shares always add up to the line. | The packet said "the last share", but nothing defines a last RFQ. | Packet P5 |
| 5 | 25 Dec | S11: a **closed** order keeps today's reversal rule; only a cancelled one changes. | The operator was asked about cancelled orders only. | Extend D-74 |
| 6 | 25 Dec | S13: files on their way to storage are listed in one table until their record exists; a daily job removes leftovers after 24 hours. | One rule for four kinds of upload, instead of one fix each. | Packet P1 |
| 7 | 25 Dec | S13: the nightly backup job checks the total storage, backups included, and fails at 80%. The app is not told. | Telling the app would need a new credential or route. | Packet P4 |
| 8 | 25 Dec | S16 is stubbed in the browser tests; the two reset routes join the sign-up routes in the second-step allow-lists. | The browser tests have no API; a half-finished sign-in would block a reset. | Packet P2a |
| 9 | 25 Dec | S17: edits, submissions and decisions lock the approval first, then money, then the document. | Two orders existed, which can deadlock or let a decision miss an edit. | Packet P4 |
| 10 | 25 Dec | S17: earlier editors of documents already in approval are not reconstructed; their creator is excluded. | The history needed is archived after a while and would be a guess. | Packet P6 |
| 11 | 25 Dec | S18: the refusal tells people to contact Support. | Roles have no screen yet. | Packet P5 |
| 12 | 25 Dec | Roadmap kinds of S11, S12 and S17 corrected to `ledger` and `engine`. | `money` and `workflow` are not kinds any agent may author, so the stories could not start. | None needed |
| 13 | 25 Dec | Work goes past batch 1: the operator asked to "get as many done as possible" and to keep one draft PR for M7. New features go to Sonnet through the fleet; fixes from reviews stay with the planner. | Both Claude accounts are free, and Sonnet is the standing author for new features. | Remove `released` |
| 14 | 25 Dec | Released first: S06, S04 and S05. S01 follows when a slot frees; S02 waits for S11. | Four stories at most run at once (operator, 3 Dec), and mine count. S06 unlocks Google sign-in and trials. S02 changes the same amendment code as S11. | Remove `released` |
| 15 | 25 Dec | S12: "open RFQs" counts requests that are out and not yet awarded or cancelled (published, closed, under evaluation). Drafts do not count. | A suspended vendor could still win one of these; a draft has invited nobody. | `open_rfqs_for_vendor` |
| 16 | 25 Dec | S12: the counts are taken when the change is requested and stay with it. Changes already waiting show "Not available". | The packet stores them with the evidence; nobody counted them before. | Packet P3 |
| 17 | 25 Dec | S12: the request dialog on the vendor page also prints a fixed 0 for both counts. Left as a follow-up. | It is outside the approver's screen this story covers. | Follow-up |
| 18 | 25 Dec | S13: an export lists a removed person with the email the organization recorded when it removed them, never their current profile. | The current profile belongs to them and their other organizations. | Packet P13 |
| 19 | 25 Dec | S13: sent sign-up emails are kept as one number per month after the request is deleted. | Keeps the monthly total right without keeping a person's data. | Packet P12 |
| 20 | 25 Dec | S13: an unfinished upload is protected by the 24-hour wait alone. | Nothing in the system may run longer than an hour. | Packet P1 |
| 21 | 25 Dec | S17: people who changed a document, and the lock on its approval, are kept per kind of document; a requisition and a Project Request count as one kind. | Two different documents could in theory share an id, and one requisition can be either type. | Packet P2, P4 |
| 22 | 25 Dec | S17: a project's creator is excluded as well as its latest submitter. | Today only the submitter is, which misses D-76 when someone else submits. | Packet P2 |
| 23 | 25 Dec | S16: a password reset stores no copy of its answer. | A reset is personal and must not be saved under an organization. | Packet P2c |
| 24 | 25 Dec | S11 waits until a story merges. Five are in flight (S04, S05, S06 with Sonnet; S12, S18 with the planner), one over the limit of four. | The planner's claims went one over the operator's limit of 3 Dec; it is not taken further. | None needed |
| 25 | 25 Dec | The local check runs a story's test files four at a time, each on its own database. Every file still runs. | One serial run took 3.5 hours (S12). | Revert `d69de829` |
| 26 | 25 Dec | S04: a person who also belongs to a withdrawn organization under a legal hold keeps their details when another organization is deleted. One in a withdrawn organization without a hold does not wait for its retention period. | The hold is a legal duty (D-70); a withdrawn organization has no business records. | `_identities` in `org/deletion.py` |
| 27 | 25 Dec | S11: opening an abandoned Project Request's project now shows its own figures, as any abandoned project does. The drill-down and the breakdown by label leave abandoned projects out like the main totals. | The packet's rule (P7) covers every abandoned project; one rule for all screens keeps their totals equal. | Bring back the seed filter in `aggregate_balance` |
| 28 | 25 Dec | When Opus stands in for Codex on an ungated story, the launch script records it as that story's reviewer. | S05 was approved, but the fleet kept waiting for Codex and reviewed it six times. | Revert `0d119450` |
| 29 | 25 Dec | S11: an abandoned currency line whose four amounts are all zero is not shown. | Every cancelled requisition abandons an empty sub-project, so the page would fill with zero lines. | Remove the filter in `budget_summary` |
| 30 | 25 Dec | S08: signing in with Google is never used as a later proof of identity. A person without a password sets up two-step verification within 10 minutes of signing in; after that they sign in again, with our own second step. An unknown Google account creates nothing until the trial story. | Google offers no way to force a fresh sign-in, so an unlocked computer would have passed the check. | Change P7 in `design/E30-S08.md` |
| 31 | 25 Dec | S17: phases, milestones and a code substituted after approval count as changing a document. Tags and labels do not, and neither does a code the approver replaces while approving. Opening or deleting an amendment records nobody; writing or submitting it does. | Only changes to what is being approved should cost someone the right to approve it. | Add or remove the `record_contributor` call in that command |
| 32 | 25 Dec | S17: before submitting, the check counts the person looking as the submitter when they may submit. | Otherwise it said "ready" and the submission was then refused, because the only approver was the submitter. | Drop `submitter_id` in `routing_check` |
| 33 | 25 Dec | S16: reset requests and resets are never stored for replay, and also answer a browser that is halfway through sign-in. | The reply belongs to a person, not an organization, and a half-finished session is exactly when a password is forgotten. | Remove the two paths from the lists |
| 34 | 25 Dec | S08: the emails about connecting or disconnecting Google are sent for up to 7 days. | Long enough to outlast a mail outage; a late notice is still useful. | Change P9 in `design/E30-S08.md` |
| 35 | 25 Dec | Local story checks use a throwaway test database when one is running. | The shared one waits 30 to 45 seconds for the disk on every test, so a check took an hour. Hosted CI is unchanged. | Revert `6bd134bc` |
