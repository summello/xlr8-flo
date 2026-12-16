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
- Any `report.view` grant, at any scope, reads the KPI names and definitions
  (`GET /api/v1/reporting/kpis/`).
- "Your projects" (`GET /api/v1/reporting/kpis/{code}/mine`, `/api/v1/reporting/time-series/mine`)
  is open to any `report.view` holder and covers exactly the projects that grant reaches.
- Summary status and as-of time are organisation-wide freshness metadata.
- Vendor tax/banking data and custom-field values never appear in reports.

## Drill-down

- `GET /api/v1/reporting/drill`: organization, units (BU or OU), projects, documents.
- A unit's figures are its own projects only; child units are listed beside them, not added in.
- The organization level needs an organization-level `report.view` grant.
- Figures are live; they are not read from the summary.
- A document the caller may not view is summed with its source type, without id or number.
- Transactions are the project ledger filtered by source (`source_type`, `source_id`); needs `ledger.read`.

## Time analysis

`GET /api/v1/reporting/time-series?grain=…&period=…` (E15-S05) returns one bucket per `year`, `quarter`, `fiscal_period`, `month`, `week` or `range` of the window `period` resolves to (RPT-004, BUD-009).
- `year` and `quarter` are **fiscal** (the fiscal calendar's start month; `fiscal_period` and `month` share bounds). Weeks are ISO 8601, Monday to Sunday (D-51).
- Amounts bucket by `effective_date` (a UTC calendar date), clipped to the window; empty buckets are `0.0000`. `period=life` allows `grain=range` only.
- Read from the daily summary with its `summary` status (`never` returns no buckets, `stale` returns figures with the status).
- Organisation and unit scopes are in the base currency at today's rate, each bucket converted on its own, so converted buckets may not sum to the converted longer window (D-52); no total is returned. A project is in its own currency.

## Dashboards

- Executive dashboard: **Reporting** (`/reporting`); needs `report.view` at the organization. Its units and projects open their own report pages.
- KPI cards are live; the "Movement Over Time" chart reads the daily summary and shows its status.
- Organisation and unit figures are in the base currency at today's rate; a project is in its own currency.
- Unit and project tables are by currency, not converted. Periods may not add up to the whole period (D-52).
- Saved report views are personal, per organisation, stored with grid preferences (`reporting.views`), at most 50 per person.
- A view keeps the report's target, grain and period only, never figures; opening it shows what the reader's own grants allow.
- Shared views are organisation records (`shared_view`), published, updated and retired by holders of `report.publish` at the organisation.
- Organization Administrator holds it by default; grant others a custom role assigned **at the organisation** (a unit-level assignment authorizes nothing).
- A reader lists a view, and a publisher changes it, only with `report.view` at its target. Views keep target, grain and period only.
- Retire is one-way and never deletes. Audit actions: `shared_view.publish`, `shared_view.update`, `shared_view.retire`.

## Exports

- **Export** (HTML, PDF, Excel) sits at the top of each report page, with the page's grain, period and dates. It needs the page's own `report.view` grant; the organisation export needs it at the organisation.
- One database snapshot per file: figures and tables are live at the generation time; "Movement Over Time" prints the summary's as-of.
- Every row is included, up to 5,000 table rows (`export_too_large` above that; the page then offers a background export).
- A direct download stores nothing server-side; each download writes one `report.export` audit row. Custom fields are never included.
- Dates are ISO 8601; numbers use the reader's decimal and group marks (three-digit grouping); Excel holds exact numeric amounts.


## Reporting dimensions

- A label group is a dimension when it is reportable, applies to projects and is not retired; restricted groups cannot be reportable.
- `GET /reporting/breakdown?group_id=` (or `/breakdown/mine`): a project under two tags is counted in both rows, so no total is given (D-64).
- Projects with no tag in the group form "(No value)"; `no_value=<group>` filters to them (D-65).
- A whole project tree follows its top-level project's tags (D-66).
- Filters `tag=` (at most 10) and `no_value=` (at most 5) apply to organisation, unit and "Your projects" reports, not to one project.
- Exports list the filters, and unit and project tables add one column per dimension with each project's own tags.
- On screen the **Filters** panel writes `tag=` and `no_value=` to the address; **Break down by** writes `by=` and shows no total.
- Personal and shared saved views keep the filters (not the breakdown axis).
- While filtered, a too-large export offers no background run, which cannot carry filters.
- A filter the reader cannot use shows an error on each panel; **Remove unavailable filters** drops it from the address.

## Home dashboard and Your projects

- The home page (`/`) layout is personal, per organisation, stored with grid preferences (`user_grid_preference`, `grid_id = dashboard.home`), at most 8 cards.
- A card is either the key figures of a scope (your projects, organisation, business unit or project) or one of your saved report views. It stores no figures.
- A card the reader may not see is left out; **Customise** lists it as not available so it can be removed.
- **Your projects** (`/reporting/mine`, needs `report.view` anywhere) covers only the projects the reader can read (D-35, D-56). It has no export and no drill tables.

## Background exports

- Over 5,000 rows, "Run in background" queues the export; the ceiling is 50,000 rows. At most 3 open per person.
- Jobs run on the 15-minute tick. Files sit in object storage under opaque keys for 7 days; the `report-export-purge` job then deletes them (`expired`).
- Only the requester lists, cancels or downloads, and downloading needs `report.view` at the report's target at that moment (otherwise 404).
- A queued export cancels at once; a running one stops at its next checkpoint.
- In-app notices: `report.export.ready`, `report.export.failed`.
- Stuck export: find the `job` row by `report_export.job_id`; failures after three attempts are in the dead-letter list. Monitors: `business_monitor=report_export_notice_failed` (failed, but no notice saved) and `report_export_stuck` (could not even be marked failed).

## reporting_refresh_failed

- **Severity:** warning. **Owner:** operator.
- **Means:** one organization's reporting summary could not be rebuilt. Previous rows stay, shown as stale.
- **Check:** the `error` class in the log line, then the API logs around it.
- **Do:** fix the cause; the next tick rebuilds. See Recovery above.

## report_export_notice_failed

- **Severity:** warning. **Owner:** operator.
- **Means:** a background export failed and the notice to its requester could not be saved.
- **Check:** the `export_id` and `error` class; the export shows as failed on the requester's exports page.
- **Do:** fix the cause of `error`; tell the requester to run the export again.

## report_export_stuck

- **Severity:** error. **Owner:** operator.
- **Means:** a background export failed on its last attempt and could not be marked failed.
- **Check:** the `job` row found through `report_export.job_id`, and the dead-letter list.
- **Do:** fix the cause of `error`; ask the requester to cancel the export and run it again.
