# Address suggestions: held contract only

The approved account setup is not an approval to activate provider calls. This
draft provides authenticated disabled configuration and unavailable POST; it
does not read a key, parse the request body, reserve usage, or call Geoapify.
Manual address entry and current-account saved locations are unaffected.

## Why a real adapter is held

Existing HealthUsagePeriod / HealthUsageReservation meter per-user SYNCFIT
microdollars and periods; neither is a provider-global address attempt ledger.
SyncAssist reserves monthly dollars per owner under a user row lock, in generic
AuditLog. AuditLog lacks its own global-day uniqueness/retention guarantees for
this purpose. Local cache/process counters reset and cannot coordinate workers.
The settings select a single default database per runtime; that does not prove
both existing Render deployments share one database, nor a single adapter/key
owner. Do not infer database mappings or repurpose unrelated customer records.

Future separately approved migration: dedicated provider quota key and durable
rolling 24-hour attempt reservations, unique (scope, authenticated user,
request UUID) with a stable global row lock per canonical provider-account
quota scope, and indexes for time/account/server-authenticated session quotas.
Reserve before transmission, commit before calling; no transmission on
reservation failure. Count every possibly transmitted attempt (timeouts,
unknown outcomes, refused responses); never refund or retry automatically.
Replay must not send again, even after process crash; fresh explicit search
requires new ID and reservation. Hold repeated/uncertain requests for user
manual entry. Do not store raw address/query, provider URL, credentials,
coordinates, purpose, medical details or result body in the ledger. Protect
quota rows from ordinary user/admin deletion; define minimum retention and
review actual production DB and role boundaries. The same provider-account
quota may include multiple keys/projects: isolate a verified free account
and prohibit other callers or account-wide budget cannot be established.

Proposed conservative ceilings: 500 attempts in any rolling 24 hours (global),
25/account/day and 10/authenticated session/day plus server-enforced time
spacing. These are planning values, not active caps. Need separately approved
canonical single DB/backend deployment proof and real PostgreSQL concurrent
race tests before implementing the adapter. Do not route via duplicate
services or grant access based only on an environment flag.

Official Geoapify documentation:
- https://www.geoapify.com/address-autocomplete/ describes 1 credit/request,
  3,000 free credits/day and *soft* usage limits.
- https://www.geoapify.com/get-started-with-maps-api/ describes quota shared
  across free projects within an account; no account-specific receipt verified.
- https://www.geoapify.com/pricing/index.html describes attribution and
  commercial free use within quota.
- https://apidocs.geoapify.com/docs/geocoding/address-autocomplete/ documents
  address autocomplete GET requests, not a SyncWorks client-side GET route.

Future policy: user explicitly selects external address lookup after a clear
disclosure that typed address and optional manually entered city/state/ZIP
will be sent to Geoapify. Never send stored profile/identity, health/purpose,
GPS, contacts, origin/destination together, or unrelated conversation. Keep
provider key server-only; disable retries and redirects, bound timeout and
response size, redact query string and headers from all logs/traces/errors
including HTTP client and proxy, and verify provider retention/DPA before
activation. No request on typing, no prefetch or background query, and no
automatic selection/booking/routing or verified availability claim. Only
manual explicit selection of one of at most five de-duplicated normalized
address suggestions with required attribution (Geoapify and accepted data
source) may update a local draft; any missing/untrusted result is manual-only.
Pure helpers are synthetic contract scaffolding, not executed by the held
HTTP route and not proof of provider behavior or actual address validity.

## Follow-on held quota implementation (no production migration approved)

This stacked draft replaces the unconditional code hold with multiple
independent, default-off requirements. The migration creates only empty
dedicated tables; no singleton or approval is seeded. The fixed scope row
must be manually provisioned in the separately verified canonical PostgreSQL
database with a separate approval operation. Neither config route nor
reservation auto-creates it. No admin route exists. This is not authorization
to run that migration on production.

Activation requires Render's actual runtime identity (RENDER=true,
IS_PULL_REQUEST=false, service type web, platform RENDER_SERVICE_ID matches
the approved canonical ID), nondebug PostgreSQL, explicit
GEOAPIFY_ADDRESS_ACTIVATION=approved-v1, key, independent 256-bit random
database-binding and HMAC secrets, exact credential/binding/secret hash
match in a server-approved singleton row, verified isolated Free account
credits, and approval dated not more than 30 days. A cloned/restored database
must never retain a matching active binding: hold external lookup, rotate
binding, conservatively wait out the quota window or restore all actual
attempt receipts before re-approval. No assumption that the two Render
services share a database.

Use provider-account-isolated free credentials only. The unique global
singleton row serializes every reservation; durable transaction completes
before transport. Persist only UUID, account/session HMAC digest and timestamp;
account deletion cannot erase active global usage. A duplicate UUID is never
sent again (even across different users); request data/result is not persisted.
No auto cleanup is implemented; privacy retention and safe durable duplicate
tombstone policy are release gates. Keep at most 500 reservations in any
rolling 25 hours (conservative buffer beyond provider 24h), 25 per account,
10 per authenticated token session, 3-second account spacing and at most 2
global reservations/second. Real provider rate limits still need account
review. A reservation must start dispatch within 5 seconds; a failure,
non-200, timeout, cancellation, or uncertain outcome stays charged. Never
retry automatically. No clock/restore/migration proof for production yet.

Future actual activation additionally requires reviewed first-party plan
screen and quota reset behavior, key restrictions and actual canonical service
ID matched to exact designated database from Render without exposing secrets,
no other account-wide callers, log/tracing redaction and provider privacy/
retention approval, separately approved migrations and PostgreSQL race
tests, and separate activation approval. No provider keys/requests were used
while building. Typeahead is false; explicit consented Search only.

Render runtime identity source: https://render.com/docs/environment-variables (RENDER_SERVICE_ID, RENDER, IS_PULL_REQUEST, RENDER_SERVICE_TYPE). These environment indicators identify the runtime, not its database; the separately reviewed binding remains necessary.
