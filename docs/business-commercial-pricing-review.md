# Business commercial terms — founder-approved review, not activated

| Single business tier | Monthly USD | SyncWorks transaction fee |
|---|---:|---|
| Leads Only | $29.95 | None; business arranges service/payment independently |
| Full Business · CRM + Leads | $49.95 | Business-paid 1% of eligible actually collected SyncWorks-recorded amounts, capped $50 per transaction |
| Full Business · Flat | $99.95 | None |

One existing Business ID; move between tiers by replacement, never create a
duplicate workspace or collect both monthly fees. The $20 increment from Leads
to metered CRM is a replacement difference, not a second subscription. Flat
is $50 more per month than metered; at 1% and without per-transaction caps the
subscription difference equals $5,000 of eligible monthly collections, but
actual break-even varies with the $50 cap, transaction sizes and verified terms.

Fee basis: actual verified eligible collected transaction, including recorded
cash/check/external POS, Venmo, Cash App and card. Fee basis is the actually
collected verified pre-tax service subtotal, excluding sales tax and the
platform fee itself. Example: $100 service subtotal + $10 illustrative tax +
$1 fee yields exactly $1 platform fee. The business remains liable; any clearly
itemized customer pass-through must be permitted and cannot add a markup
labeled SyncWorks. No tax rates are guessed. Processor/external POS fees are separate and are paid by
business/customer according to their arrangement; SyncWorks does not absorb
them. No minimum fee confirmed; preview assumes no floor. Tax/tips/refunds,
chargeback/partial-payment allocation, eligibility, discounts, trials,
seats/promo, proration, upgrade/downgrade effective date, and refund adjustments
remain pending. Do not interpret a marked-paid invoice, ticket amount, or
payment method as proof of money collected or fee remitted.

## Current incompatible runtime (not changed)
- Subscription ModuleDef pins SBO $19.99 and user checkout, not these three
  business-specific tiers; default commercial checkout is held. This draft also
  rejects legacy/new business module requests through user-scoped checkout even
  if the generic module flag is enabled, without changing existing subscriptions.
- PlatformPricing / monthly bill uses $19.99 base and uncapped aggregate 1%;
  cash invoice generator separately applies aggregate monthly cash fee.
- Invoice model recomputes uncapped fee and marks platform fee collected on
  card-paid status; processor settlement and platform receipt are not equivalent.
- Historical Dec3 preview was $0.50 minimum / $20 max; Dec29 pilot preview was
  1% capped $50 without payer. Both are superseded for this new commercial review,
  not retroactive changes to existing historical records.
- Existing held business entitlement draft recognizes Leads/Full only; it does
  not distinguish metered vs flat or verify an active Stripe plan.

These paths must not be enabled for the new terms until authenticated
business-specific price IDs, exact effective-date tier history, unique collection
identity, receipt evidence and refunds, owed vs collected fee ledger, and safe
replacement of old subscription are independently verified. Separate owner
approval required. No new Stripe products/prices, billing migration, charges,
emails or deployment are performed by this draft.

## Approved monthly fee workflow — disabled review contract

The metered plan's 1% capped fee accrues per verified collection, including
recorded Venmo and Cash App alongside card/cash/check/external POS. Billing
month is determined from actual verified collection timestamp and explicitly
selected business billing timezone. A month has immutable sorted transaction
receipts and a digest, not a rolling total that disappears when a new month
begins. Unknown dates, duplicates/conflicting records, eligibility gaps and
refund/dispute/chargebacks require review. Partial allocation and reversals do
not silently change a finalized month.

At future approved finalization, create **one combined monthly platform invoice**
on SyncWorks's own Stripe platform account for the exact business Stripe
Customer, month, currency, ledger digest and amount. The current month's base
subscription and the immediately prior month's verified variable fee appear as
separate line items. January initial metered plan $49.95; February base $49.95
plus January's verified $50 fee = $99.95. Only independently approved add-ons may
appear on additional separate lines; no add-on prices are assumed. Flat has no
ongoing variable charge but a switch to flat does not erase the previous
metered month's verified fee. Missing/unverified prior month holds review except
when exact initial-period evidence confirms no prior month. Stable business +
line type + service period keys prevent re-finalizing base or prior fee lines,
including after amendment of the source digest. Previous unpaid invoices remain
separate balances, never copied into the new invoice. Use uniquely keyed invoice creation,
verify provider receipt, and keep automatic advancement/payment/email OFF until
the workflow is authorized; a finalized Stripe invoice can expose a Hosted
Invoice Page. It is not a merchant's customer-service invoice and no service
transaction is collected by SyncWorks. Store references only, never card PAN.
The optional Stripe-hosted payment-method setup requires independent explicit
owner consent for future combined monthly platform-invoice autopay, amount/frequency terms
and revocation; attaching a payment method or closing a setup screen is not
autopay authorization.

