# SyncWorks Finance subscription disclosure

Version: 1

SyncWorks Finance is a personal and household financial management application that provides read-only account aggregation, budgeting, cash-flow analysis, debt management and AI-assisted financial education. Users can securely connect their financial accounts to better understand their financial position. SyncWorks does not initiate payments, transfers or withdrawals.

## Acceptance criteria

- Display the exact disclosure before Finance subscription checkout, including trial enrollment that converts to paid access.
- Require an unchecked explicit acknowledgment before continuing.
- Enforce current-version acceptance server-side before creating checkout; store authenticated user ID, disclosure version and server timestamp.
- Keep the disclosure available in Finance settings. Re-present it when materially changed.
- Finance subscription billing is separate from read-only linked financial accounts; never initiate payments from linked accounts.
- Test rejection of missing or stale acceptance, checkout bypass, and cross-user acceptance reuse.

Implementation status: requirements only; checkout and UI enforcement pending.
