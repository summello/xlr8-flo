# Playwright accessibility pass over the screen-reader script, 23 Dec 2026

**This is not a VoiceOver record.** Playwright cannot run VoiceOver. This pass records what Chromium exposes to a
screen reader (name, role, state, live regions) on the nine paths of `screen-reader-review.md`. It does not show what
VoiceOver with Safari speaks, so the tables and sign-off in that file stay empty.

Method: the nine keyboard-only specs in `apps/web/tests/a11y/paths/`, light theme, production build of `b977cb74`,
mocked API, with a temporary recorder that logged the focused element's accessibility node after each key, every
live-region change and an ARIA snapshot at each state. All nine specs passed. The recorder is not committed.

## Failures

| Criterion | Level | What happens | Where |
|---|---|---|---|
| 2.4.2 Page Titled | A | Sign-in, the verification code screen and the organization chooser all have the page title "Home" | `routeFor` in `apps/web/src/routes/__root.tsx` falls back to the `/` route |
| 2.1.4 Character Key Shortcuts | A | Pressing `C` anywhere outside a text field opens Create project. It cannot be turned off or remapped, and is not limited to a focused component | `create-project` in `apps/web/src/components/command/registry.ts`; handler in `AppShell.tsx` |

The audit table marks 2.4.2 as pass because axe only checks that a title exists. The 2.1.4 row in
`screen-reader-review.md` checks only that the key does nothing in a text field, which is true but not enough.

## Results by path

| Path | Result | Not proven, or worth a listen |
|---|---|---|
| 1 Sign in, MFA, organization | Announcements as scripted, except the page titles above | |
| 2 Project | As scripted; "Project status changed to Approval pending." is announced | |
| 3 Requisition | As scripted | Empty required selects and dates are exposed as invalid before any submit |
| 4 Approval inbox | As scripted | |
| 5 RFQ, bid, award | As scripted | |
| 6 Purchase order | Steps 1 to 3, 5 and 6 as scripted | **Step 4 not proven:** the mock keeps the order in Draft, so the new state was never available to announce |
| 7 Reporting | As scripted; both charts have a data table | Each bar is announced twice (its name and a live region), with "Focus or hover a bar for its amount." between bars |
| 8 Search and command menu | As scripted | "0 results" is announced while records are still loading |
| 9 Notifications and preferences | As scripted | |

## Display checks

| Check | Result |
|---|---|
| 1.4.12 Text spacing | Pass on the main screen of all nine paths: nothing lost, clipped, cut or overlapping |
| 2.1.4 Character key shortcuts | **Fail**, see above. `C` is inert in a text field and is listed in the command menu |
| 1.3.2 Meaningful sequence | No main screen uses CSS `order`, reversed flex or dense grid, and the snapshot order reads correctly. Turning CSS off in Safari was not done |
