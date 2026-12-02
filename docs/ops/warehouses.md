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
  a `transfer_id`) and `disposal` (stock out) have routes now. `assignment`, `return` and
  `adjustment` are in the table already and get their routes in later releases.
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
