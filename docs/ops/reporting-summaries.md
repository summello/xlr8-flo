# Reporting summaries

## What it is

A daily ledger summary: movement per project, currency, bucket and effective date, rebuilt from the
ledger, in original currencies. It serves organization and unit totals over a date range. It is
never the source of a balance: availability checks and life-to-date figures read `project_balance`.

## Freshness

Usually refreshed within 15 minutes of a change (the cron tick), and shown as stale until
refreshed. This is not a guaranteed bound: a busy tick leaves the job for a later one. Every figure
carries its status (`never`, `current`, `stale`) and as-of time, so a late refresh is never shown
as current. `GET /api/v1/reporting/summaries` returns the status (`report.view` at the organization).

## Monitor

`business_monitor=reporting_refresh_failed` (log, with `org_id` and the error class). The previous
rows and as-of time stay in place.

## Recovery

The next tick rebuilds a stale organization. To force a rebuild when nothing has changed, delete
the organization's `ledger_day` state row (in the summary state table); the next tick refreshes it.

## Who sees what

- Figures cover only the projects the reader may see (`report.view`; `ledger.read` for the budget
  summary), filtered in the query when read. No refresh is needed after a grant change.
- Organisation figures need an organisation-level grant.
- Summary status and as-of time are organisation-wide freshness metadata.
- Vendor tax/banking data and custom-field values never appear in reports.

## Drill-down

- `GET /api/v1/reporting/drill`: organization, units (BU or OU), projects, documents.
- A unit's figures are its own projects only; child units are listed beside them, not added in.
- The organization level needs an organization-level `report.view` grant.
- Figures are live; they are not read from the summary.
- A document the caller may not view is summed with its source type, without id or number.
- Transactions are the project ledger filtered by source (`source_type`, `source_id`); needs `ledger.read`.
