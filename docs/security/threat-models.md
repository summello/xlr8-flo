# Threat models (SEC-002)

E19-S02, assessed on the code of 17 Dec 2026. STRIDE letters: **S**poofing, **T**ampering, **R**epudiation,
**I**nformation disclosure, **D**enial of service, **E**levation of privilege. Residual rating is the risk that
remains with the named control in place. Row ids in brackets refer to [`asvs-l2.md`](asvs-l2.md).

Shared trust boundaries: browser → Cloudflare (public) → Worker → Cloud Run (authenticated by the origin shared
secret, `apps/api/src/flo/api/origin_auth.py`) → Postgres, R2, Resend.

## Authentication

- **Assets:** passwords, TOTP seeds, recovery codes, session cookies, reset and invitation tokens, the Google client secret.
- **Entry points:** `/api/v1/auth/login`, `/reset-request`, `/reset`, `/mfa/*`, `/api/v1/invitations/accept`,
  `/api/v1/signup/*`, `/api/v1/auth/google/*` (off by default).
- **Trust boundary:** unauthenticated internet to identity.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| S: credential stuffing and brute force | Failure windows per email and per client (`apps/api/src/flo/kernel/identity/throttle.py`); compromised-password list (`apps/api/src/flo/kernel/identity/policy.py`) | A third party can lock an account for 15 minutes by failing 10 times (6.1.1) | medium |
| S: password theft of a non-privileged user | MFA mandatory for privileged roles, optional otherwise (`apps/api/src/flo/kernel/identity/mfa.py`) | Single-factor sign-in for ordinary users (6.3.3) | medium |
| S/E: session theft or fixation | Opaque 256-bit token, hash at rest, `__Host-` cookie, rotation on every privilege change (`apps/api/src/flo/kernel/session/store.py`) | A stolen live cookie works until idle (8 h) or absolute (12 h) expiry | low |
| I: account enumeration | Identical answers and floor timing (`apps/api/src/flo/kernel/identity/local.py`, `apps/api/src/flo/api/signup.py`) | Timing differs for an unrehashed password after an Argon2 parameter change | low |
| I: enrolment secrets copied into replay storage | `/auth/mfa/enroll` bypasses idempotency storage (`apps/api/src/flo/kernel/idempotency/middleware.py`), fixed in E19-S02 | Rows written before the fix expire with the 24 h idempotency cleanup | low |
| S: account takeover through Google | Key is `sub`, never the email; an existing address is never linked automatically; `state`, `nonce`, PKCE, a single-use row bound to the browser cookie (`apps/api/src/flo/kernel/identity/google.py`) | ID token signature not checked: it is read only from Google's token endpoint over verified TLS | low |
| S/E: a Google link added by someone holding the session | Recent authentication to connect or disconnect, audit row and security email (`apps/api/src/flo/api/auth.py`) | A password reset does not remove a link; the person disconnects it in settings | medium |
| I: authorization code in logs | Callback query dropped from the access log; PKCE and the client secret make a logged code useless | Cloudflare and Cloud Run request logs may keep the URL | low |
| T: cross-site request forgery | Double-submit token on every unsafe method (`apps/api/src/flo/kernel/session/csrf.py`), no CORS | CSRF cookie has no `__Host-` prefix (3.3.1) | low |

## Authorization

- **Assets:** every business record and command.
- **Entry points:** every `/api/v1` route.
- **Trust boundary:** signed-in member to another member's data or duty.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| E: calling a route without the permission | One `require()` dependency; CI fails on a route with no declaration (`apps/api/src/flo/kernel/authz.py`, `apps/api/scripts/check_route_authz.py`) | Routes marked public rely on their own checks | low |
| I: reaching a record outside the BU or project grant (BOLA) | Scoped targets answer 404 (`apps/api/src/flo/modules/identity/resolver.py`) | A new query can forget a unit filter | medium |
| E: approving one's own request | Separation of duty and live eligibility (`apps/api/src/flo/modules/approvals/eligibility.py`) | Configuration errors in workflows | low |
| S: stale session performing a high-risk change | Recent-authentication check (`apps/api/src/flo/kernel/session/stepup.py`) | Applied to named routes only | low |
| R: refused attempts leave no trace | Successful commands are audited (`apps/api/src/flo/kernel/audit/writer.py`) | 403 and 404 decisions are not logged (16.3.2) | medium |

## Multi-tenancy and scope

