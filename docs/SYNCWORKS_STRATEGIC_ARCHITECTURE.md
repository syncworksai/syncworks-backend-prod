# SyncWorks strategic architecture and launch sprint

Approved direction: give people back their time through Sydney-managed, permissioned execution. Extend the existing platform; do not create competing apps, identity stores, queues, billing ledgers or integrations. December 4–13, 2026 accelerated implementation; January 1, 2027 target public launch, subject to evidence-based go/no-go.

## Architecture ownership and reuse
| Capability | Existing source foundation | Launch acceptance |
|---|---|---|
| SyncGuard | user_accounts permissions/AuditLog, feature_entitlements, assist_pilot_budget, assist_budget_policy, production_readiness_views | default-deny action scopes, tenant isolation, revocation, approvals, atomic cost reservation, evidence, stop controls |
| SyncEngine | SyncAssistJob, assist_job_queue, assist_workday_execution, assist_delegation_views, management commands | durable authorized worker execution with leases, retry, cancellation, receipts, independent heartbeat, recovery |
| SyncMemory | assistant_daily_state, assist_work_history, forge_memory_views | scoped consent, provenance, retention, correction/deletion; never share private Forge content by default |
| SyncConnect | assistant_connection_views, assist_outlook_views, assist_internal_connections, personal_calendar | verified account linkage, scoped OAuth, token renewal/revocation, no secret exposure |
| SyncNetwork | tickets, marketplace, platform_social, business directory, Concierge demand | consented leads, eligible direct/marketplace routing, claim ownership, upgrade preserves identity and records |
| SyncGoals | personal_calendar, balanced_planner, scheduling_preferences, task_planning_views, Projects/Tasks | protected commitments, explicit flexibility, persistent priorities, authorized schedule changes with audit |
| SyncImpact | assist_work_history, queue receipts, audit events, demand analytics | verified outcomes and costs; estimated vs observed time distinguished; no invented savings |
| SyncVoice | voice.py, voice_views, role voice adapters | device-compatible audio, provider budget, meaningful errors and manual fallback |
| SyncBrowser | assist_public_search, existing connector interfaces and queue | no generic browser authority at launch; bounded approved destinations/actions, no arbitrary navigation or credential access; receipts, injection defense, approval at consequential boundary |
| SyncBuilder | workflow_intake, action_drafts, existing Git/CI and sandbox | versioned workflow definitions, validation, review and rollback; no agent self-modification of production/security policy |

These names describe shared architectural capabilities, not evidence that all are implemented. Existing modules and customer routes remain intact. Sydney owns cross-module delegation and reporting; specialists retain role-scoped tools. Existing owner-only Forge, Piper/Upwork and private trading access remain restricted. Future Muse/external AI integration uses versioned adapters, tenant-scoped capability contracts, scoped consent and revocation; no dependency on these integrations for launch.

## Execution contract
Discover -> prioritize -> authorize (server-side identity, tenant, tool, target, scope, risk, budget) -> durable enqueue -> claim -> execute -> verify receipt -> report outcome -> reconcile usage. Existing queue must be extended, not duplicated. Only explicitly preauthorized low-risk internal actions may execute unattended. External sends, purchases, sensitive data sharing, irreversible actions, fixed appointments, permissions, paid operations and releases require applicable approval and verified tool authority. Unknown capabilities fail closed; no model-generated authorization. Idempotency and approval payload binding at execution boundary, recheck revocation on claim and before side effects, no blind retry of ambiguous external results. Report blocked/failed/uncertain separately from verified. No fake employee activity or time savings.

