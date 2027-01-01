# Business commercial pricing — approved January 1, 2027
These are the approved new business-plan offers, not existing subscriber charges or activated Stripe prices. Supersedes earlier business pricing proposals.

| Plan | Introductory subscription | Standard monthly subscription | Monthly platform-fee invoice |
| --- | --- | --- | --- |
| Leads Only | $19.95/month, first 12 months for eligible new subscribers | $29.95 | None |
| CRM | $19.95/month, first 12 months for eligible new subscribers | $49.95 | 1% of gross pre-tax service subtotal, capped at $50 per transaction; applies throughout introductory and standard periods |
| Flat CRM | None | $99.95 | None |

Businesses collect service payments through their own providers or cash/check. No SyncWorks service-payment custody or automatic customer charge is authorized. Taxes and separate processor fees are not included in the 1% fee base. Any existing subscription remains unchanged; this policy is not a migration.

## Release requirements
- Match separate plan/offer identifiers to verified USD monthly Stripe prices in an isolated sandbox. The existing generic SBO module checkout is held even if generic module checkout is enabled. Do not silently reuse its legacy $19.99 price or grant entitlements from client-supplied plan selection.
- Verify new-subscriber eligibility (once per eligible business; not a repeat discount on cancel/rejoin), and exactly twelve paid monthly periods at $19.95, then the disclosed standard rate for the chosen tier. Explicitly settle trial interaction and changes of plan before enabling. Existing price IDs, subscription records, and paid accounts remain unchanged.
- Verify signed, idempotent provider events, authorization, subscription entitlement and customer/business ownership, correct initial and month-13 invoices, failure/decline, cancellation, retry, and repeated webhook handling.
- Implement CRM-only fee ledger using verified tier per transaction, pre-tax subtotal, cap, actual receipt and business-side monthly invoice. Legacy fee generators and direct service checkout must remain gated until reconciled, including refunds, cash/check, and external receipts.
- No live pricing, products, subscriptions, fee invoicing, or payment activation until the sandbox tests and distinct release approval are complete.
