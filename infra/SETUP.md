# Production environment setup

This runbook provisions the production contract used by `.github/workflows/ci.yml`: one GCP
project, Workload Identity Federation (WIF), Neon PostgreSQL 17 through its pooled endpoint,
private Cloudflare R2 storage, one Secret Manager secret per credential, Artifact Registry,
Cloud Run, Cloudflare Pages, and the single public origin `xlr8flo.summello.com`.

Run these steps from an operator workstation, never from a story worktree. Commands use placeholders
and resource identifiers only. Secret values are read directly from the macOS keychain into the
receiving provider; they are never placed in a file, command argument, shell variable, or terminal
output. Do not enable shell tracing while provisioning.

## 1. Record the non-secret identifiers

Choose these values once and substitute them consistently:

| Placeholder | Required value |
|---|---|
| `GCP_PROJECT_ID` | Globally unique GCP project id |
| `GCP_PROJECT_NUMBER` | Numeric project number shown after project creation |
| `GITHUB_OWNER/GITHUB_REPOSITORY` | Repository allowed to exchange GitHub OIDC tokens |
| `CLOUDFLARE_ACCOUNT_ID` | Account that owns the zone, R2, Worker, and Pages project |
| `R2_ACCOUNT_ID` | Account id used in `https://R2_ACCOUNT_ID.r2.cloudflarestorage.com` |
| `INITIAL_IMAGE_DIGEST` | A scanned `us-central1-docker.pkg.dev/...@sha256:...` API image |

The fixed resource names are:

- region `us-central1`
- Artifact Registry repository `flo`, image `flo-api`
- Cloud Run service `flo-api`, migration job `flo-migrate`
- runtime service account `flo-runtime`, deploy service account `flo-deploy`
- R2 bucket `flo-attachments`
- Pages project `flo-web`
- Secret Manager secrets `flo-database-url`, `flo-migrate-database-url`, `flo-origin-shared-secret`,
  `flo-r2-access-key-id`, `flo-r2-secret-access-key`, and `flo-resend-api-key`

## 2. Create and secure the GCP project

1. In the GCP console, create `GCP_PROJECT_ID`, attach the production billing account, and set a
   budget notification. A billing account is required to activate Cloud Run even while usage stays
   inside the free tier.
2. Select the project and enable the required APIs:

```bash
gcloud config set project GCP_PROJECT_ID
gcloud services enable \
  artifactregistry.googleapis.com \
  iamcredentials.googleapis.com \
  monitoring.googleapis.com \
  run.googleapis.com \
  secretmanager.googleapis.com \
  sts.googleapis.com
```

3. Create the Docker repository and the two service accounts:

```bash
gcloud artifacts repositories create flo \
  --repository-format=docker \
  --location=us-central1 \
  --description='XLR8 FLO production images'

gcloud iam service-accounts create flo-runtime \
  --display-name='XLR8 FLO Cloud Run runtime'
gcloud iam service-accounts create flo-deploy \
  --display-name='XLR8 FLO GitHub deployer'
```

4. Grant the runtime identity only the non-secret read roles needed by the quota collectors:

```bash
gcloud projects add-iam-policy-binding GCP_PROJECT_ID \
  --member='serviceAccount:flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com' \
  --role='roles/monitoring.viewer'
gcloud projects add-iam-policy-binding GCP_PROJECT_ID \
  --member='serviceAccount:flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com' \
  --role='roles/artifactregistry.reader'
```

5. Grant the deploy identity permission to update Cloud Run and push images. Grant service-account
   use on `flo-runtime` at that account, not project-wide:

```bash
gcloud projects add-iam-policy-binding GCP_PROJECT_ID \
  --member='serviceAccount:flo-deploy@GCP_PROJECT_ID.iam.gserviceaccount.com' \
  --role='roles/run.admin'
# repoAdmin, scoped to the flo repository only: the prune step deletes old images and writer cannot.
gcloud artifacts repositories add-iam-policy-binding flo --location=us-central1 \
  --member='serviceAccount:flo-deploy@GCP_PROJECT_ID.iam.gserviceaccount.com' \
  --role='roles/artifactregistry.repoAdmin'
# The Worker reaches Cloud Run over the public URL, so the service needs the public invoker.
# The origin shared secret, not IAM, gates access: requests without it get a uniform 404.
gcloud run services add-iam-policy-binding flo-api --region=us-central1 \
  --member=allUsers --role=roles/run.invoker
gcloud iam service-accounts add-iam-policy-binding \
  flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com \
  --member='serviceAccount:flo-deploy@GCP_PROJECT_ID.iam.gserviceaccount.com' \
  --role='roles/iam.serviceAccountUser'
```

No service-account JSON key is created or downloaded.

## 3. Configure GitHub Workload Identity Federation

1. Create a dedicated pool and GitHub OIDC provider. The repository condition is mandatory; it
   prevents an unrelated repository from presenting a valid GitHub token to this provider.

```bash
gcloud iam workload-identity-pools create github \
  --location=global \
  --display-name='GitHub Actions'

gcloud iam workload-identity-pools providers create-oidc github \
  --location=global \
  --workload-identity-pool=github \
  --display-name='GitHub repository provider' \
  --issuer-uri='https://token.actions.githubusercontent.com' \
  --attribute-mapping='google.subject=assertion.sub,attribute.repository=assertion.repository,attribute.ref=assertion.ref' \
  --attribute-condition="assertion.repository == 'GITHUB_OWNER/GITHUB_REPOSITORY'"
```

2. Allow only that repository principal set to impersonate `flo-deploy`:

```bash
gcloud iam service-accounts add-iam-policy-binding \
  flo-deploy@GCP_PROJECT_ID.iam.gserviceaccount.com \
  --role='roles/iam.workloadIdentityUser' \
  --member='principalSet://iam.googleapis.com/projects/GCP_PROJECT_NUMBER/locations/global/workloadIdentityPools/github/attribute.repository/GITHUB_OWNER/GITHUB_REPOSITORY'
```

