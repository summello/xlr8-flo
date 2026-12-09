# Notifications and Your Preferences

Stories **E24-S01** (bell, panel, `/notifications`) and **E24-S02** (`/settings/preferences`). **The packets are binding
for behaviour, copy and API use**; this file says how the screens look. Values come only from `MASTER.md` and
`tokens.css`; the boards (second canvas, page Home and Reporting) are drawings. Decisions: `../canvas/DECISIONS.md` 6o
(247 to 275; 266 to 275 are planner B's review).

## Bell (shell header, between the command trigger and the account menu)

- Icon button, Phosphor `Bell` at 20px. When unread > 0 the count sits **inside** the button as a status pill in the
  neutral tone (`--pill-*` tokens, `--status-neutral` text and tint), `9+` above nine; the button widens by the pill and
  a 4px gap. No dot on the icon's corner. MASTER has no badge spec (record in `notes.followup`).
- Panel: the shell popover (`--raised`, `--radius-card`, `--shadow-lg`, 340px, origin top right, 150ms `--ease-out`).
  Header: `Notifications` (Heading) and the unread count (Caption). Ten rows. The list scrolls inside the panel past
  60vh; the footer (`Mark All as Read`, `View All`, Secondary buttons, space-between) never scrolls away. Below 768px
  the panel pins 12px from both screen edges.
- Loading: three skeleton rows in a `role="status"` region, `Mark All as Read` disabled. Focus tabbing out of the
  bell and panel closes it.
- Mark-all failure: an inline alert band at the top of the panel, `--status-danger` tint and text, `XCircle` icon,
  packet copy.

## Notification row (panel and page)

- 6px dot (`--fg`) in a fixed slot, then the title, then a caption line: reference in mono (`.num`, 12px) · time.
- Unread: dot, title at weight 560, visually hidden `Unread:`. Read: no dot, title at 420 in `--fg-secondary`.
- Whole row is the link; hover `--sunken` (muted text steps up to `--fg-secondary`); focus ring inset. 44px minimum
  height below 1024px.

## `/notifications`

- Page header: Display title `Notifications`, subtitle `N unread`. Header rule uses `--phase-foundation`.
- One card, capped at 75ch like Your Preferences: tab row (`All`, `Unread`, sliding indicator) with `Notification
  Settings` (MASTER 7.11 hyperlink) and `Mark All as Read` at its end; rows; `Load More` centred
  in a footer row, `Loading…` and `aria-busy` while it runs. No counts on tabs.
- States (boards): loading `NotifLoading` (eight skeleton rows at final height), empty `NotifEmpty`, unread empty
  `NotifEmptyUnread` (packet copy only, no heading), failure `NotifError` (danger signal icon + packet copy + `Try Again`). Panel: `NotifPanel`,
  `NotifPanelLoading`, `NotifPanelEmpty`, `NotifPanelError`, `NotifPanelMarkFail`. Widths: `Notifications` (1440), `NotifW375`.

## `/settings/preferences`

- Page header: `Your Preferences`, subtitle "Each card saves on its own…". Cards stacked, column capped at 75ch.
- **Display** (`id="display"`): Theme as a horizontal radio group; Language and Region select with a caption; Time
  Zone as a search input (`Filter time zones`) above the select, caption with the match count; the preview in a
  `--sunken` box, two lines (dates; amounts with the whole part at 560 and decimals at 420 in `--fg-secondary`); `Save Display` (Primary) with a status caption beside it
  (`N unsaved changes` → `Saved.`).
- **Notifications** (`id="notifications"`, heading focusable for the anchor): intro caption; ARIA table with the
  grid header row (`Event`, `In the App`, `Email`), category group labels (uppercase label style, `h3`), checkbox
  columns 96px (64px below 768px), `—` + hidden `Not available`, locked events show `LockSimple` 14px + `Always On` in
  `--fg-secondary` with disabled checkboxes; `Save Notifications` (Primary) and its status caption in the card footer.
  Below 1024px each checkbox's whole cell is its 44px target; below 768px inputs and selects are 16px.
- Errors: 409 is a warning summary at the top of Display (focused); 422 is an error summary linking to the field plus
  a field error under Time Zone with `aria-invalid`; partial notifications save is an error summary at the top of the
  table naming the failed event and linking to its checkbox, with `Email not saved` on that row.
- States (boards): `Preferences` (main), `PrefSaved`, `PrefConflict`, `PrefPartial`, `PrefInvalid`, `PrefUnlisted`.
  Widths: `PrefW1920`, `PrefW1024`, `PrefW768`, `PrefW375`.

## Open

- **Checkbox and radio colour** (DECISIONS 271): the boards draw `accent-color: var(--fg)`; it needs a MASTER line
  from the operator. Until then the screens ship the browser default.
- `LockSimple` on the Design System sheet (269).
