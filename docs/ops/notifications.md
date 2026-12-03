# Notifications (E17-S02)

One entry point: `modules/notifications/service.py::notify(conn, scope, event=, recipients=, link=,
reference=, context=, idempotency_key=)`. It runs on the caller's connection inside the caller's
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

## Adding an event

1. Add an `Event(...)` to `CATALOGUE`. No migration.
2. Call `notify(...)` from the module that owns the event, inside its transaction. The link is an
   app-relative path (`/...`, never `//` or a URL); `reference` is a document number or `None`.
3. Put no amount, comment, rationale or free text in a row. `context` reaches the email template only
   for a locked event; a digest carries label, reference and link.
4. Add a test that asserts recipient, event, reference and link.

## Email volume

Resend allows 100 emails a day. Notification email is batched into one digest per person per day
(E17-S03, `docs/ops/email.md`); only locked events send at once. The password reset stays on
`IdentityOutboxStore` and never reads preferences.

## Retention

`# ponytail:` read rows are kept forever. Purge read rows older than 180 days when the table passes
50 MB (Neon free tier is 512 MB).