3. Record the provider resource name without exposing a credential:

```bash
gcloud iam workload-identity-pools providers describe github \
  --location=global \
  --workload-identity-pool=github \
  --format='value(name)'
```

## 4. Create Neon and capture only the pooled URL

1. In the Neon console, create the production project on PostgreSQL 17 in the region closest to
   `us-central1`. Create the production database and a least-privilege application role.
2. Open **Connect**, select the application role and database, enable **Pooled connection**, and
   require TLS. The hostname must contain `-pooler.` and the URL must include `sslmode=require`.
   A hostname without `-pooler` is the session endpoint and is forbidden: the API rejects it at
   startup. Transaction pooling is compatible with tenant RLS because the application uses
   `SET LOCAL`; session-scoped `SET` is blocked by CI.
3. Store the complete pooled URL in the macOS keychain without printing it:

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_DATABASE_URL -w
# The login that runs migrations ("Database logins"):
security add-generic-password -U -a "$USER" -s FLO_PROD_MIGRATE_DATABASE_URL -w
```

Paste the value only at the hidden keychain prompt.

## 5. Create the private R2 bucket and scoped token

1. In Cloudflare **R2 Object Storage**, create bucket `flo-attachments` in the automatic location.
2. Keep public development URLs disabled, attach no public custom domain, and confirm the bucket
   has no public access policy.
3. Create an R2 API token scoped to **Object Read & Write** on the single `flo-attachments` bucket.
   Do not grant account-wide bucket administration.
4. At the one-time credential display, place each value in its own keychain item:

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_R2_ACCESS_KEY_ID -w
security add-generic-password -U -a "$USER" -s FLO_PROD_R2_SECRET_ACCESS_KEY -w
```

5. Record the non-secret S3 endpoint as
   `https://R2_ACCOUNT_ID.r2.cloudflarestorage.com`. The runtime uses region `auto` and bucket
   `flo-attachments`.
6. Create a random origin-authentication value of at least 32 bytes in a password manager, then
   paste it only at this hidden keychain prompt:

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_ORIGIN_SHARED_SECRET -w
```

   This value is shared only by Cloud Run and the Cloudflare Worker. It is never sent to a browser.

7. Create a Resend API key restricted to sending mail for the production account and place it in
   the keychain without printing it. The checked-in runtime configuration selects Resend; local
   development selects SMTP and Mailpit instead.

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_RESEND_API_KEY -w
```

   The send key stays send-only. The sending-domain check (E13-S10) uses a second, **full-access**
   Resend key that only that check reads (already created):

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_RESEND_DOMAIN_API_KEY -w
```

   Create a Resend webhook to `https://xlr8flo.summello.com/api/v1/webhooks/email` for
   `email.delivered`, `email.bounced`, `email.complained`, `email.failed` and `email.suppressed`,
   and store the signing secret Resend shows:

```bash
security add-generic-password -U -a "$USER" -s FLO_PROD_RESEND_WEBHOOK_SECRET -w
```

   The domain id is not secret: `RESEND_DOMAIN_ID` is `f71820d9-2fda-486d-8bcd-48c1390a009e`
   (domain `mail.summello.com`), set by the deploy. The automated check covers SPF and DKIM only.
   **DMARC is a manual step:** publish a `_dmarc` TXT record for the sending domain, then verify it
   by hand (`dig +short TXT _dmarc.<domain>`). Until SPF and DKIM both read `pass`, purchase order
   email is refused. Administrators see SPF and DKIM at `/admin/sending-domain` and can queue a check
   there at most once a minute.

## 6. Create one Secret Manager secret per value

Create ten secret resources (the tenth, `flo-neon-api-key`, is described below). Pipe each keychain value directly into a new version, and generate
the 32-byte urlsafe-base64 MFA encryption key directly into Secret Manager:

```bash
gcloud secrets create flo-database-url --replication-policy=automatic
gcloud secrets create flo-migrate-database-url --replication-policy=automatic
gcloud secrets create flo-origin-shared-secret --replication-policy=automatic
gcloud secrets create flo-r2-access-key-id --replication-policy=automatic
gcloud secrets create flo-r2-secret-access-key --replication-policy=automatic
gcloud secrets create flo-resend-api-key --replication-policy=automatic
gcloud secrets create flo-resend-domain-api-key --replication-policy=automatic
gcloud secrets create flo-resend-webhook-secret --replication-policy=automatic
python3 -c "import os,base64;print(base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('='))" \
  | gcloud secrets create flo-mfa-encryption-key --replication-policy=automatic --data-file=-

security find-generic-password -a "$USER" -s FLO_PROD_DATABASE_URL -w \
  | gcloud secrets versions add flo-database-url --data-file=-
# The login that runs migrations has its own keychain item, never the API's ("Database logins" below).
security find-generic-password -a "$USER" -s FLO_PROD_MIGRATE_DATABASE_URL -w \
  | gcloud secrets versions add flo-migrate-database-url --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_ORIGIN_SHARED_SECRET -w \
  | gcloud secrets versions add flo-origin-shared-secret --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_R2_ACCESS_KEY_ID -w \
  | gcloud secrets versions add flo-r2-access-key-id --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_R2_SECRET_ACCESS_KEY -w \
  | gcloud secrets versions add flo-r2-secret-access-key --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_RESEND_API_KEY -w \
  | gcloud secrets versions add flo-resend-api-key --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_RESEND_DOMAIN_API_KEY -w \
  | gcloud secrets versions add flo-resend-domain-api-key --data-file=-
security find-generic-password -a "$USER" -s FLO_PROD_RESEND_WEBHOOK_SECRET -w \
  | gcloud secrets versions add flo-resend-webhook-secret --data-file=-
```

