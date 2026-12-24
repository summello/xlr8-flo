# Business monitors

`POST /internal/jobs/business-monitors` runs daily at 06:30 UTC (Cloudflare Worker cron). It only reads and logs:
one ERROR record per non-zero figure per organization, with no names, amounts or emails. Demo organizations are
left out, except for `job_dead`.

Cloud Run log filter (all alerts and monitor failures):

```
"business_monitor="
```

Owner of every alert: the operator. `severity` in the message says how urgent it is: `error` the same day,
`warning` within the week.

A record with `error=<ExceptionClass>` means that monitor could not be read for that organization, and the cron run
failed (HTTP 503). Find the exception in the API logs, fix it, then wait for the next run.

## stuck_approvals

- **Severity:** warning. **Owner:** operator.
- **Means:** open approval tasks older than 7 days or past their due date.
- **Check:** with the `org_id`, the open `approval_task` rows of `running` instances; whether the step still has an
  eligible approver.
- **Do:** ask the organization's administrator to act, delegate, reassign or escalate. Never edit decisions by hand.

## unreconciled_balance

- **Severity:** error. **Owner:** operator.
- **Means:** the latest reconciliation drifted or failed, or none ran in 48 hours. `count` is the drift rows, at
  least 1.
- **Check:** `reconcile_run` (status, `error_class`, `started_at`) and `balance_drift_report` for the amounts; the
  02:30 cron run and the job queue.
- **Do:** find the cause of the difference. Corrections are reversal rows through the application; never update
  `project_balance` or the ledger by hand.

## expired_vendor_documents

- **Severity:** warning. **Owner:** operator.
- **Means:** expired vendor documents of required types.
- **Check:** the organization's vendor list, filtered to expired documents.
- **Do:** ask its vendor managers to collect and verify replacements.

## failed_transmissions

- **Severity:** error. **Owner:** operator.
- **Means:** emails or other external sends that gave up in the last 7 days, and purchase order sends that failed,
  bounced, drew a complaint or were suppressed.
- **`org_id=none`:** sign-up and password-reset mail, which belongs to no organization.
- **Check:** `outbox` rows in state `dead` (`last_error`); the purchase order's transmission log; the sending domain
  status.
- **Do:** fix the cause (provider, domain, address), then resend from the purchase order. Tell the organization when
  a vendor's address must change.

## job_dead

- **Severity:** error. **Owner:** operator. Logged when it happens, not by the daily run.
- **Means:** a background job used up its attempts, or its input was invalid. The record has `org_id`, `kind` and
  `job_id`, never the payload.
- **Demo organizations:** logged with `demo=True` and severity `warning`. Review within the week: the same bug may
  be in production.
- **Check:** the `job` row (`last_error`, `attempts`); the API logs around the time of the record.
- **Do:** fix the cause, then let the person start the work again (an export, an import, a report). Tell the
  organization when something they asked for did not finish.
