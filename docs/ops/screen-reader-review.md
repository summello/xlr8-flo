# Screen-reader review, M5

An agent cannot drive VoiceOver or NVDA meaningfully, so this review is the operator's. Each path below lists the steps
(taken from the keyboard-only specs in `apps/web/tests/a11y/paths/`), what must be announced at each step, and an empty
result table. Attach the filled copy to the M5 pull request, as the ACC-008 record was to M3's.

## How to run it

- **VoiceOver + Safari (macOS):** required. Turn VoiceOver on with Cmd+F5. Use VO+Right to read, Tab to move between
  controls, VO+Space to activate. Open the rotor (VO+U) for Headings and Links on each new page.
- **NVDA + Firefox (Windows):** optional. Insert+Down arrow reads on; Tab and Enter operate; Insert+F7 lists elements.
- Use the local stack as in `docs/ops/acc-008-walkthrough.md` section 1, or the mocked pages the specs use.
- A step passes when the **name, role and state** in the right-hand column are spoken without you looking at the
  screen, and any **live update** is spoken without moving focus. Record what was actually spoken when it differs.
- Record the browser, its version and the operating system at the top of each table.

Result values: `pass`, `fail` (say what was heard), `n/a`.

## Path 1 Sign in, MFA, organization choice

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open `/sign-in` | Page heading "Sign In", level 1, takes focus | | |
| 2 Tab to Email, Password | "Email, edit text"; "Password, secure edit text"; each with its label | | |
| 3 Tab to Show; Enter | "Show, button"; then "Hide, toggle button, pressed" | | |
| 4 Submit empty | An alert: "Fix 2 things before you sign in" and the two link texts; focus is on the alert | | |
| 5 Enter on a summary link | Focus moves to the named field | | |
| 6 Sign in | MFA page: "Verification code, edit text" with focus there | | |
| 7 Wrong then right code | The alert is spoken; the typed digits are kept | | |
| 8 Organization chooser | "Your organizations, group"; each button named by organization and tenant label | | |
| 9 Choose one | Home page loads; the route announcement names the page | | |

## Path 2 Create a project and submit it

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open Projects, New | "New project", heading; every field with label and "required" | | |
| 2 Create with nothing entered | Error summary spoken; focus on it; each link names its field | | |
| 3 Business unit select, type to choose | The chosen option is spoken | | |
| 4 Create project | The project record heading and status "Draft" | | |
| 5 Approval pending button | **"Project status changed to Approval pending."** spoken without moving focus | | |

## Path 3 Create a requisition and submit it

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open New requisition | Heading; fields named, "required" where required | | |
| 2 Date field | "Needed by, date" and its format | | |
| 3 Add item line | Focus lands in the new line; "Description, line 1" and the other line fields are named by line | | |
| 4 Submit for approval | A status line "Submitted for Approval"; heading changes | | |
| 5 View requisition | Detail heading; Withdraw requisition button named | | |

## Path 4 Approve from the inbox

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open Approvals | "Approval Inbox", heading; tabs named with counts; the selected tab says "selected" | | |
| 2 Arrow between tabs | Each tab and its selected state | | |
| 3 Open a row | Dialog opens: its title is spoken; focus on Close | | |
| 4 Comment, Approve | "Recorded: you ..." spoken as a status; focus on Back to Inbox | | |
| 5 Tab | "Next: ..." button named by the next request | | |

## Path 5 RFQ, bid, award

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open the RFQ | "Bids" heading; "Bid: No bid yet" | | |
| 2 Record Bid | Sheet or dialog named; focus inside | | |
| 3 Date, time, evidence file | Each named; the file input is "Evidence (the vendor's email or file)" | | |
| 4 Unit price, tax, Line 2 not quoted | Named per line; the checkbox states checked | | |
| 5 Save Draft | The total is spoken or reachable; focus stays on Save Draft | | |
| 6 Submit Bid | "Received. The figures stay sealed ..." spoken | | |
| 7 Comparison, Start Award | Award heading; Set All to Lowest named | | |
| 8 Rationale, Submit for Approval | "Approval Pending" spoken as the new status | | |

## Path 6 Create, submit and issue a purchase order

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Create Purchase Orders | Each quantity field named by line and requisition; Override Reason named | | |
| 2 Create Draft POs | The "Created purchase orders" status is spoken and has focus | | |
| 3 PO editor | "PO-0007" heading; Tax, line n fields named | | |
| 4 Submit for Approval | The new state is spoken | | |
| 5 Issue | Dialog: recipients, version, "Issuing commits ..." read; Not Yet is focused | | |
| 6 Confirm Issue | "Purchase Order Issued" and the email state spoken | | |

## Path 7 Reporting: filter, breakdown, export

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Open Reporting | "Business Units" table with caption; column headers read with each cell | | |
| 2 Filters (disclosure) | "Filters, collapsed" then "expanded"; groups named; checkboxes state checked | | |
| 3 Apply filters | The applied count is spoken; the URL changed | | |
| 4 Break down by | The select's value; "By Funding Source" table appears and is named | | |
| 5 PDF export | "Downloaded xlr8flo-...pdf." spoken; focus stays on PDF | | |
| 6 Chart | The chart is named and its data table is reachable (A11Y-009) | | |

## Path 8 Search and the command menu

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Cmd+K | "Command menu, dialog"; focus in the search combobox | | |
| 2 Type | Results count spoken ("n results") | | |
| 3 Arrow Down | Each option's name and "selected"; group names heard | | |
| 4 Escape | Dialog closes; focus returns to where it was | | |
| 5 Search page | "Search" heading; five group headings; each hit link names its number and label | | |

## Path 9 Notifications and preferences

| Step | Must be announced | VoiceOver + Safari | NVDA + Firefox |
|---|---|---|---|
| 1 Bell | "Notifications, n unread, button"; panel region named | | |
| 2 Mark All as Read | Button becomes unavailable; the unread count is spoken or the bell name changes | | |
| 3 Notifications page | Heading; tabs All and Unread, selected state | | |
| 4 Preferences | Theme radios with the checked one named; Save Display | | |
| 5 Save | "Saved." spoken | | |
| 6 Notification checkboxes | "Approval requested: In the App, checkbox, checked" | | |

## Display checks (no screen reader needed)

| Check | How | Result |
|---|---|---|
| 1.4.12 Text spacing | Apply the "Text Spacing" bookmarklet (line height 1.5, paragraph 2 x, letter 0.12 em, word 0.16 em) on paths 2, 3, 6, 7: nothing clips or overlaps | |
| 2.1.4 Character key shortcuts | Single-key shortcuts (the `shortcut` entries in the command menu) do nothing while a text field has focus, and the command menu lists them | |
| 1.3.2 Meaningful sequence | Turn author CSS off (Safari Develop menu): reading order still makes sense on paths 2, 3, 7 | |

## Sign-off

| | |
|---|---|
| Tester | |
| Date | |
| Browsers and versions | |
| Failures to raise as stories | |
