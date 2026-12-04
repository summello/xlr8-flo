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

**PO and PO line** are read-only here and show empty on manual assets. Creating an asset from a purchase
order (E14-S06) fills them.

**Access.** `asset.view`, `asset.create` and `asset.edit`, granted on the asset's unit (exact grants; a BU
grant does not reach its child OUs). Edits need the current version in `If-Match`; every change writes an
audit row with the before and after values of the fields that changed.
