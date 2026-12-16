# Email: daily cap and notification digests (E17-S03)

## Cap and reserve

Resend's free tier is 100 emails a day for the whole platform account. Two settings:

| Variable | Default | Meaning |
|---|---|---|
| `FLO_EMAIL_DAILY_CAP` | 100 | sends allowed in any 24 hours |
| `FLO_EMAIL_TRANSACTIONAL_RESERVE` | 30 | the last sends of the cap that digests may not use |

The outbox counts emails sent in the last 24 hours plus those claimed and not yet sent. From
`cap - reserve` (70) digests wait; at `cap` (100) all email waits. Waiting rows stay `pending` with no
attempt counted and no error. Other outbox topics are unaffected. The quota report
(`/internal/health/quota`, `email_sends`) uses the same cap and the same 24-hour count.

## What is a digest

Priority 1 outbox rows: the approval reminder, vendor-document expiry and notification digests.
Everything else (purchase orders, invitations, password reset, RFQ mail) is priority 0 and goes first.

An unlocked notification event no longer emails at once: its `notification` row is marked
`email_pending`. The `notification-digest` job (cron 01:30 UTC) sends one
`notification-digest-v1` email per person per UTC day with the newest 20 items and a count of the
rest. Mandatory (locked) notices are never batched.

## email_cap_reached

- **Severity:** warning. **Owner:** operator.
- **Means:** a jobs tick held email because the platform's daily cap was reached.
- **Check:** one error record per such tick, with `sent` (sent in 24 h plus in flight), `cap`, `reserve` and `held` (email rows waiting).
- **Do:** nothing at once (see How held mail drains). If it repeats daily, move to Resend's paid tier and raise the cap.

## How held mail drains

Nothing to do. As sends older than 24 hours leave the window, the next tick claims waiting rows,
transactional first. If it repeats daily, move to Resend's paid tier and raise the cap.

## Operator step before deploy

Publish the Resend template `notification-digest-v1` from
`apps/api/templates/email/notification_digest.html`, subject "Your XLR8 FLO notifications". Until it
is published a digest fails permanently (outbox dead letter); transactional mail is not blocked.
