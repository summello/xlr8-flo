# Operator documentation

The administrator guide is `docs/admin-guide.md`.

## Index

| File | What it covers |
|---|---|
| `acc-008-bid-evidence.txt` | Evidence file used by the keyboard walkthrough |
| `acc-008-walkthrough.md` | Keyboard-only walkthrough, project to issued purchase order |
| `attachment-scanning.md` | Attachment hash lookup, quarantine, turning it on, the path to full antivirus |
| `authorization.md` | Role grants, unit roll-down and global search |
| `business-monitors.md` | The daily business monitors and their alerts |
| `ci-gates.md` | CI gates, release controls and secret scanning |
| `custom-fields.md` | Custom fields, tags and label groups |
| `data-retention.md` | Retention periods, tenant deletion, legal hold, backup expiry |
| `delivery-status.md` | Delivery board, Mission Control and release steps |
| `email-deliverability.md` | Bounces, complaints and sending domains |
| `email.md` | Daily email cap and notification digests |
| `fixed-assets.md` | Fixed-asset register |
| `fleet-tooling.md` | The `flo` delivery commands |
| `free-tier-fallbacks.md` | What to do if a free-tier dependency goes away |
| `free-tier-headroom.md` | Quota monitoring and its alerts |
| `incidents.md` | Incidents and status communication |
| `manual-actuals.md` | Recording spend by hand |
| `mau.md` | Monthly active users |
| `notifications.md` | Notification catalogue and content rules |
| `performance-baseline.md` | Performance baseline at reference load |
| `plans.md` | Plan limits and how to raise them; billing status |
| `projects.md` | Project deletion |
| `purchase-orders.md` | Purchase order operator notes |
| `quick-start.md` | First steps for users and the onboarding tour |
| `reporting-summaries.md` | Reporting summaries and background exports |
| `restore-drills` | Restore drill records |
| `security-operations.md` | Cloudflare TLS and rate limit settings, app throttles |
| `screen-reader-review.md` | Screen-reader review script |
| `sonnet-round-churn.md` | Delivery analysis |
| `warehouses.md` | Warehouses and stock |
| `wcag-2.2-audit-2026-12.md` | WCAG 2.2 AA audit |

## AI assistants (`/api/v1/mcp`)

Read-only, off until `FLO_AI_ASSISTANTS_ENABLED` is set (`infra/SETUP.md`) and then per
organization. Limits: 30 calls a minute a connection, 1,000 a day an organization, 60 refused tokens
a minute a client address; the counts are per process and reset on restart. A failed tool logs
`assistant.tool_failed tool=<name> error=<exception class>` and nothing else; find the request by its
correlation id. Each call is one `assistant.tool_called` audit row. To stop it for everyone, unset
the variable and deploy.

## Operator commands

Run from `apps/api` with the environment the API uses (`DATABASE_URL` and the rest). Never paste a
password on the command line; the commands prompt for it.

| Command | Purpose |
|---|---|
| `python -m flo.api.health` | Run the API server (the container's entry point) |
| `python -m flo.kernel.migrate` | Apply database migrations (`--check` validates the chain only) |
| `python -m flo.kernel.storage` | Object storage smoke check (`ensure-bucket` creates the bucket) |
| `python -m flo.modules.org.bootstrap` | Create a tenant and its first administrator |
| `python -m flo.modules.org.deletion` | Legal hold, retention years, tenant deletion and its certificate (`data-retention.md`) |
| `python -m flo.modules.org.plans` | Raise or reset a tenant's plan limit (`set-limit`) |
| `python -m flo.modules.org.billing` | Record a tenant's billing status and period (`set`) |
| `python -m flo.modules.org.suspension` | Suspend or resume a tenant (`suspend`, `resume`) |
| `python -m flo.modules.org.features` | Turn a feature on or off for one tenant, or back to its default (`set`) |
| `python -m flo.modules.org.provisioning` | Withdraw a tenant that has no business records |
| `python -m flo.modules.org.trial` | Keep a trial on the free plan (`convert`; it does not start billing) or give it more days (`extend --days 1..90`) |
| `python -m flo.modules.org.demo` | Create the demo tenant (`create`) |
| `python -m flo.api.demo` | What `flo.modules.org.demo` runs |
| `python -m flo.api.walkthrough_seed` | Seed the local walkthrough tenant; refuses non-local databases |
| `python -m flo.modules.purchasing.fx` | One-time base-currency back-fill of purchase orders (`backfill`) |

## Alerts

Every alert line names its runbook (`runbook=`). Each alert has a `## <name>` section in this directory.
Filter Cloud Run logs by the first column.

| Cloud Logging filter | Alerts |
|---|---|
| `"business_monitor="` | the four in `business-monitors.md`, `reporting_refresh_failed`, `report_export_notice_failed`, `report_export_stuck`, `po_base_backfill_skipped`, `email_cap_reached`, `attachment_scan_stuck` |
| `"quota.alert"` | `quota.alert` |
| `"quota.plan_email_hold"` | `quota.plan_email_hold` |
| `"quota collection failed"` | `quota_collection_failed` |

`business_monitor=notification_digests` is an informational count, not an alert.
