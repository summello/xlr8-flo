# Administrator guide

For an organization administrator, task by task, as the product is now. New to it? Read
`docs/ops/quick-start.md` first. Where a task has no screen, it is listed once under
Not yet available on screen.

`{id}` in a path stands for the record's id.

## First sign-in and two-step verification

1. Get your account: the operator creates the organization and its first administrator, or you open
   an invitation link, which takes you to `/invite` to set your name and password (15 characters or
   more).
2. Sign in at `/sign-in`.
3. Administrators and auditors must use two-step verification. At `/sign-in/mfa/enroll`, scan the
   code with an authenticator app, enter the 6-digit code and keep the recovery codes.
4. Later sign-ins ask for the code at `/sign-in/mfa`. If you belong to more than one organization,
   choose one at `/sign-in/organization`.

Password reset is not available on screen yet (see Not yet available on screen). To end a session on another device, open the
Account menu, choose Sessions and Revoke.

## Approval workflows (do this first)

No workflow is seeded. Publish one for each document type you use before anyone submits. The
New Workflow screen offers six types: requisition, po, po_change, project, budget_change and
manual_actual. Awards, vendors and project requests also need a published workflow, and the screen
cannot create one yet (see Not yet available on screen). Until one is published, submitting a
vendor change or an award is refused with "No approval workflow is published".

1. Open `/admin/approval-workflows` and choose New Workflow.
2. Pick one of the six document types and the scope, then Create Workflow.
3. In the builder (`/admin/approval-workflows/{id}`), add steps and conditions, check the Route
   Preview, then Publish.

Whoever created, changed or submitted a document cannot approve it, and cannot stand in for someone
who can. That lasts until the document is approved; the creator never approves their own document.
Notes, attachments and tags do not count as a change. An approver who replaces an expired code while
approving keeps that approval, but cannot approve the document again if it comes back. An approval
given before a small edit, such as a new title, still stands even when that approver made the edit:
someone else decides the steps that are left. A change to the amount, the project, the ledger account,
the catalogue item or the number of lines starts the approval again. If a step is left without an
approver, reassign it to someone else. The organization setting `approval.separation_of_duty` turns the rule off.

## Organization units, fiscal periods and master data

There is no screen. See Not yet available on screen, at the end.

## Users, roles and plan limits

Inviting people and granting or removing roles have no screen. To see why a person can or cannot do
something, open their access explorer at `/admin/users/{id}`.

The `free` plan allows 25 users (active members plus open invitations), 500 projects, 1 GB of
attachments and 300 notification emails a month. See `docs/ops/plans.md` for exactly what counts.

## Budgets and transfers

1. Create a project at `/projects/new`, enter the budget it asks for and at least one sponsor, and
   submit it. The budget is allocated when the project is approved. A sub-project's budget moves
   from its main project.
2. See totals by currency at `/budget`, and one project's figures and ledger at `/projects/{id}`
   and `/projects/{id}/dashboard`. An abandoned project, and everything under it, is listed apart
   on `/budget` and is not in the totals.

Allocating outside project approval and moving money between projects have no screen.

## Requisitions to purchase order

1. Raise a requisition at `/requisitions/new` and submit it. A project requisition reserves its
   estimate at submit.
2. Approvers decide at `/approvals`.
3. Open the approved requisition and choose Start RFQ (`/sourcing/rfqs/new`). Invite vendors at
   `/sourcing/rfqs/{id}/edit`, then publish the RFQ.
4. Record each bid on the RFQ at `/sourcing/rfqs/{id}`. After the deadline, compare at
   `/sourcing/rfqs/{id}/comparison` and submit the award at `/sourcing/rfqs/{id}/award` for
   approval.
5. Create draft orders from the approved award at `/purchase-orders/new`, submit each from
   `/purchase-orders/{id}/edit`, and after approval choose Issue at `/purchase-orders/{id}`.

To be away, pass your approvals to a colleague at `/approvals/availability`.

## Vendors

1. Request a vendor at `/vendors/new`; once a vendor workflow is published it is approved through `/approvals`.
2. Find vendors and keep documents current at `/vendors` and `/vendors/{id}`.
3. Set the onboarding questions at `/admin/vendor-questionnaires`.
4. Check that purchase order email can be delivered, and remove suppressed addresses, at
   `/admin/sending-domain`. The operator publishes the DNS records.

## Reports and exports

1. Organization figures: `/reporting`. Your own projects: `/reporting/mine`.
2. Use Export on a report to download HTML, PDF or Excel. A report over 5,000 rows can Run in
   background; download it from `/reporting/exports` within 7 days.

