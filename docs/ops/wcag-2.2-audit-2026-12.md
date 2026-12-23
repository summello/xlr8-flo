# WCAG 2.2 AA audit of the critical paths, December 2026

Story E19-S09. Requirements A11Y-001 to A11Y-012, M5 exit criterion "WCAG 2.2 AA audit passed on critical paths".
Run against the built bundle with the API mocked, in a light and a dark theme, by Chromium.

## What was audited

Nine paths (packet P1), one Playwright spec each in `apps/web/tests/a11y/paths/`. Every spec completes its path with
the keyboard only (`press`, `fill`, `type`; the one exception is a file input, which is Tabbed to, shown to have a label,
then given its file). After **every** key press the focused element must be painted, inside the viewport and not covered
by other chrome (2.4.11, `focusOk` in `helpers.ts`). Axe runs with the `wcag2a`, `wcag2aa`, `wcag21a`, `wcag21aa` and
`wcag22aa` tags at each recorded state, in both themes. The main screen of each path is also checked at 320 px
(1.4.10) and at 640 px, which is a 1280 px window at 200 % zoom (1.4.4).

| # | Path | Spec | States checked with axe |
|---|---|---|---|
| 1 | Sign in, MFA, organization choice | `1-sign-in.spec.ts` | sign-in, error summary, MFA, chooser, home |
| 2 | Create a project and submit it | `2-project.spec.ts` | form, error summary, draft, approval pending |
| 3 | Create a requisition and submit it | `3-requisition.spec.ts` | form, with a line, submitted, detail |
| 4 | Approve from the inbox (a budget-change request arrives as the same kind of task; `/budget` is read-only) | `4-approval.spec.ts` | inbox, decision panel, decision recorded |
| 5 | RFQ, bid, award | `5-sourcing.spec.ts` | RFQ, bid sheet, bid received, comparison, award draft, award pending |
| 6 | Create, submit and issue a PO | `6-purchase-order.spec.ts` | create form, created, editor, submitted, issue dialog, issued |
| 7 | Reporting: filter, breakdown, export | `7-reporting.spec.ts` | report, filter open and applied, breakdown, export done, unit |
| 8 | Search and the command menu | `8-search.spec.ts` | command menu with results, results page |
| 9 | Notifications and preferences | `9-notifications.spec.ts` | panel, page, preferences, saved |

Path 5 starts at the published RFQ the buyer opens (the mocked API serves the next state; the `rfq-close` job has no
screen). RFQ authoring (`/sourcing/rfqs/new`) is covered by axe in `routes.spec.ts` and by the existing
`sourcing-rfq-new.spec.ts`, not by a keyboard-only path spec. Path 9 is in scope: E24-S01 and E24-S02 are merged.

