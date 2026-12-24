# Notifications (E17-S02)

One entry point: `modules/notifications/service.py::notify(conn, scope, event=, recipients=, link=,
reference=, context=, idempotency_key=, link_allowed=)`. It runs on the caller's connection inside the caller's
transaction, so a rolled-back business change leaves no notification and no email.

Per recipient it skips ex-members, resolves channels (the member's preference row, else the catalogue
default, intersected with what the event offers), inserts a `notification` row (the unique key
`org, recipient, idempotency_key` is the dedupe for every channel), and only for a newly inserted row
marks the row for the daily digest (`docs/ops/email.md`). A locked (mandatory) event instead queues
its email at once through the outbox with key `<idempotency_key>:<recipient>`.

## Catalogue

`modules/notifications/catalogue.py` is the closed list of events (code, not a database CHECK).
Each has a category (the XFN-006 class), a title-case label, the channels it offers, whether it is
locked (mandatory notices cannot be turned off) and an email template or none.

| Event | Label | Channels |
|---|---|---|
| `note.mentioned` | Mentioned in a Note | in-app, email (digest) |
| `attachment.quarantined` | Attachment Quarantined | in-app; the uploader only; never the file name |
| `note.added` | New Note on a Followed Document | in-app, email (digest) |

(Earlier events are listed in `catalogue.py`.)

## Mentions and subscriptions (E17-S05, COL-009)

- A note may mention up to 20 **active members of the organization** (`mentions` on
  `POST .../notes` and `PATCH /notes/{id}`). Anyone else, including another tenant's identity, is
  one identical 422 `mention_not_member`. Self-mentions and duplicates are dropped. A mentioned
  member who cannot read the record still gets the document number and a link to `/` (D-25).
  A person is notified at most once per note, however many edits re-mention them.
- `PUT|GET|DELETE /api/v1/documents/{type}/{id}/subscription` follows, reads and unfollows. Following
  needs read access. Every new note on a followed document notifies its followers, except the
  author and anyone already mentioned; **read access is re-checked at send time** and a follower who
  lost it hears nothing (their row is kept, so notices resume if access returns).
- Unfollow is self-scoped (the SQL matches the caller), so a member whose access was revoked can
  still leave.
- Notices carry only the label, document number and link; no note text, author or visibility.

## Content rules (E17-S04, XFN-007)

- **Subject:** `XLR8 FLO: <label>` (`subject_for`); the daily digest uses
  `Your XLR8 FLO notifications`. No caller value ever reaches a subject.
- **Preview:** every fixture's `<body>` starts with the fixed hidden preheader, so a lock screen
  shows no record data.
- **Body:** a caller may pass only the event's `context_keys`; `notify` refuses anything else.
- **Links:** only `LINK_TARGETS` (`catalogue.py`), each an existing page whose API guard authorizes
  the click. In-app links are relative; email links are absolute (`email_link`). `link_allowed`
  sends a recipient the page would refuse to `/`.
- **Recipients and `reference`** are the emitter's. They are not read-filtered (D-25).

| Page | API route whose guard applies |
|---|---|
| `/requisitions/{id}` | `GET /api/v1/requisitions/{id}` |
| `/projects/{id}` | `GET /api/v1/projects/{id}` |
| `/purchase-orders/{id}` | `GET /api/v1/purchase-orders/{id}` |
| `/sourcing/rfqs/{id}` | `GET /api/v1/sourcing/rfqs/{id}` |
| `/vendors/{id}` | `GET /api/v1/vendors/{id}` |
| `/projects` | `GET /api/v1/projects` |
| `/approvals` | `GET /api/v1/approvals/tasks` |
| `/reporting/exports` | `GET /api/v1/reporting/exports` |
| `/` | none (any signed-in member) |

**Operator step:** after merge, republish the Resend templates from `apps/api/templates/email/`:
approval outcome, approval digest, import finished, import failed, password reset, vendor document
expiry (new) and notification digest.

## Adding an event

1. Add an `Event(...)` to `CATALOGUE` and set `context_keys`. No migration. A non-locked event
   that offers email needs no template (its email is the digest); a locked one does.
2. If it links to a page not in `LINK_TARGETS`, add the pattern and API route; the page must exist.
3. Call `notify(...)` from the module that owns the event, inside its transaction, with
   `link_allowed` for a record link; `reference` is a document number or `None`.
4. Put no amount, comment, rationale or free text in a row. `context` reaches the email template only
   for a locked event; a digest carries label, reference and link.
5. An email template gets a fixture in `apps/api/templates/email/` that starts with the preheader.
6. Add a test that asserts recipient, event, reference and link.

## Email volume

Resend allows 100 emails a day. Notification email is batched into one digest per person per day
(E17-S03, `docs/ops/email.md`); only locked events send at once. The password reset stays on
`IdentityOutboxStore` and never reads preferences.

## Retention

`# ponytail:` read rows are kept forever. Purge read rows older than 180 days when the table passes
50 MB (Neon free tier is 512 MB).

## In the app

- The bell sits in the shell header and shows the unread count (`9+` above 9); its name carries the count.
- The panel lists the 10 newest; opening a row marks it read and follows its link (same-origin paths only).
- `/notifications` pages 20 at a time with All and Unread tabs, and `Mark All as Read`.
- No polling: the count refreshes on shell mount, route change and tab-visible, at most once per 60 s, because a
  timer in an idle tab keeps Neon awake and burns the free compute quota (Nov 2026 outage).

## Choosing channels

- People change their own channels at `/settings/preferences` (Account menu, `Preferences`; also `Notification Settings` on `/notifications`).
- Each event has `In the App` and `Email` boxes; a channel an event does not offer shows a dash.
- Locked events (security notices) read `Always On`, cannot be changed and are never sent by that screen.
- Each row saves on its own; if one fails, the screen names it and keeps the rest.
