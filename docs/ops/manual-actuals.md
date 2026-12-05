# Manual actuals

Phase 1's source of actual spend (D-36). API only; there is no screen yet.

## Record one

`POST /api/v1/projects/{project_id}/budget/actuals`, multipart, with an `Idempotency-Key`:

- `file`: the evidence, always required (same allow-list and 10 MiB cap as any attachment).
- `payload`: JSON `{"amount": "60.00", "currency": "USD", "effective_date": "2026-12-01",
  "reason": "10 to 500 characters", "commitment_entry_id": null}`.

The amount is in the project's currency. Without a commitment it may never exceed available
budget, even where the organization allows negative budgets. With `commitment_entry_id` it
converts that commitment, never more than its open amount, and takes its department and ledger
account codes.

Read it back at `GET /api/v1/budget/manual-actuals/{id}`.

## Who

- Post: `budget.actual.post` on the project (Budget/Finance User, Organization Administrator).
- Read: `ledger.read` on the project. Reading the evidence file through
  `/api/v1/documents/manual_actual/{id}/attachments` and `/api/v1/attachments/{id}/content` needs
  `record.read` **and** `ledger.read`.

## Approval

Off by default. To require it:

1. Publish a **Manual Actuals** approval workflow (Administration, Approval Workflows, document
   type `manual_actual`). Approvers need `budget.approve`.
2. Set the organization setting `budget.actual_approval_required` to `true` (organization only).

With the setting on and no published workflow, posting is refused (`workflow_not_set_up`). A
pending actual holds no budget: availability is checked again under the lock when it is approved,
and an approval that no longer fits fails; the approver may reject it. Rejecting, returning or
withdrawing it ends it; create a new one. Turning the setting off leaves pending ones in approval.

## Evidence

Exactly one file, sealed at creation: no further upload, new version or delete.

## What cannot be undone yet

A posted manual actual cannot be reversed or edited through the product (E14-S11). Until then an
operator corrects a wrong one with a reversal row.