**Neon compute monitor (`flo-neon-api-key`).** Create the secret **before** the next deploy: a
missing secret fails it. In the Neon console create a **read-only** API key scoped to the production
project only, store it in the keychain as `FLO_PROD_NEON_API_KEY`, then:

```bash
gcloud secrets create flo-neon-api-key --replication-policy=automatic
security find-generic-password -a "$USER" -s FLO_PROD_NEON_API_KEY -w \
  | tr -d '\n' | gcloud secrets versions add flo-neon-api-key --data-file=-
```

Set the project id as the repository **variable** `NEON_PROJECT_ID` (it is not secret). Without it
the metric reads "Not measured". Secret Manager's free tier counts active versions: disable old ones.

Grant `flo-runtime` access on each secret resource, not all secrets in the project:

```bash
for secret_name in flo-database-url flo-migrate-database-url flo-origin-shared-secret flo-r2-access-key-id flo-r2-secret-access-key flo-resend-api-key flo-resend-domain-api-key flo-resend-webhook-secret flo-mfa-encryption-key flo-neon-api-key; do
  gcloud secrets add-iam-policy-binding "$secret_name" \
    --member='serviceAccount:flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com' \
    --role='roles/secretmanager.secretAccessor'
done
```

Retain the MFA encryption key: losing it makes stored MFA factors unreadable. Do not replace it
with a freshly generated key during routine deployment.

The application reads process environment injected by Cloud Run. It has no secrets-file setting
and never calls Secret Manager directly. Rotation of the origin secret must update both the GCP
secret version and the Cloudflare Worker secret binding before the old Cloud Run revision is
retired. Never edit an ordinary config file.

## 7. Bootstrap the Cloud Run migration job

The deploy workflow updates this job to the newly scanned image digest before every execution. It
must exist before the first `main` deploy. `INITIAL_IMAGE_DIGEST` must be an immutable, scanned
application image containing the migration command delivered by the deployment story.

```bash
gcloud run jobs create flo-migrate \
  --region=us-central1 \
  --image=INITIAL_IMAGE_DIGEST \
  --service-account=flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com \
  --set-secrets=DATABASE_URL=flo-migrate-database-url:latest \
  --command=python \
  --args=-m,flo.kernel.migrate \
  --max-retries=0 \
  --task-timeout=10m
```

Describe the job and confirm the image contains `@sha256:`, the runtime account is `flo-runtime`,
and `DATABASE_URL` is a `secretKeyRef`; no secret value should appear:

```bash
gcloud run jobs describe flo-migrate --region=us-central1 --format=yaml
```

## 8. Configure GitHub deployment settings

In **Repository settings → Secrets and variables → Actions**, create only these repository secrets:

| Secret | Value |
|---|---|
| `GCP_WIF_PROVIDER` | Full WIF provider resource name from step 3 |
| `GCP_DEPLOY_SA` | `flo-deploy@GCP_PROJECT_ID.iam.gserviceaccount.com` |
| `GCP_PROJECT` | `GCP_PROJECT_ID` |
| `CLOUDFLARE_API_TOKEN` | Token scoped to Workers scripts/routes and the `flo-web` Pages project |
| `CLOUDFLARE_ACCOUNT_ID` | Owning Cloudflare account id |

Create these repository variables:

| Variable | Value |
|---|---|
| `R2_ENDPOINT_URL` | `https://R2_ACCOUNT_ID.r2.cloudflarestorage.com` |
| `CLOUD_RUN_ORIGIN` | The `https://...run.app` origin after the first service creation |

The GCP values are identifiers, not credentials. A `credentials_json` input or service-account key
is not part of this deployment. Do not add either one, the Neon URL, or either R2 key to GitHub.

## 9. Create Cloudflare Pages, Worker access, and DNS

1. In Cloudflare Pages, create project `flo-web`. Production assets are uploaded by Wrangler; do
   not connect a second automatic Git build.
2. Create a Cloudflare API token limited to this account with Pages edit, Workers Scripts edit,
   Workers Routes edit, and Zone read. Store it only in the GitHub secret from step 8.
3. Attach `xlr8flo.summello.com` as the `flo-web` custom domain. If Cloudflare does not create it
   automatically, add a proxied CNAME record named `xlr8flo` targeting `flo-web.pages.dev`.
4. The checked-in `infra/cloudflare/wrangler.toml` deploys the more-specific
   `xlr8flo.summello.com/api/*` Worker route. All unmatched paths continue to Pages. `workers_dev`
   stays disabled; do not create a second public API hostname.
5. From a clean checkout with `apps/web` dependencies installed, copy the same origin secret into
   the Worker's encrypted `ORIGIN_SHARED_SECRET` binding without printing it or writing a file:

```bash
security find-generic-password -a "$USER" -s FLO_PROD_ORIGIN_SHARED_SECRET -w \
  | npx wrangler secret put ORIGIN_SHARED_SECRET --config infra/cloudflare/wrangler.toml
```

   `wrangler.toml` declares this binding as required, so later deploys fail closed if it is absent.
   Wrangler preserves encrypted secret bindings across ordinary code deploys. The Worker overwrites
   any caller-supplied `X-FLO-Origin-Secret` header on every proxied request.
6. The same Worker has a 15-minute Cron Trigger (not one-minute: every tick wakes Neon, and a
   one-minute tick kept the free-plan compute on 24/7 until its monthly quota ran out on
   19 Nov 2026) and calls `/internal/health/quota` followed by
   `POST /internal/jobs/tick` from its scheduled handler with the encrypted binding. The tick is
   bounded to 50 seconds and drains the Postgres `SKIP LOCKED` queue and transactional outbox; no
   daemon or Redis service exists. This is the scheduler selected by D-08; do not create a second
   Google Cloud Scheduler job. Confirm **Workers & Pages → flo-api-proxy →
   Triggers** shows `*/15 * * * *` and **Settings → Variables and Secrets** shows
   `ORIGIN_SHARED_SECRET` as encrypted.
