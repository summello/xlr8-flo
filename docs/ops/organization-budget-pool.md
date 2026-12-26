# Organization budget pool

Without the pool, a direct allocation creates budget. With it, allocations draw on money the
organization has put in. It is off by default and has no screen yet (API only).

## Turning it on

Set the organization setting `budget.pool_enforced` to `true`. No project figure changes and the
pool starts empty, so the next direct allocation is refused until money is added. Budget allocated
earlier stays outside the pool. Once the pool has one entry it cannot be turned off.

## Adding and withdrawing money

`POST /api/v1/budget/pool/funding` with `Idempotency-Key`, permission `budget.allocate` at
organization scope:

```json
{"amount": "250000.00", "currency": "USD", "effective_date": "2027-01-04", "reason": "FY27 capital budget"}
```

A negative amount withdraws and is refused below zero. `evidence_ref` is required when
`budget.evidence_required` is on for the organization. There is no approval step.

`GET /api/v1/budget/pool` (`budget.view` at organization scope) returns a balance per currency and
the newest 100 entries.

## What moves it

| Event | Pool |
|---|---|
| Direct allocation, positive adjustment, standalone request approval | draws |
| Negative adjustment | returns, including budget allocated before the pool was on |
| Reversal of an allocation or adjustment | the opposite of what the original did; nothing if it was posted before the pool was on |
| Funding a child from its parent, transfers, reservations, commitments, actuals | nothing |

One pool per currency, with no conversion. `allow_negative_budget` does not apply to the pool.
A refusal is `409 INSUFFICIENT_BUDGET` with `checks.problem = organization_pool_insufficient`.

## Drift

The nightly budget reconcile also compares each pool balance with the sum of its entries. A
mismatch counts in the run's `drift_rows` (status `drift`); it has no row in the per-project drift
list and is never corrected automatically.
