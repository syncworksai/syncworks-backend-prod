# Management labor KPI source contract — held until verified sources exist

This draft does not wire an endpoint, dashboard, or employee tracking. It contains
only a synthetic-tested future calculation contract. Current SyncWorks fields
cannot establish active labor or quoted/billed labor hours reliably.

## Current verified source gaps
- TechnicianJobEvent stores action, technician, note, server occurred_at; some
  dispatcher actions currently record the dispatcher as technician, not assigned
  subject. There is no authoritative pause/resume/correction relationship.
- TicketOperationalProfile actual timestamps/work_seconds and estimated_duration_minutes
  are mutable schedule/work fields, not an event-reconciled labor ledger.
- InvoiceLineItem quantity and unit_label are generic; BusinessExpense LABOR
  quantity and cost do not establish hours. A price or total is never an hour.
- Exact active service leaf is available for new scoped requests. Approved
  complexity cohort key and explicit labor basis still need structured fields.

## Future required records and integrity
1. Canonical append-only labor events: job, business, assigned technician subject,
   authenticated actor, server timestamp, event/action, explicit nonworking
   reason and sequence. Start/resume→pause/finish forms active intervals.
   Dispatch→arrival travel is separate; parts-wait and other pauses separate.
   No GPS, location tracking, background surveillance, or clock inference.
2. Corrections are separately approved append-only events referencing original
   event and verified manager; original remains. Pending/unresolvable corrections
   and missing timestamps exclude job from numeric cohort until reconciled.
3. Quote labor hours must be explicit approved labor-time quantity recorded
   before work; billed labor hours explicitly recorded in final invoice, not
   generic quantity or pricing. Compare independently. Multi-worker active
   labor is verified sum of intervals, not one calendar window. No overlap for
   same employee. Missing hours remain unknown, not zero.
4. Require exact service leaf + explicitly approved complexity class, define
   completion window, deduplicate ticket, exclude imports/demo/excluded
   operation. Minimum five comparable complete jobs for median and mean;
   count valid and missing samples/corrections for management.
5. Separate business-wide quote mismatch (actual vs approved quote/bill on same
   cohort) from individual coaching. Individual review requires appropriate
   authorization, comparable verified single-worker or explicitly allocated
   labor, adequate samples and human contextual review. No automated adverse
   action, individual leaderboard or public/technician access to other workers.

The future CEO/coordinator surface must be owner or explicitly authorized
management scoped, not a technician view. It should show cohort date window,
exact service, complexity, sample count, observed median/mean, completeness,
pending/approved corrections, and quote/bill difference separately. It must not
show mutable estimates as actual labor, invoice totals as collected cash, or
incomplete records as zero. Until verified source bindings and authorization
tests pass, show "Not verified" rather than a numeric score.