## Commercial policy
Latest founder instruction (Dec 3, 2026): Leads Only $29.99/month; Full Business OS $19.99/month plus 1% per eligible transaction, minimum $0.50 and maximum $20 per transaction. The lower full-business subscription is intentional to incentivize upgrades and transaction volume. Preserve business identity, records, permissions and lead pool on upgrade. The proposed $2 flat platform fee is withdrawn; percentage-based pricing controls. Processor charges remain separate under existing approved payer choices, subject to provider/legal restrictions. Use integer cents, explicit rounding, idempotent settlement/refund reconciliation and versioned prospective fee policies; no duplicate fees or retroactive charges. Prior 1% business cash and settled group policies remain recorded; confirm whether the new floor/cap applies to cash, group and PM transactions, and treatment of partial refunds, before activating billing. Existing subscriptions, free personal access, founder complimentary entitlements and cost caps remain. No automatic new charges. Measure direct costs against approved 80% margin target; optional $5 top-up limited to current billing period, no unapproved overage.

## Ten-day implementation plan (targets, not completion claims)
| Date | Focus | Exit evidence |
|---|---|---|
| Dec 4 | SyncGuard + mobile P0 | current repo/deploy inventory, privacy and auth regression, dock/overlays/tasks fixes, incident/stop controls |
| Dec 5 | SyncEngine | reuse durable job queue, approval/receipt/retry tests, verified unattended internal workflow and cron evidence |
| Dec 6 | SyncMemory + SyncConnect | consented scoped context, account isolation, one verified mailbox/calendar connector, revocation/error recovery |
| Dec 7 | SyncGoals | task and calendar integrity, idempotent flexible scheduling, protect appointments, authenticated mobile acceptance |
| Dec 8 | SyncNetwork | consented service intake, leads routing/claim/upgrade, business ticket lifecycle, no contact leaks |
| Dec 9 | Business automation | authorized technician assignment/routing and status workflow, PM and existing business data preserved |
| Dec 10 | Commercial controls | fee/pricing policy version, Stripe test-mode reconciliation, durable metering/caps; no live charging absent gates |
| Dec 11 | SyncImpact + SyncVoice | verified receipts and measured outcomes, budgeted voice and failure handling, God Mode evidence |
| Dec 12 | SyncBrowser + SyncBuilder | bounded adapter/workflow validation, sandbox isolation, threat tests; disable incomplete capabilities |
| Dec 13 | Release candidate | cross-role mobile/web smoke, security, backups/restore, migration/rollback, operational and support runbook, prioritized defects |

Dec 14–31: stabilization, pilot acceptance, regression and launch review; Jan 1 public launch target only if critical gates pass. Ship verified minimum scope and hide/disable incomplete capabilities rather than misrepresent readiness. Keep production and sandbox separate; sandbox uses synthetic/test data and test credentials, no production writes; confirm actual infrastructure isolation before claiming it. No unapproved infrastructure expenses. SOC 2 control evidence now, independent attestation later; no claim of certification.

## Evidence and metrics
Track verified executions, failed/blocked/uncertain outcomes, receipt references, elapsed time, user-confirmed baseline where available, estimated time savings clearly labeled, approval latency, duplicate prevention, provider costs and privacy incidents. Count distinct operations, not attempts or generated drafts. Use existing God Mode readiness and audit models. Launch gates: authenticated tenant isolation, safe execution/stop and spending enforcement, billing reconciliation, backed-up/restorable data, mobile usability, operational monitoring, release/rollback, honest feature availability. Master checklist is frontend UI_CHECKLIST.md; source/CI/merge/deploy/runtime evidence distinct.

## Employee presentation policy — founder approved
Preserve existing named employees, avatars, voices, stable role IDs, dispatch assignments and permissions. Display name plus one concise branded job title; no duplicated conventional job description alongside the title. Sydney remains Chief of Staff; Christy SyncInbox, Naomi SyncMarketing, Olivia SyncSales, Rebecca SyncSupport, Sarah SyncProperty, Yasmine and Sophia SyncResearch, Piper SyncFreelance, Charlotte SyncMarkets where acting as market analyst, Axe SyncTrading. Existing source roles remain authoritative: Whitney accounting/finance displays SyncFinance; Kylee quality assurance displays SyncQuality. Finance-manager catalog roles use SyncFinance; do not silently reassign Charlotte or Whitney or alter voices. Strategic capability names are shared infrastructure, never replacement employee identities. Remaining UI surfaces must adopt display-only titles without changing authorization or exposing founder-only tools. No separate employee store.
