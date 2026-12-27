# XLR8 FLO — Final Build Plan

> **Supersedes:** `docs/codex-plan.md` (architecture ADRs) and `docs/nemotron-plan.md` (delivery plan).
> **Governs:** `docs/requirements.md` remains the requirements baseline. This document resolves its open decisions, adds the requirements it is missing, and defines how the build is executed.
> **Status:** Approved baseline. Changes to §1, §2, or §5 require a decision-log entry.
> **Last revised:** 24 August 2026

## 📑 Contents

1. [Decision log](#1--decision-log)
2. [Architecture](#2--architecture)
3. [Refined and added requirements](#3--refined-and-added-requirements)
4. [Delivery phases](#4--delivery-phases)
5. [Product roadmap](#5--product-roadmap)
6. [Agent operating model](#6--agent-operating-model)
7. [Graduation plan](#7--graduation-plan)
8. [Risks](#8--risks)

---

## 1. 🧭 Decision log

Every row is a decision that was contested between the two prior plans, or an open item in `requirements.md` §14. Each has a **revisit trigger** — the observable condition that reopens it. Nothing here is revisited on opinion.

| # | Decision | Chosen | Rejected | Why | Revisit trigger |
|---:|---|---|---|---|---|
| D-01 | Cost boundary | $0 software **and** $0 infrastructure until 10 paying customers **or** 200 MAU | Nemotron's $155–525/mo serverless stack | The threshold is a business gate, not a technical one. Free tiers below cover the target load with headroom on compute. | Either threshold met (see §7) |
| D-02 | Compute | FastAPI modular monolith in one OCI container on **Google Cloud Run** always-free | Vercel (Hobby licence forbids commercial use), Fly.io (free tier withdrawn), Render free (spins down, no commercial SLA) | 2M req/mo + 180k vCPU-s free, scale-to-zero, commercial use permitted, and the artifact is a plain container — portable to any host without a rewrite. | >1.6M req/mo, or p95 cold start harms UX |
| D-03 | Database | **Neon** free Postgres 17 | Cloudflare D1/SQLite, Supabase free, document DB | The ledger needs `NUMERIC`, `SELECT … FOR UPDATE`, recursive CTEs, RLS and real transactions. D1 has no interactive transactions and a single writer — disqualifying for FIN-006/ACC-001. | Storage >400 MB of the 512 MB cap |
| D-04 | Frontend | **React 19 + TypeScript + Vite SPA** on Cloudflare Pages | Next.js on Vercel | Authenticated internal app: no SEO, no SSR value. Next.js App Router adds a server runtime we would then have to host. Pages is free, commercial, unlimited requests, TLS and custom domain included. | Public marketing site needed (build it separately) |
| D-05 | Identity | **In-app auth behind an `IdentityProvider` port** (argon2id, server sessions, TOTP MFA) | Keycloak day 1 (codex ADR-005), Clerk, Supabase Auth | Keycloak is a ~1 GB always-on JVM — incompatible with every scale-to-zero free tier. The port keeps AUTH-012 cheap: Phase 2 SSO swaps the adapter, business authorization never moves. | Phase 2 SSO, or first customer demands federation |
| D-06 | Tenancy | **Pooled multi-tenant**: one deployment, one database, `org_id` on every business row, Postgres RLS + application scope checks | Per-customer deployment (codex assumption) | 10 customers × their own stack does not fit any free tier, and RLS + repository-level scoping is defence in depth for SEC-008/ACC-004. | A customer contractually requires isolated data |
| D-07 | Files | **Cloudflare R2** free (10 GB, zero egress), S3 API via `boto3` behind a `Storage` port | Local filesystem (lost on scale-to-zero), S3 (egress cost) | Cloud Run has no durable disk. Zero egress matters because attachments are downloaded far more than uploaded. | >8 GB stored |
| D-08 | Jobs | **Postgres queue** (`FOR UPDATE SKIP LOCKED`) drained by `POST /internal/jobs/tick`, triggered by a free Cloudflare Worker cron | Upstash Redis (nemotron), Celery, always-on worker | A broker is a second dependency and a second failure mode for a queue that will see hundreds of jobs a day. Same transaction as the business write = no lost jobs. | Sustained backlog, or sub-minute latency required |
| D-09 | Outbound effects | **Transactional outbox** + provider idempotency keys | Direct send from request handler | ARCH-006, PO-012, PO-015. A PO must never be sent twice or lost because the request died after commit. | — |
| D-10 | Email | **Resend** free (3k/mo, 100/day) behind an `EmailSender` port; SMTP adapter kept | SendGrid/SES (nemotron) | Free tier, modern API, DKIM setup is scripted. The port means the provider is a config change. | >80 emails/day sustained |
| D-11 | Balances | Rollup table maintained **in the same transaction** as the ledger write, plus a nightly recompute that **reports** drift | Materialized views refreshed on change (nemotron) | `REFRESH MATERIALIZED VIEW` is not transactional — a dashboard could show a balance that no ledger state ever produced, breaking FIN-005 and BUD-013. | — |
| D-12 | Custom fields | Relational definitions + **JSONB values** with GIN index; fields flagged searchable get a generated column + btree | Pure EAV (nemotron) | EAV makes every report a self-join pile. JSONB keeps CUS-009 answerable without a schema migration per field. | — |
| D-13 | Infrastructure as code | **Deferred.** Deploy scripts in CI (`gcloud run deploy`, `wrangler`); vendor consoles configured once and documented in `infra/SETUP.md` | Terraform day 1 (nemotron) | Two vendors, one environment, one operator. Terraform state is a liability before it is an asset. | Second environment, or second operator |
| D-14 | Malware scanning | Allow-list + magic-byte verification + size cap + quarantine-until-cleared + **SHA-256 reputation lookup** (hash only, never the file) | ClamAV in-process (300 MB signature DB — will not fit), uploading customer files to a third party | COL-005 is not waived: the compensating controls are named, the residual risk is accepted in writing, and full AV is a hard gate at graduation (E19-S04). | Graduation, or first attachment-borne incident |
| D-15 | Architecture style | **Modular monolith** with enforced import boundaries (`import-linter` in CI) | Microservices | Agreed with codex-plan. Budget, requisition and PO operations are one transaction; distributing them buys nothing and costs consistency. | A module needs independent scaling, with evidence |
| D-16 | Sourcing exemption | **None.** SRC-018 stands: no PO without a completed RFQ | Day-1 exemption flag | You chose the full money loop as the first sellable milestone. Relaxing SRC-018 on day 1 would hollow out GOAL-004. | A customer contract requires spot-buy |
| D-17 | Public origin | **One origin**, `xlr8flo.summello.com`. Cloudflare path-splits: `/api/*` proxies to Cloud Run, everything else serves from Pages | Split subdomains (`app.` + `api.`), path on the company apex (`summello.com/xlr8flo`) | Same origin removes CORS entirely and permits `__Host-` prefixed session cookies — which forbid a `Domain` attribute and so cannot be set or overwritten by any sibling subdomain. Split subdomains force `Domain=.xlr8flo.summello.com`, giving up that prefix and widening cookie reach to every future subdomain. A path on the apex is worse still: the marketing site and the authenticated app would share an origin, so an XSS on either reads the other's session. The cost is one Worker route. It also puts Cloud Run behind Cloudflare, so its ingress can be restricted rather than internet-facing (SEC-003). | A third-party client must call the API, making CORS unavoidable; or a second first-party frontend needs its own origin |
| D-18 | Secrets in the outbox | A single-use credential **may** sit in an outbox payload — password-reset and invitation tokens — provided the row's TTL equals the token's TTL, the payload is deleted on successful delivery, and the payload is never logged or included in an error body | Sending the email from the request handler (violates invariant 6); encrypting outbox payloads; storing only the hash and reconstructing the link at send time | A reset email must contain the plaintext token, and the outbox is the only legal path to an external effect. Encrypting payloads moves the problem to key custody for a value that is already worthless in fifteen minutes. Reconstructing at send time means the sender can mint tokens, which is a worse blast radius than a short-lived row. The compensating controls are the ones that make the token cheap: short TTL, single use, deleted on send. | An outbox payload needs to carry a long-lived secret, which this rule does not cover |
| D-19 | Pre-authentication security events | Widen `session_security_event` to identity-scoped events with a nullable `session_id`, rather than writing them to `audit_log` | `audit_log` for everything | `audit_log` is `org_id NOT NULL` under RLS, and a password-reset request happens before any tenant scope exists — there is no org to attribute it to. `session_security_event` is already identity-scoped, append-only and trigger-enforced; it needs a nullable `session_id` and a wider `event_type` check. Two append-only tables split by whether a tenant is known is a smaller lie than a fabricated `org_id`. | Identities gain a mandatory home organization, at which point the two tables can merge |
| D-20 | Multi-organization membership | **One identity may belong to any number of organizations, and one organization may exist as several separate tenants.** `identity_membership` is keyed `(identity_id, org_id)`; the session carries the **chosen** organization, selected after sign-in from the memberships the identity already holds and never named by a URL, body or header on any business route. A tenant is displayed as organization name plus an administrator-chosen **tenant label** (`Northwind Capital, EMEA`). Tenants stay fully isolated: nothing is shared, merged or moved between them, and a role granted in one confers nothing in another. **This supersedes E05-S09 D-M1-23**, which restricted an identity to exactly one organization and deferred this to a later migration; the clause of D-M1-24 that keeps `identity_membership` out of RLS stands, and D-M1-25 (bootstrap is a command) stands. | One identity per organization for all of Phase 1 (E05-S09 D-M1-23) · a separate identity per tenant for the same person · sharing data between a tenant pair | A consultant or group finance user working across portfolios is the normal case, not the exception, and the alternative — one login per tenant — multiplies credentials and makes MFA enrolment per tenant, which is worse security for the same person. Invitation acceptance (E05-S13) is the only way into an existing tenant and structurally requires a second membership for an existing account. The cost is that organization selection becomes part of the session lifecycle, so it is paid once, in E05-S12, behind one endpoint and one chooser screen. Keeping separate tenants for one legal organization is what allows portfolios under different data laws to be split without a second deployment — but it makes **no** data-residency claim: one pooled database in one region (D-03, D-06) is unchanged, and residency would be a new requirement and a new decision. | A customer requires data physically held in a named country (then: a database per region, reopening D-03 and D-06) · or two tenants of one organization need shared master data, which this decision forbids |
| D-21 | Requisition reservation timing | **A project-linked requisition reserves its estimate at submit**, under the project funding row's lock, in the same transaction that validates it and starts its approval; approval keeps the reservation and generates the sub-project. REQ-002 is read as approval *confirming* the submit-time reservation. Withdraw, reject and cancel release it exactly once per funding round; return-for-changes keeps it; resubmit re-reserves the new total. A standalone requisition reserves only at approval (D-M2-5). Operator decision, 10 Oct 2026 (`docs/m2-decisions.md` D-M2-15). | Reserve at approval (the literal REQ-002 / `requirements.md` §7.1 order, which the first M2 draft followed) | A pending request that holds no money can be approved into an overspend that its approver never saw; reserving at submit makes the funds check a real guard (ACC-001: two concurrent submissions, exactly one succeeds) and matches the reviewed screens, which show the reservation from submission. | Approval latency long enough that held-but-unapproved reservations starve projects of budget |
| D-22 | Currency of budgets and reports | **Project budgets are held in the organization's base currency only; purchase orders are the only documents that may carry another currency.** Any total that spans currencies (executive dashboards, KPIs, portfolio rollups) is shown as one figure in the base currency, converted at the **current day's** rate; the original-currency amount stays on the PO and its ledger entries, and conversion never mutates a stored amount or a bid (SRC-010). Operator decision, 23 Oct 2026 (M4 packet pass, E15-S01). | One value per currency on dashboards; conversion at each entry's own date; multi-currency budgets | An executive needs one comparable number, and a budget set in one currency is what makes it comparable; POs vary because vendors invoice in their own currency. Current-day rates keep the dashboard a statement of today's exposure. Closed 2 Dec 2026 (operator, E15-S01): when today's rate is not yet published, use the latest ECB rate on or before today and show its date; existing non-base project budgets are converted in the total, never migrated; refusing non-base budgets on new projects is E15-S10. | A customer needs budgets in more than one currency, or period-end reporting at historical rates **Amended 2 Dec 2026 (operator):** every PO carries its own currency **and** a base-currency conversion, recalculated and recorded when the PO is drafted, when it is submitted for approval and when it is sent to the vendor; the send-time conversion is frozen (E15-S11). |
| D-23 | PO PDF renderer | **A pure-Python PDF library (`fpdf2`) with no system packages** renders the purchase-order PDF from its stored snapshot and template version (E13-S08). Operator decision, 30 Oct 2026 (option A). Supersedes the `WeasyPrint` named in §2 and the "HTML + Playwright PDF" row of `requirements.md` §13 for PO documents; E15-S08's report PDFs may choose separately. | WeasyPrint (Pango and fonts from `apt`) · HTML + Playwright PDF (a browser in the API image) | The PDF is hash-checked against its stored snapshot, so its bytes must not depend on host font or system-library versions; wheels only keep the slim Cloud Run image under the 0.5 GB Artifact Registry ceiling and need no `Containerfile` change. | A document needs layout a drawing API cannot express (rich HTML, CSS paged media), or report PDFs need a shared engine |
| D-24 | Unit grants roll down | **A role granted at a business unit applies to every organisational unit beneath it**; grants never flow up or sideways. Approval pools for OU documents therefore include BU-level approvers. Operator decision, 3 Dec 2026 (E14-S08), after the impact note in `docs/m4-planner-decisions.md` §1.3. |
| D-25 | Notification references | **A notification recipient sees the document number even without read access to the record**, so they can follow up with colleagues; the record itself stays behind its page guard at click time (E17-S04). Operator decision, 3 Dec 2026 (closes the COL-009 question raised as E17-S10). |
| D-26 | Custom fields on final documents | **Custom field values are locked once a document is final** (issued-or-later PO, submitted requisition): writes return 409 `document_frozen`. Operator decision, 3 Dec 2026 (closes E16-S11; E16-S02's interim rule is final). |
| D-27 | Supported currencies | **Only currencies the ECB publishes are supported for POs**; a currency with no ECB rate cannot be drafted (`fx_rate_unavailable`). Manual rates are a **known gap**, deferred until a customer needs one. Operator decision, 3 Dec 2026. |
| D-28 | Stock valuation scope | **Weighted-average cost is kept per warehouse and item**; a transfer moves stock at the source warehouse's average and re-averages the destination (E14-S04). Operator decision, 3 Dec 2026. |
| D-29 | Negative stock | **No warehouse may hold negative stock in Phase 1**; there is no policy exception (AST-007 satisfied by the absolute prevention shipped in E14-S02). Operator decision, 3 Dec 2026. |
| D-30 | FIFO exception override | **A new permission `asset.fifo_override`, held by organization administrators only**, allows assigning stock out of FIFO order; every override records a free-text reason (planner default: at least 10 characters) and is audited (E14-S09). Operator decision, 3 Dec 2026. |
| D-31 | Tags on final documents | **Tags stay editable on final documents** (issued PO, submitted requisition): they classify a document without changing it (TAG-004); every change is audited. Unlike custom fields (D-26). Operator decision, 3 Dec 2026. |
| D-32 | Asset cost from a PO line | An asset created from a PO line costs the line's **full landed amount** (price + tax + freight) at the PO's frozen issue rate (`line_total_base`), split equally per unit with cumulative rounding so the units sum to the line exactly. Operator decision, 4 Dec 2026. |
| D-33 | Who creates assets from a PO | Needs **both** `asset.create` and `purchase_order.view` at the PO's unit. Operator decision, 4 Dec 2026. |
| D-34 | Report freshness status | The organisation-wide summary freshness status (current/stale, as-of; no amounts) is shown to **every report reader**. Operator decision, 4 Dec 2026. |
| D-35 | Organisation totals | Organisation totals need an **organisation-level grant**; other readers get a separately labelled "Your projects" scope (E15-S06). Operator decision, 4 Dec 2026. |
| D-36 | Manual actual | New permission `budget.actual.post` (budget-finance-user, organization-administrator); **attachment always required**; approval via the approvals engine when the org enables it, else posts at once; may not exceed available budget (lock, then check) unless it consumes a named commitment. Operator decision, 4 Dec 2026. |
| D-37 | Stock-count approval | Org setting on/off plus a base-currency value threshold; adjustments whose absolute value ≥ threshold need approval by a holder of new `stock.adjust.approve` at the warehouse's unit; never the requester. Operator decision, 4 Dec 2026. |
| D-38 | Stock-count and budgets | Stock-count adjustments change **warehouse value only**; nothing posts to project budgets. Operator decision, 4 Dec 2026. |
| D-39 | E14-S07 split | Stock count stays E14-S07; manual actual posting becomes **E14-S10**. Operator decision, 4 Dec 2026. |
| D-40 | Verdict carry on re-chain | A review verdict carries across a commit whose only change re-chains a migration (parent line, file rename, `test_migrate.py` list). Operator decision, 4 Dec 2026. |
| D-41 | PO change after assets exist | An asset's cost is **fixed at creation**; a later change order altering the line's price, tax or freight does not revise it. Units created afterwards split what is left of the new line amount; the difference shows as the line's variance. Operator decision, 4 Dec 2026. |
| D-42 | Manual actual reversal | A posted manual actual is reversed by a holder of `budget.actual.post`, reason required, **no approval** (a reversal never consumes budget); a consumed commitment is restored in the same transaction so the ledger returns exactly to its prior state. Story E14-S11. Operator decision, 4 Dec 2026. |
| D-43 | BU figures and OUs | A BU's figures count its **own** projects only; its OUs are separate rows (drill-down, budget summary, KPI unit values). Operator decision, 4 Dec 2026. |
| D-44 | Deleting a project with a balance | A project **cannot be deleted while its balance is non-zero**; release or transfer the budget first. Story E15-S12. Operator decision, 4 Dec 2026. |
| D-45 | Ledger route and document ids | The existing ledger route keeps showing `source_id` to every `ledger.read` holder, even for a document they cannot open: an id is not the document's contents. The E15-S04 drill-down's fail-closed row stays as built. Operator decision, 5 Dec 2026. |
| D-46 | Search screen | Global search gets a screen in M4, story E17-S10, after the E17-S01 API. Operator decision, 5 Dec 2026. |
| D-47 | Rule publishing | A custom-field rule needs **no approval step**: an administrator with custom-field administration access publishes it directly (CUS-005's "approved rule" = published by an authorized admin). Operator decision, 6 Dec 2026 (E16-S05). |
| D-48 | Rule power | Phase-1 rules: **add, subtract and multiply** over number and money fields of the **same document**, and **set a field to a fixed value when a condition holds**. Money results are rounded by `kernel/money.py` to the field's currency; mixing currencies is refused. No look-ups to other records. Operator decision, 6 Dec 2026 (E16-S05). |
| D-49 | Rule-driven values | A field a rule populates is **read-only** to users; there is no override. Operator decision, 6 Dec 2026 (E16-S05). |
| D-50 | Rule versions | A new rule version applies to an open document **on its next save**; final documents never change (D-26). Each value records the rule version that produced it. Operator decision, 6 Dec 2026 (E16-S05). |
| D-51 | Reporting week | Weekly figures use the **ISO 8601 week** (Monday to Sunday, numbered 1–53), the same for every reader. Operator decision, 7 Dec 2026 (E15-S05). |
| D-52 | Cross-grain rounding | In multi-currency organisations each time bucket is converted and rounded on its own, so buckets may not sum to the longer window by a minor unit or two; **accepted**, and time analysis returns **no total** of its rows. Operator decision, 7 Dec 2026 (E15-S05). |
| D-53 | Mentioning a non-reader | A mention of a member who cannot read the record **notifies them with the document number and a home link only** (D-25's rule). Operator decision, 7 Dec 2026 (E17-S05). |
| D-54 | When a project's custom fields are final | A project's custom field values lock (D-26) only at **`completed` and `abandoned`**, the two terminal statuses; every other status stays editable and recomputes rules on each save. Operator decision, 7 Dec 2026 (E16-S06). |
| D-55 | Who reads KPI definitions | Any member holding `report.view` **at any scope** reads the KPI names and definitions (code constants, no tenant data); no grant at all → 403. Figures stay guarded per scope. Operator decision, 7 Dec 2026 (E15-S15). |
| D-56 | The "Your projects" scope (D-35) | `scope=mine` on the KPI value and time-series routes, open to anyone holding `report.view` at some scope; figures cover exactly the projects the caller can already read (their `GrantedScopes`), labelled "Your projects", never "Organisation". Operator decision, 7 Dec 2026 (E15-S15). |
| D-57 | Who publishes shared views | A new permission **`report.publish`**, granted at organisation level: any holder publishes, edits and retires any shared dashboard view; no approval step. Operator decision, 7 Dec 2026 (E15-S16). |
| D-58 | Who sees a shared view | Only members holding **`report.view` at the view's target** (organisation, unit or project) see it listed; figures always come from the reader's own guarded routes. Operator decision, 7 Dec 2026 (E15-S16). |
| D-59 | Retiring a shared view | One-way **`published → retired`**, never deleted, never re-published; every publish, edit and retire writes an audit row. Operator decision, 7 Dec 2026 (E15-S16). |
| D-60 | Who downloads a background export | Only the person who requested it, and only while they still hold `report.view` at the report's target when they download; otherwise 404. The file holds rows computed under the requester's own grants. Operator decision, 7 Dec 2026 (E15-S09). |
| D-61 | Background export retention | A finished export file is kept **7 days**, then deleted automatically; the job then reads `expired` and the person exports again. Operator decision, 7 Dec 2026 (E15-S09). |
| D-62 | Cancelling a background export | Requester only. A queued export is cancelled at once; a running one stops at its next checkpoint. Audited. Operator decision, 7 Dec 2026 (E15-S09). |
| D-63 | Publisher reach and default holders (amends D-57) | A `report.publish` holder publishes, edits or retires a shared view only where they also hold `report.view` at the view's target; any other view answers 404 to them (D-58, SEC-008). By default only Organization Administrator holds `report.publish` (USR-006 default-deny); others need a custom role granted at organisation level. Operator decision, 7 Dec 2026 (E15-S16). |
| D-64 | Breakdown by a multi-select label group | Each tag row shows the full figures of every project carrying that tag; a project with several tags in the group counts under each, so rows may overlap and **no total row is shown or computed** (stated on screen and in exports; the D-52 precedent). No money is split or prorated. Operator decision, 7 Dec 2026 (E16-S10). |
| D-65 | Projects with no tag in a reported group | They appear as a separate **"(No value)"** row in a breakdown, and "no value in group G" is a filter (TAG-016's absence of a required group value). Operator decision, 7 Dec 2026 (E16-S10). |
| D-66 | Whose tags place a sub-project's money | A whole project tree follows its **top-level project's** tags when reports are filtered or broken down by a label group; KPIs, trends, drill tables, breakdowns and exports all use that rule so totals reconcile (RPT-007). Sub-project tags are still shown and exported as columns but move no money. Operator decision, 7 Dec 2026 (E16-S10). |
| D-67 | Approval workflows on a new tenant | Provisioning (E18-S01) seeds **no** approval workflow: D-M2-21 stands, and the first administrator publishes one per document type before first use. Provisioning seeds the administrator and neutral master data only. Operator decision, 9 Dec 2026. |
| D-68 | The first plan | One plan, **Free**: 25 users, 500 projects, 1 GB of attachments, 300 notification emails a month (PO transmissions and security notices are never counted or blocked, TEN-005). Limits are data on the plan and an operator may raise them per tenant. Operator decision, 9 Dec 2026 (E18-S04). |
| D-69 | Suspension grace period | A suspended tenant keeps read and export access for **30 days** by default, configurable per tenant; sign-in for writes and every write are blocked from the moment of suspension. Operator decision, 9 Dec 2026 (E18-S06). |
| D-70 | Retention after tenant deletion | Financial and audit records outlive a tenant's deletion, de-identified, for **8 years** by default (India Companies Act s.128), configurable per tenant for other jurisdictions. A legal hold blocks deletion outright. Operator decision, 9 Dec 2026 (E18-S08). |
| D-71 | Archive by default | A customer is **archived, never deleted**, for suspension or inactivity. Archiving is the existing suspension: read and export access for the grace period (D-69), then access ends and every record stays. Nothing deletes a customer automatically. The operator's deletion command (D-70) runs only on a verified written request from the customer or a legal order. Operator decision, 23 Dec 2026. |
| D-72 | 30-day trials | Each trial gets its **own tenant** with one default business unit. Limits: **3 users, 10 projects, 100 MB, 100 emails a month**. A trial that does not convert is **deleted 90 days after it ends**, after a warning email: the one exception to D-71. D-70 still applies, so de-identified financial and audit rows remain. Operator decision, 24 Dec 2026 (E30-S09). |
| D-73 | AI assistants (MCP) | An MCP server is planned after M5, **read-only** first. It is **off by default**; an organization's administrator switches it on, and every call is audited. It answers only what the connected person can already see. Preparing drafts is a later stage. Approving, awarding, issuing orders and changing users or settings stay out. Operator decision, 24 Dec 2026 (E30-S14, E30-S15). |
| D-74 | Reversal after a cancelled order | Reversing a manual actual whose purchase order was since **cancelled** returns the amount to **available**, not to the commitment. Every other case follows D-42. Operator decision, 25 Dec 2026 (E30-S11). |
| D-75 | Abandoned projects | **Every** abandoned project leaves the budget totals and is reported on the Abandoned line, as abandoned Project Requests already are (extends D-M2-22). Operator decision, 25 Dec 2026 (E30-S11). |
| D-76 | Who made a change | For separation of duty, the people who made a change are its creator, its submitter and anyone who changed the content since the last approved version. A note or an attachment alone does not count. Operator decision, 25 Dec 2026 (E30-S17). |

### 1.1 Open decisions from `requirements.md` §14 — now closed

| §14 # | Topic | Resolution |
|---:|---|---|
| 1 | Cost constraint | D-01. Zero infrastructure cost too, until the graduation trigger. |
| 2 | Roll mode | Set per BU/OU, inherited by projects, **no project-level override** (one rule per unit is auditable; per-project overrides make roll-up unprovable). |
| 3 | Deferred project | `Deferred` reachable from `Active` only. Returns to `Active`, or goes to `Completed`/`Abandoned` after open activity resolves (PROJ-018). |
| 4 | Requisition-generated sub-project | May receive transfers and manual actuals; may **not** receive another requisition (REQ-003). Editable name/dates; budget only via transfer. |
| 5 | Budget lifecycle | Requisition approval **reserves**; PO issue **commits**; confirmed actual **expenses**. PO *approval* does not commit — only issue does, so a failed transmission never strands a commitment. |
| 6 | Tax/freight | Independent booleans per BU/OU, applied per document type, always separately visible (FIN-008, PO-016). |
| 7 | Cross-hierarchy transfer | One transaction, one `transfer_group_id`, balanced entries at every ancestor level (BUD-003, BUD-004). |
| 8 | Multi-currency | Org sets a base currency. Documents keep original currency. Rates from the **ECB daily reference feed** (free, no key), stored with effective date and source. Conversion never mutates a bid (SRC-010). |
| 9 | Approval rejection | Returns to `Draft` by default; `Final Reject` is a per-workflow option. |
| 10 | Approval membership | Snapshot at task creation (APR-018). |
| 11 | Approval depth | Logically unlimited; hard operational limit **20 steps**, configurable down. |
| 12 | Vendor scope | Global vendor may be locally disabled, never locally rewritten (VEN-009, VEN-013). |
| 13 | Inventory | FIFO for physical assignment, weighted average for valuation (AST-004, AST-005). |
| 14 | Actual expenditure | Phase 1 source is an **authorized manual actual** with evidence. Goods receipt arrives in E14. |
| 15 | SSO | D-05. Port now, adapter in Phase 2. |
| 16 | Availability/recovery | Free tier cannot honour 99.5%/RTO 8h. Stated target while free: **best-effort, RPO ≤ 24 h, RTO ≤ 48 h**, disclosed in the ToS. The requirements' targets become binding at graduation. |
| 17 | Retention | Financial and audit records: 7 years, archived to R2 after 90 days in Postgres. All other classes configurable per org. |
| 18 | Data volumes | Reference load defined in §2.3. |
| 19 | Threshold approvals | Amount conditions ship in Phase 2 with the engine (APR-005 already requires "any attribute", which includes amount — APR-010 is redundant and folded in). |
| 20 | Goods receipt | E14, Phase 4. AP/payment stays out of scope. |

---

## 2. 🏛️ Architecture

### 2.1 The constraint, stated precisely

> Every mandatory component must be **free for commercial use at our scale**, with a documented free-tier limit, a monitored headroom metric, and a named paid successor. Nothing in the build may depend on a vendor feature that has no portable equivalent.

Vercel's Hobby plan was excluded on this rule alone: it is free, but its terms forbid commercial use — which is exactly what a paying customer is.

### 2.2 Components

| Concern | Choice | Free-tier limit | Projected use at 10 customers / 200 MAU | Headroom | Paid successor |
|---|---|---|---|---|---|
| Static web | Cloudflare Pages | Unlimited requests, 500 builds/mo | ~200 builds/mo | Large | Pages Pro $20 |
| API compute | Cloud Run (us-central1) | 2M req, 180k vCPU-s, 360k GiB-s /mo | ~130k req, ~20k vCPU-s | **~15×** | ~$8–15/mo with `min-instances=1` |
| Database | Neon free | 512 MB storage, 190 compute-h/mo, 24 h PITR | **~300–400 MB**, ~60 compute-h | **Tight — binding constraint** | Neon Launch $19 |
| Object storage | Cloudflare R2 | 10 GB, 1M Class A, 10M Class B ops, **0 egress** | ~3–6 GB attachments | Moderate | $0.015/GB-mo |
| Email | Resend free | 3,000/mo, **100/day** | ~40–90/day | **Tight — second binding constraint** | Resend Pro $20 |
| Cron | Cloudflare Worker cron trigger | 100k req/day | ~1,440/day | Large | — |
| DNS / TLS / WAF / CDN | Cloudflare free | — | — | Large | — |
| Logs | Cloud Logging | 50 GiB/mo | ~2–5 GiB | Large | $0.50/GiB |
| Secrets | GCP Secret Manager | 6 active versions, 10k access/mo | ~10 secrets | Large | negligible |
| CI | GitHub Actions | 2,000 min/mo private | ~600–1,200 min/mo | Moderate | $0.008/min |
| Registry | Artifact Registry | 0.5 GB | ~0.4 GB with aggressive pruning | **Tight** | $0.10/GB-mo |
| FX rates | ECB daily reference XML | Unlimited, no key | 1 fetch/day | Large | — |

**Only real cost: a domain, ~$12/year.**

The two binding constraints are **Neon storage** and **email/day** — not compute, which every prior plan assumed. Both are designed around in §2.9.

### 2.3 Reference load (closes §14.18)

| Dimension | Phase-1 acceptance figure |
|---|---|
| Organizations | 10 |
| Users | 200 MAU, 40 concurrent peak |
| Projects (incl. sub-projects) | 5,000 |
| Ledger entries | 150,000 |
| Requisitions / RFQs / POs | 6,000 / 3,000 / 4,000 |
| Attachments | 20,000 files, ≤ 25 MB each, ≤ 6 GB total |
| Largest import | 10,000 rows |
| Grid page | 50 rows, virtualized |

PERF-001/002/003 are measured against these figures, with cold start excluded and reported separately.

### 2.4 Deployment topology

```mermaid
flowchart TB
    subgraph CF["Cloudflare — free"]
        DNS[DNS · TLS · WAF]
        PAGES[Pages · React SPA]
        R2[(R2 · attachments)]
        CRON[Worker cron · every 60s]
    end
    subgraph GCP["Google Cloud — always-free"]
        RUN["Cloud Run · FastAPI monolith<br/>min=0 · concurrency=80"]
        SM[Secret Manager]
        LOG[Cloud Logging]
    end
    NEON[(Neon · PostgreSQL 17<br/>pooled endpoint)]
    RESEND[Resend · transactional email]
    ECB[ECB daily FX feed]

    U[Browser] --> DNS
    DNS -->|"xlr8flo.summello.com/*"| PAGES
    DNS -->|"xlr8flo.summello.com/api/* · same-origin cookie session"| RUN
    CRON -->|"POST /internal/jobs/tick"| RUN
    RUN --> NEON
    RUN --> R2
    RUN --> SM
    RUN --> LOG
    RUN -->|outbox drain| RESEND
    RUN -->|daily| ECB
    RUN -.->|"nightly pg_dump → R2"| R2
```

One public origin (D-17): Cloudflare splits `xlr8flo.summello.com` by path, so the browser never makes a cross-origin request and the session cookie carries the `__Host-` prefix. Cloud Run is reached only through Cloudflare.

Four vendors, each replaceable: container runtime, Postgres wire protocol, S3 API, HTTP email. No vendor-proprietary runtime feature is used anywhere in application code.

### 2.5 Application structure

One container, one process, bounded modules. Module boundaries are those in `requirements.md` §12.6 and are **enforced by `import-linter` in CI** — a module that imports another module's internals fails the build, not the review.

```
apps/api/src/flo/
  kernel/          # cross-cutting: db session, RLS scope, errors (RFC 9457), idempotency,
                   # audit, outbox, jobs, storage port, email port, identity port, money, clock
  modules/
    org/           # organization, BU/OU, addresses, master data
    identity/      # users, sessions, MFA, roles, permissions, effective-access
    projects/      # hierarchy, lifecycle, milestones, risks
    budget/        # ledger, balances, transfers, adjustments, periods
    requisitions/  # header, lines, catalogue, generated sub-projects
    approvals/     # definitions, versions, instances, tasks, decisions
    vendors/       # profiles, contacts, documents, questionnaires, scores
    sourcing/      # RFQs, invitations, bids, comparison, awards
    purchasing/    # POs, change orders, snapshots, transmissions
    assets/        # warehouses, stock movements, fixed assets
    reporting/     # read models, KPI definitions, exports
    tenancy/       # provisioning, plans, quotas, MAU metering
  api/             # routers only: parse, authorize, call a module service, serialize
```

Rules that make this hold:

- A module exposes a `service.py` and `schemas.py`. Everything else is private.
- A module never imports another module's `models`, `repo` or `db` — only its `service` and `schemas`.
- Cross-module writes happen through the caller's service inside the **same transaction**, or through the outbox where eventual consistency is acceptable (ARCH-006).
- `api/` contains no business rules. A conditional on a money amount in a router is a review rejection.

### 2.6 The money path

This is the part that must be right; everything else is CRUD around it.

**Storage.** `NUMERIC(18,4)` for all amounts, `CHAR(3)` ISO 4217 currency alongside every amount, Python `Decimal` end to end. `float` is banned in `budget/`, `purchasing/`, `sourcing/` and `requisitions/` by a CI lint rule, not by convention (FIN-001).

**Ledger.** Append-only, one table:

```sql
CREATE TABLE ledger_entry (
  id                BIGSERIAL PRIMARY KEY,
  org_id            UUID        NOT NULL,
  bu_id             UUID        NOT NULL,
  project_id        UUID        NOT NULL,
  entry_type        ledger_type NOT NULL,   -- allocation|reservation|commitment|actual
                                            -- |release|reversal|transfer|adjustment
  amount            NUMERIC(18,4) NOT NULL, -- signed; sign is determined by entry_type
  currency          CHAR(3)     NOT NULL,
  source_type       TEXT        NOT NULL,   -- requisition|purchase_order|manual|transfer|import
  source_id         UUID,
  transfer_group_id UUID,                   -- BUD-004: all legs of one transfer share this
  reverses_entry_id BIGINT REFERENCES ledger_entry(id),
  department_code   TEXT, ledger_account_code TEXT,
  effective_date    DATE        NOT NULL,
  posted_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  actor_id          UUID        NOT NULL,
  reason            TEXT,
  idempotency_key   TEXT,
  UNIQUE (org_id, idempotency_key)
);
CREATE TRIGGER ledger_entry_append_only
  BEFORE UPDATE OR DELETE ON ledger_entry
  FOR EACH ROW EXECUTE FUNCTION raise_append_only();
```

Corrections are reversal + replacement rows (FIN-004). The trigger means a buggy agent-written `UPDATE` fails in the database, not in production.

**Balances.** `project_balance` holds `allocated / reserved / committed / actual / available`, updated in the **same transaction** as the ledger insert. A nightly job recomputes every balance from the ledger and writes a `balance_drift` report — it never silently corrects (BUD-013). Any non-zero drift is a P1 alert.

**Concurrency (ACC-001).** Every budget-consuming command runs:

```python
# 1. lock the funding row for the duration of the transaction
row = session.execute(
    select(ProjectBalance)
    .where(ProjectBalance.project_id == project_id)
    .with_for_update()
).scalar_one()
# 2. validate against the locked value
if row.available < amount and not policy.allow_negative:
    raise InsufficientBudget(available=row.available, requested=amount)
# 3. insert ledger entry + update balance, same transaction
```

Two concurrent requisitions therefore serialize on the row lock; the second sees the first's effect. This is a required test, not an aspiration — `test_concurrent_reservation_cannot_overspend` runs two real sessions against a real Postgres.

**Idempotency (DATA-003, FIN-012, PO-012).** Every state-changing `POST` accepts `Idempotency-Key`. Middleware stores `(org_id, key) → response` and replays the stored response on a repeat, keyed additionally on a request-body hash so a reused key with different content is a 422, not a silent wrong answer.

**Transfers (BUD-003).** One transaction, one `transfer_group_id`, balanced legs at every ancestor of both sides, resolved by recursive CTE. All legs commit or none.

### 2.7 Tenancy and authorization

Three independent layers — any one failing does not leak data:

1. **Session context.** Every request resolves `org_id` from the session, never from the URL or body. A request that names an org it is not scoped to is a 404, not a 403 (do not confirm existence).
2. **RLS.** `SET LOCAL app.org_id = …` at transaction start; every business table has `USING (org_id = current_setting('app.org_id')::uuid)`. Works under PgBouncer transaction pooling because `SET LOCAL` is transaction-scoped.
3. **Repository scope.** Every query goes through a base repository that requires an explicit scope object (`org_id`, plus `bu_ids` where the module is BU-scoped). A query built without one does not compile past the type checker.

BU/OU scope, project permissions and separation of duty (USR-007, APR-019) live in the application, evaluated server-side on every protected operation (USR-005). An `effective-access` endpoint explains *why* a user has a permission (USR-010) and an `explain-routing` endpoint explains *why* an approver was selected (APR-021) — both are requirements that are almost never built unless they are stories, so they are stories.

### 2.8 Frontend

| Concern | Choice | Note |
|---|---|---|
| Framework | React 19 + TypeScript strict + Vite | SPA, no SSR |
| Routing | TanStack Router | Type-safe params, search-param state for saved views |
| Server state | TanStack Query | Cache, optimistic updates, retry |
| Client state | Zustand, sparingly | Only shell state: theme, sidebar, palette |
| Tables | TanStack Table + `@tanstack/react-virtual` | XFN-002 grid behaviour, PERF-005 virtualization |
| Charts | Apache ECharts | RPT-005; every chart ships an accessible data table (RPT-013, A11Y-009) |
| Forms | React Hook Form + Zod | Zod schemas generated from OpenAPI |
| Primitives | Radix UI, app-owned components | No theme lock-in; "neutral chrome, chromatic data" is ours to control |
| Styling | Tailwind CSS v4 + design tokens | Light/dark from one token set (UX-006) |
| Workflow builder | `@dnd-kit` **plus** a keyboard/list editor with identical capability | APR-002 and A11Y-003 are acceptance criteria, not a follow-up |
| API client | `openapi-typescript` + `openapi-fetch`, generated in CI | The type bridge across the Python/TS split; a drifting client fails the build |
| Design system | **`design-system/MASTER.md`** — tokens, type scale, density, motion, component specs, UI definition of done | Binding on every UI story. Style is *Data-Dense Dashboard × Swiss Minimalism*: neutral chrome, colour reserved for status, money direction and module wayfinding. Hardcoding a value instead of a token is a blocking review finding |

**The language split is deliberate.** Python earns its place on import/export (`openpyxl`, `pandas`), PDF (`fpdf2`, D-23), and decimal-heavy financial rules. The cost — two languages — is paid once, at the OpenAPI boundary, by a generator. Agents never hand-write a request type.

### 2.9 Operations on a free tier

**Backups (REL-004/005/006).** Neon free retains 24 h of PITR — insufficient. Nightly job: `pg_dump -Fc` → gzip → R2 under `backups/YYYY/MM/DD/`, 30 dailies + 12 monthlies retained. **A restore drill into a Neon branch runs monthly and its evidence is committed to `docs/ops/restore-drills/`.** An untested backup is not a backup; this is a merge-blocking story (E19-S05), not a runbook line.

**Neon storage headroom (the binding constraint).**
- Attachments never touch Postgres — metadata only (ARCH-005).
- `audit_log` and `ledger_entry` are partitioned monthly; partitions older than 90 days are exported to R2 as JSONL and detached. Auditors query archived periods through a restore path (AUD-009).
- A daily job records `pg_database_size` and alerts at 60 % / 80 % / 90 % of 512 MB.

**Email headroom (the second binding constraint).** POs are transactional and always send immediately. Notifications are **batched into a per-user digest** (default hourly, XFN-005 preference-configurable) so a workflow storm cannot consume the 100/day cap and block a PO. Mandatory security notices bypass batching. The outbox tracks per-day send count and shifts non-critical mail to the next window before the cap is hit.

**Cold start.** `min-instances=0` means a first request after idle pays ~1–2 s. Accepted while free, disclosed in the ToS, excluded from PERF-001 and measured separately. The cron tick every 60 s keeps an instance warm during business hours at no cost.

**Observability (OBS-001…006).** Structured JSON to stdout with `trace_id`, `org_id`, `user_id`, `story_id` of the deploying commit. OpenTelemetry SDK is wired from day 1 with the exporter disabled — enabling a backend later is configuration, not instrumentation work. Business monitors (OBS-004) — stuck approvals, non-zero balance drift, expired vendor documents, failed transmissions — are queries on a `/internal/health/business` endpoint the cron checks.

**Secrets (SEC-005).** GCP Secret Manager, injected as Cloud Run env vars. Nothing in the repo, nothing in the browser bundle, `gitleaks` in CI.

### 2.10 Portability

| Vendor | Replaced by | Effort |
|---|---|---|
| Cloud Run | Any container host (Fly, Hetzner + Podman, Oracle free VM) | Change a deploy script |
| Neon | Any Postgres 17 | Change `DATABASE_URL` |
| R2 | Any S3-compatible store | Change endpoint + credentials |
| Resend | SMTP or any provider | Swap the `EmailSender` adapter |
| Cloudflare Pages | Any static host | Change a deploy script |

This is the insurance premium on betting a business on free tiers, and it satisfies COMP-003, COMP-004 and ARCH-011 as written.

---

## 3. 📋 Refined and added requirements

`requirements.md` is a strong internal-application specification. It is not yet a **SaaS** specification — there is no way for a customer to arrive, no way to know when 200 MAU is reached, and no legal surface. The blocks below are additive; existing IDs are unchanged.

### 3.1 Tenancy and commercial lifecycle — `TEN-*`

| ID | Requirement |
|---|---|
| TEN-001 | A tenant (organization) must be provisionable by an operator in Phase 0 and self-serve from Phase 5, producing an isolated `org_id`, a first Organization Administrator, and seeded master data. |
| TEN-002 | Tenant provisioning must be idempotent and reversible before first business transaction. |
| TEN-003 | **MAU must be defined and metered**: a distinct user with ≥1 authenticated session in a rolling 30-day window, counted per organization and in total, exposed on an internal dashboard. Without this the free-tier exit trigger is unobservable. |
| TEN-004 | Plan limits (users, projects, storage, monthly emails) must be data-driven per tenant, enforced server-side, and produce an actionable error naming the limit and the upgrade path. |
| TEN-005 | Quota enforcement must never block a read, an export of the tenant's own data, or a security-critical action. |
| TEN-006 | A billing hookpoint must exist — plan, status, and period on the tenant record — with no payment processor integrated in Phase 1. |
| TEN-007 | Tenant suspension must block sign-in and writes while preserving reads and export for a configurable grace period. |
| TEN-008 | A tenant must be able to export all its business data and attachments in documented formats, unattended (COMP-005). |
| TEN-009 | Tenant deletion must honour financial and audit retention, de-identify where history must remain, and produce a certificate of deletion. |
| TEN-010 | Cross-tenant isolation must be covered by an automated test suite that runs on every merge, asserting that tenant A cannot read, write, search, export, or enumerate tenant B by any route. |
| TEN-011 | A demo/sandbox tenant with representative seed data must exist for sales and for agent development, and must be visibly marked as non-production. |
| TEN-012 | Self-serve signup must have anti-abuse controls: email verification, rate limiting per IP and per domain, and disposable-domain blocking. |

### 3.2 Free-tier operations — `OPS-*`

| ID | Requirement |
|---|---|
| OPS-001 | Every free-tier limit in §2.2 must have an automated headroom metric with 60/80/90 % alerts. |
| OPS-002 | Each graduation trigger in §7 must have a named owner, a pre-agreed action, and a costed successor. |
| OPS-003 | Database and attachment backups must be verified by a **monthly restore drill with committed evidence**. |
| OPS-004 | The application must degrade rather than fail when a free-tier limit is reached: email queues instead of erroring, exports queue instead of erroring, writes fail last. |
| OPS-005 | Every external free dependency must have a documented fallback and a maximum tolerable outage. |
| OPS-006 | Cold-start latency must be measured and reported separately from PERF-001. |
| OPS-007 | A single command must reproduce the full stack locally (Postgres, MinIO, mail catcher) with no cloud account. |

### 3.3 Email deliverability — `EML-*`

The requirements make email the Phase-1 PO transmission channel (PO-004) but never require it to **arrive**.

| ID | Requirement |
|---|---|
| EML-001 | The sending domain must publish SPF, DKIM and DMARC, verified by an automated check before first customer send. |
| EML-002 | Bounces and complaints must be ingested, stored against the vendor contact, and surfaced on the PO transmission record. |
| EML-003 | A hard-bounced or complained address must enter a suppression list and must not be retried silently; the PO must show as undelivered and be actionable (PO-015). |
| EML-004 | Non-critical notifications must be batched into digests so transactional sends are never starved by the daily cap. |
| EML-005 | Vendor-facing email must never include internal-only notes or attachments (PO-017); this must be covered by an automated test. |
| EML-006 | Every send must record provider message id, recipient, template version, document snapshot id, and result (PO-004). |

### 3.4 Document numbering — `SEQ-*`

| ID | Requirement |
|---|---|
| SEQ-001 | Project, requisition, RFQ, award, PO and asset numbers must be unique within their configured organization/BU/OU scope (PROJ-019, PO-006). |
| SEQ-002 | Numbering must be **monotonic but not gapless**; gaps from rolled-back transactions are acceptable and must be documented for auditors. Gapless numbering would require a serialized counter and is not worth the contention. |
| SEQ-003 | The format must be configurable per scope (prefix, year segment, width) and must not be reinterpreted retroactively. |
| SEQ-004 | Number allocation must be concurrency-safe and must not reuse a number after a rollback. |

### 3.5 Currency and rates — `FX-*`

| ID | Requirement |
|---|---|
| FX-001 | Each organization must declare a base currency; documents retain their original currency (FIN-002). |
| FX-002 | Rates come from the ECB daily reference feed, stored with rate, source, and effective date, retained permanently. |
| FX-003 | A conversion shown to a user must display rate, source and effective date, and must never mutate the source document (SRC-010, FIN-003). |
| FX-004 | A missing rate for a required date must block the conversion with an actionable error, never fall back to a stale rate silently. |

### 3.6 Status, tags, and label groups — `TAG-*`

Every transactional and budget document carries **two** classification affordances with opposite rules. `requirements.md` specifies neither, and conflating them is how a strict status vocabulary decays into decoration.

| ID | Requirement |
|---|---|
| TAG-001 | Every transactional and budget document must display a **status badge** drawn from a closed, per-document-type vocabulary mapped to one of five semantic tones (neutral, info, success, warning, danger). |
| TAG-002 | Status tone must be **derived from status, never authored**. A tenant, administrator or user must not be able to recolour a status or add a status value without a code change and a workflow-version bump. |
| TAG-003 | A status badge must always render tone colour **and** an icon **and** text. It must never be a bare coloured dot. |
| TAG-004 | Tenants must be able to define **tags** (custom labels) applicable to configured document types, independent of status. |
| TAG-005 | Tags must be organized into **label groups** — named dimensions such as Risk Tier, Funding Source, CapEx Category — that own their tags. |
| TAG-006 | A label group must declare single- or multi-select, whether it is required on a document type, and whether it is a **reporting dimension**. |
| TAG-007 | A group marked as a reporting dimension must automatically become available as a group-by axis, a filter facet, and an export column, with no per-report implementation. |
| TAG-008 | Tag colour must be selected from a **pre-verified swatch set** whose every member meets 4.5:1 against its own tint in both light and dark themes. Arbitrary tenant-supplied colour values must not be accepted. |
| TAG-009 | A tag with no colour preference must be assigned one deterministically from its name, so the same tag is the same colour for every user, permanently. |
| TAG-010 | Tags and status badges must be **visually distinguishable in greyscale** — by shape and weight, not by colour alone (§7.1/§7.2 of the design system: status is a square-ish filled tint with an icon; a tag is a pill outline with a dot). |
| TAG-011 | A tag referenced by any document must not be deletable; it may be retired, hiding it from new entry while preserving history (consistent with ORG-009). |
| TAG-012 | Tag and group names are tenant-supplied data: length-capped, never rendered as raw HTML, and always shown with their group as context in filters (`Risk Tier: High`) so groups may share tag names. |
| TAG-013 | Tags must be scoped by organization and BU/OU, and must respect field-level authorization where a group is marked sensitive. |
| TAG-014 | Tag and group changes must be audited, and must not retroactively reinterpret historical values (consistent with CUS-007). |
| TAG-015 | Grids must render at most three tags inline per row, with the remainder behind a `+n` affordance reachable by hover **and** keyboard focus. |
| TAG-016 | Saved views and reports must be able to filter on any tag, any group, and the absence of a required group value. |

### 3.7 Support and product surface — `SUP-*`

| ID | Requirement |
|---|---|
| SUP-001 | Every user-facing error must display a correlation id that support can use without exposing business data (OBS-006). |
| SUP-002 | An in-app feedback control must capture the current route, correlation id and tenant. |
| SUP-003 | A public status page must exist before the first external customer. |
| SUP-004 | Incomplete modules must be hidden behind per-tenant feature flags, not partially exposed — phases are long and the app ships continuously. |
| SUP-005 | Administrator and operator documentation must be updated in the same PR as the feature it describes (UX-010). |

### 3.8 Legal — `LEG-*`

| ID | Requirement |
|---|---|
| LEG-001 | Terms of Service, Privacy Policy and a subprocessor list (Google, Cloudflare, Neon, Resend) must be published before the first external customer. |
| LEG-002 | A Data Processing Agreement template must be available on request. |
| LEG-003 | The ToS must disclose the free-tier availability posture in §1.1 row 16 honestly. |
| LEG-004 | A security incident notification commitment must be stated and operationally achievable. |

### 3.9 Corrections to existing requirements

| Existing ID | Change | Why |
|---|---|---|
| APR-010 | Fold into APR-005; amount thresholds ship with the engine in Phase 2 | APR-005 already requires conditions on "any document attribute". A separate Phase-2 item invites a second condition evaluator. |
| PO-008 | Commitment is created on **issue**, not approval | An approved-but-untransmitted PO holding a commitment strands funds when transmission fails (PO-015). |
| REL-001 / REL-005 | Restated for the free phase in §1.1 row 16; original targets bind at graduation | Publishing 99.5 % on `min-instances=0` would be a false commitment. |
| COL-005 | Malware scanning delivered as D-14's compensating controls until graduation, with the residual risk accepted in writing | Full AV does not fit the free tier; the requirement is not waived, its implementation is staged and gated. |
| PERF-001 | Excludes cold start, which is measured under OPS-006 | Otherwise the metric measures the hosting tier, not the application. |

---

## 4. 🚚 Delivery phases

Sized in **stories, not weeks** — throughput depends on agent caps (§6), so a week estimate would be fiction. Indicative rate at the current fleet is **3–5 stories/day**.

Each phase ends at a **milestone** (`M0`…`M5`). A milestone is the only thing that produces a pull request to `main` (§6.4).

| Milestone | Name | Delivers | Exit criteria | Stories |
|---|---|---|---|---:|
| **M0** | Rails | A deployed, empty, production-shaped application: sign in, one seeded tenant, an audited CRUD screen, CI green, agent orchestration proven end-to-end. Nothing business-valuable — everything the business logic will stand on. | Deployed to Cloud Run + Pages on a real domain; auth with MFA; RLS proven by the TEN-010 isolation suite; audit, idempotency, outbox, job runner, storage and email ports all exercised by a test; OpenAPI→TS client generated in CI; app shell with ⌘K, dark/light, virtualized grid; a11y harness failing on a seeded violation. | 26 |
| **M1** | Budget spine | The trustworthy system of record. Organizations, BU/OUs, master data, projects to five levels with roll-up/roll-down, and the complete budget ledger including cross-hierarchy transfers, plus Excel/CSV import. | ACC-001 and ACC-003 pass against real Postgres; every dashboard balance reconciles to its ledger; nightly drift report reads zero; 10,000-row import completes as a background job with a row-level error report. | 26 |
| **M2** | Governed demand | Capital requisitions that reserve real money, and the approval engine that authorizes them — including the visual builder and its keyboard equivalent. | A requisition moves Draft→Approved through a multi-level conditional workflow, generates its sub-project, and reserves budget atomically; editing the workflow does not alter in-flight documents (ACC-007); the builder is fully operable without a mouse (APR-002). | 25 |
| **M3** | **First sellable release** | Vendors, RFQs, bid comparison, awards, and purchase orders issued by email with change orders. Closes the money loop end to end. | ACC-002, ACC-005, ACC-006 pass; a complete project→requisition→RFQ→award→PO→email flow is operable without a mouse (ACC-008); PO PDF reproduces from its snapshot (PO-014); SPF/DKIM/DMARC verified (EML-001). **This is the first release you can sell.** | 28 |
| **M4** | Full Phase-1 scope | Warehouses and fixed assets, reporting and exports, custom fields and rules, search, notifications, preferences and help. Completes `requirements.md` Phase 1. | Every Phase-1 ✅ in `requirements.md` §2.2 is implemented and traced; HTML/PDF/Excel exports reconcile to the dashboard under identical filters (RPT-007). | 34 |
| **M5** | Customer-ready | Self-serve tenancy, plan quotas, MAU metering, security and accessibility verification, backup/restore evidence, legal surface, graduation dashboard. | ASVS L2 self-assessment complete with no open critical/high; WCAG 2.2 AA audit passed on critical paths; restore drill evidence committed; ToS/Privacy/DPA published; graduation triggers instrumented and alerting. | 24 |

**Total: 162 stories.**

Phase order is not negotiable and follows dependency, not preference: money before demand, demand before sourcing, sourcing before commitment. Reporting sits in M4 because a report of nothing is nothing.

---

## 5. 🗺️ Product roadmap

> **This table is generated.** The source of truth is `agents/roadmap.yaml`. Run `agents/scripts/flo roadmap` to regenerate. CI fails the build if this block drifts from the YAML (`flo roadmap --check`), which is the mechanism that keeps the roadmap current on every merge.

<!-- ROADMAP:BEGIN -->
<!-- generated by agents/scripts/flo roadmap — do not edit by hand -->

#### M0 — Rails · 26/26 done

> A deployed, empty, production-shaped application. No business value, everything the business logic stands on.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E01-S01** Monorepo skeleton, tooling, ruff/mypy/eslint/tsc config | E01 | chore | M | COMP-004 | — |
| ✅ | **E01-S02** Local stack: Postgres 17 + MinIO + Mailpit via one command | E01 | chore | M | OPS-007 | ~~E01-S01~~ |
| ✅ | **E01-S03** API container image, slim multi-stage, non-root, health endpoints | E01 | chore | M | REL-003 | ~~E01-S01~~ |
| ✅ | **E01-S04** CI: lint, types, tests, gitleaks, import-linter, roadmap drift check | E01 | chore | L | SEC-012 | ~~E01-S03~~ |
| ✅ | **E01-S05** Deploy API to Cloud Run and SPA to Cloudflare Pages from CI | E01 | chore | L | SEC-003, SEC-005, COMP-004, SEC-012 | ~~E01-S04~~ |
| ✅ | **E01-S06** Neon + R2 + Secret Manager wiring, infra/SETUP.md, registry pruning | E01 | chore | M | SEC-005, OPS-001 | ~~E01-S05~~ |
| ✅ | **E01-S07** Gate self-tests - every CI gate proves it fails on a planted violation | E01 | chore | M | SEC-012 | ~~E01-S04~~ |
| ✅ | **E01-S08** Production migration runner, packaged in the image, run by flo-migrate | E01 | migration | M | REL-002, SEC-005 | ~~E01-S05~~ |
| ✅ | **E02-S01** IdentityProvider port + LocalIdentityProvider, argon2id, NIST password policy | E02 | security | L | AUTH-003, AUTH-004, AUTH-005, AUTH-007, D-05 | ~~E01-S02~~ |
| ✅ | **E02-S02** Server sessions, httpOnly cookies, CSRF, idle and absolute timeout, revocation | E02 | security | L | AUTH-009, AUTH-010, SEC-007 | ~~E02-S01~~ |
| ✅ | **E02-S03** Password reset: single-use short-lived tokens, no account enumeration | E02 | security | M | AUTH-007, AUTH-008 | ~~E02-S02~~, ~~E03-S06~~ |
| ✅ | **E02-S04** TOTP MFA, mandatory for privileged roles, step-up re-auth for high-risk actions | E02 | security | L | AUTH-006, SEC-009 | ~~E02-S02~~ |
| ✅ | **E02-S05** RBAC: roles, permissions, org/BU/project/record/action scope, default-deny | E02 | security | L | USR-001, USR-002, USR-003, USR-004, USR-005, USR-006 | ~~E02-S02~~, ~~E03-S02~~ |
| ✅ | **E02-S06** Effective-access explorer endpoint and screen | E02 | api | M | USR-010, USR-008, USR-009 | ~~E02-S05~~ |
| ✅ | **E03-S01** Money primitives: Decimal, NUMERIC(18,4), central rounding, float lint ban | E03 | ledger | M | FIN-001, FIN-002, FIN-009 | ~~E01-S01~~ |
| ✅ | **E03-S02** Tenancy kernel: session org_id, RLS SET LOCAL, scoped repository base | E03 | security | L | SEC-008, ACC-004, D-06 | ~~E01-S02~~ |
| ✅ | **E03-S03** RFC 9457 problem details, error taxonomy, no internal disclosure | E03 | api | M | ARCH-007, SEC-011, UX-005 | ~~E01-S01~~ |
| ✅ | **E03-S04** Audit trail: append-only table, triggers, before/after, correlation id | E03 | security | L | AUD-001, AUD-002, AUD-003, AUD-004, AUD-006, AUD-010 | ~~E03-S02~~ |
| ✅ | **E03-S05** Idempotency middleware keyed on (org, key, body hash) | E03 | concurrency | M | DATA-003, FIN-012, WF-004 | ~~E03-S03~~ |
| ✅ | **E03-S06** Job queue (SKIP LOCKED), outbox, cron tick endpoint, Storage and Email ports | E03 | engine | L | ARCH-006, REL-007, PERF-004, COL-006, D-07, D-08, D-10 | ~~E03-S04~~ |
| ✅ | **E04-S01** Design tokens, Tailwind v4 setup, light/dark, neutral chrome palette | E04 | ui | M | UX-006, A11Y-005 | ~~E01-S01~~ |
| ✅ | **E04-S02** App shell: nav, breadcrumbs, command palette, focus management, skip links | E04 | ui | L | UX-001, XFN-010, A11Y-002 | ~~E04-S01~~ |
| ✅ | **E04-S03** Data grid: TanStack Table, virtualization, server filter/sort, saved views, grid semantics | E04 | ui | L | XFN-002, XFN-003, PERF-005, A11Y-008 | ~~E04-S02~~ |
| ✅ | **E04-S04** OpenAPI to TS client generation, forms kit, a11y harness (axe + keyboard) in CI | E04 | ui | L | A11Y-001, A11Y-006, A11Y-010, XFN-008 | ~~E04-S03~~, ~~E03-S03~~ |
| ✅ | **E04-S05** StatusPill primitive: closed per-document-type tone map, icon always, never author-coloured | E04 | ui | M | TAG-001, TAG-002, TAG-003, A11Y-004 | ~~E04-S01~~ |
| ✅ | **E04-S06** Material layer: tinted shadows, lit edge, grain, honest glass, glow focus ring | E04 | ui | M | UX-006, A11Y-005 | ~~E04-S01~~ |

#### M1 — Budget spine · 32/32 done

> The trustworthy system of record. Projects, hierarchy and the complete budget ledger.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E05-S01** Organization and BU/OU with unique codes, settings precedence | E05 | crud | M | ORG-001, ORG-002, ORG-012 | ~~E02-S05~~ |
| ✅ | **E05-S02** Bill To / Ship To addresses with effective dates | E05 | crud | S | ORG-005 | ~~E05-S01~~ |
| ✅ | **E05-S03** Master data: departments, ledger accounts, UoM, tax codes, payment terms, categories | E05 | crud | L | ORG-010, ORG-011, ORG-009, XFN-009 | ~~E05-S01~~ |
| ✅ | **E05-S04** Fiscal calendar and period open/close with authorization and audit | E05 | engine | M | BUD-010, FIN-010 | ~~E05-S01~~ |
| ✅ | **E05-S05** FX: ECB daily rate ingest, rate table, effective dating, missing-rate block | E05 | engine | M | FX-001, FX-002, FX-003, FX-004, FIN-003 | ~~E03-S06~~ |
| ✅ | **E05-S09** Identity belongs to an organization: membership, org_id on the session, seeded first tenant and bootstrap command | E05 | security | L | AUTH-001, AUTH-005, ORG-001, TEN-010 | ~~E05-S01~~ |
| ✅ | **E05-S10** Sign-in screen: CSRF bootstrap, login, MFA challenge, logout, error and locked states | E05 | ui | L | AUTH-001, AUTH-007, AUTH-010 | ~~E05-S09~~ |
| ✅ | **E05-S11** Login throttling: per-identity and per-client failure limits, trusted client IP behind Cloudflare | E05 | security | M | AUTH-004, AUTH-007, SEC-001 | ~~E05-S09~~ |
| ✅ | **E05-S12** Multi-organization membership: (identity_id, org_id) key, chosen organization on the session, chooser, switcher, tenant label | E05 | security | L | AUTH-001, SEC-008, TEN-010 | ~~E05-S09~~, ~~E05-S10~~ |
| ✅ | **E05-S13** Invitation acceptance: issue, validate, accept, withdraw and resend with a hashed single-use token | E05 | security | M | AUTH-001, AUTH-003, AUTH-004, AUTH-005, AUTH-006, AUTH-007, AUTH-008, AUTH-011, SEC-006, SEC-008, TEN-010 | ~~E05-S11~~, ~~E05-S12~~ |
| ✅ | **E05-S14** Invitation acceptance screen: /invite/:token, uniform unavailable state, MFA handoff | E05 | ui | S | AUTH-003, AUTH-004, AUTH-006, AUTH-007, A11Y-006, UX-004, UX-005 | ~~E05-S13~~ |
| ✅ | **E06-S01** Project entity, scoped numbering sequence, department and ledger account | E06 | crud | M | PROJ-001, PROJ-014, PROJ-019, SEQ-001, SEQ-002, SEQ-003, SEQ-004 | ~~E05-S03~~ |
| ✅ | **E06-S02** Five-level hierarchy with recursive CTE traversal and depth guard | E06 | engine | L | PROJ-004, PROJ-005 | ~~E06-S01~~ |
| ✅ | **E06-S03** Project lifecycle state machine with permission and budget-effect enforcement | E06 | engine | L | PROJ-012, PROJ-013, PROJ-018, WF-002, WF-006 | ~~E06-S01~~ |
| ✅ | **E06-S04** Roll-down and roll-up funding modes, set per BU/OU and inherited | E06 | ledger | L | PROJ-006, PROJ-007, PROJ-008 | ~~E06-S02~~, ~~E07-S02~~ |
| ✅ | **E06-S05** Phases, milestones, planned vs actual dates, owner, sponsor, health, percent complete | E06 | crud | M | PROJ-011, PROJ-015 | ~~E06-S01~~ |
| ✅ | **E06-S06** Project risks with likelihood, impact, owner, mitigation, due date, status | E06 | crud | M | PROJ-016 | ~~E06-S01~~ |
| ✅ | **E06-S07** Project list and detail screens, filter/sort/group/search, saved views | E06 | ui | L | PROJ-020, XFN-002 | ~~E06-S03~~, ~~E04-S03~~ |
| ✅ | **E06-S08** Project dashboard with hierarchy visual and drill-down to ledger entries | E06 | ui | L | PROJ-009, PROJ-021, RPT-002, RPT-003, A11Y-009 | ~~E06-S07~~, ~~E07-S06~~ |
| ✅ | **E07-S01** Ledger schema, append-only triggers, entry types, partitioning, source linkage | E07 | migration | L | FIN-004, FIN-007, BUD-005, BUD-006, ARCH-003 | ~~E03-S01~~, ~~E03-S04~~ |
| ✅ | **E07-S02** project_balance rollup maintained in-transaction with the ledger write | E07 | ledger | L | FIN-005, FIN-006, BUD-011, D-11 | ~~E07-S01~~ |
| ✅ | **E07-S03** Allocation command with authorization, reason, effective date and audit | E07 | ledger | M | BUD-001, BUD-006, BUD-007 | ~~E07-S02~~ |
| ✅ | **E07-S04** Reservation and release primitives, exactly-once release guarantee | E07 | ledger | L | FIN-011, FIN-012, BUD-008, ACC-001, ACC-006 | ~~E07-S02~~ |
| ✅ | **E07-S05** Commitment, actual and reversal primitives with source-document lineage | E07 | ledger | L | FIN-004, FIN-011, AUD-007 | ~~E07-S04~~ |
| ✅ | **E07-S06** Balance query API: MTD/QTD/YTD/fiscal/life-to-date/range, reconcile to entries | E07 | api | M | BUD-009, BUD-011, ACC-003 | ~~E07-S05~~ |
| ✅ | **E07-S07** Same-level transfer, atomic, one transfer_group_id | E07 | ledger | M | BUD-002, BUD-004 | ~~E07-S05~~ |
| ✅ | **E07-S08** Cross-hierarchy transfer up-then-down through both ancestries, one transaction | E07 | ledger | L | BUD-003, BUD-004, WF-003 | ~~E07-S07~~, ~~E06-S02~~ |
| ✅ | **E07-S09** Nightly reconciliation job: recompute from ledger, report drift, never correct | E07 | engine | M | BUD-013, OBS-004 | ~~E07-S06~~, ~~E03-S06~~ |
| ✅ | **E08-S01** Import framework: template versioning, column mapping, type and reference validation | E08 | engine | L | IMP-001, IMP-002, IMP-003, IMP-004 | ~~E03-S06~~ |
| ✅ | **E08-S02** Dry-run preview, row/column error report, atomic or explicitly partial commit | E08 | engine | L | IMP-005, IMP-006, IMP-007 | ~~E08-S01~~ |
| ✅ | **E08-S03** Import batch record, idempotent re-import by external key, async with progress | E08 | engine | M | IMP-008, IMP-009, IMP-012, PERF-004 | ~~E08-S02~~ |
| ✅ | **E08-S04** Project and budget import templates end to end | E08 | crud | M | PROJ-001, IMP-001 | ~~E08-S03~~, ~~E07-S03~~ |

#### M2 — Governed demand · 31/31 done

> Requisitions that reserve real money, and the approval engine that authorizes them.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E09-S01** Requisition header, scoped numbering, project-linked and standalone | E09 | crud | M | REQ-001, REQ-010, SEQ-001 | ~~E06-S03~~ |
| ✅ | **E09-S02** Item and service lines with explicit type tagging and quantity/amount tracking | E09 | crud | M | REQ-006, REQ-015 | ~~E09-S01~~ |
| ✅ | **E09-S03** Catalogue: BU/OU-scoped suggestions from prior requested, sourced and purchased items | E09 | engine | M | REQ-007, REQ-008, XFN-009 | ~~E09-S02~~ |
| ✅ | **E09-S04** Submission validation: fields, active master data, eligibility, funds, routing | E09 | engine | L | REQ-011, WF-002, WF-006 | ~~E09-S02~~, ~~E07-S06~~ |
| ✅ | **E09-S05** Requisition lifecycle state machine | E09 | engine | L | REQ-005, REQ-016, WF-002 | ~~E09-S04~~, ~~E09-S03~~, ~~E10-S05~~, ~~E10-S06~~ |
| ✅ | **E09-S06** Approval reserves budget and generates the sub-project, one transaction | E09 | ledger | L | REQ-002, REQ-003, REQ-004, PROJ-003, ACC-001, WF-003 | ~~E09-S05~~, ~~E07-S04~~, ~~E10-S05~~ |
| ✅ | **E09-S07** Release on reject, withdraw, cancel, expire or reduce — exactly once | E09 | ledger | M | REQ-013, FIN-011, ACC-006 | ~~E09-S06~~ |
| ✅ | **E09-S08** Controlled return, amendment and resubmission preserving prior values | E09 | engine | M | REQ-012, APR-015, DATA-002 | ~~E09-S05~~, ~~E09-S07~~, ~~E10-S07~~ |
| ✅ | **E09-S09** Linked-record graph: RFQs, bids, awards, POs, approvals, notes, ledger entries | E09 | api | M | REQ-009, WF-001 | ~~E09-S06~~, ~~E09-S10~~, ~~E10-S07~~, ~~E09-S08~~ |
| ✅ | **E09-S10** Notes and attachments on all business documents, upload validation, quarantine | E09 | security | L | COL-001, COL-002, COL-003, COL-004, COL-005, COL-006, COL-007, COL-008, D-14 | ~~E03-S06~~, ~~E09-S01~~ |
| ✅ | **E09-S11** Requisition screens: create, lines, submit, track, quantity rollup | E09 | ui | L | REQ-015, UX-003, UX-004 | ~~E09-S09~~, ~~E04-S03~~, ~~E09-S08~~, ~~E10-S06~~ |
| ✅ | **E09-S12** Resubmit and amendment screens: review changes, funding effect, version lineage | E09 | ui | L | REQ-012, APR-015, DATA-002, UX-003 | ~~E09-S08~~, ~~E09-S11~~ |
| ✅ | **E09-S14** M2 exit criterion end to end: a requisition through a multi-level conditional workflow to approval, sub-project and reservation | E09 | test | S | WF-002, WF-003, REQ-002, ACC-001 | ~~E09-S12~~ |
| ✅ | **E09-S13** Roles and permission catalogue: every checked permission grantable, Project Manager role, budget governance decisions and user guide | E09 | security | M | USR-007, TEN-010 | ~~E09-S12~~ |
| ✅ | **E09-S15** Project Requests: own document type, workflow, permission and name; sponsors; abandoned on cancel and kept out of budget totals | E09 | engine | L | REQ-004 | ~~E09-S13~~ |
| ✅ | **E09-S16** Sub-project funding: an approved requisition's sub-project draws from its main project; funds return on cancel | E09 | ledger | L | REQ-002, ACC-001, WF-003, FIN-011 | ~~E09-S13~~ |
| ✅ | **E09-S17** Block governed actions until their approval workflow is published | E09 | engine | M | BUD-007, WF-001 | ~~E09-S13~~, ~~E09-S15~~ |
| ✅ | **E09-S18** Expired master codes: flag, substitute at approval, block downstream; no code changes by amendment | E09 | engine | L | AUD-001 | ~~E09-S13~~ |
| ✅ | **E10-S01** Workflow definition schema, versioning, active-document version pinning | E10 | migration | L | APR-011, ACC-007 | ~~E03-S04~~ |
| ✅ | **E10-S02** Condition evaluator over any document attribute including amount and custom fields | E10 | engine | L | APR-005, APR-010 | ~~E10-S01~~ |
| ✅ | **E10-S03** Graph validation: cycle detection, unreachable steps, duplicate approvals, depth limit | E10 | engine | M | APR-006, APR-007, APR-008, APR-012 | ~~E10-S01~~, ~~E10-S02~~ |
| ✅ | **E10-S04** Approver eligibility resolution scoped to organization and BU/OU | E10 | engine | M | APR-004, APR-019, USR-007 | ~~E10-S02~~, ~~E02-S05~~, ~~E10-S03~~ |
| ✅ | **E10-S05** Execution engine: instances, tasks, any-one/all/quorum groups, live membership | E10 | engine | L | APR-009, APR-018, WF-002 | ~~E10-S04~~ |
| ✅ | **E10-S06** Decisions: approve, reject, return, comment, withdraw; full attribution recorded | E10 | engine | M | APR-013, APR-014, AUD-001 | ~~E10-S05~~ |
| ✅ | **E10-S07** Stale-version guard and material-change resubmission policy | E10 | concurrency | M | APR-015, APR-016, DATA-002, WF-001 | ~~E10-S06~~ |
| ✅ | **E10-S08** Delegation, out-of-office, due dates, reminders and escalation | E10 | engine | L | APR-017 | ~~E10-S06~~ |
| ✅ | **E10-S09** Routing explainability: which rule matched and why this approver | E10 | api | M | APR-021 | ~~E10-S05~~, ~~E10-S06~~, ~~E10-S08~~ |
| ✅ | **E10-S10** Approval inbox: pending, overdue, completed, delegated views | E10 | ui | L | APR-020 | ~~E10-S06~~, ~~E04-S03~~, ~~E10-S08~~, ~~E10-S09~~ |
| ✅ | **E10-S11** Visual workflow builder, drag-and-drop canvas | E10 | ui | L | APR-001 | ~~E10-S03~~, ~~E04-S02~~ |
| ✅ | **E10-S12** Workflow list, version history and diff, route preview (the keyboard outline ships with the canvas in E10-S11) | E10 | ui | L | APR-011, APR-021, ACC-007 | ~~E10-S11~~, ~~E10-S05~~ |
| ✅ | **E10-S13** Wire workflows to projects, requisitions, vendors, RFQs, awards, POs, budget changes | E10 | engine | M | APR-003, PROJ-002, VEN-005, BUD-007 | ~~E10-S07~~ |

#### M3 — First sellable release · 100/100 done

> Vendors, RFQs, awards and purchase orders by email. Closes the money loop end to end.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E11-S01** Vendor profile, searchable list, global and BU/OU scope, local disable | E11 | crud | M | VEN-001, VEN-008, VEN-009, ORG-003 | ~~E05-S01~~ |
| ✅ | **E11-S09** Status vocabulary aligned to MASTER 2.3: vendor, RFQ, award and purchase-order maps and labels | E11 | ui | S | TAG-001, TAG-002, TAG-003, A11Y-004, VEN-012, PO-007 | ~~E11-S01~~ |
| ✅ | **E11-S10** Shared decision panel at phone width: footer reflow, close button never covered | E11 | ui | M | A11Y-011, A11Y-002, UX-008, APR-020 | ~~E11-S09~~ |
| ✅ | **E11-S02** Typed contacts: billing, service/delivery, additional types | E11 | crud | S | VEN-002 | ~~E11-S01~~ |
| ✅ | **E11-S03** Vendor documents with issue/expiry, verification status, expiry notification | E11 | crud | M | VEN-003, VEN-011, OBS-004 | ~~E11-S01~~, ~~E09-S10~~ |
| ✅ | **E11-S04** Field-level access control and masking for tax and banking data | E11 | security | M | VEN-014, CUS-008, PRIV-001 | ~~E11-S01~~, ~~E02-S05~~ |
| ✅ | **E11-S05** Onboarding request, configurable questionnaire, weights and scoring | E11 | engine | L | VEN-004, VEN-006 | ~~E11-S01~~ |
| ✅ | **E11-S06** Duplicate identifier detection, approval on create/activate/suspend/reactivate | E11 | engine | M | VEN-005, VEN-010, VEN-012 | ~~E11-S05~~, ~~E10-S13~~, ~~E11-S02~~, ~~E11-S04~~ |
| ✅ | **E11-S07** Performance scoring across quality, price, delivery, service, with dispute history | E11 | crud | M | VEN-007, VEN-015 | ~~E11-S01~~ |
| ✅ | **E11-S08** Vendor open questions for the operator (parking story) | E11 | docs | S | VEN-003, VEN-007, VEN-014 | — |
| ✅ | **E11-S11** Vendor eligibility: one server rule, one web component | E11 | engine | M | VEN-012, A11Y-004 | ~~E11-S03~~, ~~E11-S06~~, ~~E11-S09~~ |
| ✅ | **E11-S12** Vendor list and profile screens, documents table and document sheet | E11 | ui | L | VEN-001, VEN-002, VEN-003, VEN-011, VEN-013, OBS-004 | ~~E11-S02~~, ~~E11-S03~~, ~~E11-S11~~ |
| ✅ | **E11-S13** Tax and Banking card: masked by default, audited reveal | E11 | ui | M | VEN-014, CUS-008, PRIV-001 | ~~E11-S04~~, ~~E11-S12~~ |
| ✅ | **E11-S14** Request a vendor: form, live duplicate check, drafts, submit | E11 | ui | L | VEN-004, VEN-010, A11Y-006 | ~~E11-S06~~, ~~E11-S12~~ |
| ✅ | **E11-S15** Onboarding decision panel: vendor evidence block | E11 | ui | M | VEN-005, VEN-010, APR-020 | ~~E11-S06~~, ~~E11-S10~~, ~~E11-S11~~ |
| ✅ | **E11-S16** Vendor status, availability and local-disable dialogs | E11 | ui | M | VEN-005, VEN-008, VEN-009, A11Y-002 | ~~E11-S06~~, ~~E11-S12~~ |
| ✅ | **E11-S17** Questionnaire administration screen | E11 | ui | M | VEN-006, CUS-007, A11Y-003 | ~~E11-S05~~ |
| ✅ | **E11-S18** Vendor Performance card and scorecard sheet | E11 | ui | M | VEN-007, VEN-015 | ~~E11-S07~~, ~~E11-S12~~ |
| ✅ | **E11-S19** Live duplicate check carries identifiers in the body, never the URL | E11 | security | S | VEN-014, AUD-006 | ~~E11-S06~~, ~~E11-S14~~ |
| ✅ | **E11-S20** The approver sees a directly created vendor has no questionnaire | E11 | ui | S | VEN-004, VEN-005, VEN-006 | ~~E11-S05~~, ~~E11-S06~~, ~~E11-S15~~ |
| ✅ | **E11-S21** Eligible Here only for a unit the user actually belongs to | E11 | ui | M | VEN-012, VEN-008 | ~~E11-S11~~, ~~E11-S12~~ |
| ✅ | **E11-S22** Scorecard actions follow the server's per-action permissions | E11 | ui | S | VEN-015 | ~~E11-S07~~, ~~E11-S18~~ |
| ✅ | **E12-S01** RFQ from approved requisition lines, open-quantity guard | E12 | engine | L | SRC-001, SRC-003, SRC-018 | ~~E09-S06~~, ~~E11-S01~~ |
| ✅ | **E12-S02** RFQ content, invitations, deadline, terms, attachments, vendor eligibility check | E12 | crud | M | SRC-002, VEN-012 | ~~E12-S01~~, ~~E11-S02~~, ~~E11-S11~~ |
| ✅ | **E12-S03** RFQ lifecycle and post-publication versioning communicated to invitees | E12 | engine | M | SRC-004, SRC-005 | ~~E12-S02~~ |
| ✅ | **E12-S04** Bid capture: line prices, currency, tax, freight, lead time, validity, exceptions | E12 | crud | M | SRC-006 | ~~E12-S03~~ |
| ✅ | **E12-S05** Bid confidentiality and late-bid block with audited override | E12 | security | M | SRC-007, SRC-008 | ~~E12-S04~~ |
| ✅ | **E12-S06** Comparison engine: normalized total and unit cost, tax, freight, lead time, vendor score | E12 | engine | L | SRC-009, SRC-010 | ~~E12-S04~~, ~~E05-S05~~, ~~E12-S05~~ |
| ✅ | **E12-S07** Evaluation scoring with comments and conflict-of-interest declarations | E12 | crud | M | SRC-011 | ~~E12-S06~~ |
| ✅ | **E12-S08** Award: split by line/quantity, scope and reserved-funds guard, non-lowest justification | E12 | ledger | L | SRC-012, SRC-013, SRC-014, SRC-016, REQ-014 | ~~E12-S07~~, ~~E07-S04~~ |
| ✅ | **E12-S09** Cancel or supersede RFQ/award, preserve history, reconcile budget effect | E12 | ledger | M | SRC-017, SRC-015, WF-005 | ~~E12-S08~~ |
| ✅ | **E12-S10** Comparison dashboard screen with accessible table equivalent | E12 | ui | L | SRC-009, A11Y-009, RPT-013 | ~~E12-S06~~, ~~E04-S03~~, ~~E12-S07~~, ~~E11-S09~~, ~~E12-S21~~, ~~E12-S22~~ |
| ✅ | **E12-S11** RFQ list and RFQ detail screens | E12 | ui | L | SRC-004, SRC-015, SRC-007 | ~~E12-S03~~, ~~E11-S09~~ |
| ✅ | **E12-S12** New RFQ from approved lines: line picker with the open-quantity guard | E12 | ui | M | SRC-001, SRC-003, REQ-014, REQ-015 | ~~E12-S01~~, ~~E12-S11~~ |
| ✅ | **E12-S13** RFQ editor, invitations with the eligibility picker, publish and amend | E12 | ui | L | SRC-002, SRC-004, SRC-005, VEN-012 | ~~E12-S02~~, ~~E12-S03~~, ~~E12-S11~~, ~~E11-S11~~ |
| ✅ | **E12-S14** Record a bid: bid sheet, two times, vendor currency, late-bid override | E12 | ui | L | SRC-006, SRC-008, SRC-010 | ~~E12-S04~~, ~~E12-S05~~, ~~E12-S11~~ |
| ✅ | **E12-S15** Evaluation screen: declare first, then score | E12 | ui | M | SRC-011 | ~~E12-S07~~, ~~E12-S11~~ |
| ✅ | **E12-S16** Award draft screen: lines, justification, scope and funds check | E12 | ui | L | SRC-012, SRC-013, SRC-014, SRC-016 | ~~E12-S08~~, ~~E12-S10~~ |
| ✅ | **E12-S17** Award decision panel: Award Evidence block | E12 | ui | M | SRC-013, APR-003, APR-020 | ~~E12-S08~~, ~~E11-S10~~, ~~E12-S16~~ |
| ✅ | **E12-S18** Cancel RFQ and supersede award dialogs | E12 | ui | M | SRC-017 | ~~E12-S09~~, ~~E12-S11~~ |
| ✅ | **E12-S19** Sourcing open questions for the operator (parking story) | E12 | docs | S | SRC-016, SRC-017 | — |
| ✅ | **E12-S20** RFQ editor: Evaluation Criteria and Evaluators cards (split from E12-S13) | E12 | ui | M | SRC-002, SRC-011 | ~~E12-S07~~, ~~E12-S13~~ |
| ✅ | **E12-S21** Comparison engine follow-up: selection totals, amount to spare, late override, counts (for E12-S10) | E12 | engine | M | SRC-009, SRC-008, SRC-014, SRC-016 | ~~E12-S06~~ |
| ✅ | **E12-S22** Comparison engine: converted unit price on each cell (SRC-009 unit cost, for E12-S10) | E12 | engine | S | SRC-009, SRC-010 | ~~E12-S06~~, ~~E12-S21~~ |
| ✅ | **E12-S23** No zero-value lines: bids refuse a quoted price of 0 or one that rounds to 0, a bid must quote a line, and the zero-price special cases go | E12 | engine | M | SRC-006, FIN-009 | ~~E13-S02~~ |
| ✅ | **E12-S24** Lines with no priced quote: one derived rule across documents, auto-cancel at award approval, a small notice | E12 | engine | L | SRC-009, SRC-018 | ~~E12-S23~~, ~~E12-S08~~, ~~E13-S07~~ |
| ✅ | **E12-S25** Retrying a submit replays it instead of re-saving the draft (bids, scores, award) | E12 | ui | M | ACC-002, UX-005 | ~~E12-S14~~, ~~E12-S15~~, ~~E12-S16~~ |
| ✅ | **E12-S26** Release audit fixes: award reads behind the declaration, lowest-price flag at submit, PO read figures, webhook signature | E12 | engine | M | SRC-011, SRC-014, PO-013, SEC-011 | ~~E12-S07~~, ~~E12-S16~~, ~~E13-S06~~, ~~E13-S10~~, ~~E13-S12~~ |
| ✅ | **E12-S27** A declared conflict outlives removal from the evaluator list | E12 | engine | S | SRC-011 | ~~E12-S07~~, ~~E12-S26~~ |
| ✅ | **E12-S28** RFQ change responses carry the caller's edit and approve flags | E12 | api | S | SRC-002, UX-005, ACC-008 | ~~E12-S03~~, ~~E12-S27~~ |
| ✅ | **E13-S01** PO from awarded requisition lines or authorized project items, scoped numbering | E13 | crud | L | PO-001, PO-002, PO-006, SEQ-001 | ~~E12-S08~~, ~~E12-S09~~ |
| ✅ | **E13-S02** Tax and freight per BU/OU policy, separately visible on line and document | E13 | ledger | M | FIN-008, FIN-009, PO-016 | ~~E13-S01~~ |
| ✅ | **E13-S03** PO lifecycle state machine | E13 | engine | M | PO-007, WF-002 | ~~E13-S01~~, ~~E11-S09~~ |
| ✅ | **E13-S04** PO approval workflow before issue | E13 | engine | M | PO-003, APR-003 | ~~E13-S03~~, ~~E10-S13~~, ~~E13-S02~~ |
| ✅ | **E13-S05** Issue converts reservation to commitment atomically; partial POs reduce open quantity only | E13 | ledger | L | PO-008, PO-009, WF-003, ACC-002 | ~~E13-S04~~, ~~E07-S05~~, ~~E12-S23~~ |
| ✅ | **E13-S06** Immutable issued PO; numbered, approved change orders with field-level diff | E13 | engine | L | PO-010, PO-011, DATA-005, ACC-005 | ~~E13-S05~~ |
| ✅ | **E13-S07** Cancel or reduce releases unused commitment exactly once, history preserved | E13 | ledger | M | PO-013, FIN-011, ACC-006, WF-005 | ~~E13-S06~~ |
| ✅ | **E13-S08** PO PDF reproducible from stored snapshot and template version | E13 | engine | L | PO-014, DATA-005 | ~~E13-S06~~ |
| ✅ | **E13-S09** Email transmission via outbox, recipient/time/result/version recorded, retry without duplication | E13 | engine | L | PO-004, PO-012, PO-015, ARCH-006, ACC-002 | ~~E13-S08~~, ~~E03-S06~~ |
| ✅ | **E13-S10** Deliverability: SPF/DKIM/DMARC verification, bounce and complaint handling, suppression list | E13 | engine | M | EML-001, EML-002, EML-003, EML-006 | ~~E13-S09~~ |
| ✅ | **E13-S11** Internal vs vendor-facing notes and attachments, enforced by test | E13 | security | M | PO-017, EML-005, COL-002 | ~~E13-S09~~, ~~E09-S10~~ |
| ✅ | **E13-S12** PO list and PO detail screens | E13 | ui | L | PO-007, PO-013, UX-004 | ~~E13-S03~~, ~~E13-S05~~, ~~E11-S09~~, ~~E13-S06~~, ~~E13-S09~~ |
| ✅ | **E13-S13** Create POs from awarded lines | E13 | ui | M | PO-001, PO-009, SRC-018 | ~~E13-S01~~, ~~E13-S12~~ |
| ✅ | **E13-S14** PO editor: header, lines with tax and freight apart, budget preview, vendor eligibility | E13 | ui | L | PO-002, PO-016, PO-017, VEN-012 | ~~E13-S01~~, ~~E13-S02~~, ~~E13-S04~~, ~~E13-S11~~, ~~E13-S12~~, ~~E11-S11~~ |
| ✅ | **E13-S15** Issue: confirmation and signature moment 5 | E13 | ui | M | PO-008, PO-012, A11Y-009 | ~~E13-S05~~, ~~E13-S09~~, ~~E13-S12~~ |
| ✅ | **E13-S16** Transmission log, change recipient and resend | E13 | ui | M | PO-004, PO-015, EML-002, EML-003 | ~~E13-S09~~, ~~E13-S10~~, ~~E13-S12~~ |
| ✅ | **E13-S17** Vendor copy preview: email and PDF as the supplier sees them | E13 | ui | M | PO-014, PO-017, EML-005 | ~~E13-S08~~, ~~E13-S11~~, ~~E13-S12~~ |
| ✅ | **E13-S18** Change order screen: field diff, signed budget effect, reapproval line | E13 | ui | M | PO-010, PO-011, ACC-005 | ~~E13-S06~~, ~~E13-S12~~ |
| ✅ | **E13-S19** Cancel or reduce dialog | E13 | ui | M | PO-013, ACC-006 | ~~E13-S07~~, ~~E13-S12~~ |
| ✅ | **E13-S20** PO decision panel: Purchase Order Evidence block | E13 | ui | M | PO-003, APR-020 | ~~E13-S04~~, ~~E11-S10~~ |
| ✅ | **E13-S21** Sending domain status and suppression list (Administration) | E13 | ui | M | EML-001, EML-003 | ~~E13-S10~~ |
| ✅ | **E13-S22** Purchase-order open questions for the operator (parking story) | E13 | docs | S | PO-007 | — |
| ✅ | **E13-S23** PO lock order: withdrawal takes the approval instance before the PO; change-order submit takes the award first | E13 | concurrency | S | PO-007 | ~~E13-S07~~ |
| ✅ | **E13-S24** Vendor cancellation email for a cancelled issued PO, through the outbox | E13 | engine | M | PO-013, PO-015, ARCH-006 | ~~E13-S07~~, ~~E13-S09~~ |
| ✅ | **E13-S25** Per-file vendor-facing mark on PO attachments (records intent, sends nothing until E19-S04) | E13 | security | M | PO-017 | ~~E13-S11~~ |
| ✅ | **E13-S26** An issued purchase order stays immutable after it is closed or cancelled | E13 | migration | S | PO-011, PO-013, PO-014 | ~~E13-S06~~, ~~E13-S07~~, ~~E13-S16~~ |
| ✅ | **E13-S27** Close an issued purchase order from its detail page | E13 | ui | S | PO-007, ACC-008 | ~~E13-S03~~, ~~E13-S12~~ |
| ✅ | **E13-S28** Typed budget effect on a PO change, no hand-written client type | E13 | crud | S | PO-011 | ~~E13-S06~~, ~~E13-S18~~, ~~E13-S19~~ |
| ✅ | **E13-S29** ACC-008 evidence, a keyboard-only walkthrough of the project-to-PO flow | E13 | chore | M | ACC-008 | ~~E13-S27~~, ~~E13-S31~~ |
| ✅ | **E13-S30** Issue refuses to queue a PO email the sending domain cannot send | E13 | engine | M | EML-001, PO-012, UX-005 | ~~E13-S10~~, ~~E13-S21~~ |
| ✅ | **E13-S31** Start Evaluation from a closed RFQ, by keyboard | E13 | ui | S | ACC-008, SRC-004 | ~~E12-S03~~, ~~E12-S10~~, ~~E12-S11~~, ~~E12-S15~~ |
| ✅ | **E13-S32** Release audit follow-ups: one row per PO in the list, early delivery events retried, no vendor edits while a create request is pending | E13 | engine | M | PO-007, EML-003, VEN-012, SEC-011 | ~~E11-S06~~, ~~E13-S10~~, ~~E13-S12~~, ~~E12-S26~~ |
| ✅ | **E13-S33** Focus never falls to the page body on the project-to-PO chain | E13 | ui | M | A11Y-002, ACC-008 | ~~E12-S28~~, ~~E04-S02~~ |
| ✅ | **E13-S34** Change-order and cancellation emails follow the sending-domain gate | E13 | engine | S | EML-001 | ~~E13-S30~~, ~~E13-S24~~, ~~E13-S06~~ |
| ✅ | **E13-S35** Screen corrections from the ACC-008 keyboard runs | E13 | ui | M | UX-004, UX-007, A11Y-002, ACC-008 | ~~E13-S33~~, ~~E22-S09~~, ~~E22-S14~~ |
| ✅ | **E22-S01** Create Project with budget: form and Excel, sponsors, through the project approval workflow | E22 | engine | L | PROJ-003 | ~~E09-S17~~ |
| ✅ | **E22-S02** Soft delete for every draft document | E22 | crud | M | DATA-002 | ~~E09-S15~~ |
| ✅ | **E22-S03** One audit helper instead of twelve, behaviour-preserving | E22 | chore | M | AUD-001 | — |
| ✅ | **E22-S04** M2 milestone review follow-ups: Money zero prop, shared lookup helper, internal collaboration readers, approvals read via service, e2e focus helper | E22 | chore | M | A11Y-001, UX-007 | — |
| ✅ | **E22-S05** Replace MinIO with SeaweedFS in the local stack; bucket via the S3 API | E22 | chore | S | OPS-007 | — |
| ✅ | **E22-S06** Baseline roles read the projects and master data they work against | E22 | security | S | USR-003, USR-005, USR-006, USR-008, ACC-004 | — |
| ✅ | **E22-S07** People have a display name, stored, copied at acceptance, returned beside every email | E22 | migration | M | USR-009, USR-010, SEC-011 | — |
| ✅ | **E22-S08** Expired requisitions use the warning tone | E22 | ui | S | A11Y-004 | — |
| ✅ | **E22-S09** Show people by name, with the email as secondary text | E22 | ui | M | A11Y-004, UX-007 | ~~E22-S07~~ |
| ✅ | **E22-S10** Approval Availability: set, list and revoke an out-of-office delegation | E22 | ui | M | APR-004, APR-014, APR-017, APR-019, A11Y-006 | — |
| ✅ | **E22-S11** Faster checks: template test databases, sharded backend and E2E CI | E22 | chore | M | SEC-012 | — |
| ✅ | **E22-S12** Balanced E2E shards on a production build; backend static job; combined checks need detect | E22 | chore | M | SEC-012 | — |
| ✅ | **E22-S13** One list-scope rule, project grants roll down in lists as in point checks | E22 | security | M | USR-003, ACC-004 | ~~E22-S04~~, ~~E22-S06~~ |
| ✅ | **E22-S14** The unit list follows the list-scope rule: a unit-scoped grant lists its units | E22 | security | S | USR-003, ACC-004, ACC-008 | ~~E22-S13~~, ~~E11-S05~~ |
| ✅ | **E22-S15** Unit-scoped grants reach the requisition lookups and out-of-office delegation | E22 | security | M | USR-003, ACC-004, ACC-008 | ~~E22-S14~~, ~~E09-S02~~ |

#### M4 — Full Phase-1 scope · 49/49 done

> Assets, reporting, custom fields, search and notifications. Completes requirements.md Phase 1.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E14-S01** Warehouses: locations, custodians, status, supported categories | E14 | crud | M | AST-001, AST-002, ORG-007 | ~~E05-S01~~ |
| ✅ | **E14-S02** Append-only stock movements: receipt, transfer, assignment, return, adjustment, disposal | E14 | migration | L | AST-003, AST-006, ARCH-003 | ~~E14-S01~~ |
| ✅ | **E14-S03** FIFO physical assignment, returns and lineage (exception override split to E14-S09) | E14 | engine | M | AST-004 | ~~E14-S02~~ |
| ✅ | **E14-S04** Weighted-average valuation, negative-stock prevention | E14 | ledger | M | AST-005, AST-007 | ~~E14-S02~~ |
| ✅ | **E14-S05** Fixed-asset register with full attribute set and BU/OU linkage | E14 | crud | M | AST-008, ORG-006 | ~~E14-S01~~ |
| ✅ | **E14-S06** Asset creation from PO with lineage to the originating purchase | E14 | engine | M | AST-009, AUD-007 | ~~E14-S05~~, ~~E13-S05~~ |
| ✅ | **E14-S07** Stock-count adjustment with reason and configurable approval (D-37, D-38) | E14 | ledger | M | AST-010, AST-003 | ~~E14-S04~~ |
| ✅ | **E14-S10** Manual actual posting with evidence, configurable approval and budget check (D-36) | E14 | ledger | M | BUD-007, FIN-006 | ~~E07-S05~~ |
| ✅ | **E14-S11** Reverse a posted manual actual, restoring a consumed commitment (D-42) | E14 | ledger | S | FIN-004, BUD-007 | ~~E14-S10~~ |
| ✅ | **E14-S08** A unit grant covers every unit beneath it (BU to OU roll-down; operator decision D-24, 3 Dec 2026) | E14 | security | M | AUTH-001 | — |
| ✅ | **E14-S09** FIFO exception override with admin-only permission asset.fifo_override and audited reason (D-30) | E14 | security | S | AST-004 | ~~E14-S03~~ |
| ✅ | **E15-S01** Governed KPI registry: definition, source, calculation, time basis, currency, refresh | E15 | engine | M | RPT-001, RPT-006 | ~~E07-S06~~ |
| ✅ | **E15-S02** Read models and materialized summaries with as-of time and refresh status | E15 | engine | L | ARCH-004, RPT-014, PERF-003 | ~~E15-S01~~ |
| ✅ | **E15-S03** Row- and field-level authorization enforced at query time | E15 | security | M | RPT-012, SEC-008 | ~~E15-S02~~, ~~E02-S05~~ |
| ✅ | **E15-S04** Drill-down: organization to BU/OU to project to document to transaction | E15 | api | M | RPT-002, PROJ-010 | ~~E15-S03~~ |
| ✅ | **E15-S05** Time analysis across year, fiscal period, quarter, month, week and range | E15 | api | M | RPT-004, BUD-009 | ~~E15-S04~~, ~~E05-S04~~ |
| ✅ | **E15-S06** Executive dashboard, operational dashboards, configurable home dashboard | E15 | ui | L | PROJ-010, RPT-005, XFN-004, RPT-013 | ~~E15-S05~~, ~~E04-S03~~ |
| ✅ | **E15-S07** Saved personal views and governed shared views | E15 | crud | M | RPT-008, XFN-003 | ~~E15-S06~~ |
| ✅ | **E15-S08** Export to HTML, PDF and Excel with context header, reconciling to the dashboard | E15 | engine | L | RPT-009, RPT-010, RPT-007, IMP-010, IMP-011 | ~~E15-S06~~ |
| ✅ | **E15-S09** Async long reports and bulk exports with progress and notification | E15 | engine | M | RPT-011, IMP-012, PERF-004 | ~~E15-S08~~, ~~E03-S06~~ |
| ✅ | **E15-S10** Refuse non-base-currency budgets on new projects (D-22 placeholder, operator 2 Dec 2026) | E15 | crud | S | RPT-006 | ~~E15-S01~~ |
| ✅ | **E15-S11** PO base-currency conversion recorded at draft, submit and send; frozen at send (D-22 amendment, operator 2 Dec 2026) | E15 | engine | M | RPT-006 | ~~E15-S01~~ |
| ✅ | **E15-S12** Refuse deleting a project whose balance is non-zero (D-44) | E16 | crud | S | PROJ-010, RPT-002 | ~~E15-S03~~ |
| ✅ | **E15-S13** Project children, tree and balance roll-up count only sub-projects the caller can see | E16 | api | S | SEC-008, RPT-012 | ~~E15-S03~~ |
| ✅ | **E15-S14** Operational dashboards and configurable home dashboard (split from E15-S06, 7 Dec 2026) | E16 | ui | L | RPT-005, XFN-004, RPT-013 | ~~E15-S06~~, ~~E15-S15~~, ~~E15-S07~~ |
| ✅ | **E15-S15** KPI definitions for any report.view holder (D-55) and the 'Your projects' scope=mine on KPI values and time series (D-56) | E16 | api | S | RPT-001, RPT-005 | ~~E15-S01~~, ~~E15-S05~~ |
| ✅ | **E15-S16** Governed shared dashboard views: report.publish (D-57), audience by report.view at the target (D-58), one-way audited retire (D-59) | E16 | api | M | RPT-008 | ~~E15-S07~~ |
| ✅ | **E16-S01** Field definitions: types, scope, effective dates, order, permissions, retirement | E16 | engine | L | CUS-001, CUS-002, CUS-003, CUS-010 | ~~E05-S03~~ |
| ✅ | **E16-S02** JSONB values with GIN index; generated column plus btree for searchable fields | E16 | migration | L | CUS-009, D-12 | ~~E16-S01~~ |
| ✅ | **E16-S03** Field-level authorization, export and log exclusion for sensitive fields | E16 | security | M | CUS-008, AUD-006, IMP-010 | ~~E16-S02~~, ~~E02-S05~~ |
| ✅ | **E16-S04** Propagation of project custom fields into downstream transactions | E16 | engine | M | CUS-004 | ~~E16-S02~~ |
| ✅ | **E16-S05** Rule engine: deterministic, versioned, auditable, cycle-protected | E16 | engine | L | CUS-005, CUS-006, CUS-007 | ~~E16-S04~~ |
| ✅ | **E16-S06** Custom fields in forms, grids, filters, imports and exports | E16 | ui | M | CUS-002, IMP-003, XFN-002 | ~~E16-S05~~, ~~E04-S04~~ |
| ✅ | **E16-S07** Label groups and tags: scoped definitions, single/multi, required, retire-not-delete | E16 | engine | L | TAG-004, TAG-005, TAG-006, TAG-011, TAG-012, TAG-013, TAG-014 | ~~E16-S01~~ |
| ✅ | **E16-S08** Tag swatch palette: 14 pre-verified colours, deterministic assignment, no free-form hex | E16 | ui | M | TAG-008, TAG-009, TAG-010, A11Y-005 | ~~E16-S07~~, ~~E04-S05~~ |
| ✅ | **E16-S09** Tag component and grid density: pill outline plus dot, max 3 inline plus overflow, keyboard reachable | E16 | ui | M | TAG-010, TAG-015, A11Y-002 | ~~E16-S08~~ |
| ✅ | **E16-S10** Reportable groups become group-by axis, filter facet and export column automatically | E16 | engine | M | TAG-007, TAG-016, RPT-008, IMP-010 | ~~E16-S07~~, ~~E15-S07~~ |
| ✅ | **E16-S12** Custom fields in the project grid: columns, server-side filters, saved views (split from E16-S06, 7 Dec 2026) | E16 | ui | M | XFN-002 | ~~E16-S06~~ |
| ✅ | **E16-S13** Reporting tag filter facet, breakdown table and filtered saved views (split from E16-S10, 7 Dec 2026) | E16 | ui | M | TAG-007, TAG-016, RPT-008 | ~~E16-S10~~, ~~E15-S16~~ |
| ✅ | **E17-S01** Global search over authorized records: identifiers, names, vendor, project, documents | E17 | api | L | XFN-001, SEC-008, SEC-010 | ~~E15-S03~~ |
| ✅ | **E17-S02** Notification engine: in-app and email channels, per-event preferences | E17 | engine | L | XFN-005, XFN-006, AUTH-001 | ~~E03-S06~~ |
| ✅ | **E17-S03** Digest batching so notifications never starve transactional email | E17 | engine | M | EML-004, OPS-004 | ~~E17-S02~~ |
| ✅ | **E17-S04** Safe notification content: authorized deep links, no sensitive data in subjects or previews | E17 | security | M | XFN-007, COL-009, AUD-006 | ~~E17-S02~~ |
| ✅ | **E17-S05** Mentions and subscriptions without exposing unauthorized records | E17 | engine | M | COL-009 | ~~E17-S04~~ |
| ✅ | **E17-S06** User preferences: locale, timezone, theme, notification settings, grid defaults | E17 | crud | M | AUTH-001, UX-007, XFN-003 | ~~E04-S04~~ |
| ✅ | **E17-S07** Contextual field help and tooltips across every screen | E17 | ui | M | XFN-008, UX-010 | ~~E04-S04~~ |
| ✅ | **E17-S08** Role-based onboarding tour, skippable, plus quick-start documentation | E17 | ui | M | UX-009, UX-010, SUP-005 | ~~E17-S07~~ |
| ✅ | **E17-S09** Contextual help on purchasing, sourcing, vendor and approval-evidence detail screens (split from E17-S07, 2 Dec 2026) | E17 | ui | M | XFN-008 | ~~E17-S07~~ |
| ✅ | **E17-S10** Global search screen over the E17-S01 search API (D-46) | E17 | ui | M | XFN-001 | ~~E17-S01~~ |

#### M5 — Customer-ready · 40/40 done

> Self-serve tenancy, verification, backup evidence, legal surface, graduation instrumentation.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E18-S01** Operator tenant provisioning: idempotent, reversible, seeds admin and master data | E18 | engine | M | TEN-001, TEN-002 | ~~E05-S03~~ |
| ✅ | **E18-S02** Self-serve signup with email verification and anti-abuse controls | E18 | security | L | TEN-012, SEC-010, TEN-001 | ~~E18-S01~~, ~~E02-S03~~ |
| ✅ | **E18-S03** MAU metering: distinct authenticated users per rolling 30 days, per tenant and total | E18 | engine | M | TEN-003, OPS-002 | ~~E18-S01~~ |
| ✅ | **E18-S04** Plan limits, server-side quota enforcement, actionable limit errors | E18 | engine | L | TEN-004, TEN-005, OPS-004 | ~~E18-S03~~, ~~E18-S09~~ |
| ✅ | **E18-S05** Billing hookpoint on the tenant record; no processor integrated | E18 | crud | S | TEN-006 | ~~E18-S04~~ |
| ✅ | **E18-S06** Tenant suspension: block sign-in and writes, preserve read and export in grace period | E18 | security | M | TEN-007 | ~~E18-S05~~ |
| ✅ | **E18-S07** Unattended full tenant data and attachment export | E18 | engine | L | TEN-008, COMP-005, PRIV-005 | ~~E18-S06~~, ~~E15-S09~~, ~~E19-S03~~ |
| ✅ | **E18-S08** Tenant deletion honouring retention and legal hold, de-identification, deletion certificate | E18 | security | L | TEN-009, PRIV-002, PRIV-003, PRIV-006, AUD-008 | ~~E18-S07~~ |
| ✅ | **E18-S09** Demo tenant with representative seed data, visibly marked non-production | E18 | chore | M | TEN-011, PRIV-004 | ~~E18-S01~~, ~~E18-S02~~, ~~E18-S03~~ |
| ✅ | **E18-S10** Signup hardening, password set at verify, repeat signup cannot kill a pending link | E18 | security | M | AUTH-007, AUTH-008, AUTH-004, TEN-012, SEC-010 | ~~E18-S02~~ |
| ✅ | **E18-S11** Release-review fixes, deletion removes import files, backups skip exports, business triggers alert, withdrawal respects a legal hold | E18 | security | M | TEN-009, PRIV-002, PRIV-003, PRIV-006, REL-004, REL-006, OPS-001, OPS-002 | ~~E18-S08~~, ~~E19-S05~~, ~~E20-S06~~ |
| ✅ | **E18-S12** Terms and Privacy say customers are archived, not deleted, unless they ask | E18 | ui | S | PRIV-002, PRIV-003 | ~~E18-S02~~ |
| ✅ | **E18-S13** Release-review fixes, second round, shared users, exports, tag permissions, silent failures | E18 | security | L | SEC-008, TEN-001, PRIV-002, PRIV-006, TAG-004, OBS-003, OBS-006 | ~~E19-S12~~ |
| ✅ | **E18-S14** Release-review fixes, last round: sign-in race, export factor, backup keys, deploy settings | E18 | security | M | SEC-002, SEC-008, TEN-008, REL-006, PRIV-003 | ~~E18-S13~~ |
| ✅ | **E24-S01** Notification bell and in-app inbox in the app shell (M4 release review: API-only in M4) | E24 | ui | M | XFN-005, XFN-006 | ~~E17-S02~~, ~~E17-S04~~ |
| ✅ | **E24-S02** Your preferences screen: locale, time zone, theme and per-event notification settings (M4 release review) | E24 | ui | M | AUTH-001, UX-007, XFN-005 | ~~E17-S06~~, ~~E17-S02~~ |
| ✅ | **E24-S03** Tag swatches on the reporting filter facet and breakdown rows (project detail swatches ride E24-S08) | E24 | ui | S | TAG-012 | ~~E16-S09~~, ~~E16-S13~~ |
| ✅ | **E24-S04** Kernel problem helpers out of vendors.schemas; 4-place unit-cost rounding in kernel/money (M4 Opus minors) | E24 | chore | S | FIN-001 | ~~E14-S07~~ |
| ✅ | **E24-S05** Batch the export's per-row tag read (one query for all project rows) | E24 | chore | S | PERF-004 | ~~E16-S10~~ |
| ✅ | **E24-S06** CSP blocks the inline theme pre-paint script in index.html: move it to a same-origin /theme-init.js so script-src stays 'self' (prod: stored dark theme flashes light) | E24 | chore | S | SEC-007 | ~~E04-S02~~ |
| ✅ | **E24-S07** Tags on documents, API: read and set tags on projects, requisitions, vendors, RFQs and POs; required groups enforced at submit (E16-S07 follow-up 1, missed in M4) | E24 | api | M | TAG-004, TAG-006, TAG-013, TAG-014 | ~~E16-S07~~ |
| ✅ | **E24-S08** Tags on documents, UI: tag editor and swatches on the five detail screens | E24 | ui | M | TAG-004, TAG-012, TAG-015 | ~~E24-S07~~, ~~E16-S09~~ |
| ✅ | **E19-S01** Cross-tenant isolation suite covering read, write, search, export and enumeration | E19 | test | L | TEN-010, ACC-004, SEC-008 | ~~E18-S02~~ |
| ✅ | **E19-S02** ASVS 5.0 L2 self-assessment with evidence and threat models | E19 | security | L | SEC-001, SEC-002 | ~~E19-S01~~ |
| ✅ | **E19-S03** Browser protections: CSP, secure cookies, CSRF, clickjacking, HSTS; abuse throttling | E19 | security | M | SEC-007, SEC-010, SEC-003 | ~~E19-S02~~ |
| ✅ | **E19-S04** Attachment scanning gate: hash reputation lookup, quarantine, upgrade path to full AV | E19 | security | M | COL-005, COL-007, ACC-009, D-14 | ~~E19-S03~~ |
| ✅ | **E19-S05** Nightly pg_dump to R2, retention policy, monthly restore drill with committed evidence | E19 | engine | L | REL-004, REL-005, REL-006, OPS-003, ACC-010 | ~~E03-S06~~ |
| ✅ | **E19-S06** Free-tier headroom monitors with 60/80/90 percent alerts and degradation behaviour | E19 | engine | M | OPS-001, OPS-004, OPS-005, OBS-002 | ~~E19-S05~~ |
| ✅ | **E19-S07** Business monitors: stuck approvals, balance drift, expiring documents, failed transmissions | E19 | engine | M | OBS-003, OBS-004, OBS-005 | ~~E19-S06~~ |
| ✅ | **E19-S08** Performance baseline at reference load; cold start measured separately | E19 | test | L | PERF-001, PERF-002, PERF-003, PERF-006, OPS-006 | ~~E19-S07~~ |
| ✅ | **E19-S09** WCAG 2.2 AA audit of critical paths, keyboard and screen-reader review, remediation | E19 | test | L | A11Y-001, A11Y-007, A11Y-011, A11Y-012, ACC-008 | ~~E17-S08~~ |
| ✅ | **E19-S10** Headroom metrics for the remaining free-tier limits in plan section 2.2 | E19 | engine | S | OPS-001 | ~~E19-S06~~ |
| ✅ | **E19-S11** Accessibility fixes, page titles, no single-key shortcut, quieter announcements | E19 | ui | S | A11Y-001, XFN-010 | ~~E19-S09~~, ~~E18-S10~~ |
| ✅ | **E19-S12** Tenant isolation holds in the database, tests run as a restricted login, migrations get their own | E19 | security | M | TEN-001, TEN-010, SEC-001 | ~~E18-S11~~ |
| ✅ | **E20-S01** Terms of Service, Privacy Policy, subprocessor list, DPA template | E20 | docs | M | LEG-001, LEG-002, LEG-003 | ~~E19-S02~~ |
| ✅ | **E20-S02** Public status page and incident notification commitment | E20 | chore | M | SUP-003, LEG-004 | ~~E19-S07~~ |
| ✅ | **E20-S03** Correlation id surfaced in user errors; in-app feedback capture | E20 | ui | M | SUP-001, SUP-002, OBS-006 | ~~E03-S03~~ |
| ✅ | **E20-S04** Per-tenant feature flags so incomplete modules are hidden, never half-exposed | E20 | engine | M | SUP-004 | ~~E18-S04~~ |
| ✅ | **E20-S05** Administrator and operator documentation, runbooks linked from every alert | E20 | docs | M | UX-010, SUP-005, OBS-003 | ~~E19-S07~~ |
| ✅ | **E20-S06** Graduation dashboard: MAU, customers, storage, email, requests against §7 triggers | E20 | ui | M | OPS-002, TEN-003 | ~~E19-S06~~, ~~E18-S03~~ |

#### M7 — Future roadmap · 19/20 done

> Agreed future items with no date, logged so they are not lost. Pulled into a dated milestone when the operator schedules them.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E30-S01** Organisation budget pool: allocations draw from an organisation-level pool instead of creating budget | E30 | ledger | L | BUD-007 | — |
| ✅ | **E30-S02** Release and re-reserve when an amendment or substitution changes a code or ledger account | E30 | ledger | M | REQ-012 | ~~E09-S18~~ |
| ✅ | **E30-S03** Bin: view and restore soft-deleted drafts | E30 | ui | M | DATA-002 | ~~E22-S02~~ |
| ✅ | **E30-S04** Withdrawn tenants can be de-identified and their stored exports are purged | E30 | security | M | TEN-009, PRIV-003 | ~~E18-S11~~ |
| ✅ | **E30-S05** Import source files count toward the storage quota, or are deleted once the batch is finished | E30 | engine | S | TEN-004, OPS-004 | ~~E18-S11~~ |
| ✅ | **E30-S06** flo.kernel.session imports in a fresh interpreter (session, identity import cycle) | E30 | engine | S | OPS-007 | ~~E19-S11~~ |
| ✅ | **E30-S07** UI/UX review: every screen meets the impeccable and taste standards | E30 | ui | L | UX-001, UX-004, UX-005, UX-006, UX-008, A11Y-001 | ~~E19-S11~~ |
| ✅ | **E30-S08** Sign in with Google: an external identity beside the password | E30 | security | L | AUTH-012, AUTH-006, AUTH-007, SEC-010 | ~~E18-S10~~, ~~E30-S06~~ |
| ✅ | **E30-S09** 30-day trial: a private tenant with one business unit, created on sign-up | E30 | security | L | TEN-001, TEN-004, TEN-007, TEN-010, TEN-012 | ~~E30-S08~~, ~~E18-S06~~ |
| ✅ | **E30-S10** Trial screens: sign-up, email verification, Continue with Google, days left | E30 | ui | L | UX-005, AUTH-007, A11Y-001 | ~~E30-S09~~ |
| ✅ | **E30-S11** Budget locks and balances: defects from the M5 money review | E30 | ledger | M | FIN-005, FIN-006 | ~~E18-S13~~ |
| ✅ | **E30-S12** Approvers see current vendor evidence; reassignment follows the step's rules | E30 | engine | M | APR-009, APR-014, APR-016, APR-017 | ~~E18-S13~~ |
| ✅ | **E30-S13** Small operations, sign-in and screen leftovers from the M5 reviews | E30 | chore | M | PRIV-003, PRIV-006, SEC-010, OBS-003 | ~~E18-S13~~ |
| ✅ | **E30-S14** Connect an AI assistant: sign-in, consent, off switch | E30 | security | L | SEC-002, SEC-008, SEC-009, SEC-010, AUTH-010, AUD-001, AUD-006, ARCH-009 | ~~E18-S13~~ |
| ✅ | **E30-S15** Read-only MCP server for customers' AI assistants | E30 | security | L | SEC-008, SEC-010, SEC-011, ARCH-008, ARCH-009, AUD-002 | ~~E30-S14~~ |
| ✅ | **E30-S16** Password reset screens | E30 | ui | S | AUTH-002, AUTH-008 | ~~E18-S14~~ |
| ✅ | **E30-S17** Nobody approves changes they made themselves | E30 | engine | M | APR-014, APR-019, USR-007 | ~~E18-S14~~ |
| ✅ | **E30-S18** The full export needs the right to see vendor bank and tax details | E30 | security | S | VEN-014, PRIV-005, COMP-005 | ~~E18-S14~~ |
| ✅ | **E30-S19** An amendment cannot go below what awards already covered | E30 | ledger | S | FIN-006 | ~~E30-S11~~ |
| ⬜ | **E30-S20** Four screens that hide or garble what they show | E30 | ui | M | UX-001, UX-007, A11Y-004 | ~~E30-S07~~ |

#### MT — Delivery tooling · 20/20 done

> Operator-facing delivery tooling that ships standalone, by pull request to main, outside any product milestone.

| | Story | Epic | Kind | Size | Requirements | Depends on |
|---|---|---|---|---|---|---|
| ✅ | **E21-S01** Delivery status from git: six story states, board and Mission Control read one snapshot, release runbook tab | E21 | chore | L | SUP-005, OBS-003 | — |
| ✅ | **E23-S01** Stage durations in the scorecard record, with a flo score --durations report | E23 | chore | S | SUP-005, OBS-002 | — |
| ✅ | **E23-S02** Sonnet round-churn analysis by kind and tag, with a routing recommendation | E23 | chore | S | SUP-005 | — |
| ✅ | **E23-S03** The nemotron launcher reads its model from agents.yaml and records what it launched | E23 | chore | S | SUP-005 | — |
| ✅ | **E23-S04** Reorder author_priority by measured record, reconcile nemotron history, pin it with tests | E23 | chore | S | SUP-005 | ~~E23-S02~~ |
| ✅ | **E23-S05** flo start refuses a story with no packet pre-flight record | E23 | chore | S | SUP-005 | — |
| ✅ | **E23-S06** flo reassign: capacity-aware, liveness-checked, per-story locked author reassignment | E23 | concurrency | M | SUP-005 | ~~E23-S04~~ |
| ✅ | **E23-S11** Track the fleet supervisor in the repo, with tests for its decision rules | E23 | chore | M | SUP-005 | — |
| ✅ | **E23-S12** Sonnet's effort comes from agents.yaml, which now says medium | E23 | chore | S | SUP-005 | — |
| ✅ | **E23-S13** Scorecard rounds come from the round files; void rounds are not charged; older records are marked | E23 | chore | S | SUP-005, OBS-002 | ~~E22-S12~~ |
| ✅ | **E23-S07** Start a story when its would-be author has room, not only when a Claude account does | E23 | chore | S | SUP-005 | ~~E23-S11~~ |
| ✅ | **E23-S08** Structured, commit-bound test-evidence records that flo gate verifies | E23 | chore | M | SUP-005, SEC-012 | — |
| ✅ | **E23-S09** Build the SPA bundle once in CI and deploy the same artifact | E23 | chore | S | SEC-012 | ~~E22-S12~~ |
| ✅ | **E23-S10** Completion-triggered supervisor wakeup instead of a fixed 300 s poll | E23 | chore | S | SUP-005 | ~~E23-S01~~, ~~E23-S11~~ |
| ✅ | **E23-S14** One run record per reviewer, one reviewer at a time per story | E23 | chore | M | SUP-005 | — |
| ✅ | **E23-S15** Process-owned locks for finish, submit and launch; one live author and one submit per story | E23 | chore | M | SUP-005 | — |
| ✅ | **E23-S16** Re-review economy: CI-only commits keep verdicts, void verdicts retry once, milestone red is fixed once | E23 | chore | M | SUP-005 | ~~E23-S14~~ |
| ✅ | **E23-S17** Recoverable execution records: write before launch, process identity, transient-error retries | E23 | chore | M | SUP-005 | ~~E23-S14~~, ~~E23-S15~~ |
| ✅ | **E23-S18** Light-check e2e retries failed specs once and reports load flakes apart from failures | E23 | chore | S | SUP-005 | — |
| ✅ | **E23-S19** Fleet watch with deterministic detectors, a daily digest and an accept/reject log for supervisor proposals | E23 | chore | M | SUP-005 | — |

<!-- ROADMAP:END -->

### 5.1 Epic index

| Epic | Name | Milestone | Owns |
|---|---|---|---|
| E01 | Platform & delivery | M0 | Monorepo, container, CI/CD, deploy, local stack |
| E02 | Identity & access | M0 | Auth, sessions, MFA, roles, scope, effective access |
| E03 | Application kernel | M0 | Errors, audit, idempotency, jobs, outbox, storage, email, money, clock |
| E04 | Design system & shell | M0 | Tokens, material layer, layout, ⌘K, grid, forms, status pills, a11y harness |
| E05 | Organization & master data | M1 | Org, BU/OU, addresses, code lists, effective dating |
| E06 | Projects | M1 | Hierarchy, lifecycle, milestones, risks, health |
| E07 | Budget ledger | M1 | Allocation, reservation, commitment, actual, transfer, adjustment, reconciliation |
| E08 | Import & export framework | M1 | Templates, mapping, dry run, batch, error report |
| E09 | Requisitions | M2 | Header, lines, catalogue, generated sub-projects, reservation |
| E10 | Approvals | M2 | Engine, builder, versioning, delegation, inbox, explainability |
| E11 | Vendors | M3 | Profiles, contacts, documents, onboarding, scoring, scope |
| E12 | Sourcing | M3 | RFQ, invitations, bids, comparison, awards |
| E13 | Purchase orders | M3 | PO, change orders, snapshot, PDF, transmission |
| E14 | Assets & warehouses | M4 | Warehouses, stock movements, FIFO/WAC, fixed assets |
| E15 | Reporting | M4 | Dashboards, saved views, KPIs, exports |
| E16 | Custom fields, rules & tags | M4 | Definitions, JSONB values, propagation, rule engine, label groups, tag swatches |
| E17 | Search, notifications, preferences | M4 | Global search, digests, saved views, help |
| E18 | Tenancy & commercial | M5 | Provisioning, plans, quotas, MAU metering, export/delete |
| E19 | Hardening | M5 | ASVS, a11y, performance, backup/restore, DR |
| E20 | Launch | M5 | Legal, status page, support, docs, graduation dashboard |

---

## 6. 🤖 Agent operating model

Full, binding rules live in **`AGENTS.md`** at the repository root — read automatically by Codex CLI, OpenCode CLI and (via `CLAUDE.md`) Claude Code. This section is the summary; `AGENTS.md` wins on any conflict.

### 6.1 The fleet, sized to actual limits

| Agent | Model | Plan | Effective capacity | Role |
|---|---|---|---|---|
| **Opus** | `claude-opus-5` (high) | Claude **Pro** | Scarcest — the bottleneck | Technical design (batched per milestone), final review on gated stories, arbitration |
| **Codex** | GPT-5.x via Codex CLI | ChatGPT **Plus** | Scarce — tight weekly cap | Author of high-value backend work only: ledger, approvals engine, concurrency, migrations |
| **OpenCode-nemotron** | nemotron-ultra | Free | **Unmetered** | Default author for most stories |
| **OpenCode-ox** | ox-alpha | Free | **Unmetered** | Second free model — so a free author still gets a free reviewer |
| **Qwen** | qwen-3-coder via OpenRouter | **< $20/mo** | Metered by spend | Reviewer primarily; author of small stories |

**Consequence you should internalize:** Opus and Codex are rationed; the two OpenCode models are not. The orchestration is built around that — Opus designs a whole milestone in one pass rather than one story at a time, and its final review is *required* only on gated stories (money, auth, security, migration, UI, concurrency). Codex is spent only on the ledger, the approvals engine, concurrency and migrations. The free pool carries everything else, including review. This is encoded in `agents/agents.yaml` and computed by `flo assign`, not left to judgement.

### 6.2 Per-story pipeline

```
flo start E07-S03          → branch + worktree + task packet
  ↓ design                 Opus (batched at milestone start) writes design/E07-S03.md
  ↓ author                 assigned agent implements + self-regression
  ↓ review ×2              two other agents review independently, JSON verdicts
  ↓ rounds                 author fixes; max 3 rounds, then Opus arbitrates
  ↓ gate                   flo gate: tests, lint, types, a11y, boundaries, DoD
  ↓ final                  Opus review if story is gated (security + UI/UX)
flo done E07-S03           → squash-merge into milestone branch, status → done
```

Reviewers receive the diff, the design packet and the requirement IDs — **never the author's rationale**. A review that agrees with reasoning it was shown is not an independent review.

### 6.3 Review matrix

Not a fixed rotation — a capacity-aware assignment, computed by `flo assign`:

- Author = cheapest agent with remaining capacity that is allowed the story's `kind`.
- Reviewers = two agents that are not the author; **at least one comes from the free pool**. Running both free models rather than one is deliberate: when a free agent authors, the other free agent reviews, so Codex's weekly cap is never spent on a review.
- Opus final review required when `tags ∩ {money, auth, security, migration, ui, concurrency} ≠ ∅`.
- If an agent is unavailable (429, cap reached, preview endpoint pulled), `flo assign` falls back per `agents.yaml` and records the substitution in the task packet. Two reviewers is the floor; a story never merges on one.

### 6.4 Branching, worktrees and merges

```
main
 └── milestone/M1-budget-spine          ← PR to main, one per milestone
      ├── story/E07-S01-ledger-schema   ← squash-merged into the milestone branch
      ├── story/E07-S02-allocate
      └── story/E07-S03-reserve
```

- **One branch and one git worktree per story.** `flo start` creates both; `flo done` removes the worktree. Parallel agents never share a working tree.
- A story branch is squash-merged into its milestone branch — **one commit per story**, message `E07-S03: reserve budget on requisition approval`.
- **A pull request is opened only when a milestone is complete**, from `milestone/Mx` to `main`, as a merge commit preserving one commit per story. Squashing the whole milestone would erase story traceability, which the roadmap depends on.
- `main` is protected: **no direct pushes**, CI green required, milestone PR requires an Opus review of the full milestone diff. Enforced by `.githooks/pre-push` (`git config core.hooksPath .githooks`) — local and bypassable with `--no-verify`, so GitHub branch protection on `main` is the real control and both should be on.
- **No milestone PR opens on a schedule.** Opus proposes one when the milestone's exit criteria in §4 are met and the full-diff review is clean. A partial milestone stays on its branch.

### 6.5 The roadmap stays current by construction

`flo done` sets the story's status in `agents/roadmap.yaml`, regenerates the §5 table and `agents/project-memory.md`, and includes those edits in the story's squash commit. CI runs `flo roadmap --check` and `flo gate --all`; a drifted roadmap fails the build. Nobody has to remember.

---

## 7. 🎓 Graduation plan

Leaving the free tier is triggered by measurement, not by feeling. Each trigger has a pre-agreed action so the decision is already made when the alert fires.

| Trigger | Threshold | Action | Cost |
|---|---|---|---|
| **Business** | 10th paying customer signed, **or** 200 MAU sustained 30 days | Execute the whole table below | ~$60–90/mo |
| Neon storage | > 400 MB (78 % of cap) | Archive audit partitions to R2 first; then Neon Launch | $19/mo |
| Neon compute | > 150 h/mo | Neon Launch | included |
| Cloud Run requests | > 1.6M/mo | Still free; set `min-instances=1` for latency | ~$8–15/mo |
| Cold start complaints | Any customer-reported | `min-instances=1` immediately | ~$8–15/mo |
| R2 storage | > 8 GB | Pay-as-you-go | ~$0.15/mo per 10 GB |
| Email | > 80/day sustained | Resend Pro | $20/mo |
| CI minutes | > 1,600/mo | Trim matrix, then pay | ~$10/mo |
| Artifact Registry | > 0.4 GB | Prune to 3 images (automate first) | ~$0 |
| Security | First customer requiring SOC 2 / full AV / SSO | Keycloak or a managed IdP; full AV scanning | ~$25–50/mo |

Total post-graduation run rate: **~$60–90/month** — an order of magnitude under nemotron's $155–525, because compute stays scale-to-zero and identity stays ours.

---

## 8. ⚠️ Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| Neon 512 MB cap reached before graduation | **High** | High | Audit/ledger partition archive to R2 from M0; daily size alert at 60 % (OPS-001); Launch tier is $19 and one env var |
| Free agent endpoints (nemotron-ultra, ox-alpha) withdrawn mid-build | **High** | High | `agents.yaml` fallback chain; two-reviewer floor; qwen absorbs overflow within its cap; the pipeline degrades to sequential rather than stopping |
| Opus (Pro) cap throttles design throughput | **High** | Medium | Batched milestone design, gated-only final review, `flo` writes the task packet so no Opus tokens are spent on context reconstruction |
| Agent-written money code has a subtle rounding or sign error | Medium | **Critical** | Append-only DB triggers, `float` banned by lint in money modules, nightly drift reconciliation, mandatory concurrency tests, Opus final review on every `money` story |
| Cross-tenant leak from an agent-written query | Medium | **Critical** | Three independent layers (§2.7); TEN-010 isolation suite on every merge; repository refuses an unscoped query at type-check |
| Cold start on `min-instances=0` reads as "slow product" | Medium | Medium | 60 s cron keeps an instance warm in business hours; disclosed in ToS; `min-instances=1` is a one-line, $10 fix |
| Scope: M3 is 100 stories away from first revenue | **High** | High | M0–M2 are demoable to design partners; feature flags (SUP-004) allow early access; if revenue pressure rises, D-16 is the lever to reopen |
| Vendor account suspension (GCP/Cloudflare/Neon free tiers) | Low | **Critical** | Nightly `pg_dump` to R2 (different vendor), container image portable, §2.10 replacement table, restore drill monthly |
| Requirements drift as agents interpret ambiguity | Medium | Medium | Every story cites requirement IDs; `flo gate` fails a story whose design packet has no requirement trace |
