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
