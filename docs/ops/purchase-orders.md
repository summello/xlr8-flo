# Purchase orders — operator notes

## Vendor-facing mark on attachments (E13-S25)

Each file on a purchase order can be marked **vendor-facing**. The mark records intent only.
**Nothing is sent to the supplier until full antivirus scanning ships** (the hash lookup in `attachment-scanning.md` is not full scanning): the supplier email
carries one PDF and the PDF names no file, whatever the mark says.

- Default is internal. Marking needs `purchase_order.create` while the PO is a draft and
  `purchase_order.amend` in every other status. A cancelled PO refuses it (409).
- The mark belongs to the file, so it follows the file across change orders.
- **Uploading a new version of a marked file resets the mark.** The new bytes read as internal
  until someone marks them again.
- A mark can be set on a file that has not passed scanning; the UI says "Not sent until scanning
  available".
- Marking does not change the PO's version, so it never conflicts with an issue, approval or cancel
  in progress. Every change is audited as `purchase_order.attachment.vendor_facing`.

## Change orders (E13-S18)

An issued purchase order is a record. To change it, press **Start Change Order** on the PO (needs
`purchase_order.amend`). The change order screen shows what changes, the signed budget effect and
whether approval is needed; every figure comes from the server.

- A change order may change a line's quantity (and its price, tax or freight, price only downward),
  the document freight, the terms and the needed-by date. Project, department and ledger account
  cannot change here: use a budget transfer.
- **A date or terms change applies at once** (`Apply`): it becomes the next version with no approval.
- **An amount change** (quantity, price, tax, freight, line count) **needs the `po_change`
  workflow**: `Submit for Approval`. With no published workflow the change order stays a draft and
  the screen says so.
- **A lower amount is held again for the requisition**: the difference is released from the PO's
  commitment, so another PO can order it without new approval.
- The prior version stays readable from the version control. Withdrawing a submitted change order,
  discarding a draft, and removing or adding lines are not on this screen yet.

## Editing a draft (E13-S14)

A draft can be changed at `/purchase-orders/<id>/edit` by a user who holds `purchase_order.create` on its unit. It may change Ship To (any active Ship To of the unit or above), terms, needed-by date, line quantities, line tax and freight, and the freight mode (per line or per document). Totals are recomputed by the server on every save; the screen never sums them. **Submit for Approval saves unsaved edits first**, then submits the saved draft; if the save fails nothing is submitted. Only the buyer who drafted the order can submit it. The vendor, its recipients and any eligibility override are fixed when the draft is created and cannot change here. Notes are internal unless marked Sent to Vendor; a file marked For the vendor is not sent until scanning is available.

## Base-currency conversion (E15-S11)

Every purchase order carries its own currency and a base-currency equivalent (`base` on the PO read, `line_total_base` on each line). The conversion is **recorded at three points and frozen at the third**:

1. **Draft**: when the PO is created, at the latest ECB rate on or before today.
2. **Submit for approval**: re-recorded at that day's rate (a returned or withdrawn PO keeps its submit conversion until it is submitted again).
3. **Issue**: recorded at that day's rate and **frozen**. A database trigger refuses any later change. Issuing without an email also freezes here. A change-order revision is sent to the vendor, so it records one frozen conversion of its own; the superseded PO is never touched.

Editing a draft's lines recomputes the amounts at the rate already recorded; it does not fetch a new rate. The header base total is the sum of the rounded line amounts. `GET /api/v1/purchase-orders/<id>/base-conversions` lists every recorded conversion, oldest first.

**`fx_rate_unavailable` (409).** A PO in a currency with no ECB rate on or before the day cannot be drafted, submitted or issued, and nothing is written. Check the FX feed status (Administration, FX rates); a currency ECB does not publish stays blocked until the operator decides on a manual-rate path. **`base_currency_unset` (409)** means the organization has no base currency.

**One-time back-fill after the M4 deploy (operator step).** Purchase orders from before this story have no conversion (`base` is null) until this runs; run it once with the production `DATABASE_URL`:

```sh
python -m flo.modules.purchasing.fx backfill
```

Issued orders get stage `issue` at the rate on or before their `issued_at` date and are frozen; approved and pending orders get `submit`, drafts get `draft`, both at today's rate; a cancelled-never-issued order is skipped. It takes one order at a time in its own transaction, so it is safe to run while buyers are working. Running it again changes nothing. A PO with no available rate is skipped and logged as `business_monitor: po_base_backfill_skipped`; fix the rate and run it again.

The keyboard-only walkthrough from a project to an issued order, with its dev seed, is `docs/ops/acc-008-walkthrough.md` (E13-S29).

## po_base_backfill_skipped

- **Severity:** warning. **Owner:** operator.
- **Means:** the base-currency back-fill skipped a purchase order, usually because no exchange rate exists.
- **Check:** the `po_id` in the log line and the rates for its currency.
- **Do:** add or ingest the rate, then run `python -m flo.modules.purchasing.fx backfill` again.
