# Authorization

## Unit grants roll down (E14-S08, D-24)

**A role granted at a business unit or organisation unit applies to every unit beneath it**, and to
those units' projects. A grant never flows up (to the parent) or sideways (to a sibling), and never
crosses organisations. Project-to-project roll-down is unchanged. A unit created later is covered at
once. Units cannot be moved to another parent.

### Who gains what

- A role held at a unit now applies to its child units in every module: projects, requisitions,
  RFQs, awards, purchase orders, unit-scoped vendor data, warehouses, assets, reports, imports, and
  notifications sent to holders of a permission.
- Approval pools for a child unit's documents now include parent-unit holders of the approver
  permission. Separation-of-duty rules are unchanged, and a project's workflow and settings are
  still taken from its own (nearest) unit.
- Lists show child-unit rows to parent-unit users.

### Review the change before deploying

Run the access report against **staging** before merging the milestone pull request. It is read-only
and uses the same `DATABASE_URL` as the other operator commands (see `infra/SETUP.md`):

```sh
cd apps/api && uv run python scripts/rolldown_report.py > rolldown.csv
```

One row per user, role, unit the role is granted at, and unit beneath it that the grant newly covers.
`permissions` is the role's permissions; `approval_permissions` is the subset that makes the user an
eligible approver on the covered unit. A unit the user already holds the same role on (directly or
organisation-wide) is not listed. Deactivated users are not listed, nor is a
grant whose start date is still in the future (it too will cover child units once it starts, so run
the report again then if you use dated grants). The file holds user emails:
treat it as personal data and delete it after review.

If a row is not wanted, change the grant (move it to a narrower unit) before deploying.

### Data change and rollback

Migration `20261203_0110` re-parents every unit's authorization scope under its parent unit. It
writes no audit rows (structural change; this note is the record). To roll back, run the down
migration: every unit scope returns to the organisation and parent-unit grants stop covering child
units. Both directions are derived from `org_unit`, so nothing is lost.

## Global search

`GET /api/v1/search` matches numbers and names: projects, requisitions (incl. project requests),
RFQs, purchase orders (number, vendor name, line project number) and vendors. Each result follows
that record's own list route, view permission and scope; vendors need an organization-level
`vendor.view`. Tax identifiers, bank details and custom-field values are never searched.
One identity gets 60 searches a minute per organization (per API instance), then 429 with
`Retry-After`; the log line is `search.throttled key=<digest> count=<n>`, never the query.
