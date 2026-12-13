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

## OBS-002 coverage

| Area | Covered by |
|---|---|
| Storage, saturation, email delivery headroom | this monitor |
| Email bounces and complaints | `docs/ops/email-deliverability.md` |
| Database health | `/readyz`; size and compute here |
| Job backlog and failures | E19-S07 (business monitors) |
| Backup results | E19-S05 workflow's failed-run mail; E19-S07 |
| Availability, latency, errors | Cloud Run and Cloudflare built-in metrics only; no OpenTelemetry |
