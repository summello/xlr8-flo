# Warehouses (E14-S01)

A **warehouse** is a place a business unit or organization unit keeps unassigned fixed assets and
stock (AST-001, ORG-007). A unit may own many.

- **Locations** are the bins, aisles or rooms inside a warehouse (AST-002). A location code is
  unique within its warehouse. Locations are never deleted; mark one inactive instead, because
  stock will point at it.
- **Custodians** are the people accountable for a warehouse (up to 20). They must belong to the
  organization. Changing the custodian list replaces it.
- **Supported categories** are `item_category` master codes (up to 100). A code that is unknown,
  inactive or not yet effective is refused. Changing the list replaces it.
- **Codes are immutable.** A warehouse's code and owning unit cannot change after creation, because
  moving a warehouse between units would move who may manage it. Create a new warehouse instead.
  Codes are upper-case letters, digits, `-` and `_` (1 to 30 characters).
- **Deactivating** a warehouse (or location) is allowed at any time in this release and is
  reversible, except that a warehouse with stock on hand cannot be deactivated (see Stock).

Who can do what: `asset.view` reads and lists, `asset.create` creates, `asset.edit` changes a
warehouse, its custodians, categories and locations. Each is granted per unit; a grant on a
business unit covers that unit only, not the organization units under it.

Edits need `If-Match` with the warehouse `row_version` (the `ETag` of a read). A stale version is a
409 `stale_version`; reload and retry. Adding or changing a location also changes the warehouse's
version. Every write is audited (`warehouse.create`, `.update`, `.deactivate`, `.reactivate`,
`.location.create`, `.location.update`).

## Stock (E14-S02)

Stock is a history of **movements**, never an edited number. Each movement records who, when,
how many, why and where from (AST-003). A warehouse's quantity on hand per item is kept in step
with that history inside the same transaction, so it always equals the sum of the movements
(AST-006).

- **Kinds.** `receipt` (stock in), `transfer_out` / `transfer_in` (one transfer, two rows that share
  a `transfer_id`) and `disposal` (stock out), `assignment` and `return` have routes. `adjustment` is in the table already
  and gets its routes in a later release.
- **No edit, no delete.** The database refuses to change or remove a movement (ARCH-003). A mistake
  is corrected by a later movement.
- **Reason is required** on every movement. `reference` (delivery note, waybill) is optional.
- **Receipts are valued in the organization's base currency.** Leave `currency` out, or send the
  base code. Another currency is refused; so is a receipt before a base currency is set.
- **Transfers stay inside one unit**, between two active warehouses of that unit. Moving stock
  between units is not supported yet.
- **Stock never goes negative.** An outbound movement larger than what is on hand is refused with
  `insufficient_stock` and nothing is written.
- **Items.** Only catalogue items (not services) visible to the warehouse's unit can be stocked,
  and only of a category the warehouse supports. A warehouse with no supported categories takes
  every item.
- **Deactivation guard.** A warehouse cannot be deactivated while any item has stock in it
  (`stock_on_hand`), and a supported category cannot be removed while stock of that category is
  there (`category_in_use`). Move or dispose of the stock first.

Receipts, transfers and disposals need `asset.edit` at the warehouse's unit; stock and movement
lists need `asset.view`. Audit actions: `stock.receipt`, `stock.transfer`, `stock.disposal`.

## Assignment, returns and FIFO (E14-S03)

- **Strict FIFO.** An assignment, disposal or transfer takes the oldest received units of the item
  in that warehouse, except for the assignment override below. A transfer keeps each unit's
  original receipt date, so the order holds across warehouses.
- **Layers carry quantity and origin only, never value.** Valuation is a separate rule.
- **Assign** stock to a project (of the warehouse's unit or a unit beneath it), a custodian, a
  location note, or several of these. At least one is required.
- **Return** against the assignment, at the same warehouse, up to what is still out. Returned units
  are the newest ones that assignment took, with their original receipt dates. An assignment is
  never edited. A deactivated warehouse takes no returns until it is reactivated.
- **Lineage.** `GET .../stock/movements/{movement_id}/lineage` lists the receipts whose units a
  movement carried, with each receipt's reference, cost and source.

Assign and return need `asset.edit` at the warehouse's unit; the assignment list and lineage need
`asset.view`. Audit actions: `stock.assignment`, `stock.return`.

## Valuation (E14-S04)

Stock is valued at **weighted average purchase cost**, separately for each warehouse and item
(AST-005, D-28), always in the organization's base currency.

- **Receipts** add quantity times unit cost, rounded half up to the currency's minor unit.
- **Stock leaving** (disposal, transfer out, assignment) takes the same share of the value as of the quantity,
  rounded the same way. The last units take whatever value is left, so empty stock is worth zero.
- **Returns** bring units back at the value they left with, in proportion to the quantity; the
  final return of an assignment takes exactly what is left of its value, and no return can bring
  back more value than is still out. FIFO decides which units move; the average decides their value.
- **Transfers** carry the source's value across; the destination's average is recalculated.
- Every movement records its signed value; a balance's value is always the sum of its movements.
  The average cost shown in the stock list is calculated when read (4 decimal places), never stored.
- `GET /api/v1/warehouses/{id}/stock/valuation` gives a warehouse's total value and the number of
  items it holds (`asset.view`).
- **Negative stock** is not permitted; no policy allows it in this release (AST-007, D-29).

## FIFO exception override (E14-S09)

An assignment may name the receipts it takes from (`origins`, each with a quantity) instead of
following FIFO.

- **Who.** Organization administrators only (`asset.fifo_override`, checked at the warehouse's
  unit, on top of `asset.edit`). The permission cannot be granted to any other role
  (`permission_reserved`).
- **Rules.** `override_reason` is required, 10 to 500 characters. Each receipt is named once, the
  quantities add up to the assigned quantity, and each must still be in this warehouse for this
  item (`origin_unavailable`). Disposals and transfers cannot be overridden.
- **What is recorded.** The reason is stored on the assignment and can never be changed. The audit
  action is `stock.assignment.fifo_override`, with the receipts taken, the receipts strict FIFO
  would have taken, and the reason. `GET .../stock/assignments?override=true` lists overrides.
