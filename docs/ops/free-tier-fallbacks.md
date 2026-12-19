# Free-tier dependencies: fallbacks (OPS-005)

Maximum tolerable outage is the plan's best-effort RTO (`docs/claude-plan.md` section 1.1, row 16)
for every dependency.

| Dependency | Fallback | Maximum tolerable outage |
|---|---|---|
| Cloud Run | Any container host (Fly, Hetzner + Podman, Oracle free VM); change the deploy script | 48 h |
| Neon | Any Postgres 17; change `DATABASE_URL` | 48 h |
| Cloudflare R2 | Any S3-compatible store; change endpoint and credentials | 48 h |
| Resend | SMTP or any provider; swap the `EmailSender` adapter | 48 h |
| Cloudflare Pages | Any static host; change the deploy script | 48 h |
| Cloudflare Worker (cron) and DNS | Any DNS host plus path routing in a reverse proxy on the container host | 48 h |
| Cloud Logging | The replacement host's collection of stdout | 48 h |
| GCP Secret Manager | The replacement host's secret store | 48 h |
| GitHub Actions | `flo check` and the deploy script run from the operator's machine | 48 h |
| Artifact Registry | Any OCI registry | 48 h |
| ECB reference feed | Another published daily reference source loaded in the same file shape; app behaviour unchanged | 48 h |
