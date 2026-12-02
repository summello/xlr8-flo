# Custom fields (operator notes)

Custom fields let an organization add its own typed data to documents without a code change
(CUS-001). This release delivers the **definitions** only: there is no administration screen yet
(a registered gap) and no values are stored. Definitions are managed through
`/api/v1/custom-fields`.

**Who may manage them.** Only the organization administrator (`master.manage`). Anyone holding
`master.read` can list and read definitions; a reader scoped to a unit sees organization-wide
definitions and those of their own units.

**The nine types.** text, number, money, date, datetime, boolean, single_select, multi_select
and reference (to a vendor, a project or a master-data kind). Number and money bounds are decimal
strings. A money default must name its currency. Amounts are refused, never rounded, when they
carry more places than the currency allows. A reference field cannot have a default.

**Every definition** has a label, required help text (XFN-008), a required flag, a default,
validation rules, a scope (organization-wide or one unit and the units beneath it), effective
dates, a display order, and read and edit permission codes (stored now, enforced by a later
story), plus the searchable and reportable flags.

**Retire, never delete (CUS-010).** There is no delete route and the database refuses a delete.
A retired field is hidden from new entry but stays readable, and its key can never be reused.
A retirement cannot be undone.

**Immutable.** `key`, `document_type` and `field_type` cannot change. A select option can be
relabelled or retired, never removed, so historical values keep their meaning.

**Concurrent edits.** Changes carry `If-Match` with the definition version; a stale version
answers 409.
