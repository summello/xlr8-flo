# Projects

## Deleting a project

Only a draft can be deleted; the delete is soft (number and external reference stay on the row).
A project holding budget cannot be deleted (D-44): if any of allocated, reserved, committed or
actual is not zero, the delete is refused with `409 balance_not_zero`. Release or transfer the
budget first, then delete again.

## The Bin

Account menu, **Bin**, lists deleted drafts: requisitions, project requests, projects and approval
workflow drafts. A person sees only what they may delete, and restoring needs the same permission.
Nothing is ever purged from it. A restore brings the record back as a draft with its number, and
moves no money. These refusals leave the draft in the Bin:

| `409` problem | Why | What to do |
|---|---|---|
| `plan_limit_reached` | The organization is at its plan's project limit | Delete a draft project that is not needed, or raise the plan |
| `parent_unavailable` | The parent project (or the requisition's project) is deleted | Restore the parent first |
| `scope_in_use` | The workflow already has a draft, or another active workflow covers its scope | Publish or delete that draft, or retire the other workflow |
| `stale_version` | The record changed after the list was loaded | Reload the Bin and try again |