7. In **SSL/TLS**, select **Full (strict)**. Enable **Always Use HTTPS**. After the Pages certificate
   is active and HTTPS has been stable, enable HSTS with a conservative max-age; include subdomains
   only when every subdomain is HTTPS-ready.

Cloud Run ingress remains `all` because a Cloudflare Worker is not a Google load balancer. The
shared-secret dependency returns the same HTTP 404 for every request to the default `run.app` URL
that lacks the Worker header, closing that bypass without a paid load balancer. Do not switch to
`internal-and-cloud-load-balancing`; it would break every `/api/*` request.

## 10. First release and service configuration

Push to `main` only through the milestone pull request. The deploy job authenticates through WIF,
scans the local image, pushes it, resolves its digest, updates and executes `flo-migrate`, and then
deploys `flo-api` with:

- 1 GiB memory, 2 CPUs, concurrency 80, minimum instances 0
- runtime identity `flo-runtime`
- nine Secret Manager references, including `flo-neon-api-key`: `flo-database-url`, `flo-origin-shared-secret`,
  `flo-r2-access-key-id`, `flo-r2-secret-access-key`, `flo-resend-api-key`,
  `flo-resend-domain-api-key`, `flo-resend-webhook-secret`, and
  `flo-mfa-encryption-key`, never literal secret environment values
- R2 endpoint/bucket/region and GCP resource identifiers as ordinary non-secret variables
- immutable `@sha256:` image reference

If this is the first service creation, copy its HTTPS `run.app` origin into the GitHub repository
variable `CLOUD_RUN_ORIGIN`, then re-run the failed deploy job. Do not put that hostname in a
`VITE_` variable or browser bundle.

The SPA is built once by the `frontend-build` job (main pushes and `main`/`milestone/*` dispatches only,
when `apps/web` changed) and uploaded as the `web-dist` artifact with a `dist.sha256` manifest. The deploy
job downloads it from the same run, verifies the manifest, runs the bundle guards (secret marker, GCP
project id, Cloud Run host, absolute API URL) against those bytes, and uploads that bundle. It runs no
`npm ci` or `vite build`; a failed `frontend-build` stops the deploy.

The migration job alone reads `flo-migrate-database-url`; the service never does ("Database logins").

The fixed release order is:

1. Scan the built image and generate its SBOM.
2. Push it and resolve the immutable digest.
3. Update and execute `flo-migrate --wait`.
4. Deploy `flo-api` only after the migration exits zero.
5. Run `prune_registry.py`, which deletes older versions, lists again, and fails unless the expected
   three newest available digests remain.
6. Deploy the path-scoped Worker and Pages assets.

## 11. Verify Neon, R2, quotas, registry, and secret handling

Run these checks from the operator workstation after a successful deployment.

### Immutable image and pooled Neon

```bash
gcloud run services describe flo-api --region=us-central1 \
  --format='value(spec.template.spec.containers[0].image)'
curl --fail --silent --show-error https://xlr8flo.summello.com/api/readyz
```

The image must contain `@sha256:`. Readiness must return HTTP 200 with `database` and `storage`
reported as `ok`. In Neon **Monitoring → Connections**, verify application connections use the
pooled endpoint. The application config guard independently rejects a Neon hostname without
`-pooler`.

### R2 round-trip through the Storage port

Create a one-off job using the serving digest and the same secret references. It runs
`python -m flo.kernel.storage`, which writes random bytes through the `Storage` port, reads and
compares them, and deletes the object in a `finally` block. It prints no SDK exception details.

```bash
gcloud run jobs create flo-storage-smoke \
  --region=us-central1 \
  --image="$(gcloud run services describe flo-api --region=us-central1 --format='value(spec.template.spec.containers[0].image)')" \
  --service-account=flo-runtime@GCP_PROJECT_ID.iam.gserviceaccount.com \
  --set-secrets=S3_ACCESS_KEY_ID=flo-r2-access-key-id:latest,S3_SECRET_ACCESS_KEY=flo-r2-secret-access-key:latest \
  --set-env-vars="S3_ENDPOINT_URL=https://R2_ACCOUNT_ID.r2.cloudflarestorage.com,S3_BUCKET=flo-attachments,S3_REGION=auto" \
  --command=python \
  --args=-m,flo.kernel.storage \
  --max-retries=0
gcloud run jobs execute flo-storage-smoke --region=us-central1 --wait
gcloud run jobs delete flo-storage-smoke --region=us-central1 --quiet
```

The execution must print `storage round-trip passed and the smoke object was deleted`. Confirm the
R2 bucket has no `operator-smoke/` object afterward.

### Quota document and alert actions

```bash
curl --fail --silent --show-error \
  https://xlr8flo.summello.com/api/internal/health/quota
```

The document must contain exactly `neon_storage`, `neon_compute`, `cloud_run_requests`,
`r2_storage`, `artifact_registry` and `email_sends`. Metrics, steps, actions, costs and the
`quota.alert` log record are in `docs/ops/free-tier-headroom.md`; fallbacks are in
`docs/ops/free-tier-fallbacks.md`.

The Cloudflare Cron Trigger calls this endpoint every 15 minutes through the scheduled Worker
handler. The edge Worker adds the same encrypted header for manual and scheduled calls; the value
never appears in this command, the response, or Worker logs.

### Registry pruning after four deploys

After four successful deploys, list the versions:

```bash
gcloud artifacts docker images list \
  us-central1-docker.pkg.dev/GCP_PROJECT_ID/flo/flo-api \
  --sort-by='~UPDATE_TIME' \
  --format='table(version,updateTime,imageSizeBytes)'
```

