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

## Reversing a manual actual

A holder of `budget.actual.post` on the project reverses a **posted** actual with
`POST /api/v1/budget/manual-actuals/{id}/reversal` (effective date and a reason of 10 to 500
characters). There is no approval, even when `budget.actual_approval_required` is on: a reversal
never consumes budget. Pending, rejected and withdrawn actuals refuse (`manual_actual_not_posted`),
and a second reversal refuses (`manual_actual_reversed`).

- If the actual consumed a commitment, that commitment is restored in the same transaction, so the
  ledger returns exactly to its state before posting. If the commitment's remainder was released
  since, the restored amount reappears as open commitment.
- If the purchase order behind the commitment is cancelled, the commitment is not restored: the
  amount becomes available again. The audit entry says `order_cancelled: true`.
- A closed period refuses the reversal (`period_closed`); reopen it first. A closed or deferred
  project does not block it.
- The original evidence stays on the actual; a reversal carries a reason only.
- Editing a posted actual is not offered; reverse it and post a new one.
