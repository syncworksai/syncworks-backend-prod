"""Run bounded Sync Assist jobs from an independent scheduler or worker service."""
import os
from django.core.management.base import BaseCommand, CommandError
from sync_ai.assist_job_queue import run_batch
from sync_ai.founder_access import get_verified_founder


class Command(BaseCommand):
    help = "Run queued, owner-authorized internal Sync Assist tasks; no outbound actions."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process up to --max-jobs and exit.")
        parser.add_argument("--max-jobs", type=int, default=5)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--scheduled", action="store_true", help="Attest external scheduler invocation.")

    def handle(self, *args, **options):
        limit = options["max_jobs"]
        if not 1 <= limit <= 20:
            raise CommandError("--max-jobs must be 1 to 20")
        if options["dry_run"]:
            from user_accounts.models import SyncAssistJob
            from django.utils import timezone
            count = SyncAssistJob.objects.filter(
                state__in=["QUEUED", "RETRY"], next_run_at__lte=timezone.now()
            ).count()
            self.stdout.write(f"Eligible persisted jobs: {count}. No execution occurred.")
            return
        if os.environ.get("SYNC_ASSIST_DURABLE_WORKER_ENABLED") != "true":
            raise CommandError("Durable worker is disabled; explicit deployment opt-in required.")
        if not options["once"]:
            raise CommandError("Use --once with an independently configured scheduler. This command never runs a hidden loop.")
        if options["scheduled"] and os.environ.get("SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED") != "true":
            raise CommandError("Scheduled execution requires separate explicit opt-in.")
        owner = get_verified_founder()
        if owner is None:
            raise CommandError("Verified founder identity not configured; queued jobs were not touched.")
        results = run_batch(limit=limit, owner_id=owner.pk)
        from user_accounts.models import AuditLog
        owner = get_verified_founder()
        if owner and options["scheduled"]:
            from sync_ai.assist_followup_worker import run_due_executive_correspondence_review
            run_due_executive_correspondence_review(owner)
            # Read-only SyncInbox preview requires a separate deployment switch
            # and explicit mailbox opt-in; never executes a provider move.
            if os.environ.get("SYNCINBOX_SCHEDULED_PREVIEW_ENABLED") == "true":
                from sync_ai.syncinbox_worker import run_due_previews
                previews = run_due_previews(owner)
                self.stdout.write(f"SyncInbox preview reports: {len(previews)}")

            AuditLog.objects.create(
                actor=owner, action="sync_assist.queue.worker_tick",
                metadata={"run_source": "independent_worker", "processed": len(results),
                          "states": results[:20], "external_actions": 0},
            )
        self.stdout.write(f"Processed {len(results)} job(s): {results}")
