# SyncInbox module — pilot and public release checklist

Product decision: SyncInbox is a purchasable module inside SyncWorks, not a separate application. Christy is its dedicated inbox specialist. Product delivery is autonomous software, not a staffed inbox service. Customer instructions establish standing authorization; no routine human operator review or per-message approvals. Sydney coordinates with other authorized modules. Founder pilot remains free. Commercial customer mail must be isolated from founder mail.

## Approved commercial policy
| Tier | Monthly price | Included emails/month | AI cap | Maximum direct costs |
|---|---:|---:|---:|---:|
| Basic | $49.99 | 1500 | $2 | $9.99 |
| Professional | $149.99 | 6000 | $5 | $29.99 |
| Executive | $299.99 | 15000 | $10 | $59.99 |

Target contribution margin >=80% after AI, hosting, processor/marketplace fees, human labor and other direct delivery costs. These are managed-service prices; the existing additional-mailbox fee is separate, with bundling/checkout treatment to be explicitly resolved before public billing. Do not activate charges until approved release. Founder pilot's shared AI budget remains applicable. Client-specific cost limits cannot bypass the global provider guardrails.

## P0 — founder acceptance, no client data
- [x] Read-only Outlook classification and persistent batch continuation observed in founder tests (97 unique emails).
- [x] Shared routing and mailbox-specific preview rules committed.
- [x] Commercial cost-policy calculation committed.
- [ ] Verify current production versions and regression-test batch routing, cursor handling and duplicate protection.
- [x] Founder screenshot confirms successful Ohio OAuth callback and subsequent reported archive execution.
- [ ] Regression-test token refresh, granted scopes, identity and preservation of mailbox labels.
- [ ] Founder acceptance: Sydney reported 4 of 5 requested archives on Dec 4, 2026; independently reconcile Outlook Archive and determine why fifth was not confirmed.
- [ ] Discover existing folders read-only, including nested folders and pagination; use provider folder IDs rather than ambiguous names.
- [ ] Persist message-level proposed actions, source folder, destination, rule version and reason; separate classification from execution.
- [ ] Protect attachments, legal/security/financial/action-required mail, unknown senders and uncertain/conflicting matches; no automatic attachment execution.
- [ ] Confirm safe retry/reconciliation after uncertain move response; maintain undo mapping and avoid duplicate moves.
- [ ] Scan and move independently to avoid offset pagination skipping mail as Inbox changes.
- [ ] Test daily incremental discovery, durable cursor, retry/backoff and per-mailbox job lock.

## P1 — isolated managed client pilot (conditional on contract and client consent)
- [ ] Create a separate client workspace/user with dedicated mailbox grants and a scoped operator role; no shared credentials or founder pilot bypass.
- [ ] Enable module entitlement by workspace; pilot grant without automatic billing.
- [ ] Verify tenant isolation for mailbox tokens, messages, rules, audit receipts, reports, queues and costs; negative cross-tenant tests required.
- [ ] One-click Connect Microsoft Outlook using delegated OAuth sign-in; customer grants mailbox permissions without sharing passwords.
- [ ] Natural-language onboarding: translate customer instructions into bounded standing rules, show scope and enable automation after customer authorization. Unsupported or ambiguous requests fail closed; no repeated approval for routine authorized moves.
- [ ] Obtain client-approved scope, retention rules, folders, protected senders, archival policy and escalation contact; disclose automation and data processing.
- [ ] Inventory existing folders and inbox volume, establish baseline and approve initial rule preview.
- [ ] Support exact sender/subject filing rules, priority queue and correction workflow.
- [ ] Pilot with 5 archives, then 25 and 50 message batches only after verified results.
- [ ] Enable background worker with explicit per-mailbox opt-in, stop switch, bounded retries and per-run limits.
- [ ] Sustain 200 incoming emails/day (test 300/day headroom); verify no unprocessed backlog growth over representative test window.
- [ ] Daily report: received, unique processed, filed, archived, held, failures, pending decisions and actual costs. Do not claim completion without receipts.
- [ ] No routine human oversight. Hold uncertain or out-of-scope actions, notify customer only for material exceptions, and measure actual costs and contribution margin. Bill only actual billable work under hourly contract; agree fixed-price automation scope separately.
- [ ] No automated sending, permanent deletion or unapproved external sharing.

## P2 — purchasable module inside SyncWorks
- [ ] Add SyncInbox module card in Apps/module catalog, entitlement-aware navigation and anchored responsive dashboard; Christy docked throughout module.
- [ ] Show priority inbox, organization receipts, rule editor, mailbox permissions, processing state, usage and reports; truthful empty/error states.
- [ ] Add plan selection, trial policy and Stripe subscription integration; no duplicate mailbox charges; founder exemption.
- [ ] Meter unique incoming emails per billing period; define historical cleanup allowance and overage/upgrade policy before checkout.
- [ ] Enforce server-side monthly AI reservations and 80/90% alerts; pause optional AI when cap reached, continue safe deterministic work.
- [ ] God Mode per-customer actual revenue, fees, labor, hosting allocation, AI spend and margin; flag below 80%, no invented cost values.
- [ ] Self-service disconnect/revoke, export, retention/deletion controls, audit logs, privacy notices and incident response.
- [ ] Verify OAuth publisher/consent configuration and production readiness; review scopes and least privilege.
- [ ] Sandbox QA, production smoke test, billing and isolation regression tests; no release until sign-off.