Exactly three digests must remain. The deploy job itself verifies the same condition after every
delete; a successful delete command that leaves an image behind makes the job fail.

### Secret non-disclosure

```bash
gcloud run services describe flo-api --region=us-central1 --format=yaml
gcloud run jobs describe flo-migrate --region=us-central1 --format=yaml
```

The documents may show secret resource names and versions, but never values. Search the deployment
logs and API error bodies for neither the Neon hostname/user nor either R2 credential. Do not run
`env`, `printenv`, shell tracing, SDK wire logging, or a command that renders a secret version. API
collector failures return a generic RFC 9457 503 and log only the failed metric name.

Resolve the non-secret `run.app` URL and prove direct callers cannot discover either the public or
internal API paths. Both calls must return HTTP 404 and must not open a Neon connection; the edge
request with the Worker's correct binding must still return HTTP 200:

```bash
curl --silent --output /dev/null --write-out '%{http_code}\n' \
  "$(gcloud run services describe flo-api --region=us-central1 --format='value(status.url)')/healthz"
curl --silent --output /dev/null --write-out '%{http_code}\n' \
  -H 'X-FLO-Origin-Secret: deliberately-wrong' \
  "$(gcloud run services describe flo-api --region=us-central1 --format='value(status.url)')/internal/health/quota"
curl --fail --silent --show-error \
  https://xlr8flo.summello.com/api/internal/health/quota
```

## 12. Edge verification

From outside the Cloudflare and GCP networks:

```bash
curl --head http://xlr8flo.summello.com
curl --head https://xlr8flo.summello.com
curl --fail --silent --show-error https://xlr8flo.summello.com/api/healthz
```

The HTTP request must redirect to HTTPS, the HTTPS response must include
`Strict-Transport-Security`, and the API request must return the Cloud Run health document through
the same origin. Same-origin responses must not contain CORS headers.

## 13. Rollback

### API traffic

List revisions and identify the revision immediately before the current one:

```bash
gcloud run revisions list --service=flo-api --region=us-central1 \
  --sort-by='~metadata.creationTimestamp' \
  --format='table(metadata.name,status.conditions[0].status,metadata.creationTimestamp)'
```

Move all traffic to that revision:

```bash
gcloud run services update-traffic flo-api --region=us-central1 \
  --to-revisions=PREVIOUS_REVISION=100
```

Confirm `/readyz`, `/internal/health/quota`, and the application smoke path. Traffic rollback does
not reverse a database migration, so every production migration must remain backward-compatible
with the previously serving revision.

### Pages and Worker

In Cloudflare **Workers & Pages → flo-web → Deployments**, select the previous successful production
deployment and choose **Rollback to this deployment**. If the Worker caused the incident, redeploy
the last known-good repository commit with its checked-in `infra/cloudflare/wrangler.toml`; do not
edit the route ad hoc in the dashboard. Re-run all three edge checks after rollback.

### Failed migration

The workflow uses `gcloud run jobs execute flo-migrate --wait` before `gcloud run deploy`. A
non-zero migration therefore skips the new service revision and leaves existing traffic unchanged.
Inspect the job execution, correct the migration in a new commit, and redeploy. Never bypass the job
or manually point traffic at the unserved image.

### Rehearse on a staging branch first

Migrations and the bootstrap command change the production database. Rehearse both on a
disposable Neon branch before running them against production:

1. In the Neon console, open the production project, create a branch named `staging` from
   the production branch, and copy its **pooled** connection string (strip any trailing
   `&channel_bin` fragment the console truncates).
2. Keep it apart from production: macOS keychain item `FLO_STAGING_DATABASE_URL` and Secret
   Manager secret `flo-database-url-staging`, created exactly like `flo-database-url`
   (see the secrets section above). Never reuse the production names.
3. Run the pending migrations and the bootstrap command (next section) as a Cloud Run job or
   locally with `DATABASE_URL` read from the staging keychain item at the point of use. Locally
   the migration runner defaults to the container path `/app/migrations`, so set
   `MIGRATIONS_DIR` to the repository's `migrations` folder first:

   ```sh
   cd apps/api
   export MIGRATIONS_DIR="$PWD/../../migrations"
   uv run python -m flo.kernel.migrate --check
   DATABASE_URL="$(security find-generic-password -a "$USER" -s FLO_STAGING_DATABASE_URL -w)" \
     uv run python -m flo.kernel.migrate
   ```

   Check the exit code, then sign in against it if a staging deploy exists.
4. Only when the rehearsal is clean, repeat against production. If the rehearsal fails or
   leaves the branch in a bad state, delete the branch and recreate it from production.

The branch shares the project's 512 MB storage allowance, so delete it when you are done
rather than leaving it to grow. A full second environment (another Cloud Run service, R2
bucket and Worker route) waits for the graduation trigger.

### Bootstrap the first tenant

After applying migrations, run the operator command against the disposable local
stack, or execute it as the command of a Cloud Run job using the API image:

```sh
python -m flo.modules.org.bootstrap --org-name "Example" --org-code EXAMPLE --admin-email admin@example.com
```

The job command/args are `python`, `-m`, `flo.modules.org.bootstrap`, followed by
those organization and email options. Bind `DATABASE_URL` and the one-time
`FLO_BOOTSTRAP_PASSWORD` through the job's existing secret bindings; never put the
password in job arguments. Locally, omit `FLO_BOOTSTRAP_PASSWORD` to use the
no-echo prompt. Optional `--base-currency` accepts an ISO 4217 code.

The command commits the organization, code registry, identity, membership,
administrator grant and audit evidence together. The administrator must sign in
and enroll MFA before using tenant routes. A repeated code with the original
administrator is a no-op (exit 0); another administrator exits 3. Invalid code,
currency or password exits 2. A database failure exits 1 without partial state.