- **Assets:** one organisation's data against every other organisation.
- **Entry points:** every route, list, search, export, job and webhook.
- **Trust boundary:** tenant to tenant inside one database and one bucket.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| I/T: cross-tenant read or write by id | `org_id` from the session only (`apps/api/src/flo/kernel/tenancy/middleware.py`); scoped queries; cross-tenant sweep in CI (`apps/api/tests/isolation/test_cross_tenant_sweep.py`) | Low while the sweep covers each new route | low |
| I: a query that forgets the organisation | Forced row-level security (`apps/api/src/flo/kernel/tenancy/rls.py`) | Tests now enforce a login without `BYPASSRLS`; the production switch is an operator step that is still open (13.2.2, `infra/SETUP.md`, "Database logins"). The application login owns its tables on purpose, to create audit partitions, and forced row-level security applies to it | medium |
| I: object storage key guessing | Opaque keys, private bucket, download through the API (`apps/api/src/flo/kernel/ports/storage.py`) | One bucket for all tenants | low |
| I: an edge cache serving one tenant's download to another caller | Attachment downloads send `private, no-store` | Other API responses send no `Cache-Control`; `errors.csv` has a cacheable extension (14.3.2) | medium |

## Financial business logic

- **Assets:** balances, ledger, reservations, commitments, purchase orders, sealed bids.
- **Entry points:** budget, requisition, approval, sourcing and purchasing commands.
- **Trust boundary:** an authorised user acting outside the rules.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| T: overspend by concurrent requests | Funding row locked before validation, one transaction (`apps/api/src/flo/modules/budget/ledger.py`, `apps/api/tests/budget/test_concurrency.py`) | A new consuming path could skip the lock | low |
| T: replaying a command | Idempotency keys (`apps/api/src/flo/kernel/idempotency/store.py`) | Keys expire after 24 h; state machines still apply | low |
| T/R: rewriting history | Append-only triggers on ledger, audit, decisions and stock (`apps/api/tests/budget/test_ledger_schema.py`) | A database owner can disable a trigger; the application role should not own tables (13.2.2) | medium |
| T: skipping a step (PO without an RFQ, approval bypass) | State machines and approval assertion (`apps/api/src/flo/modules/approvals/service.py`) | Low | low |
| I: reading bids before the deadline | Server-side sealing (`apps/api/tests/sourcing/test_sealed.py`) | Database operators can read bids | low |

## Imports

- **Assets:** master data, projects and budgets written in bulk.
- **Entry points:** `/api/v1/imports` upload, mapping, validate, commit, error download.
- **Trust boundary:** a user-supplied CSV or XLSX parsed by the server.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| D: zip bomb or oversized workbook | 10 MiB, member, ratio, expansion and row caps (`apps/api/src/flo/modules/imports/xlsx_reader.py`) | Repeated uploads are not throttled (2.4.1) | medium |
| T/I: XML entities, macros, formulas, external links | Refused before parsing (`apps/api/tests/imports/test_xlsx_safety.py`) | Low | low |
| T: formula injection through the error report | Cells starting `= + - @` are neutralised (`apps/api/src/flo/modules/imports/reports.py`) | Low | low |
| E: importing rows outside one's scope | Per-row permission check at validate and commit (`apps/api/src/flo/modules/imports/validation.py`) | Low | low |

## Uploads

- **Assets:** attachments on business documents, vendor documents.
- **Entry points:** attachment upload, new version and download routes.
- **Trust boundary:** an untrusted file stored and later opened by another user.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| T/E: executable or scripted content | Extension and content allow-list, macros refused (`apps/api/src/flo/modules/collaboration/scan_rules.py`) | No antivirus or reputation check until E19-S04 (5.4.3, D-14) | medium |
| I: content sniffed and run in the app origin | Attachment disposition, `nosniff`, `sandbox` CSP (`apps/api/src/flo/api/collaboration.py`) | Low | low |
| D: oversized stream | Bounded multipart reader and storage limits (`apps/api/src/flo/kernel/multipart.py`) | Upload rate is not throttled (E19-S03) | medium |

## Integrations

- **Assets:** provider keys, outbound email, delivery status, FX rates.
- **Entry points:** email webhook, cron-triggered `/internal/*` routes, FX and provider calls.
- **Trust boundary:** third parties and the scheduler.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| S: forged delivery webhook | Svix signature with a time window (`apps/api/src/flo/kernel/adapters/resend.py`) | Webhook is not throttled (E19-S03) | low |
| S: calling internal jobs directly | Origin secret; Worker refuses `/internal` (`apps/web/worker/api-proxy.ts`) | One static secret for all service calls (13.2.1) | medium |
| I/T: SSRF | Outbound hosts are fixed in code; only the FX URL is configurable and must be HTTPS (`apps/api/src/flo/kernel/config.py`) | Clients follow redirects (15.3.2) | low |
| T: header injection into email | CR/LF refused (`apps/api/src/flo/kernel/adapters/resend.py`) | Provider-side templates must keep escaping variables | low |
| D: provider outage | Transactional outbox and job retries (`apps/api/src/flo/kernel/outbox/dispatcher.py`) | Delay only | low |

## Administrative functions

