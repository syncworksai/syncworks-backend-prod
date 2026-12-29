# Household Finance Review Lab — synthetic only

## User goal

Individuals keep their own accounts, credentials and records. Sharing belongs to
each data owner, not a spouse, household manager, staff member or platform admin.
Whitney prepares a daily/weekly review for Sydney from explicit owner consent:
recorded bill dates, next expected paycheck, expected rent or paycheck past its
scheduled date for **receipt verification**, not a verified missing payment.
No money movement, connection syncing, provider use or external messages.

## Current production architecture audit

- `HouseholdProfile` references an explicit `SocialGroup.Kind.HOUSEHOLD`.
  `GroupMembership` has ACTIVE/INVITED/REQUESTED/REMOVED and timestamps.
  `HouseholdMemberSettings` has seven default-false sharing booleans including
  `share_finance_with_ai`. The existing finance action only checks current
  membership and these booleans. It does not bind consent to the specific
  audience at grant time; an added or rejoined member may inherit old grants.
- The old settings API permits an owner to update their own booleans, but there
  is no immutable grant/recipient/audience revision record and no audited
  revocation authority. Generic `AuditLog` is mutable at the database level
  and has no append-only or unique grant constraint. Do **not** treat that
  log, a last-updated timestamp, a checkbox, or an administrator flag as actual
  new assistant-sharing authorization.
- Current Sydney daily briefing (`sync_ai.assistant_daily_state._finance_state`)
  reads only the authenticated user's recorded accounts and obligations.
  No household/Whitney partner finance feed has been connected.
- Existing finance records distinguish manual entries and connection sync times;
  expected income date/amount alone does not prove cash receipt. Obligations
  and liabilities can overlap. A balance snapshot is not verified available cash.
- This candidate also tightens legacy household identity updates and removes
  implicit member-settings creation from the old Finance GET. The separate legacy
  member-settings GET still initializes the caller's default private profile;
  replace that behavior with an explicit setup step as part of durable consent
  migration. No legacy consent flags are treated as new Whitney authorization.

## What this candidate actually implements

Private founder-only `/private?tab=household-finance-lab` uses
`GET /api/v1/household/finance-review-lab/` for its initial fictional data and
`POST` to the same stateless preview endpoint for bounded simulation events.
POST creates no records. The canonical founder God Mode authorization is
required even on the synthetic endpoint; ordinary user/staff/admin roles fail.
The fixture engine has no ORM, network, bank, assistant or payment imports.

Two separate fictional households, an invited person and a nonmember admin allow
owner/partner selection, independent categories, explicit simulated consent
for an exact audience revision, revoke, category-only preference edits,
audience expansion/removal/rejoin and denied cross-household requests.
The local-only audit history is append-style in the in-memory simulation,
rejecting duplicate event IDs; a latest preference edit/revocation or membership
revision change invalidates earlier simulated consent. Synthetic daily vs weekly
Whitney previews distinguish human sharing from permission to use categories in
the assistant review. Recorded expected income and bill obligations are not bank
or payment confirmations. Draft reminders are intentionally unsent.

No fixture replay persists, uses live financial data, creates real invitations,
creates a provider connection, sends messages, charges money, or adds a schedule.

## Required before real data or recurring jobs

1. Add reviewed database models for owner-granted per-recipient/category consent
   or versioned explicitly reviewed household audience. Immutable grant identity
   includes owner, household, recipient(s), category scopes, assistant permission,
   purpose, membership revision, effective time and explicit expiry/revocation.
   No implicit permission for newly added/rejoined members.
2. Transactionally append grant/revoke/category/audience events in an immutable
   audited store (constraints and database-side protections), derive the current
   permission from an authoritative scoped grant record, and fail closed on
   ambiguities. Do not use the generic audit log as the permission source.
   Expose owner-controlled receipts and revoke, with independent admin access
   denied and no credential-sharing fields.
3. Build a read-only source that queries only the authorized category/owner,
   checks active membership and grants both before the read and on delivery,
   invalidates cached summaries immediately on revoke, records non-financial
   access metadata, and never forwards raw account identifiers, connection
   secrets or transaction text by default. Protect against stale sessions,
   cross-household selection and membership drift. Make old flags private until
   the owner reconfirms the new audience. Review this migration with the owner.
4. Validate receipt evidence separately: expected schedule, user-confirmed
   receipt or authorized imported transaction match; never a lateness allegation
   from a missing connection. Deduplicate bills vs loan minimums and label
   unknown or stale records. No initiating payments, transfers or external sends.
5. Add a deterministic Whitney-to-Sydney daily/weekly summary receipt under the
   recipient's explicit permission and schedule opt-in. Re-evaluate consent on
   each recurring run and at preview/display; no stale generation or unsolicited
   external communication. Use existing infrastructure and local deterministic
   rules first; no paid provider required. Verify with synthetic API and role
   tests, real device acceptance, and separate founder release approval.

The lab is a usable design and permission-test prototype, **not production
sharing authorization** and not an automatic live Sydney integration.
