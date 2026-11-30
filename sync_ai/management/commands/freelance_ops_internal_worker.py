"""Produce bounded, zero-cost internal preparation checklists for founder requests.

This worker never logs in to Upwork, contacts clients, generates AI content,
creates provider applications, spends Connects, or represents a client hire.
"""
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from user_accounts.models import AuditLog
from sync_ai.freelance_draft_queue import CREATED, PREPARED, _records
from django.contrib.auth import get_user_model


def preparation_checklist(title):
    title = title.lower()
    steps = [
        "Re-open the job posting and confirm it remains available",
        "Verify client payment method, scope, required skills and application cost",
    ]
    if "phone" in title or "call" in title:
        steps.append("Confirm a real human can make the requested calls; AI may draft scripts only")
    elif "etsy" in title or "store" in title:
        steps.append("Confirm product count, storefront access permissions and manual review duties")
    elif "research" in title:
        steps.append("Identify verifiable primary sources and expected research deliverable")
    else:
        steps.append("Break the client request into verifiable deliverables and human-required steps")
    steps.extend([
        "Prepare an individualized proposal draft after verifying client and job details",
        "Present exact bid, fees and Connects for separate founder approval before any submission",
    ])
    return steps


def run_batch(limit=3):
    if not 1 <= limit <= 3:
        raise ValueError("limit must be from 1 to 3")
    processed = 0
    User = get_user_model()
    # Explicitly restrict to the founder identity pinned by FREELANCE_PILOT_USER_ID.
    from django.conf import settings
    target = str(getattr(settings, "FREELANCE_PILOT_USER_ID", "") or os.getenv("FREELANCE_PILOT_USER_ID", "")).strip()
    if not target:
        return 0
    with transaction.atomic():
        user = User.objects.select_for_update().filter(pk=target, email_verified=True).first()
        if not user or (user.email or "").strip().lower() != "jacoblord7@outlook.com":
            return 0
        records = _records(user)
        for item in reversed(records):
            if processed >= limit:
                break
            if item["status"] != "DRAFT_REQUESTED":
                continue
            # Checklist text never contains client files or private message bodies.
            AuditLog.objects.create(
                actor=user, action=PREPARED,
                metadata={"request_id":item["id"], "checklist":preparation_checklist(item["title"]),
                          "generator":"DETERMINISTIC_INTERNAL", "external_actions":0, "model_calls":0},
            )
            processed += 1
    return processed


class Command(BaseCommand):
    help = "Process private internal freelance checklists at zero model cost."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true")
        parser.add_argument("--max-jobs", type=int, default=3)
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, **options):
        count = options["max_jobs"]
        if not 1 <= count <= 3:
            raise CommandError("max-jobs must be 1–3")
        if options["dry_run"]:
            self.stdout.write("Dry run. No external actions or checklist writes.")
            return
        if not options["once"] or os.getenv("FREELANCE_OPS_INTERNAL_WORKER_ENABLED") != "true":
            raise CommandError("Explicit --once and FREELANCE_OPS_INTERNAL_WORKER_ENABLED=true required")
        result = run_batch(count)
        self.stdout.write(f"Internal preparation checklists created: {result}. External actions: 0.")