Bootstrap also seeds neutral master data in the same transaction: units of measure `EA`, `HR`, `DAY`,
`M`, `KG`, `L`, `M2`, `LOT` and payment terms `DUE`, `NET30`, `NET45`, `NET60`. It seeds no tax code,
account, department or category, and **no approval workflow**: publish one per document type before
first use (next section, D-M2-21).

A mistyped code is undone before first use with
`python -m flo.modules.org.provisioning withdraw --org-code CODE --confirm CODE`. It keeps the rows
(audit is append-only) but frees the code, removes memberships, revokes sessions and invitations, and
dead-letters queued work. Exit 3 means the tenant already has business records (a project, requisition,
RFQ, purchase order, ledger entry, vendor, asset, import, stock movement or count, budget change or
approval) or a legal hold (release it first); 4 unknown code; 5 work in progress, retry in a few minutes. Bootstrapping the freed code
again with the same email re-attaches that administrator and keeps the old password; a forgotten one
is reset at `/forgot-password`.

## Database logins

Row-level security is inert for a login with `BYPASSRLS`, so the API and the migrations log in
separately. The arrangement once all the steps below are done:

| Login | Attributes | Used by |
|---|---|---|
| `flo_api` | `LOGIN NOBYPASSRLS`, owns every table | the API (`flo-database-url`) |
| `flo_app` | `BYPASSRLS`, member of `flo_api` | migrations only (`flo-migrate-database-url`) |
| `flo_backup` | `BYPASSRLS`, read only | backups ("Backups and restore drills") |

`flo_api` owns the tables because the application creates the monthly `audit_log` partitions and
their policies at run time. Forced row-level security still applies to an owner without `BYPASSRLS`.
Migrations read across tenants, so they fail under `flo_api`; after each revision the runner hands
what it created to the owner of `schema_migration`.

In order:

1. **Before merging the change that adds this section:** create the secret
   `flo-migrate-database-url`, holding the connection URL of `flo_app`, readable by `flo-runtime`
   (section 6). Keep that URL in the keychain as `FLO_PROD_MIGRATE_DATABASE_URL`.
   The deploy fails without the secret. Nothing else changes yet.
2. **After a successful deploy, rehearsed on a staging branch first**, connected as `flo_app`:

   ```sql
   CREATE ROLE flo_api LOGIN NOBYPASSRLS PASSWORD '...';
   GRANT flo_api TO flo_app WITH INHERIT TRUE, SET TRUE;
   GRANT CREATE, USAGE ON SCHEMA public TO flo_api;
   REASSIGN OWNED BY flo_app TO flo_api;
   ```

   Create the role with SQL: a role created in the Neon console gets `BYPASSRLS`.
3. Check. Both rows must show `rolsuper` false, and `flo_api` must show `rolbypassrls` false:

   ```sql
   SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN ('flo_api', 'flo_app');
   ```

   Then, connected as `flo_api`, `SELECT count(*) FROM role;` must be refused.
4. Store the `flo_api` pooled URL in the keychain as `FLO_PROD_DATABASE_URL`, add it as a new version of
   `flo-database-url`, and deploy a new revision. Leave `FLO_PROD_MIGRATE_DATABASE_URL` and its secret as
   they are: swapped, the API would bypass row-level security without an error.
5. **To undo:** make the previous secret version current again and redeploy. `flo_app` still works,
   because it is a member of `flo_api`.

`ALTER DEFAULT PRIVILEGES` covers only tables created by the login that runs it. Both logins create
tables, so run the two `flo_backup` default-privilege statements once as `flo_app` and once as
`flo_api`.

## Self-serve signup (E18-S02)

The sign-up form takes no password: the person who opens the emailed link sets it and accepts the
terms (`POST /api/v1/signup/verify`). Downgrading migration `20261219_0148` deletes pending signups.

**Do not turn it on yet:** the web app has no `/signup` or `/verify` screen, so the emailed link
cannot be completed (E30-S10 builds them).

Off by default. Before turning it on, create the `signup-verify-v1` (variables `verify_url`,
`expires_hours`) and `signup-existing-v1` (`sign_in_url`) templates in the Resend dashboard, then
set the repository variables `FLO_SIGNUP_ENABLED` to `true` and `FLO_SIGNUP_TERMS_VERSION` to the
published terms, and deploy. Never set them on the service by hand: each deploy replaces every
variable there. To change a limit, add it to `--set-env-vars` in `.github/workflows/ci.yml`. Limits: `FLO_SIGNUP_IP_LIMIT`, `_DOMAIN_LIMIT`,
`_EMAIL_LIMIT`, `_VERIFY_IP_LIMIT`, `_RATE_WINDOW_SECONDS`, `_RESEND_SECONDS`, `_TOKEN_TTL_SECONDS`,
`_TERMS_VERSION` (each prefixed `FLO_SIGNUP`). Refresh the disposable-domain list by replacing
`kernel/identity/data/disposable_domains.txt` from the source named in its header.

## Trials (E30-S09)

Off by default; screens come later. With it on, **every** self-serve sign-up makes a 30-day trial
(3 users, 10 projects, 100 MB of files, 100 notification emails a month). Before setting
`FLO_TRIAL_ENABLED`, in this order:

1. Create the Resend templates, from `apps/api/templates/email/trial_*.html`: `trial-ending-v1`
   (variables `days_left`, `ends_on`, `link`), `trial-ended-v1` (`read_until`, `delete_on`, `link`)
   and `trial-deletion-v1` (`delete_on`, `link`). Without them a notice fails like any missing
   template, shows in the dead-mail monitor, and no trial is ever deleted.
2. Publish the terms and set `FLO_SIGNUP_TERMS_VERSION`.
3. Switch sign-up on (`FLO_SIGNUP_ENABLED`).
4. Set the repository variable `FLO_TRIAL_ENABLED` to `true` and deploy.

