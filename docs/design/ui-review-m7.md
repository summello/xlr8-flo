# UI and UX review, M7 (E30-S07)

Reviewed 27 Dec 2026 against `design-system/MASTER.md`, with the `impeccable` (audit, critique; Operate mode, Persuade for sign-in, Read for the legal pages), `design-taste-frontend` 2.6, `taste-copywriting` and `review-animations` skills.

## How it was measured

1. `apps/web/playwright.review.config.ts` runs every browser suite. After each test it measures the screen the test ended on, then opens that address again over the same stubs as loading, empty, failed, partly failed and read-only (`tests/review/capture.ts`). Each state is measured in light and dark at 375, 768, 1024 and 1440 px: page overflow, axe, touch targets under 44 px below 1024 px, and a screenshot. `tests/review/visits.spec.ts` opens the two screens no suite ends on.
2. The result of every cell is in `ui-review-m7.matrix.json`, written by `tests/review/matrix.mjs`. A state a screen cannot have carries its reason there. `review-coverage.test.ts` fails when a screen, state, theme, width or reason is missing, when any cell has an axe violation or overflow, or when a screen with a small target is not listed here.
3. Screenshots are not in git. Every state was looked at in light at 1440 px and dark at 375 px, and every normal state at all four widths in both themes. The other cells were measured, not looked at one by one.
4. Performance was judged from code, not profiled per screen, so it is 3 wherever a screen loads data. Scores are one reviewer's judgement. Audit order: accessibility, performance, theming, responsive, integrity.
5. Scores are after the fixes in this story.
6. `look.mjs` was not run.

## Screens

