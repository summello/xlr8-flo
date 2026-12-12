# Page: Tags on Documents (E24-S08)

**Status:** boards drawn for approval (DECISIONS 300 to 309); no packet yet. **Story:** E24-S08, after E24-S07 (merged, the API). **Requirements:** TAG-004, TAG-012, TAG-015, TAG-010, A11Y-004, A11Y-006, UX-004, UX-005.
**Read first:** `design-system/MASTER.md` 2.4 and 7.2, `design/E24-S07.md` (the contract these screens call). **Boards:** `design-system/canvas-2/project/TagEditor.dc.html`, wrappers `Tags*.dc.html` (second canvas, page Cross-Cutting Surfaces). Boards are drawings: values come from tokens and MASTER, never from them.

## Placement
| Screen | Strip under the title | Tags card | Edit permission (E24-S07) |
|---|---|---|---|
| Project | yes | yes | project write |
| Requisition | yes | yes | requisition write |
| Vendor | yes | yes | `vendor.edit` (also while a change is pending) |
| RFQ | yes | yes | `rfq.edit` |
| Purchase order | yes | yes | `purchase_order.create` while draft, `.amend` after |

## Rules
- Strip: at most 3 tags then `+N more`; every tag is a pill with a dot and its name (TAG-010); swatch from the name hash unless the tenant set one.
- Card: one row per readable group (name, `Choose one|any`, `required`), its tags or `None chosen`. Groups the person cannot read are absent.
- Sheet (`Edit Tags`): radios for single-select, checkboxes for multi-select, each option its swatch tag; `Cancel` and `Save Tags`. Focus moves into it; Escape closes and returns focus.
- States drawn: ready, dark, 375, required group missing at submit, required group unreadable, sheet with an empty required group, after submission, retired tag, view only, no groups, loading, load error, save failure.
- Copy: `Choose a <group name>.`, `A required label you cannot see is missing. Ask an administrator.`, `You can change a required tag but not clear it.`, `Tags could not be saved. Nothing was changed. Your choices are still here. Try again.`
- API: `GET` and `PUT /api/v1/documents/{document_type}/{document_id}/tags`; the types are the generated client's, never hand-written.

## Tests (E24-S08 packet to require)
Playwright happy path, axe on every route in both themes, keyboard-only path (open, change, save, Escape), the MASTER section 8 checklist; the canvas spec `tags-graduation.spec.mjs` is the model.