The API refuses to start with trials on while sign-up is off, the terms version ends in `-draft` or
`MFA_ENCRYPTION_KEY` is missing. That key also keys the one-trial-per-person hashes: **changing it
forgets every claim.**

## Sign in with Google (E30-S08)

Off by default. The web app has no button yet (E30-S10). Before turning it on:

1. In the Google Cloud console, under "Google Auth Platform", configure the consent screen (External,
   scopes `openid`, `email`, `profile` only) and create an OAuth client of type "Web application" with
   the authorised redirect address `https://xlr8flo.summello.com/api/v1/auth/google/callback`.
2. Store the client id and secret, never in the repository. `read -rs` keeps them out of the history:

   ```sh
   for name in flo-google-client-id flo-google-client-secret; do
     gcloud secrets create "$name" --replication-policy=automatic
     gcloud secrets add-iam-policy-binding "$name" \
       --member="serviceAccount:flo-runtime@${GCP_PROJECT}.iam.gserviceaccount.com" \
       --role=roles/secretmanager.secretAccessor
     read -rs "value?$name: "; printf '%s' "$value" | gcloud secrets versions add "$name" --data-file=-
   done
   ```

3. Create the `google-connected-v1` and `google-disconnected-v1` templates (variable `sign_in_url`) in
   the Resend dashboard, from `apps/api/templates/email/google_*.html`.
4. Set the repository variable `FLO_GOOGLE_SIGN_IN_ENABLED` to `true` and deploy. The deploy names the
   two secrets only then; the API refuses to start with the setting on and either value empty.

Switching it off again (set the variable to `false`, deploy) makes `start`, `callback` and `disconnect`
answer 404. People without a password then use "Forgot your password?" to set one. Nothing is deleted,
so switching it on again restores their link. Downgrading migration `20261226_0157` is refused while any
account has no password.

## AI assistants (E30-S14)

Off by default. Before turning it on:

1. Create the `assistant-connected-v1` template in the Resend dashboard (variables `client_name`,
   `client_host`, `sign_in_url`), from `apps/api/templates/email/assistant_connected.html`.
2. Set the repository variable `FLO_AI_ASSISTANTS_ENABLED` to `true` and deploy. The deploy also needs
   the Worker routes for the two `/.well-known/` paths (`infra/cloudflare/wrangler.toml`).

Setting it back to `false` and deploying makes every assistant route answer 404 and stops existing
tokens. Each organization still has to switch it on for itself.

## Create the demo tenant (E18-S09)

Run once against the deployment's pooled `DATABASE_URL` (and its storage settings), from `apps/api`:
`python -m flo.modules.org.demo create [--org-code DEMO]`. It asks for the password of the demo accounts
(or reads `FLO_DEMO_PASSWORD`). Sign in as `demo.admin@example.com` and enroll MFA. All data is
synthetic and marked `Demo`; it sends at most 10 emails a day. Exit 3 means the code exists. After a
failed run (exit 1) the tenant is partial: run again with another `--org-code`, whose addresses
carry the code (`demo.admin.<code>@example.com`). Never point a worktree at Neon for this.

## Publish approval workflows before first use (D-M2-21)

A new tenant has no approval workflow, and the system refuses to act as if it had one. Until an
administrator publishes a workflow for the document type, these actions answer 409
`workflow_not_set_up` and write nothing: submitting a project, a requisition or a Project Request,
and requesting a budget allocation, adjustment or transfer. Publish one workflow each for
`project`, `requisition`, `project_request` and `budget_change` (Settings, Approval workflows)
before the first user works. Budget allocations, including imported rows, now create pending
requests and post only when approved.
A pending allocation request also locks the funding mode of its units, like a ledger entry does; an approval refuses (`funding_plan_changed`) if the mode changed since the request.

## Test database templates and CI shards

Use `flo db reset` to select this worktree's private test database before pytest. The shared
`migrated_database` fixture clones a migrated template keyed by the migration filenames, contents
and worktree database name. Only templates marked `complete` are reused; interrupted builds and
old migration hashes for this worktree are rebuilt or removed. Migration roundtrip tests still
start with an empty database.

CI distributes sorted API test files across four `backend-shard` runners using
`apps/api/scripts/test_shard.py N 4`, pinning the exactly-once property file to shard 1. Coverage
artifacts combine in `backend`, which retains the 80% floor and fails if any shard fails. Static
backend checks, TEN-010 and the Python SBOM run once in `backend-static`, which `backend` also
requires. Gitleaks is installed once by governance and shared with all
shards because gate self-tests need it. Frontend static checks run once in `frontend-static`;
Playwright uses three `frontend-e2e` shards with `fullyParallel: true` to split by test. CI builds
the SPA once per shard and serves it with `vite preview`; dev-only grid and form HTTP fixtures
are also registered for preview. The `perf` project still runs after `main`. The final `frontend`
job requires static checks and every E2E shard to succeed. Both combined checks unconditionally
require successful `detect`, even when the area output is missing; successful detection of an
untouched area still skips its checks.
Branch protection continues to require `detect`, `governance`, `security`, `backend` and `frontend`.
Local Playwright still uses the dev server and reuses an existing server. CI retains one retry;
remove it only after three consecutive green milestone runs report zero flaky tests.
Runs use two workers: four workers on the shared fleet host caused browser and axe
timeouts on both dev and preview. Tests remain fully parallel; override with `--workers`
on an idle host. This matches Playwright's default on a four-CPU runner.
CI's server startup timeout is 300 s (local dev remains at 60 s): build plus preview took
268.17 s locally under host load around 69. This is a loaded-host observation; record the
hosted startup and shard durations on submission. Source-mutation E2E plants target dev TSX
locally and the production JS bundle on CI; each asserts that its mutation target exists,
then retains the same guard-failure assertion. Parallel runs also exposed two skeleton tests
whose fixed delays expired during geometry inspection; their responses now wait for the test
to release them. Colour comparisons resolve the token in the browser so production CSS
minification cannot turn equivalent spellings into a false failure.
E22-S12 local validation: three complete fully parallel runs (dev, production, production).
The final production run passed 441/441 in 5.2 min with two workers, no retries and no serial
groups, including the dependent frame-budget test. Discovery runs under load found the fixture
races and representation differences above; four-route axe scans also exceeded their 30 s
budget while browser runs overlapped. No timeout or assertion was weakened for those scans.
The planner still records hosted shard spread, combined wall times and failure-plant links.


