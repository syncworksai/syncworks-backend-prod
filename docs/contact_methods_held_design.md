# Held selected-contact intake and accepted-participant projection

Pure validation/projection only; no route imports, no model/schema, no
storage/mutation or messages. No actual email/SMS/phone verification.

Actual current source 932e552a:
* ServiceRequestCreateSerializer validates legacy preference call/text/either/
  email; only email branch checks an email and rejects phone. Legacy either
  means call or text, not email+phone. Frontend always includes customer_email
  even for phone-only preferences, and TicketDetail can fall back to account/
  requester/created_by contacts regardless of explicit reviewed preference.
* TicketSerializer preclaim Marketplace projection is redacted. After
  acceptance its service_request field is a primary key, not nested intake or
  description; ServiceRequestViewSet only returns the current user's own
  records. Business TicketDetail currently parses a nested/top-level
  description that this response does not include. Avoid broadening the
  private ServiceRequest endpoint or returning the entire raw intake.
* The customer-facing invoice portal and any separately authorized invoicing
  notification are different business purposes, not blanket contact consent.

Future nested v2 envelope version syncworks_contact_methods_v2 uses distinct
email/call/text methods and literal explicit share_selected_contacts. Provide
the selected contact_email and/or contact_phone only; reject unused,
missing or arbitrary fields. International explicit E.164 phone format,
valid email syntax, no inference, no account fallback, no ownership claim.
A phone number may be selected for call, text, or both, while email+phone is
a true independent multi-method choice. No auto email/SMS, dispatch or PHI.

Future server-side projection must use exact authenticated customer vs current
assigned business and verified acceptance. Establish actual user ID, customer
visibility, explicit active business ID, current assigned business ID,
accepted timestamp and role/capability from trusted DB/session context.
Only owner/explicitly authorized assigned participant may view selected
contacts; no unassigned eligible providers, unrelated employees/businesses,
broad admin role, stale scope or hidden internal placeholder. Return the
validated selected methods/fields alone, no raw intake, account profile
fallback, location, medical reason, unrelated conversation or provider data.
Projection helper accepts trusted evidence for future integration, not client
boolean assertions. Role/tenant/assignment tests and immutable review/receipt
idempotency are required before adding a live serializer route. Existing v1
legacy behavior stays unchanged today; do not infer v2 consent from v1,
especially either. Manual review instead of automatic fallback.