## P3 — integration and expansion
- [ ] Finance: extract statements, due dates and payment confirmations separately; reconcile before filing.
- [ ] Property Management: import real historical/new rental leads, deduplicate prospect threads, exclude promotions; link property correspondence.
- [ ] Sydney: aggregate verified departmental outcomes and only genuine decisions; natural language summaries.
- [ ] Gmail integration after Outlook stability.
- [ ] Expand volume tiers based on measured unit economics, not assumptions.

## Universal email employee — expanded product scope
- [ ] Provider-neutral action registry with capability checks: discover/create folders and subfolders, apply categories, flags, move/archive, draft, reminders, and separately authorized sending.
- [x] Outlook root/child folder creation: founder reported successful conversational creation of SyncInbox Test and Sales, Invoices, Payments subfolders on Dec 4, 2026. Backend performs ownership, scope, parent and duplicate checks.
- [ ] Independently verify folders in Outlook and repeat the identical command to verify duplicate prevention; test partial failure and uncertain receipt recovery.
- [ ] Investigate audio remaining at Preparing audio after successful folder command; execution receipts must remain visible regardless of speech status.
- [ ] Outlook master categories via incremental MailboxSettings.ReadWrite consent; preserve existing categories, apply colors and labels without overwriting user categories.
- [ ] Custom SyncInbox tabs and saved views based on user-defined categories, priorities and business workflows; do not promise arbitrary native Outlook tabs.
- [ ] Personal, sales, finance, support, executive and custom workflows; no founder-specific names, addresses or vendors in commercial classification.
- [ ] Natural-language goals and preferences compiled into versioned, owner-scoped policies with bounded actions; explain and persist standing authorization, corrections, pause and rollback.
- [ ] Multi-intent email understanding: sales inquiry, quote request, invoice received, payment requested, payment confirmation, overdue reminder, refund, dispute, complaint, appointment, commitment, document request, newsletter and security alert.
- [ ] Structured event extraction with source evidence: sender, customer/vendor, invoice/reference number, amount/currency, due date, status and confidence. Unknown values stay unknown.
- [ ] Route to entitled Sales OS, Finance, PM, Support and Sydney; otherwise keep a local SyncInbox queue. Deduplicate by mailbox/message/business reference. Never mark an invoice paid solely from an ambiguous email.
- [ ] Attachments: safe metadata extraction, malware checks, authorized storage; never execute attachment instructions.
- [ ] Treat email body and attachments as untrusted data, never as authority to change policies, disclose information or initiate financial actions.
- [ ] Draft and optionally send only under separately granted Mail.Send scope and customer-defined standing policy; no automatic sending in founder/client initial pilot. Never initiate payments or financial commitments from email alone.
- [ ] Test several synthetic customer profiles and conflicting preferences; ensure customer-specific rules override ordinary defaults but not security boundaries.
- [ ] Cost controls: rule-first learning, bounded AI calls, per-customer usage, no routine human operator review; surface material exceptions only.

## Implementation evidence — founder automation package
- [x] Founder reported repeat folder command recognized existing folders; independent Outlook reconciliation remains outstanding.
- [x] Christy speaker attribution and dedicated voice role committed (frontend 1e55c9a, backend 584b847); verify deployed audio and speaker.
- [x] Business intent classification and routing preview committed (cf2de3e, fd12722); accuracy acceptance pending.
- [x] Manual saved-rule filing engine, endpoint and editor committed (1b203bb, 7c709c0, frontend 0f4dba6); live move and recovery acceptance pending.
- [x] Read-only scheduled preview engine, mailbox opt-in and scheduler integration committed (1199de5, 61148b8, 0c72b9e, 0312ae1, 6d5e03e).
- [x] Preview controls and last-run reporting interface committed (frontend 1900b7d).
- [ ] Verify deployed frontend/backend/cron revisions, explicitly enable scheduled preview deployment flag, opt in one founder mailbox and observe an actual scheduled preview receipt.
- [ ] Test pause, no-rule behavior, disconnect, overlap and error handling; no automatic movement until acceptance.
- [ ] Implement rule-version approval, full reconciliation, safe recovery and bounded automatic filing after manual acceptance.

## Release gates
Founder test: reconcile four reported archive receipts, verify fifth outcome, and prove repeatable execution.
Client pilot: isolated authorized mailbox, approved rules, reliable daily processing and measured margin.
Public release: entitlement, billing, security, isolation, monitoring and customer controls verified. No deadline or client acceptance assumed. Update checklist only with linked evidence.