Across every route in `ROUTE_PATHS`, `tests/a11y/routes.spec.ts` now also checks target size (2.5.8), that no control is
named by `title` alone, and that the help entry (the shell's search and command trigger, which opens keyboard help) sits
in the same header position (3.2.6). The sign-in screen is checked for paste and `autocomplete` (3.3.8, A11Y-012).

## Failures found and fixed in this story (P5)

| Criterion | Screen | Evidence found by | Fix |
|---|---|---|---|
| 2.4.11 Focus Not Obscured | every scrolling page: the sticky header covered a Tab-focused control (project record, "About Owner") | path 2 | `scroll-padding-block` on `:root` in `base.css` |
| 2.5.8 Target Size | error-summary links on sign-in (17 px high) | path 1 | `.auth-summary a` min-height in `auth.css` |
| 2.5.8 | help tips at 1024 px and wider were 16 x 16 | path 7 | 24 px minimum in `help.css`; the glyph stays 16 px |
| 2.5.8 | mobile navigation button showed on desktop (a 32 px target beside the breadcrumb): `.icon-button` overrode `display: none` | `routes.spec.ts` on `/purchase-orders` | selector doubled in `base.css` |
| 2.5.8 | "Open report" links on home and reporting | `routes.spec.ts` on `/` | `.report-link` in `dashboard.css`, class set in `reporting/NodeTables.tsx` |
| 2.5.8 | comparison header link | path 5 | `.cmp-head > a` in `comparison.css` |
| 4.1.2 Name, Role, Value | command menu: a heading and a region inside a `role="listbox"` | path 8 | `role="group"` and `role="presentation"` in `CommandMenu.tsx` |
| 1.4.3 Contrast (Minimum) | command menu footer, light theme, 3.74:1 on the translucent panel | path 8 | `--fg-secondary` in `base.css` |
| 4.1.3 Status Messages | project status change was only painted | path 2 | a `role="status"` line in `projects/Transitions.tsx` |
| 4.1.3 | sign-in steps (MFA, organization chooser) had no live announcement | path 1 | a polite hidden line in `auth/Screens.tsx` |
| 4.1.3 | bid sheet Save Draft, bell Mark All as Read, report Apply and Clear filters and the breakdown result were silent | paths 5, 9, 7 | `role="status"` lines in `BidSheet.tsx`, `NotificationBell.tsx`, `FilterFacet.tsx`, `Breakdown.tsx` |
| 2.4.3 Focus Order | Save Display and Save Notifications disable the pressed button, which dropped focus to the body | path 9 | the result line takes focus (`settings/preferences.tsx`) |
| 2.4.3 | a record's title resolving a frame late cancelled the route-change focus, so focus stayed on the body after creating a project | path 2 | `useFocusOnRouteChange` no longer cancels its frame (`lib/focus.ts`) |
| 2.4.3 | the project status button is replaced after the record reloads; focus gave up after 10 frames | path 2 | `focusSoon(..., 120)` in `projects/Transitions.tsx` |
| 1.4.10 Reflow | the approval inbox hid its sort buttons at 640 px (function lost) | path 4 | the header row stays as a wrapped row of sort buttons (`approvals.css`) |

Nothing needed a design decision or an API change, so no `fail-story` rows exist.

## Every Level A and AA success criterion

Status: **pass** (automated evidence, named), **fail-fixed** (table above), **fail-story** (none), **pending-manual**
(the evidence is the operator's record in `docs/ops/screen-reader-review.md`; the row names the section), **not applicable**.
"Axe" means the per-state axe pass in the path specs and `routes.spec.ts`. Where a criterion is only partly machine
checkable the row says what the manual part is.

| SC | Name | Status | Evidence |
|---|---|---|---|
| 1.1.1 | Non-text Content | pass | axe (`image-alt`, `svg-img-alt`, `input-image-alt`) at every state; chart data tables per A11Y-009 |
| 1.2.1 to 1.2.5 | Time-based media | not applicable | no audio or video in the product |
| 1.3.1 | Info and Relationships | pending-manual | automated partial: axe (`label`, `list`, `th-has-data-cells`, `aria-required-*`) at every state; the listbox structure fix. Closes with the announced structure in the SR record, every path |
| 1.3.2 | Meaningful Sequence | pending-manual | focus order checked by every keyboard step; reading order in the SR record, every path |
| 1.3.3 | Sensory Characteristics | pending-manual | SR record, "instructions are not by shape or colour alone" row on paths 2, 3, 6 |
| 1.3.4 | Orientation | pass | no orientation lock in `src`; screens reflow at 320 px (`reflow` in paths 1, 3, 4, 5, 6, 7, 8, 9) |
| 1.3.5 | Identify Input Purpose | pass | `autocomplete` on sign-in asserted in `routes.spec.ts`; axe `autocomplete-valid` |
| 1.4.1 | Use of Color | pass | MASTER §8 (status needs icon or text); axe `link-in-text-block`; money signs in parentheses |
| 1.4.2 | Audio Control | not applicable | no audio |
| 1.4.3 | Contrast (Minimum) | fail-fixed | axe `color-contrast` in both themes at every state; command menu footer fixed |
| 1.4.4 | Resize Text | pass | 640 px viewport (200 % of 1280) in `reflow`, paths 1 to 9: every control and heading present at full size is still visible; no control, heading, label, paragraph or table text overlaps another text line or control (sticky bars, text clipped by its own container, closed disclosures and a unit drawn inside its field excepted); none clipped at a side edge; no sideways scroll. Plants: `guards.spec.ts` (lost, control overlap, text overlap, clipped) |
| 1.4.5 | Images of Text | pass | none in the UI; the sign-in backdrop has no text |
| 1.4.10 | Reflow | fail-fixed | the same checks at 320 px, paths 1 to 9; the inbox sort fix |
| 1.4.11 | Non-text Contrast | pass | axe `color-contrast` plus MASTER §2.7 `contrast.test.ts` pairs; focus ring |
| 1.4.12 | Text Spacing | pending-manual | partial: Playwright measurement on the main screen of all nine paths, `screen-reader-playwright-2026-12-23.md`; SR record, "Display checks" section |
| 1.4.13 | Content on Hover or Focus | pass | `tests/a11y/help.spec.ts` (axe with the help bubble open, both themes); `tests/e2e/help.spec.ts` (Escape dismisses) |
| 2.1.1 | Keyboard | pass | all nine paths complete with no pointer |
| 2.1.2 | No Keyboard Trap | pass | dialogs and sheets close with Escape and return focus (paths 4, 6, 8, 9) |
| 2.1.4 | Character Key Shortcuts | pass | no single-key shortcut exists outside a focused grid; `tests/e2e/shell.spec.ts` (pressing `c` does nothing) |
| 2.2.1 | Timing Adjustable | not applicable | no content time limit; server session expiry keeps the return path (`sign-in.spec.ts` "session expiry") |
| 2.2.2 | Pause, Stop, Hide | pass | motion respects `prefers-reduced-motion` (`routes.spec.ts`; every path runs `reducedMotionSame`: same content, same order, main control operable); no auto-updating content except polled status that is a live region |
| 2.3.1 | Three Flashes | pass | no flashing content; the issue moment is a finished-picture fade (`po-issue.spec.ts` reduced motion) |
| 2.4.1 | Bypass Blocks | pass | "Skip to main content" link first in every shell route; axe `bypass`, `region` |
| 2.4.2 | Page Titled | pass | `tests/a11y/paths/1-sign-in.spec.ts`, `tests/e2e/invitation.spec.ts`, `tests/e2e/shell.spec.ts` (title equals the heading, or "Page Not Found"); axe `document-title` only proves a title exists |
| 2.4.3 | Focus Order | pending-manual | automated partial: `focusOk` after every key (a focus dropped to the body now fails); route changes focus `main`. Closes with the SR record's focus-order rows |
| 2.4.4 | Link Purpose (In Context) | pending-manual | automated partial: axe `link-name`; "Open report" repeats by card, each inside a named section. Closes with the SR links list |
| 2.4.5 | Multiple Ways | pass | sidebar, breadcrumb, command menu, search page |
| 2.4.6 | Headings and Labels | pass | axe `heading-order`, `label`; path 8 asserts the five result headings |
| 2.4.7 | Focus Visible | pass | `tabTo` asserts a non-`none` outline at every stop it lands on |
| 2.4.11 | Focus Not Obscured (Minimum) | fail-fixed | `focusOk` after every key in all nine paths; the sticky header fix. Plant: `guards.spec.ts` |
| 2.5.1 | Pointer Gestures | pass | no multi-point or path gestures |
| 2.5.2 | Pointer Cancellation | pass | actions fire on `click` (up event), none on `mousedown` |
| 2.5.3 | Label in Name | pass | axe `label-content-name-mismatch` |
| 2.5.4 | Motion Actuation | not applicable | no motion-triggered input |
| 2.5.7 | Dragging Movements | pass | every drag has Move Up and Move Down buttons (A11Y-003): `sourcing-rfq-editor.spec.ts`, ACC-008 walkthrough |
| 2.5.8 | Target Size (Minimum) | fail-fixed | axe `target-size` on every route and every path state; six fixes above. Plant: `guards.spec.ts` |
| 3.1.1 | Language of Page | pass | axe `html-has-lang` |
| 3.1.2 | Language of Parts | pass | the UI is in one language (`en`); no foreign passages |
| 3.2.1 | On Focus | pass | no context change on focus (every keyboard step) |
| 3.2.2 | On Input | pass | grain, breakdown and theme selects change content in place; `Space`/arrow steps in paths 7 and 9 |
| 3.2.3 | Consistent Navigation | pass | one shell component on every route |
| 3.2.4 | Consistent Identification | pass | one component per function (Notifications, Account menu, Search) |
| 3.2.6 | Consistent Help | pass | `helpPlacement` on every route. The help entry is the header's search and command trigger (opens keyboard help); in-context help tips sit beside their label |
| 3.3.1 | Error Identification | pass | error summaries with field links (paths 1, 2, 3; `forms.spec.ts`) |
| 3.3.2 | Labels or Instructions | pass | axe `label`; required marks and help text |
| 3.3.3 | Error Suggestion | pass | summaries say how to recover; inputs are kept (A11Y-006) |
| 3.3.4 | Error Prevention (Legal, Financial, Data) | pass | issue PO asks first (path 6); award and approval show a confirmation state before commit |
| 3.3.7 | Redundant Entry | pass | forms keep input after a failure; the PO create form needs nothing the award already holds |
| 3.3.8 | Accessible Authentication (Minimum) | pass | `routes.spec.ts`: paste allowed, `autocomplete="username"` and `"current-password"`, no captcha or puzzle; TOTP code is typed or pasted |
| 4.1.2 | Name, Role, Value | fail-fixed | axe `aria-*`, `button-name`; the command menu listbox |
| 4.1.3 | Status Messages | fail-fixed | every async action in paths 1 to 9 must produce a completion message that the action itself newly added to a live region (`announce`: mandatory expected text, compared with the regions before the action, so a copy already present or an unrelated region changing proves nothing). Plants: `guards.spec.ts` (copy already there, wrong message, none required); six regions added (see the table above). Plant: removing the export `role="status"` fails path 7 |
| 4.1.1 | Parsing | not applicable | removed from WCAG 2.2 |

## Known limits of the automated evidence

- The unobscured-focus check uses `elementFromPoint`. It cannot see a pseudo-element or an element with
  `pointer-events: none` laid over a control; the plant that proves it works uses a real element.
- Axe is run from the top of the page, so a control scrolled half under the sticky header is judged by `focusOk`
  (which scrolls it into view by focusing it), not by the target-size rule.
- Chromium only. Safari and Firefox behaviour of focus rings, `<details>` and date inputs is in the manual record.
- The API is mocked; every state shown is one the fixtures serve.

## Open items for the planner

- `pending-manual`: 1.3.2, 1.3.3, 1.4.12, 1.3.1, 2.4.3 and 2.4.4 (each with its automated partial evidence in the table). They close when
  the operator attaches the filled record from `docs/ops/screen-reader-review.md` to the M5 pull request.
- No `fail-story` rows.