- **Assets:** users, roles, settings, workflows, fiscal periods, operator commands, deployment.
- **Entry points:** `/api/v1/admin/*`, settings routes, operator routes, command-line tools, CI deploy.
- **Trust boundary:** tenant administrator, operator, and the cloud accounts.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| E: hijacked administrator session changing roles | Mandatory MFA and recent authentication (`apps/api/src/flo/api/admin_users.py`) | Low | low |
| R: unattributable change | Append-only audit in the same transaction (`apps/api/tests/kernel/test_audit.py`) | Application logs have no configured format or level (16.2.1) | medium |
| S: operator route used by a tenant user | Operator allow-list from configuration (`apps/api/src/flo/api/operator.py`) | Depends on the configured addresses | low |
| T: a vulnerable or unreviewed build deployed | Image scan, immutable digest, federated CI identity (`.github/workflows/ci.yml`) | No written remediation time frames (15.1.1) | low |

## AI assistant connection

- **Assets:** access and refresh tokens, authorization codes, everything the consenting person can read.
- **Entry points:** `/.well-known/oauth-*`, `/api/v1/oauth/*`, `/connect-assistant`, the assistant's bearer token.
- **Trust boundary:** a client nobody registered, described only by a document it hosts.

| Threat | Existing control (path) | Residual | Rating |
|---|---|---|---|
| S: stolen token | Hashed at rest; access 1 h; refresh single-use, reuse deletes the connection; ended with sessions (a consent under way included), second-factor reset and switch-off; person and administrator can disconnect (`apps/api/src/flo/kernel/session/assistants.py`) | A stolen access token reads for up to an hour | medium |
| S: look-alike client | The verified website is shown beside the untrusted name; loopback clients get a warning (`apps/web/src/features/assistants/ConnectAssistant.tsx`) | A person can still agree to a convincing host | medium |
| S: redirect abuse | The redirect address must match the client's document exactly (any port on loopback); an unverified client gets no address; a faulty request leaves our site only when the person presses the button that names the host (RFC 9700 4.11.2); PKCE `S256` | Low | low |
| I: server-side request forgery through the client document | HTTPS only, every resolved address must be public, the connection is pinned to it, no redirects, 64 KB, one 5 s deadline over lookup, connection and body, at most 8 lookups under way (`apps/api/src/flo/kernel/client_metadata.py`) | Low | low |
| E: consent for the wrong organization | The session's organization is shown, and consent is refused if the session has moved to another one since (`apps/api/src/flo/api/oauth.py`); recent sign-in; CSRF; the connection is bound to it | Low | low |
| T: hostile content in records steering the assistant | No tool writes and PostgreSQL holds each call read-only; record text appears only as values of named fields, cut at 500 characters, never in a tool description or error (`apps/api/src/flo/api/mcp_tools.py`) | The assistant is outside our control | medium |
| I: an assistant reads more than its person | Each tool runs the screen's own GET handler behind that route's permission check; output fields are listed one by one (`apps/api/src/flo/api/mcp_tools.py`, `apps/api/tests/api/test_mcp.py`) | Low | low |
| D: bulk reading or token guessing | 30 calls a minute a connection, 1,000 a day an organization, 60 refused tokens a minute an address; 64 KB body (`apps/api/src/flo/api/mcp.py`) | Counts are per process | low |

## Security facts relied on by the assessment

**Sign-in pathways** (6.1.3): password plus optional TOTP (`/auth/login`, `/auth/mfa/verify`, recovery code);
invitation acceptance, which issues a session for a new identity and still requires MFA where the role does; signup
verification and password reset, neither of which signs the user in. An AI assistant gets a read-only
bearer token through OAuth, only after a signed-in person agrees; it is not a session. There is no enterprise SSO and no API key.

**Throttling** (6.1.1): sign-in, 10 failures per email and 30 per client in 15 minutes
(`login_identity_max_failures`, `login_client_max_failures`, `login_window_seconds`); MFA, 5 failures in 5 minutes
lock the factor for 15; reset, 5 per email and 20 per address an hour; signup and search have their own windows.

**Sessions** (7.1.2): idle 8 h, absolute 12 h, both configurable (`apps/api/src/flo/kernel/config.py`). The number of
concurrent sessions is not limited.

**Cryptographic inventory** (11.1.2):

| Key or secret | Use | Where it lives |
|---|---|---|
| MFA encryption key (AES-256-GCM, identity id as associated data) | TOTP seeds at rest | Secret Manager `flo-mfa-encryption-key` |
| Argon2id (t=3, m=64 MiB, p=4, per-hash salt) | passwords, recovery codes | parameters in `config.py` |
| SHA-256 | session, reset and invitation token hashes; file checksums; throttle keys | database |
| HMAC-SHA-1 | TOTP (RFC 6238) | derived from the seed |
| Origin shared secret | Worker to Cloud Run | Secret Manager and Worker secret |
| Resend webhook secret (HMAC-SHA-256) | delivery events | Secret Manager |
| Database URL, R2 keys, Resend keys, Neon key | service access | Secret Manager |
| age key pair | backup encryption | GitHub secret and operator keychain |
| TLS certificates | transport | Cloudflare and Google managed |
