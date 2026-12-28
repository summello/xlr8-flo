# Free-tier headroom (OPS-001, OBS-002)

The Worker cron calls `GET /internal/health/quota` every 15 minutes. Each run measures the metrics
below, stores the latest reading in `platform_quota_state` and logs an alert on a new crossing.

| Id | Source | Plan limit | Section 7 trigger |
|---|---|---:|---:|
| `neon_storage` | `pg_database_size` | 512 MB | 400 MB |
| `neon_compute` | Neon API, project `compute_time_seconds` this billing period | 100 h | 80 h |
| `cloud_run_requests` | Cloud Monitoring, this calendar month | 2M | 1.6M |
| `r2_storage` | R2 object listing | 10 GB | 8 GB |
| `email_sends` | `outbox`, rolling 24 hours | 100/day | 80/day |
| `artifact_registry` | Artifact Registry image sizes | 0.5 GB | 0.4 GB |
| `cloud_run_vcpu_seconds` | Cloud Monitoring CPU allocation time, this calendar month | 180,000 vCPU-s | none: the limit |
| `cloud_run_memory_gib_seconds` | Cloud Monitoring memory allocation time, this calendar month | 360,000 GiB-s | none: the limit |
| `email_sends_month` | `outbox`, since the 1st 00:00 UTC | 3,000/mo | none: the limit |
| `log_ingest_bytes` | Cloud Monitoring billed log bytes, this calendar month, whole project | 50 GiB/mo | none: the limit |
| `paying_customers` | tenants with `billing_status` active, demo excluded | none | 10 |
| `monthly_active_users` | distinct users of the last 30 days, demo excluded | none | 200 |

The `cloud_run_*_seconds`, `email_sends_month` and `log_ingest_bytes` rows are not graduation triggers
and are not on the operator dashboard. Their steps are shares of the free-tier limit itself.
`paying_customers` and `monthly_active_users` are the plan's headline graduation triggers, not
free-tier headroom, so section 2.2 below does not list them; the dashboard shows their figures. No log series at all is a failed reading, not zero.

## Coverage of `docs/claude-plan.md` section 2.2

OPS-001 is **partly** met: the rows below that say why are not measured.

| Concern | Measured by | Not measured, and why |
|---|---|---|
| Static web | | Pages builds: needs a Cloudflare API token |
| API compute | `cloud_run_requests`, `cloud_run_vcpu_seconds`, `cloud_run_memory_gib_seconds` | |
| Database | `neon_storage`, `neon_compute` | |
| Object storage | `r2_storage` | Class A and B operations: needs a Cloudflare API token |
| Email | `email_sends`, `email_sends_month` | |
| Cron | | Worker cron requests: needs a Cloudflare API token |
| DNS / TLS / WAF / CDN | | No numeric limit |
| Logs | `log_ingest_bytes` | |
| Secrets | | Versions and accesses: needs another IAM grant |
| CI | | Minutes are unmetered for this public repository |
| Registry | `artifact_registry` | |
| FX rates | | No numeric limit |

Readers: the operator, from Cloud Run logs and the route's JSON; the dashboard at `/operator/graduation` reads the table.
Only an MFA-enrolled sign-in whose email is listed in the repository variable `OPERATOR_EMAILS`
(space separated; empty means nobody) may open it; everyone else gets 404.

## Steps (share of the trigger)

| Step | Meaning | Do |
|---:|---|---|
| 60 | Watch | Check the growth rate |
| 80 | Plan | Read the metric's action and cost (section 7 of `docs/claude-plan.md`) |
| 90 | Act soon | Schedule the action |
| 100 | Trigger met | Carry out the action |

An alert is one ERROR log record starting `quota.alert`, with `metric`, `step`, `share_percent`,
`action` and `cost`. It is written once per upward crossing; a fall (new month, archive) is silent
and a later rise alerts again. There is no email. In Cloud Run logs, filter for `"quota.alert"`.
It cannot be silenced: raise the limit by graduating.

A failed collector keeps its last reading (`error = collector_failed`), the route answers 503 and
the Worker's cron run fails. `stale: true` means not measured for over 45 minutes. `neon_compute`
without `NEON_PROJECT_ID` and the API key is "Not measured", not zero.

At the **plan limit** of `r2_storage` or `neon_storage` (a fresh reading), attachment uploads answer
503. Reads, deletes and every other write continue.

Backup staleness (E19-S05) is **not** monitored here: the app holds no backup credentials.

`r2_storage` counts `flo-attachments` only. The free 10 GB covers both buckets, so after each nightly
backup `backup.yml` adds up `flo-backups` and `flo-attachments` and fails the run, which mails the
owner, at 80%. The backup itself is complete by then. **What to do:** shorten the `db/daily/` or
`db/monthly/` expiry in the retention policy, or move R2 to the paid plan.

`email_sends_month` includes sign-up mail whose expired request was removed since: the sweep adds
the messages it removes to `email_sent_removed`, a month and a number.

## OBS-002 coverage

| Area | Covered by |
|---|---|
| Storage, saturation, email delivery headroom | this monitor |
| Email bounces and complaints | `docs/ops/email-deliverability.md` |
| Database health | `/readyz`; size and compute here |
| Job backlog and failures | E19-S07 (business monitors) |
| Backup results | E19-S05 workflow's failed-run mail; E19-S07 |
| Availability, latency, errors | Cloud Run and Cloudflare built-in metrics only; no OpenTelemetry |

## quota.alert

- **Severity:** warning. **Owner:** operator.
- **Means:** a free-tier metric crossed a new step (60, 80, 90 or 100 percent).
- **Check:** `metric`, `step`, `share_percent` in the log line and the table above.
- **Do:** follow Steps above and the line's `action` and `cost`.

## quota_collection_failed

- **Severity:** error. **Owner:** operator.
- **Means:** a quota metric could not be read (log text `quota collection failed`); the route answers 503.
- **Check:** `metric` in the log line, its source in the table above, and that source's credentials and permissions.
- **Do:** restore access; the next 15-minute run clears it.
