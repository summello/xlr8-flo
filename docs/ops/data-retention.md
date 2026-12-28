# Data retention, tenant deletion and backup expiry

Requirements: TEN-009, PRIV-002, PRIV-003, PRIV-006, AUD-008, D-70. The table-by-table map is
`apps/api/src/flo/modules/ops/retention_map.py`; a test fails on an unclassified table.

## Data classes

| Class | Examples | Owner | Kept while the tenant lives | On tenant deletion |
|---|---|---|---|---|
| Financial and audit record | ledger, balances, audit, approvals, budget, projects, requisitions, sourcing, purchase orders, actuals, assets, stock, numbering | Tenant; operator holds it | Indefinitely | Retained until `retain_until` (8 years by default, 1 to 30 per tenant), de-identified |
| Contact data in the record | vendor bank details and tax numbers (cleared), vendor contacts, send records of issued orders, recipients of never-issued orders | Tenant | Indefinitely | Replaced with `Deleted contact` / `deleted-<uuid>@invalid` |
| People | identity, MFA factors, sessions, Google sign-in links, AI assistant connections | The person | Until deactivated; an assistant connection also ends when it is disconnected, when assistants are switched off, or after 30 days unused | Sole-member identities de-identified and deactivated; MFA, Google links and assistant connections removed; sessions deleted unless a security event references them (then revoked and kept). A person who also belongs to another organization loses only this membership |
| Working data | notifications, preferences, subscriptions, feedback, invitations, grid preferences, imports, vendor identifiers (tax or national ids), exports, search and usage rows, jobs, email queue, idempotency keys, signup requests | Tenant | Per feature | Deleted |
| Files | attachments on purchase orders, actuals, bids and awards | Tenant | Indefinitely | Retained |
| Files | every other attachment, uploaded import source files, report exports, tenant export archives | Tenant | Per feature | Deleted |

## Accepted residual

These are never rewritten, so personal text or references in them stay until `retain_until`:
append-only tables (audit, ledger and its evidence, approval decisions, note revisions, attachment
file names, RFQ, order, requisition and workflow versions, submitted bids and scores, status and security events including their IP prefix and user
agent, vendor scores and disputes, stock movements, shared view names), notes, custom field
definitions and values (free text entered there is not rewritten), and the recipients on a purchase
order that was issued. Business names of vendors and organizations are part of the financial record.
The certificate lists them.

## Archive by default (D-71)

A customer is archived, never deleted, for suspension or inactivity. Archiving is suspension: the
customer can read and export for the grace period (30 days by default), then access ends and every
record stays. `python -m flo.modules.org.suspension` has the commands. No job deletes a customer.

**One exception (D-72): an unconverted 30-day trial.** It is deleted 90 days after it ended by the
daily `trials` job, only while it is still on the trial plan, suspended by the trial itself and not
under legal hold, and only when the warning email sent from day 76 was delivered at least 14 days
before. What deletion leaves is the same as for any tenant (D-70 below).

`trial_claim` also stays: a keyed hash of the address and of the Google account id of everyone who
has had a trial, so that one person gets one. It holds no `org_id` and no plain text.

Archived data has no end date today. Counsel must confirm that this is acceptable for personal data
before the legal pages take effect.

Withdrawing an organization that was created by mistake and never used is not deletion: its settings,
audit trail and the names in them stay. For an erasure request use suspension and then deletion, never
withdrawal. Withdrawal is refused while a data or report export is stored; exports go after 7 days.

## Deleting a tenant

Only on a verified written request from the customer, or a legal order. Confirm that the request
comes from an administrator of that organization, offer an export first, and put the request's date
and reference in `--reason`. Never put personal details there: the reason is kept.

Operator only, from a shell with `DATABASE_URL` and storage settings:

```sh
python -m flo.modules.org.suspension suspend --org-code X
```

Wait for the grace period to end, and then at least 10 more minutes so that requests admitted before
the suspension have drained (Cloud Run times a request out after 300 seconds). The 10 minutes are
counted from the end of the grace period as it now stands, so after shortening a grace period
(`suspend --grace-days`) wait 10 minutes from that change before deleting.

```sh
python -m flo.modules.org.deletion delete --org-code X --confirm X --reason "..."
```

The command prints the `org_id`. If it fails after the data was deleted, finish the file deletion:

```sh
python -m flo.modules.org.deletion resume --org-id <org_id>
```

A legal hold blocks deletion outright:

```sh
python -m flo.modules.org.deletion hold --org-code X --reason "..."
python -m flo.modules.org.deletion release --org-code X
python -m flo.modules.org.deletion set-retention --org-code X --years 10
```

## Deleting a withdrawn organization

A withdrawn organization has no code, so it is addressed by its `org_id` (`withdraw` prints it).
The same rules apply: only on a verified written request or a legal order, never automatically.
Wait 10 minutes after the withdrawal.

```sh
python -m flo.modules.org.deletion delete --org-id U --confirm U --reason "..."
python -m flo.modules.org.deletion hold --org-id U --reason "..."
python -m flo.modules.org.deletion release --org-id U
python -m flo.modules.org.deletion set-retention --org-id U --years 10
```

`resume` and `certificate` work as below. An organization withdrawn before these commands existed
has no record yet; write it once, then delete it:

```sh
python -m flo.modules.org.deletion adopt --org-id U
```

`adopt` takes the code, retention years and members from the audit trail. A member who never held
a role and never acted cannot be found that way; check for one before relying on the certificate.

A person who also belongs to a withdrawn organization under a legal hold is left untouched. They are
de-identified when that organization is deleted after its release.

## Certificate

`python -m flo.modules.org.deletion certificate --org-code X [--org-id U]` prints
`{"certificate": ..., "sha256": ...}`. It holds no personal data. To verify it, hash the
certificate object as `json.dumps(cert, sort_keys=True, separators=(",", ":"), ensure_ascii=False)`
encoded UTF-8, with SHA-256, and compare. Save a copy outside the database.

`tables.retained` counts the audit log and, under its own name, each month already detached from it.
`objects.deleted.unfinished` counts files whose upload was cut off before their record was written.

## Uploads that were cut off

Every upload first records its storage key in `pending_object`; writing the file's own record removes
it. A key left for 24 hours belongs to an upload that died: the next cron tick queues
`pending-object-purge`, which deletes the file and then the key. A delete that fails is retried.

## Backup expiry

| Backup | Expires after |
|---|---|
| `db/daily/` | 30 days |
| `db/monthly/` | 365 days |
| `attachments/` | 365 days (lifecycle rule in `infra/SETUP.md`, checked every night) |

Backups copy attachments and import source files only, never exports. A deleted tenant's non-kept
files are not copied again.

Deleted data and files remain in backups until the certificate's `backup_expiry_date`.

## After a restore

A restore brings deleted tenants back. Re-run the deletion for every `tenant_deletion` newer than
the backup, from the saved certificates, before the restored database serves traffic.

## Not built

Retained records are not purged at `retain_until`.
