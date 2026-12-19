# Custom fields (operator notes)

Custom fields let an organization add its own typed data to documents without a code change
(CUS-001). This release delivers the **definitions** only: there is no administration screen yet
(a registered gap) and no screen or route reads or writes values. Definitions are managed through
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
dates, a display order, and read and edit permission codes (enforced on values, see below), plus the
searchable, reportable and sensitive flags.

**Retire, never delete (CUS-010).** There is no delete route and the database refuses a delete.
A retired field is hidden from new entry but stays readable, and its key can never be reused.
A retirement cannot be undone.

**Immutable.** `key`, `document_type` and `field_type` cannot change. A select option can be
relabelled or retired, never removed, so historical values keep their meaning.

**Concurrent edits.** Changes carry `If-Match` with the definition version; a stale version
answers 409.

## Searchable fields

- Marking a field searchable builds search rows for it, back-filled at once. No schema change.
- Text search ignores case and width, with prefix and "contains" (3 characters or more).
- Text longer than 600 characters cannot be searchable; searchable money needs a fixed currency.
- Retiring a field keeps its values and search rows. Turning searchable off removes only the rows.
- `values_count` on a definition is the number of records holding a value.
- The search rows are derived: they can be rebuilt from `custom_field_value`.

## Sensitive and restricted fields

- `read_permission` and `edit_permission` must also be held on the document, on top of its own.
- Editing requires reading. A refused change answers 403 and writes nothing.
- A field you cannot read is omitted: no key and no mask.
- A `sensitive` field is never exported, whoever exports.
- A sensitive or read-restricted field cannot be searchable; turn searchable off in the same change.
- Defaults apply on create whoever creates; a required field the creator cannot edit needs a default.
- No custom field value is ever logged or audited; the audit row lists changed keys only.

## Propagation from projects

- Set `propagate_from` on a requisition or purchase order field to a `project` field of the same type.
- The project's value is copied once, when the document is created. Later changes do not flow, and a
  rule change affects only documents created afterwards. A PO uses its requisition's project.
- A value the target refuses (unknown option, too long, other currency) is skipped, never converted.
  The `custom_field.propagated` audit row lists applied and skipped keys, never values.
- Sensitive or read-restricted project fields never propagate.
- A PO change order carries the old revision's header and line values to the new revision.

## Label groups and tags

- A group (`/api/v1/label-groups`) owns its tags; it names the document types it applies to and is required on.
- Single or multi select is fixed at creation. Document types can be added, never removed.
- Names can be edited; documents store tag ids, so a rename changes only how a tag is shown.
- Groups and tags are retired, never deleted. A retired tag stays on every document that holds it.
- A group is organization-wide, or scoped to one unit and the units beneath it.
- `read_permission`, `edit_permission` and `sensitive` behave as for custom fields.
- A sensitive or read-restricted group cannot be a reporting dimension.
- Tags stay editable on final documents, but a required group cannot be emptied there.
- A tag's colour is one of 14 fixed swatches; custom colours are refused (API and database).
- A tag created without a colour is assigned one from its name, once, and the choice is stored.
- A rename keeps the colour. Changing it is an audited tag edit (`swatch` on the tag PATCH), like a rename.
- **Tagging a document:** `GET`/`PUT /api/v1/documents/{type}/{id}/tags` for project, requisition,
  purchase order, vendor and RFQ. A PUT replaces the tags of each group it names. Who may tag: the
  type's edit permission (purchase order: `create` while draft, `amend` after); a vendor editor may
  tag while a change is pending. A group with a read or edit permission is hidden from, and
  refused to, anyone without it. No screen yet (E24-S08).
- **Required groups at submit:** a project, requisition (and its amendment), purchase order, vendor
  or RFQ is refused with 422 `required_tags_missing` until every required group has a tag. A group
  the submitter cannot read is not named: they see "A required label you cannot see is missing."
- **On screen:** project, requisition, purchase order, vendor and RFQ pages show up to three tags
  under the header and a Tags card. Edit Tags opens a side sheet; only the groups you change are
  saved. People who cannot tag see the card read only, and it lists only groups they may read.

## Rules

- An organization administrator (`master.manage`) publishes a rule on a field at `POST /api/v1/custom-fields/{id}/rule`. There is no approval step.
- Two kinds: `calc` (add, subtract, multiply number and money fields of the same document type; one money operand per multiplication) and `cases` (the first matching condition sets a fixed value). Conditions use eq, ne, lt, lte, gt, gte, has, empty, filled with all, any, not.
- A rule-driven field is read-only for every user, administrators included. The target must not be required, have a default or take a value from a project field.
- An empty operand clears the result. No empty value is ever read as zero.
- Money is rounded once, at the end, to the currency's decimal places (half up). All money in one rule shares one currency setting; mixed currencies are refused. A number result is never rounded: one that does not fit its decimal places is refused.
- A rule is a list of immutable versions. Publish and retire take `If-Match` (the latest version, `"0"` for the first). A new version changes a document on its next custom-field save; final documents never change. Each stored value records its rule id and version.
- A rule that would read a sensitive or read-restricted field into a less restricted one is refused. A rule cycle is refused with the path, for example `total → subtotal → total`.
- A definition change that would break an active rule is refused (`rule_conflict`). Retire the rule before retiring its fields (`field_in_rule`).
- Audit rows name rule ids and keys, never values. A save fails with a clear error if a rule result breaks the target's own limits.
- No screen yet; document forms must show rule targets read-only.

## On projects

- **Entering values.** Create Project lists the fields open for the chosen business unit today, in display order, each with its help text; required ones are marked and defaults are prefilled. Retired fields and options are not offered. A project's values change afterwards through the API (`PATCH /projects/{id}` with `custom_fields`) or an import; there is no project edit screen yet.
- **Seeing values.** The project page Overview lists the fields you may read, including a closed field that still holds a value. A sensitive field shows "Restricted"; its value is never sent to the browser.
- **Rule-driven fields** are read-only everywhere: the form shows them disabled, and a create, PATCH or import that supplies one is refused field by field. Every save of an open project recalculates them under the newest rule version.
- **Final projects.** At `completed` and `abandoned` the values are locked: a request that carries values gets 409 `document_frozen`; a PATCH without values still saves the other columns and leaves values and rule results unchanged.
- **Imports.** In the projects import, map a source column to `custom_fields.<key>`. Sensitive, read-restricted and rule-driven fields are refused by name; retired ones are not listed. Cell formats: `true` or `false` for yes/no, `;` between the codes of a multi-select, an amount only for money (the currency is the field's or the project's), dates as `YYYY-MM-DD`. Rows are checked by a rolled-back real save, so the preview and the error report show the same field errors the form would. An empty cell means "not given"; an import never clears a value.

## Project grid

The project list shows one column per eligible project field. A field is eligible when it is not
retired, not sensitive, has no read permission and is not a reference field. Columns can be
resized, reordered, pinned, hidden and kept in a personal saved view.

A field that never becomes a column:

- **Sensitive**: values are not shown in lists.
- **Read permission set**: the permission may be held on one unit and not another, and the list
  does not check it row by row.
- **Reference**: the stored value is an id, and the list does not look up its name.
- **Retired**: not offered for new columns or filters.

**Custom field filters** (up to five, combined with the search, status and unit filters) offer only
eligible fields that are also **searchable**. A saved view or a link that names any other field is
refused with one message, whatever the reason; remove that row and apply again. The list cannot be
sorted by a custom column.
