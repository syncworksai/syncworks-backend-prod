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


## Finance-native invitation demonstration

The founder Finance > Household tab now has an explicit **Preview household
invite link** control, alongside the unchanged Family settings route. It opens
`/private?tab=household-finance-lab&view=invite`. The demo accepts no real
email/name, does not invoke the legacy Social invitation endpoint, and issues
no actual token. Copy demo entry link copies only the authenticated founder
preview address; it contains no member or scenario history and opens a fresh
demo, not a shareable household invitation.

The backend stateless event history demonstrates manager issue to a specific
fictional addressee, a 24-hour deadline using a simulated clock, recipient
request to join, manager approval, expiry, explicit revoke, one-use status, and
audience revision invalidation. A recipient who requested membership still
cannot read the selected household until manager approval. Admission increments
the audience revision; every previously granted category fails closed until
its owner explicitly confirms the expanded audience. The newly admitted
person's records remain separate and private by default. This simulates
recipient authentication under the founder's isolated session; it does not
replace actual recipient authentication.

### Real invite release blockers

- Design a dedicated household invitation record: random high-entropy secret
  generated server-side, stored as a one-way digest, bound to household,
  issuer, recipient verified account/email, intended role, audience revision,
  expiry and status. Never expose the raw token in public previews, server
  logs or analytics. A signed-in recipient must independently authenticate as
  the intended verified account before they see a neutral accept screen.
- Require a separate explicit request to join and approval by an active
  manager. Validate current issuer/manager and recipient identity, revision,
  expiration, revocation and status inside a transaction with row-level locks
  and uniqueness constraints; reject token replay and race between approval,
  expiry and revocation. A manager may revoke a pending invite; accepted
  membership removal is a distinct operation. Invitation creation, preview,
  accept and approval never copy a bank connection or grant any category.
- Integrate audience-bound durable consent authority described above before
  enabling a new Invite Finance route. All actual read paths (including the
  legacy household finance summary, assistant, cache and export) must enforce
  the same current audience/version/recipient scopes; existing broad booleans
  cannot silently confer access to a newly joined or rejoined person.
- Verify using distinct synthetic actors, unrelated households, revoked and
  expired links, mismatched recipients, concurrent consumption, logout/login,
  consent withdrawal, and old receipt/cache invalidation. Then run authenticated
  device acceptance in a no-real-data sandbox. Only after separate founder
  approval should a real shareable invite be enabled; the existing general
  Family route is unchanged, and this lab does not use that legacy invite API.
