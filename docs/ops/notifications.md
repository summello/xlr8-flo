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
| `/` | none (any signed-in member) |

**Operator step:** after merge, republish the Resend templates from `apps/api/templates/email/`:
approval outcome, approval digest, import finished, import failed, password reset, vendor document
expiry (new) and notification digest.

## Adding an event

1. Add an `Event(...)` to `CATALOGUE` and set `context_keys`. No migration.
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
