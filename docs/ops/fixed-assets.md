# Fixed-asset register (E14-S05)

Each business unit (BU) or organizational unit (OU) keeps its own register of fixed assets (ORG-006).
An asset belongs to exactly one unit; the unit and the asset number never change.

**What an asset holds (AST-008).** Asset number, description, category, status, project, PO and PO line,
purchase cost and currency, acquisition date, location (a warehouse location), custodian, serial number.
Only the description is required, so a partial record from manual entry is valid.

**Numbering (SEQ-001).** The number is allocated when the asset is created, per unit, from the unit's
`asset` numbering format (default `AST00001`, `AST00002`, ...). A format added for the unit under
Organization > Numbering is used from its effective date. A create that fails after allocation leaves a
gap; a number is never reused.

**Status codes are tenant master data.** Define them under master data as kind `asset_status` (code,
name, effective dates; deactivate, never delete). Any usable code may replace any other: there is no
fixed lifecycle in Phase 1. Categories are the existing `item_category` codes.

**Cost is in the base currency (D-22).** Leave the currency out and the base currency is stored; any other
currency is refused. If the organization has no base currency yet, a cost cannot be recorded (set the base
currency first); an asset without a cost needs no base currency. The cost must use no more decimals than
the currency allows.

**Same-unit links.** The project, and the warehouse of the location, must belong to the asset's unit, and
the location must be active. The custodian must be a user of the organization.

**PO and PO line** are read-only here and show empty on manual assets. Only creating an asset from a
purchase order fills them.

## Assets from a purchase order

`POST /api/v1/assets/from-po` turns units of one PO line into numbered assets, one per unit (1 to 100 at a
time). You need **both** `asset.create` and `purchase_order.view` on the order's unit.

- The order must be issued (or later, up to closed); use the current revision. The line quantity must be a
  whole number, and a line never yields more assets than its quantity, counted across all revisions.
- Each asset takes the order's unit, the line's project, and its share of the line's landed amount (price,
  tax and freight) in the base currency recorded at issue. Shares differ by at most one minor unit and add
  up to the line exactly.
- The acquisition date lies between the order's first issue and today.
- **Cost is fixed at creation.** A later change order does not revise it; units created afterwards split
  what is left of the new line amount. If a change order leaves the line worth less than the assets already
  made, no more can be created. `GET /api/v1/assets/from-po/{po_id}/lines/{line_no}` shows quantity,
  assets created, amount allocated and, once every unit is an asset, the variance.
- PO, line, cost, currency, project and unit can never be edited; location, custodian, status and the rest
  can. A change order cannot take a line's quantity below the number of assets made from it.
- `GET /api/v1/assets?po_id=&po_line_no=` lists them; filter by each revision's `po_id`.

**Access.** `asset.view`, `asset.create` and `asset.edit`, granted on the asset's unit (exact grants; a BU
grant does not reach its child OUs). Edits need the current version in `If-Match`; every change writes an
audit row with the before and after values of the fields that changed.
