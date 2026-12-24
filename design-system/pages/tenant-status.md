# Tenant status: suspended notice and demo banner (E18-S06, E18-S09)

Drawn in `design-system/canvas-2/project/TenantStatus.dc.html` and the `Tn*` boards (Common Screens). Decisions: `canvas/DECISIONS.md` 6p (276 to 281). Demo rows: Items 276 and 281 (the demo strip and tab title) approved 13 Dec 2026 under the operator's delegation ("keep going autonomously with recommended option"); the suspended notices (E18-S06) approved 15 Dec 2026 with the E18-S06 design pass (operator: take the recommended option).

Requirements: TEN-007, TEN-011, PRIV-004, UX-005, A11Y-004. Operator decision D-69.

## Rules

- The strip is part of the app shell: under the header, pinned with it, on every signed-in route, `role="region"` named `Organization status`. No dismiss or collapse control. Not a live region.
- Icon plus title plus one sentence. Tokens only: `--status-warning-tint` (suspended), `--status-info-tint` (demo), `--border`, `--fg`; `.sig` (MASTER 7.14) for icon and title. Icons: PauseCircle, Flask.
- State comes from the server with the session. Never from the URL, local storage or a build flag.
- Blocked controls are not rendered. Never disabled. The server refuses every write independently of the UI.

## Copy

| State | Title | Sentence |
|---|---|---|
| Suspended, organization administrator | Organization Suspended | Read-only until {date}. Export what you need before then. To restore access, contact XLR8 FLO support. |
| Suspended, anyone else | Organization Suspended | Read-only until {date}. You can view and export, but not change anything. Ask your organization administrator. |
| Demo | Demo Organization | Sample data, not for real purchasing. |

{date} is the grace end in the person's own date format and time zone.

Trial rows (days left, trial ended) are in `trial.md` section 5.

## Screens and states

| Screen | Behaviour | Board |
|---|---|---|
| Any list | no create button; Export stays | `TenantStatus`, `TnSuspMember` |
| Detail with a decision or edit | controls absent; `Read-only: no decision or comment can be recorded while the organization is suspended. The request stays where it is.` | `TnSuspDetail` |
| Create or edit route opened directly | state panel `Read-Only Organization` with a link back | `TnSuspCreate` |
| Write refused on an open form | focused alert: `Your {document} was not submitted. The organization was suspended and is now read-only. Nothing was saved. What you typed is still on this page: copy anything you need before you leave.` Input kept; strip refreshed | `TnSuspRefused` |
| Grace period over | `Access Ended`, no data, no export, `Back to Sign In` | `TnSuspEnded` |
| Organization chooser | `Suspended, read-only` or `Demo` beside the name | `TnOrgs` |
| Demo, any page | strip; nothing else is blocked; tab title starts `Demo ·` | `TnDemo*` |
| Demo and suspended | both rows, suspended first | `TnDemoSuspended` |

Widths 1920, 1440, 1024, 768, 375: the sentence wraps, nothing truncates. Loading and error: the strip has none of its own; it arrives with the session.

## Tests the stories must leave behind

- Strip visible after scrolling on desktop and 375, with no focusable element inside it.
- Suspended: no write control on a list and a detail page; Export present and succeeds; a refused write focuses the alert and keeps input.
- One API test per write family that a suspended tenant is refused and reads succeed; after the grace end both are refused.
- A non-demo tenant never shows the demo strip.
- axe in light and dark with each strip shown.

## Open

Settled by DECISIONS 317 (sign-in during grace, the POST allow-list, the after-grace screen, the date, no reason). Not settled here: outbound email (demo: capped at 10 a day, DECISIONS 314; the rest open) and PDFs from the demo organization, and the full data export screen (E18-S07, not drawn).