Local evidence, 22 Oct 2026 (same worktree and Postgres 17): full API `pytest -q` wall time was
3412.98 s before and 2691.17 s after. The before run had 2853 passed, 1 skipped and 10 failures
because the direct venv interpreter invocation omitted `lint-imports` from PATH. The after run
included the venv tools on PATH: 2872 passed, 1 skipped and one existing identity timing-test
failure (`test_saturated_unknown_and_known_paths_remain_timing_equivalent`, 17.6% versus its 10%
limit); that test passed unchanged on an isolated rerun (1.31 s). Host load was around 7 during
the baseline and reached 15–16 during the after run, so these wall times are observations rather
than a controlled speedup claim. A setup-only sample under load measured 0.720 s for empty plus
migrations and 0.273 s for a template clone. The planner records hosted wall times and the planted
backend/E2E failure-run links after submitting the branch.

## Reading in-app feedback (E20-S03)

The operator reads every tenant's feedback through the origin-secret router, newest first, at most 200:
`GET /internal/feedback?since=<ISO time>` with the `X-FLO-Origin-Secret` header. Rows carry the organization
code, page path, reference, message and time, and no person identifier. No email is sent.

## Backups and restore drills

`backup.yml` (00:15 UTC daily) dumps production with `pg_dump -Fc`, encrypts it with `age`, and
writes `db/daily/YYYY/MM/DD/flo-<run>-<attempt>.dump.age` to the `flo-backups` R2 bucket (day 01 also copies it to
`db/monthly/YYYY/MM/`), copies attachments and import source files (the keys `apps/api/scripts/backup_keys.sql` lists,
never exports) to `attachments/`, and writes `db/latest.json`.
`restore-drill.yml` (03:00 UTC on the 1st) restores the latest dump into a throwaway Postgres,
reconciles every tenant, hashes 50 sampled attachments and commits `docs/ops/restore-drills/YYYY-MM.md`
to the `ops/restore-drills` branch. A failed run mails the repository owner. RPO 24 h, RTO 48 h.

Operator setup (once, after merge):

1. Create R2 bucket `flo-backups` with lifecycle rules `db/daily/` expire 30 days and `db/monthly/`
   expire 365 days (the nightly run fails if either is missing), and `attachments/` expire 365 days
   (tenant deletion certifies that a deleted object is gone from backups by then; the nightly copy
   re-uploads an expired object that still exists, so only deleted ones disappear). Create an R2 API token with
   read/write on `flo-backups` and read on `flo-attachments`.
2. `age-keygen`: public key becomes repository variable `BACKUP_AGE_RECIPIENT`; private key becomes
   repository secret `BACKUP_AGE_IDENTITY` and keychain item `FLO_BACKUP_AGE_IDENTITY`.
3. Secret Manager: `flo-r2-backup-access-key-id`, `flo-r2-backup-secret-access-key`. Service account
   `flo-backup` with `secretAccessor` on those two and `flo-backup-database-url` (**not** on
   `flo-database-url` or `flo-migrate-database-url`), bound to this repository's
   `main` ref in the WIF provider; its email becomes repository secret `GCP_BACKUP_SA`.
4. Create the backup's own read-only database login (every tenant table forces row-level security,
   so `pg_dump` needs `BYPASSRLS`, which the API login `flo_api` must not have). Run it only after the
   application's migrations have run, as the role that owns the tables:

   ```sql
   CREATE ROLE flo_backup LOGIN BYPASSRLS PASSWORD '...';
   GRANT CONNECT ON DATABASE <database> TO flo_backup;
   GRANT USAGE ON SCHEMA public TO flo_backup;
   GRANT SELECT ON ALL TABLES IN SCHEMA public TO flo_backup;
   GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO flo_backup;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO flo_backup;
   ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON SEQUENCES TO flo_backup;
   ```

   Run the two `ALTER DEFAULT PRIVILEGES` statements once as `flo_app` and once as `flo_api`
   ("Database logins"): both create tables.

   Store its pooled URL (host containing `-pooler`) as the secret `flo-backup-database-url`. A missing
   grant or attribute makes the nightly run fail loudly; it never produces a partial backup.
5. Run `backup.yml`, then `restore-drill.yml`, once by hand (Actions, Run workflow). The first
   evidence file lands on `ops/restore-drills`.

Restore production from a dump: download the key from `db/latest.json` (or a `db/monthly/` copy),
`age -d -i <(security find-generic-password -a "$USER" -s FLO_BACKUP_AGE_IDENTITY -w) flo.dump.age |
pg_restore --no-owner --no-acl -d "$NEW_BRANCH_URL"` into a new Neon branch. `--no-owner` leaves
every object owned by the restoring login, so restore as `flo_app` and repeat the ownership step of
"Database logins" (step 2, without `CREATE ROLE` if the branch already has `flo_api`). Then point
`flo-database-url` and `flo-migrate-database-url` at the new branch and redeploy. The app deletes a recorded file only on tenant deletion, so
attachments are restored by copying `attachments/` back into `flo-attachments`; then re-run every
deletion newer than the dump (`docs/ops/data-retention.md`). A tenant deletion that runs during a
backup is accepted: its files were copied on earlier nights and that re-run removes them again.
