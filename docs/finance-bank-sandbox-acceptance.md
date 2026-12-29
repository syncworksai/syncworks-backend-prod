# Read-only Finance connections: sandbox acceptance candidate

This draft does not enable any provider integration. Do not add these settings to production, an existing production database, or a customer/founder profile. No keys, database names, real accounts, user details, or linked data are supplied here.

## Isolated testing only

The connection status requires an explicit sandbox flag, exact Sandbox environment, an explicit matching **isolated synthetic database**, dedicated token encryption key, Plaid sandbox credentials, and an allowlist of fictional test user IDs:

- `FINANCE_PLAID_SANDBOX_ENABLED=true`
- `PLAID_ENV=sandbox`
- `FINANCE_PLAID_SANDBOX_DATABASE_NAME`
- `FINANCE_PLAID_SANDBOX_USER_IDS`
- `FINANCE_TOKEN_ENCRYPTION_KEY`
- `PLAID_CLIENT_ID` / `PLAID_SECRET`

Do not put secrets or database values in source, issue text, browser logs, or test fixtures. Never use bank credentials in the synthetic environment. Keep the existing manual finance records untouched. The new Link consent requests Transactions only; no payment initiation or transfer endpoint exists in this candidate. The server requires a completed provider receipt from the same signed owner-bound Link intent before exchanging a public token. Embedded Link event entitlement may need confirmation; failure to obtain a completed receipt blocks the exchange, rather than silently weakening verification.

## Release gates (not proven by mocked CI)

- Verify the actual Plaid team plan, available items, product costs and billing alarms from its authorized dashboard before real traffic. Sandbox is free; do not infer a specific team's real-data trial eligibility from the public site.
- Prove the real provider-hosted/OAuth return path and Link receipt in isolated sandbox; prove provider disconnection and retention without real credentials.
- Verify production-grade per-user entitlement, audience-bound revocable household sharing and consent before connecting any actual user, with audit trail and account-matching review. Never combine members' raw finances by default.
- Do not infer all balances or full cash flow from recorded data. Confirm currencies, refresh timestamps, unsupported institutions, pending/posted identifiers, refunds and unknown categories.
- Transaction summaries use posted USD records in the viewer's personal history. Card payments and transfers are separate from purchases; refunds, debt payments and review-only activity are disclosed separately. Historical disconnected data remains available, not fresh proof. The account link UI remains disabled unless isolated sandbox is verified.
- Coordinate with the independent Finance overview/payoff and household candidates against exact main, rerun integrated CI, review and separately approve any release. Production requires a future explicit design; there is no production switch in this candidate.

Provider documentation: [Link](https://plaid.com/docs/link/), [Link API](https://plaid.com/docs/api/link/), [Sandbox](https://plaid.com/docs/sandbox/), [Billing](https://plaid.com/docs/account/billing/).