| Route | States measured | Audit /20 | Critique | Open findings | Verdict |
|---|---|---|---|---|---|
| `/` | normal, loading, empty, error, partial, read-only, 2 dialogs | 18/20 (4 3 4 3 4) | 31/40 | P2: R20; P3: O5 | Pass |
| `/organization` | normal, 1 dialog | 18/20 (4 4 4 3 3) | 29/40 | P2: placeholder screen (R13) | Pass |
| `/administration` | normal | 20/20 (4 4 4 4 4) | 32/40 | none | Pass |
| `/operator/graduation` | normal, loading, error | 18/20 (4 3 4 3 4) | 30/40 | P2: R20 | Pass |
| `/admin/approval-workflows` | normal, loading, empty, error, read-only, 2 dialogs | 17/20 (4 3 4 3 3) | 29/40 | P2: R11, R23 | Pass |
| `/admin/vendor-questionnaires` | normal, loading, error, read-only | 17/20 (4 3 4 3 3) | 31/40 | P2: R23 | Pass |
| `/admin/sending-domain` | normal, loading, empty, error, partial, read-only | 17/20 (4 3 4 3 3) | 31/40 | P3: O5 | Pass |
| `/projects` | normal, loading, empty, error, partial, read-only, 1 dialog | 16/20 (3 3 4 3 3) | 27/40 | none | Pass |
| `/projects/new` | normal, loading, empty, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | P3: O5 | Pass |
| `/budget` | normal, loading, empty, error, partial, read-only, 2 dialogs | 18/20 (4 3 4 4 3) | 31/40 | P2: R9, R18 | Pass |
| `/reporting` | normal, loading, empty, error, partial, read-only, 1 dialog | 16/20 (3 3 4 3 3) | 30/40 | P2: R10, R23 | Pass |
| `/reporting/mine` | normal, loading, empty, error, partial, read-only | 16/20 (3 3 4 3 3) | 30/40 | P2: R10 | Pass |
| `/reporting/exports` | normal, loading, error, read-only | 16/20 (3 3 4 3 3) | 30/40 | P2: R10 | Pass |
| `/requisitions` | normal, loading, empty, error, partial, read-only | 16/20 (3 3 4 3 3) | 28/40 | P2: R5, R6 | Pass |
| `/requisitions/new` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 33/40 | P3: O5 | Pass |
| `/approvals` | normal, loading, empty, error, read-only, 11 dialogs | 18/20 (4 3 4 3 4) | 32/40 | P2: R7, R26 | Pass |
| `/approvals/availability` | normal, loading, empty, error, partial, read-only, 1 dialog | 18/20 (4 3 4 3 4) | 32/40 | none | Pass |
| `/vendors` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 32/40 | none | Pass |
| `/vendors/new` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 32/40 | P3: R29 | Pass |
| `/sourcing` | normal, loading, empty, error, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R5 | Pass |
| `/sourcing/rfqs` | normal, loading, empty, error, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R5 | Pass |
| `/sourcing/rfqs/new` | normal, loading, empty, error, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R14 | Pass |
| `/purchase-orders` | normal, loading, empty, error, read-only | 16/20 (3 3 4 3 3) | 27/40 | none | Pass |
| `/purchase-orders/new` | normal, loading, error, read-only | 17/20 (4 3 4 3 3) | 30/40 | none | Pass |
| `/assets` | normal, 2 dialogs | 18/20 (4 4 4 3 3) | 29/40 | P2: placeholder screen (R13) | Pass |
| `/search` | normal, loading, empty, error, read-only, 1 dialog | 18/20 (4 3 4 3 4) | 31/40 | P3: O5 | Pass |
| `/notifications` | normal, loading, empty, error, read-only | 18/20 (4 3 4 3 4) | 31/40 | P2: R17 | Pass |
| `/bin` | normal, loading, empty, error, read-only | 18/20 (4 3 4 3 4) | 31/40 | P2: R17, R28 | Pass |
| `/settings/preferences` | normal, loading, empty, error, partial, read-only, 1 dialog | 15/20 (3 3 4 3 2) | 25/40 | none | Pass |
| `/settings/data-export` | normal, loading, empty, error, read-only | 18/20 (4 3 4 3 4) | 31/40 | P2: R21 | Pass |
| `/settings/ai-assistants` | normal, loading, empty, error, read-only | 18/20 (4 3 4 3 4) | 31/40 | P2: R20, R21 | Pass |
| `/help/keyboard` | normal | 18/20 (4 4 4 3 3) | 29/40 | P2: placeholder screen (R13) | Pass |
| `/views/archive` | normal | 18/20 (4 4 4 3 3) | 29/40 | P2: placeholder screen (R13) | Pass |
| `/forgot-password` | normal | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/reset` | normal | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/sign-up` | normal, loading, error, partial | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/sign-up/verify` | normal | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/sign-up/company` | normal, loading, error, partial | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/verify` | normal, loading, error | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/invite` | normal, loading, error | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/sign-in` | normal, error, partial | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/sign-in/mfa` | normal, error | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/sign-in/mfa/enroll` | normal, loading, error, partial | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/sign-in/organization` | normal, loading, empty, error, partial | 19/20 (4 3 4 4 4) | 34/36 | none | Pass |
| `/terms` | normal | 20/20 (4 4 4 4 4) | 27/32 | none | Pass |
| `/privacy` | normal | 20/20 (4 4 4 4 4) | 27/32 | none | Pass |
| `/subprocessors` | normal | 20/20 (4 4 4 4 4) | 27/32 | none | Pass |
| `/status` | normal, loading, error | 20/20 (4 4 4 4 4) | 27/32 | none | Pass |
| `/connect-assistant` | normal, loading, error, partial | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/invite/:token` | see `/invite` | 19/20 (4 3 4 4 4) | 33/36 | none | Pass |
| `/admin/approval-workflows/:id` | normal, loading, empty, error, partial, read-only, 2 dialogs | 16/20 (3 3 4 3 3) | 29/40 | P2: R11 | Pass |
| `/projects/:id` | normal, loading, empty, error, partial, read-only, 2 dialogs | 17/20 (4 3 4 3 3) | 30/40 | P2: R9, R18 | Pass |
| `/projects/:id/dashboard` | normal, loading, empty, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R9, R18, R19 | Pass |
| `/requisitions/:id` | normal, loading, empty, error, partial, read-only, 5 dialogs | 18/20 (4 3 4 3 4) | 33/40 | P2: R28 | Pass |
| `/requisitions/:id/edit` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 33/40 | P3: O5 | Pass |
| `/requisitions/:id/resubmit` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 33/40 | P3: O5 | Pass |
| `/requisitions/:id/amend` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 33/40 | none | Pass |
| `/requisitions/:id/amend/review` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 33/40 | P3: O5 | Pass |
| `/vendors/:id` | normal, loading, empty, error, partial, read-only, 9 dialogs | 18/20 (4 3 4 3 4) | 32/40 | P2: R28 | Pass |
| `/vendors/:id/edit` | normal, loading, empty, error, partial, read-only | 18/20 (4 3 4 3 4) | 32/40 | none | Pass |
| `/purchase-orders/:id` | normal, loading, empty, error, partial, read-only, 8 dialogs | 17/20 (4 3 4 3 3) | 30/40 | none | Pass |
| `/purchase-orders/:id/issue` | normal, loading, empty, error, partial, read-only, 1 dialog | 17/20 (4 3 4 3 3) | 30/40 | none | Pass |
| `/purchase-orders/:id/vendor-copy` | normal, loading, error, read-only | 15/20 (3 3 4 2 3) | 27/40 | none | Pass |
| `/purchase-orders/:id/changes/:number` | normal, loading, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R25 | Pass |
| `/purchase-orders/:id/edit` | normal, loading, empty, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | none | Pass |
| `/sourcing/rfqs/:id` | normal, loading, empty, error, partial, read-only, 6 dialogs | 17/20 (4 3 4 3 3) | 30/40 | P2: R14, R28 | Pass |
| `/sourcing/rfqs/:id/comparison` | normal, loading, empty, error, partial, read-only, 1 dialog | 17/20 (4 3 4 3 3) | 30/40 | P2: R15 | Pass |
| `/sourcing/rfqs/:id/award` | normal, loading, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R14 | Pass |
| `/sourcing/rfqs/:id/evaluation` | normal, loading, error, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R14 | Pass |
| `/sourcing/rfqs/:id/edit` | normal, loading, empty, error, partial, read-only, 1 dialog | 17/20 (4 3 4 3 3) | 30/40 | P2: R14 | Pass |
| `/sourcing/rfqs/:id/amend` | normal, loading, empty, error, partial, read-only | 17/20 (4 3 4 3 3) | 30/40 | P2: R14 | Pass |
| `/reporting/units/:id` | normal, loading, empty, error, partial, read-only | 16/20 (3 3 4 3 3) | 30/40 | P2: R10, R23 | Pass |
| `/reporting/projects/:id` | normal, loading, empty, error, partial, read-only | 16/20 (3 3 4 3 3) | 30/40 | P2: R10, R23 | Pass |
| `/admin/users/:user` | normal, loading, empty, error, partial, read-only | 16/20 (3 3 4 3 3) | 29/40 | P2: R8 | Pass |

Totals: no open P0; no open P1 in shared components; the four page-specific P1 (R1 to R4) were fixed in E30-S20.

## Dialogs and side sheets

Dialogs captured open in the sweep, by title: Abandoned; Bolt Supply; Cancel PO-0007; Change Order 2 Submitted; Change Recipient; Close PO-0007; Command menu; Edit Tags; Enable Here; Navigation; New Workflow; Press brake 1; Press brake 2; Publish RFQ; Publish Version 1?; Record Bid · Acme Tooling; Reduce PO-0007; Retire shared view?; Revoke this delegation?; Route Preview; Scorecard; Send Feedback; Substitute codes; Version History; Welcome to XLR8 FLO; Withdraw requisition?. Every file below was read; those not in that list have their open state asserted by their own specs, not looked at here. S3 and S4 apply to them from the shared stylesheets. No file-specific finding is open.

| File |
|---|
| `components/admin/email/RemoveSuppressionDialog.tsx` |
| `components/approvals/DecisionPanel.tsx` |
| `components/codes/SubstituteCodes.tsx` |
| `components/command/CommandMenu.tsx` |
| `components/drafts/DeleteDraftDialog.tsx` |
| `components/help/HelpTip.tsx` |
| `components/onboarding/Tour.tsx` |
| `components/projects/Preview.tsx` |
| `components/projects/Transitions.tsx` |
| `components/purchasing/dialogs/CancelOrReduce.tsx` |
| `components/purchasing/dialogs/ClosePo.tsx` |
| `components/purchasing/issue/IssueDialog.tsx` |
| `components/purchasing/transmissions/ChangeRecipient.tsx` |
| `components/purchasing/transmissions/TransmissionSheet.tsx` |
| `components/purchasing/vendor-copy/VendorCopySheet.tsx` |
| `components/reporting/RetireSharedView.tsx` |
| `components/requisitions/WithdrawDialog.tsx` |
| `components/requisitions/changes/AmendEditor.tsx` |
| `components/shell/Sidebar.tsx` |
| `components/sourcing/ChangeContactDialog.tsx` |
| `components/sourcing/ExtendDeadlineDialog.tsx` |
| `components/sourcing/ReasonDialog.tsx` |
| `components/sourcing/bids/BidSheet.tsx` |
| `components/sourcing/comparison/VendorSheet.tsx` |
| `components/sourcing/editor/PublishDialog.tsx` |
| `components/tags/TagEditSheet.tsx` |
| `components/ui/StepUp.tsx` |
| `components/vendors/DocumentSheet.tsx` |
| `components/vendors/dialogs/VendorDialog.tsx` |
| `components/vendors/performance/ScorecardSheet.tsx` |
| `components/vendors/questionnaire/PublishDialog.tsx` |
| `components/workflows/history/History.tsx` |
| `components/workflows/history/Sheet.tsx` |
| `components/workflows/preview/Preview.tsx` |
| `features/assistants/AssistantsCard.tsx` |
| `features/auth/SignInMethods.tsx` |
| `features/support/FeedbackDialog.tsx` |
| `routes/admin/approval-workflows/[id].tsx` |
| `routes/admin/approval-workflows/list.tsx` |
| `routes/approvals/availability.tsx` |
| `routes/settings/ai-assistants.tsx` |

## Fixed here (shared code), and in E30-S20

| Id | Severity | Finding | Where | Before | After |
|---|---|---|---|---|---|
| S1 | P0 | Administration was a blank page, so approval workflows, questionnaires and the sending domain had no way in from the navigation. | `routes/__root.tsx`, `components/shell/Unbuilt.tsx` | Heading over nothing | Five links with what each does |
| S2 | P1 | Other shell addresses (Organization, Keyboard help, Archive view) were also blank. | same | Blank | One sentence saying what is there |
| S3 | P2 | The style reset removed heading size, so dialog titles and the not-found heading read as body text. | `styles/base.css` | Body text | Heading token sizes |
| S4 | P2 | A dialog's close button covered its words at 375 px. | `styles/grid.css` | Overlap | Title and first paragraph stop short of it |
| S5 | P1 | The search button had no accessible name below 768 px (WCAG 4.1.2). | `components/shell/Header.tsx` | Unnamed button | Named |
| S6 | P1 | Page styles boxed every grid sort button and turned each resize handle into an empty button. | `styles/grid.css` | Stray boxes between headings | Bare header |
| S7 | P1 | Projects with custom columns scrolled the whole page sideways (653 px at 1440). | `styles/grid.css` | Page scrolls | Only the grid scrolls |
| S8 | P2 | Sort buttons, column menu commands and icon buttons were under 44 px below 1024 px. | `styles/grid.css`, `styles/base.css` | 32 px | 44 px |
| S9 | P2 | An unknown address was headed "Home". | `routes/__root.tsx` | Home | Page Not Found |
| S10 | P2 | A command list with nothing to offer was an empty listbox (WCAG 4.1.2). | `components/command/CommandMenu.tsx` | axe violation | A listbox only while it has options |
| S11 | P2 | A non-JSON error response showed the parser's message in a grid. | `components/grid/DataGrid.tsx` | "Unexpected token '<' ..." | Plain failure sentence |
| S12 | P2 | The product mark went to Projects, not Home. | `components/shell/Sidebar.tsx` | `/projects` | `/` |
| S14 | P1 | At 375 px a wide table pushed the whole page sideways on RFQ award (117 px) and PO change order (25 px). | `styles/base.css`, `components/sourcing/award/Checks.tsx` | Page scrolls | The card scrolls and takes keyboard focus |
| S15 | P1 | The header trail named a business unit, a parent project and a plant that no customer has. | `routes/__root.tsx` | "Infrastructure BU", "North plant renewal", "Cooling system upgrade" | The organization and the real records only |
| S16 | P2 | The business unit in a project's trail led to a page that does not exist. | `routes/__root.tsx` | `/organization/<unit>` | Budget, on that unit |
| S17 | P1 | The Bid Comparison header covered the first line's bids at every width. | `styles/comparison.css` | Hidden prices | Header sticks only where the table fits |
| S18 | P2 | Comparison tables could not be scrolled by keyboard. | `components/sourcing/comparison/` | Pointer only | Named regions that take focus |
| S19 | P2 | A hovered row in the vendor sheet showed the currency below 4.5:1. | `styles/comparison.css` | Muted text | Secondary text |
| S20 | P1 | The currency code sat on top of the typed digits in every money field (was R12). | `styles/form.css` | "100.00" under "USD" | Room kept for the code |
| S21 | P2 | On about ten screens the first line touched the rule under the title. | `styles/base.css` | No gap | One spacing step |
| S22 | P2 | The read-only notice on create and edit screens was three slivers side by side. | `styles/base.css` | Row | Heading, sentence, link |
| S23 | P2 | A help bubble could close as it opened when Tab had just scrolled the page (11 of 40 keyboard runs). | `components/help/HelpTip.tsx` | Closes on any scroll | Closes when its button moves |
| S24 | P2 | The command menu's notice was inside the list of options (WCAG 1.3.1). | `components/command/CommandMenu.tsx` | In the listbox | Above it |
| S25 | P2 | Heading levels skipped in the empty states of Vendors and Availability, and the access screen's loading label had no role. | `routes/vendors/list.tsx`, `routes/approvals/availability.tsx`, `routes/admin/users/$id.tsx` | h1 to h3 | In order, announced |
| S26 | P2 | When the order list could not load, its tabs pointed at a panel that was not there (WCAG 4.1.2, was R16). | `routes/purchase-orders/list.tsx` | No panel | One panel in every state |
| S27 | P2 | Sign Up, Company and Verify had no heading while they loaded. | `features/auth/SignUp.tsx` | Plain text | A heading |
| R1 | P1 | Theme radios sit apart from their labels as oversized circles; Save Display and Try Again look like plain text. Fixed in E30-S20. | `routes/settings/preferences.tsx:217`, `:263`, `:106` | Oversized circles; plain text | Theme radios sit beside their words; Save Display, Save Notifications and Try Again are bordered buttons |
| R2 | P1 | Vendor copy at 375 px breaks the line table into unlabelled stacked numbers. Fixed in E30-S20. | `components/purchasing/vendor-copy/VendorCopyView.tsx` | Unlabelled numbers | Each stacked number on the vendor copy carries its column name |
| R3 | P1 | The Sent cell is cut off, hiding whether the email was delivered. Fixed in E30-S20. | `routes/purchase-orders/list.tsx:59` | Result cut off | One line with an ellipsis and the full words as title; the Sent column starts wider (E-6) |
| R4 | P1 | The Owner column shows a raw UUID, wrapped over three lines (D-M2-16: show the email). Fixed in E30-S20. | `routes/projects/list.tsx:240` | UUID | Owner by name and email, from the list API; no id in the list or preview |
| R27 | P2 | The estimate on Amend reads "20.0000". Fixed in E30-S20. | `components/requisitions/changes/AmendEditor.tsx:172` | "20.0000" | Formatted as money |

## Fix stories (for the planner to register)

| Id | Severity | Finding | Where | Fix |
|---|---|---|---|---|
| **F-AS: administration and settings** | | | | |
| R8 | P2 | Access explorer clips the explanation cell and its column commands are small on touch. | `routes/admin/users/$id.tsx` | Let the row grow |
| R11 | P2 | Workflow canvas nodes overlap; the list page stacks its search label, field and button unevenly. | `routes/admin/approval-workflows/` | Layout pass |
| R17 | P2 | Bin shows a parser error for a non-JSON response; notification tabs are under 44 px at 375. | `routes/bin.tsx:32`, `routes/notifications.tsx` | Plain sentence; touch target |
| R20 | P2 | The "could not reach the server" and graduation pages are unstyled text. Buttons on AI Assistants' failed state read as text. | `routes/__root.tsx`, `routes/operator/`, `routes/settings/ai-assistants.tsx` | Use the shell's page and button styles |
| R21 | P2 | "Ready" and "Disconnect" break inside the word in narrow tables. | `routes/settings/data-export.tsx`, `routes/settings/ai-assistants.tsx` | Stack the row or keep the word whole |
| R22 | P2 | An answer without the parts a screen expects leaves a blank page: there is no error boundary. | `routes/__root.tsx` | One boundary with the standard failure screen |
| R23 | P2 | Icons sit above their words on New Workflow, New Draft, Search and the export buttons. | `styles/` | Icon and word on one line |
| R13 | P2 | Organization, Assets, Keyboard help and Archive view are placeholders. | `components/shell/Unbuilt.tsx` | Build or remove the entries |
| **F-PA: purchasing and assets** | | | | |
| R25 | P2 | On a change order the line labels run together, and below 768 px the table overlaps itself. | `routes/purchase-orders/changes.tsx` | Labelled cards when narrow |
| **F-PB: projects and budget** | | | | |
| R9 | P2 | ISO dates beside localised ones (UX-007); "Requires requisitions (M2)" is shown to users. | project detail and dashboard; `apps/api/src/flo/modules/projects/risk_indicators.py:96` | Format dates; replace the stale sentence |
| R18 | P2 | A failed load repeats the same sentence, up to five times on the project dashboard and twice on Budget and Project. | `routes/projects/`, `routes/budget/` | Say it once for the screen |
| R19 | P2 | A large empty gap above the figures on the project dashboard. | `styles/dashboard.css` | Remove it |
| **F-RQ: requisitions and approvals** | | | | |
| R6 | P2 | The two-line title cell is cramped in the fixed row height. | `routes/requisitions/list.tsx:89` | Grow the row |
| R7 | P2 | Approval table sort buttons, summaries and date inputs are under 44 px at 375. | `styles/approvals.css:30` | Touch targets |
| R26 | P2 | Below desktop width the approvals list shows its column headings above cards they do not belong to, and the document cell is drawn as a button. | `styles/approvals.css` | Hide the headings with the cards; plain cell |
| **F-RP: reporting** | | | | |
| R10 | P2 | Heading levels skip in "About these figures"; filter checkboxes stack with wide gaps. | `components/reporting/KpiRow.tsx:75` | Correct levels |
| **F-SV: sourcing and vendors** | | | | |
| R5 | P2 | RFQ grid cells with two lines are cramped. | `routes/sourcing/rfqs/list.tsx` | Grow the row |
| R14 | P2 | Oversized line checkboxes on New RFQ; unstyled links and radios on RFQ forms. | `routes/sourcing/rfqs/` | Form pass |
| R28 | P2 | Retry, Restore, Record Bid and Reveal Values stretch across their card. | `styles/` for sourcing, vendors, requisitions, bin | Button as wide as its words |
| R29 | P3 | New Vendor says nothing when its lists fail to load. | `routes/vendors/new.tsx` | The standard retry line |
| R15 | P2 | Cost bars animate `width`, which MASTER 6.2 forbids. | `styles/comparison.css:52` | `transform: scaleX` or no motion |

Not fixed although shared: **S13 (P2)**, breadcrumbs at 375 px shrink to single letters and bare slashes. `tests/e2e/shell.spec.ts` requires all three links at that width, so a fix needs a header layout decision; the page heading and the navigation drawer still locate the person. Proposed for F-AS.

## Motion

| Before | After | Why |
|---|---|---|
| `transition: width` on cost bars (`styles/comparison.css:52`) | `transform` or none (R15) | Layout property |
| Nothing else changed | | Other motion follows MASTER's tokens; the disagreements are listed below |

## For the operator

- **O1. Fonts first.** `tokens.css` names Inter Variable and JetBrains Mono but no font file ships, so most people see a system font. Both are under the SIL Open Font License 1.1. As variable Latin WOFF2 they are of the order of a few hundred KB together; that figure was not measured (no network).
- **O2.** The skills ban the small phase label above each page title ("PLAN", "DEMAND"). Kept: it is part of the current look.
- **O3.** `review-animations` wants no `ease-in` on exit and no motion on keyboard actions; MASTER 6.2 prescribes `--ease-in` exits, a 120 ms focus-ring glow (3.5) and a 120 ms row hover (7.3). Not applied.
- **O4.** The skills want hover motion gated behind `(hover: hover)` and a softer reduced-motion treatment than the global `.01ms` override. MASTER and the packet allow both as they are.
- **O5.** P3: the content region shows a focus ring after navigation (E13-S33 moves focus there); the search hint says ⌘K on every platform.

## Confirming pass

The capture above is the confirming pass, repeated for E30-S20 on the code as fixed there: 74 screens, 462 states, 3,696 cells. No cell has an axe violation and no page scrolls sideways; `review-coverage.test.ts` fails if one does. All 1,494 tests passed.

One kind of finding remains, `small` in the matrix: a target under 44 px in one direction below 1024 px. In grids these are column resize handles (8 px, with a menu command that does the same) and sort buttons that are 44 px high but narrower than that in a narrow column. The rest are R7, R17, R20, native checkboxes and date fields inside taller rows, and the hidden file input behind Choose File. The screens: `/`, `/admin/users/:user`, `/admin/vendor-questionnaires`, `/approvals`, `/approvals/availability`, `/notifications`, `/projects`, `/projects/:id/dashboard`, `/purchase-orders`, `/purchase-orders/:id`, `/purchase-orders/:id/edit`, `/requisitions`, `/requisitions/:id/edit`, `/requisitions/new`, `/settings/ai-assistants`, `/settings/preferences`, `/sourcing`, `/sourcing/rfqs`, `/sourcing/rfqs/:id/edit`, `/vendors`, `/vendors/:id`, `/vendors/:id/edit`, `/vendors/new`.
