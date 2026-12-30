# Held advance-ride cancellation, change and interaction history

This is a pure planning contract/test only. No API imports it. No new table,
migration, customer record, operator decision, route, dispatch, payment, fare,
contact or notification is created. Prior named-business pilot remains off.

At owner policy setup, future cancellation configuration must be an explicit
local wall clock on the ride date, in the same reviewed IANA timezone as the
advance-day cutoff. Display both the actual effective cutoff (earliest of
configured local cutoff and requested start) and the terms before customer
confirmation; ambiguous/nonexistent DST timestamps are rejected. Freeze
the selected policy revision, local timezone, effective instant and shown
terms on the request, not merely the business's mutable current setting.
The user's explicit reviewed priority preference may be STANDARD or
TIME_SENSITIVE, never medical purpose, actual capacity, priority dispatch
or a paid upgrade. Luggage count remains optional and unverified.

The customer request timestamp at or before cutoff is the free classification,
not when an operator gets around to responding. Before acceptance, an early
withdrawal removes the record from the active queue but preserves history.
Accepted rides always require manual operator acknowledgement to cancel or
change. After cutoff, require operator review even if unaccepted. No automatic
late fee, charge, payment, dispatch or reroute. If work has already begun or
the ride is complete, no silent cancellation/changes. A separate proposed
revision never overwrites the original reviewed schedule; validate new
date/time, exact provider, current eligibility and both ZIPs/cutoff, then
require customer's explicit review and accepted-ride operator acknowledgement.
Actual late terms, any discretionary fee policy and consumer disclosures
need independent review; this design cannot authorize fee collection.

A future real adapter needs dedicated immutable lifecycle event rows,
server-generated UTC timestamp, exact ride/business and actor role/identity,
prior/new state, reviewed policy revision, separate requested change/cancel
and owner decision IDs, no freeform sensitive purpose or customer identifier
in public/shared data. Current three-state held AdvanceRideRequest and generic
AuditLog do not implement these semantics. New held schema would need explicit
approval/rebase, row locks across request and policy, idempotent duplicate
request and operator decision tests (accept vs cancel vs change), historical
projection to rider and exact owner only, pending/active/terminal queue
filtering, correction/retention and account deletion review. No activation
until these and prior held #435 ZIP territory reconciliation and migration
numbering conflict with #440 are resolved. The pure functions have no
authorization authority and must not be wired to routes by themselves.

Incident/interaction notes: current BusinessCustomer.notes/access_notes is an
editable business-level CRM field, not exact ticket history and not suitable
for least-privilege safety incidents. TicketOperationalProfile.internal_note
is mutable and has no per-entry author or correction history. TicketMessage
is participant-visible, not private. A future dedicated business-private
incident record must require exact completed ticket (or verified completed
ride once supported), business owner or explicitly granted coordinator,
reporter/participant evidence, factual category (phone interaction, driver/
technician incident, access denied), bounded observation, timestamps,
coordinator review and correction history. Do not collect recording content,
medical/other sensitive purpose, speculation, protected attributes or
customer scoring. No cross-business sharing, public labels, blacklist,
automated exclusion/acceptance, or financial consequence. Manual pre-work
decline is a separate held lifecycle gate (#413), never an automatic action
derived from note history. Smart routing remains manual reviewed
recommendations using verified travel and capacity evidence; no changes
to live dispatch/tracker or booking.