Only an authenticated, deduplicated matching signed invoice webhook plus
independently verified provider invoice/payment receipt may reconcile a full
paid month. Verify exact platform account, environment mode, business Customer,
invoice ID, month, amount/currency, ledger digest, payment actually collected,
and zero remaining. Stripe invoice.paid can also represent an out-of-band mark
or credit; those are held rather than treated as verified cash collection.
Failure leads to warning/review, never an immediate lock. After at least 90
calendar days overdue, verified prior warning and no open appeal, management
may review a controlled restriction on **new work**. Existing job/status,
read-only records/export, billing and pay, support and appeal stay available.
No automatic restriction or lock exists in this draft. Refund/chargeback/
reversal, ambiguous receipts, duplicate invoices and partial payment remain
review-only. Earlier open months remain separate even when later months pay.

Official Stripe implementation references consulted for future verification
(no Stripe actions performed):
- Hosted Invoice Page / collection method / paid_out_of_band:
  https://docs.stripe.com/api/invoices/object
- Explicit finalization and auto-advance:
  https://docs.stripe.com/api/invoices/finalize
- Webhook events (invoice.paid may be out-of-band):
  https://docs.stripe.com/api/events/types
- Saved payment methods and specific-use consent:
  https://docs.stripe.com/payments/existing-customers?platform=web&ui=stripe-hosted
- Webhook signature validation: https://docs.stripe.com/webhooks#verify-events

Use Stripe's existing Billing and Invoicing integration with separate verified
sandbox before any real action; Stripe's current guidance recommends evaluating
Metronome for new usage-based billing, but no additional service/cost is
authorized. This draft only designs a transaction-reconciled invoice review.
Stripe Tax/tax registrations and amount basis must be evaluated before enabling
automatic tax; never assume it is active.

Founder-only future projection should distinguish verified vs proposed tier, accrued-as-of, known owed/overdue, matched actual platform invoice/fee collections and next base + accrued subset. Missing payment timestamps cannot be attributed to a month. No raw IDs, card data or PII in this projection; access must be enforced by the future endpoint. Customer transaction settlement accrues the 1% fee, but only matching verified **platform** invoice collection counts as SyncWorks revenue; merchant direct Stripe timing/overlap remains held, never collect twice.

## Manual verified invoice tax and fixed-fare auto-draft review (held)

Fee basis is specifically eligible actually collected **pre-tax service
subtotal**; sales tax and the fee itself are excluded. Example only: $100
service subtotal + $10 illustrative verified tax + $1 separately permitted
pass-through = $111 customer total, $1 SyncWorks fee (business liable).
No compounding, disguised platform markup, guessed rates or tax remittance.
Customer pass-through is optional only with lawful verified itemization; its
own tax treatment must be reviewed. Other disclosed charges must not be called
SyncWorks' fee.

Before invoice issuance require business/admin-reviewed line-specific taxability,
actual delivery/service jurisdiction and category, rate and amount with
authority/provenance/effective date, verified registration and exemption where
applicable. Zero tax is a verified determination, not a default when unknown.
Alabama DOR notes separately stated repair/installation labor can be exempt,
unlike fabrication labor; Kentucky DOR taxes selected services and has
specific bundling/repair rules. Those examples are not a universal rate or
classification. References:
- https://www.revenue.alabama.gov/sales-use/sales-tax/
- https://www.revenue.alabama.gov/wp-content/uploads/2021/12/810-6-1-.84.pdf
- https://revenue.ky.gov/Business/Sales-Use-Tax/Pages/default.aspx
- https://revenue.ky.gov/News/Publications/Sales%20Tax%20Newsletters/Sales%20Tax%20Facts%20Winter%202025-2026.pdf

Current invoice helper defaults tax=0 and supports optional auto-send;
generic ticket issue can bypass reviewed tax provenance. Do not activate
those automation paths under the new tax policy. In a future fixed-fare
fictional taxi example, a merchant explicitly approves exact fare, service
rule, tax provenance and payment-upon-delivery terms; after verified driver
completion/dropoff, optional auto-draft can prepare an invoice **for review**
only if no existing invoice. Completion is not paid. Payment recording
requires independent authorized cash/external receipt or verified card processor
settlement. Optional auto-issue/email requires separate merchant opt-in,
customer-permitted delivery, verified tax/legal basis and explicit approval.
No instant automatic charge, actual invoice, payout, message or ride dispatch
in this draft; current passenger ride is planning-only.