## Exporting all of your data

Organization administrators (two-step verified) can take everything the organization holds, with
its attachments, at `/settings/data-export` (account menu, Data Export). Requesting an export and downloading a file also
need the permission to reveal vendor bank and tax details (`vendor.sensitive.reveal`), because the export holds them in full. The
built-in Organization Administrator has it; for a custom role, Support adds it. Choose Request Export; it
starts within 15 minutes, you are notified when it is ready, and the files stay for 7 days. One
export runs at a time, and it stays available while the organization is suspended within its grace
period. The export is complete, including fields that only some roles can see, so keep the files
private. Every request and download is audited.

- `data-1.zip`: `data/<table>.csv` for every table holding the organization's records (UTF-8, a
  header row, RFC 4180 quoting, times in ISO 8601 UTC, JSON columns as JSON text, money as stored),
  `data/users.csv` (id, email, display name and status of each member, and the id and last known email
  of each person you removed, with the status `removed`) and `manifest.json`.
- `files-1.zip`, `files-2.zip` ...: every attachment version, live or deleted, that has passed the
  upload scan, at `attachments/<attachment id>/<version>_<file name>`, up to 100 MB of files per
  archive. A version that is quarantined, rejected or still unscanned is not included: the manifest
  lists it with its scan status and no file. The manifest in the last archive lists every archive
  with its size and SHA-256, and every file with its SHA-256 and the archive that holds it.
- Sealed bids stay sealed: while an RFQ's bidding deadline has not passed, its bids, bid lines and
  requirement answers, notes and note revisions are left out of the data files, the text of their
  audit entries is blanked, and its bid evidence files and their file names are not included
  (the manifest counts the omitted bids). Export again after the deadline to receive them.
- Migration bookkeeping tables are not exported.
- A text cell that a spreadsheet would run as a formula gets a leading apostrophe. Sessions, MFA
  secrets and recovery codes, password and invitation tokens, replay keys, queues and storage keys
  are never exported. If a new column looks like a secret, the export fails until it is reviewed.

## Notifications and preferences

Read them at `/notifications`. Each person chooses theme, language, time zone and which events
reach them in the app or by email at `/settings/preferences`. Security notices are always on.

## AI assistants

Off until the operator enables the feature and an organization administrator switches it on at
`/settings/ai-assistants` (a sign-in from the last 15 minutes is needed). People then connect their own
assistant from the assistant itself, using the address shown under "Connected Assistants" in Your
Preferences. An assistant reads what that person can see and changes nothing. A person disconnects
their own there; an administrator sees and disconnects everyone's. Switching it off ends every
connection, so people have to connect again.

An assistant can search, list and open projects (with their budget balance), requisitions and
purchase orders, and list the approvals waiting on its person. Each answer is what the app would show
that person, with the amounts and currencies the screens show. It never sees email addresses, vendor
contacts, tax or bank details, an order's recipients or bill-to block, attachments or custom fields,
and it cannot create, change, submit or approve anything. It cannot run reports or exports.

One connection may make 30 calls a minute, and one organization 1,000 a day. Every call is in the
audit log as `assistant.tool_called`, with the tool and the assistant's website, not what was asked.

## When a limit is reached

At the user, project or storage limit the next write is refused and the message names the limit.
Deactivating a user or withdrawing an invitation frees a seat. At the email limit, mail stays
queued and sends next month. Reads, exports, sign-in and approvals are never blocked. To raise a
limit, ask the operator.

## Not yet available on screen

The `/organization` and `/administration` entries in the sidebar are placeholders.

| Task | Who does it instead |
|---|---|
| Create the organization and first administrator | Operator: `python -m flo.modules.org.bootstrap` |
| Raise a plan limit | Operator: `python -m flo.modules.org.plans` |
| Withdraw an unused organization | Operator: `python -m flo.modules.org.provisioning` |
| Organization units, addresses, settings, base currency, record label | Support |
| Fiscal calendar and periods | Support |
| Departments, ledger accounts and other master data | Support |
| Custom fields and label groups | Support |
| Invite people, grant or remove roles, deactivate a user | Support |
| Allocate or adjust a budget, transfer between projects, record a manual actual | Support |
| Approval workflows for awards, vendors and project requests | Support |
| Reset a forgotten password (the Forgot your password link on `/sign-in` only says it is planned) | Support |
| Spreadsheet imports | Support |
| Warehouses, stock and fixed assets | Support |
