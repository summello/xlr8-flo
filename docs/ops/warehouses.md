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
  reversible. A later release (E14-S02) blocks it while stock is on hand.

Who can do what: `asset.view` reads and lists, `asset.create` creates, `asset.edit` changes a
warehouse, its custodians, categories and locations. Each is granted per unit; a grant on a
business unit covers that unit only, not the organization units under it.

Edits need `If-Match` with the warehouse `row_version` (the `ETag` of a read). A stale version is a
409 `stale_version`; reload and retry. Adding or changing a location also changes the warehouse's
version. Every write is audited (`warehouse.create`, `.update`, `.deactivate`, `.reactivate`,
`.location.create`, `.location.update`).
