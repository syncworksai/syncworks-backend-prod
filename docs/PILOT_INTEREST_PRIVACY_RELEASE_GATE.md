# Pilot interest privacy gate (draft; no activation)

This candidate applies only to the explicit pilot interest records. It never sends email or messages, grants accounts, changes other CRM records, or activates provider integrations.

## Proposed operational policy for founder approval
- Pilot contact consent lasts 90 days from submission, earlier on manual closure or verified withdrawal. Optional marketing is a separate consent lasting 365 days, and does not extend pilot contact.
- Founder review reads only effective active contact scopes. Expired pilot-only details are hidden immediately and scrubbed during approved retention cleanup; marketing-only records need only email. Records with no active scope are erased by retention or verified privacy request.
- Verified requests: check the requester's control of the exact address through an authorized channel before manually attesting identity and scope. The private founder route never performs identity verification itself. It applies withdrawal or erasure across all matching pilot-interest records, not other SyncWorks accounts. No identity documents are collected.
- Verified withdrawal or erasure keeps only a stable keyed pseudonymous email digest for the requested scope for up to 365 days. Unauthenticated duplicate or suppressed submissions return generic receipts, never re-enable an existing consent. A new verified re-consent workflow is separate and not implemented. Do not override suppression because of a new unverified submission.
- Rate buckets use server-peer/hour keyed digests with 48-hour retention; new accepted intake opportunistically removes a bounded batch, and the scheduled retention operation must remove the remainder even when there are no submissions. No raw IP in pilot tables. Review platform/provider server log retention separately.
- Non-identifying privacy receipts store action, count and timestamp, retained for up to 365 days; no email, digest, source or row ID retained in receipt.
- The public notice gives the business inbox jlord@syncworksapp.com for access, separate withdrawals and removal. Verify this mailbox and founder's operating process before approving activation. This draft does not connect the mailbox or send verification/confirmations.

## Gate before release or public linking
1. Approve the exact consent notice v2 and proposed time limits; ensure verified business inbox and actual identity/request handling process.
2. Set an independent, stable, secret suppression key (32 or more characters, server-side only, **never** in logs or clients). Do not rotate it without a reviewed migration/expiry strategy; lost/rotated keys otherwise cannot match old suppression hashes. No key/config changes are performed by this PR.
3. Verify actual Render proxy topology and peer throttling behavior with fictional or isolated traffic. No public probing/real lead writes. Separate dashboard access needs verified pinned founder.
4. Approve and test the retention command in isolated mode, then verify a no-additional-cost existing scheduled execution path. Default command is count-only; applying requires the explicit privacy + retention approval flags, stable key and pinned verified founder, and is bounded per invocation:
   - `python manage.py pilot_interest_retention` (dry-run counts only)
   - `python manage.py pilot_interest_retention --apply --limit 500` (destructive pilot-only cleanup; not authorized by this draft)
   Keep flag off until approved; intake stays off unless privacy approval, retention approval and key are all configured. Confirm actual scheduler, backups and suppression/receipt TTL on isolation before ever enabling public intake.
5. Run exact coordinated backend/frontend tests, review public route and founder queue with fictional data. Then approve production release separately. Never enable outgoing messaging, marketing, invitation or real payment from this intake change.
