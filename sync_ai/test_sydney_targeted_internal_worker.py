"""Exercise the targeted pilot command with synthetic owner records only."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from sync_ai.assist_pilot_views import PILOT_EMAIL
from sync_ai.workday_pause import set_paused
from user_accounts.models import AuditLog, SyncAssistJob

BASE = "/api/v1/sync-ai/assist/pilot/workday/"


class TargetedWorkerTests(APITestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="targeted-pilot", email=PILOT_EMAIL, password="test-password",
        )
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        self.enterContext(self.settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)))
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(
            "/api/v1/sync-ai/assist/pilot/growth/prospects/",
            {"company": "Synthetic Mechanical", "niche": "home_services",
             "website": "https://example.org", "channel": "EMAIL"}, format="json",
        ).status_code, 201)

    def make_job(self):
        goal = self.client.post(BASE, {
            "goal": "Synthetic internal research test",
            "steps": [{"role": "RESEARCH_ANALYST", "task": "Review owner-entered prospects"}],
            "source_mode": "INTERNAL_ONLY",
        }, format="json")
        self.assertEqual(goal.status_code, 201)
        goal_id = goal.data["created_goal_id"]
        self.assertEqual(self.client.post(BASE + "jobs/", {
            "goal_id": goal_id, "allow_background_internal": True,
        }, format="json").status_code, 201)
        return SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)

    def run_target(self, job, approved=None, enabled="true", founder_id=None, scheduled=False, **flags):
        env = {
            "SYDNEY_TARGETED_INTERNAL_WORKER_ENABLED": enabled,
            "SYDNEY_TARGETED_INTERNAL_JOB_ID": str(approved or job.pk),
            "SYNC_ASSIST_PREFLIGHT_ONLY": "false",
            "SYNC_ASSIST_DURABLE_WORKER_ENABLED": "false",
            "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "false",
            **flags,
        }
        with override_settings(FREELANCE_PILOT_USER_ID=str(founder_id or self.owner.pk)), patch.dict(
            "os.environ", env
        ):
            output = StringIO()
            args = ["--job-id", str(job.pk)]
            if scheduled:
                args.append("--scheduled")
            call_command("sydney_targeted_internal_worker", *args, stdout=output)
            return output.getvalue()

    def test_exact_target_receipt_and_no_duplicate_or_other_job(self):
        older = self.make_job()
        SyncAssistJob.objects.filter(pk=older.pk).update(created_at=timezone.now()-timedelta(days=1))
        target = self.make_job()
        self.run_target(target)
        target.refresh_from_db()
        older.refresh_from_db()
        self.assertEqual(target.state, "WAITING")
        self.assertIsNotNone(target.last_receipt_id)
        self.assertEqual(older.state, "QUEUED")
        self.assertIsNone(older.last_receipt_id)
        receipts = AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt")
        self.assertEqual(receipts.count(), 1)
        self.assertEqual(receipts.first().metadata["goal_id"], str(target.goal_id))
        self.assertEqual(AuditLog.objects.filter(actor=self.owner,
            action="sync_assist.queue.targeted_pilot_receipt").count(), 1)
        with self.assertRaises(CommandError):
            self.run_target(target)
        self.assertEqual(receipts.count(), 1)

    def test_disabled_mismatched_or_general_worker_flags_refuse(self):
        job = self.make_job()
        for kwargs in [
            {"enabled": "false"}, {"approved": uuid4()},
            {"SYNC_ASSIST_PREFLIGHT_ONLY": "true"},
            {"SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true"},
            {"SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "true"},
        ]:
            with self.assertRaises(CommandError):
                self.run_target(job, **kwargs)
        job.refresh_from_db()
        self.assertEqual(job.state, "QUEUED")
        self.assertIsNone(job.last_receipt_id)

    def test_wrong_identity_and_stale_job_refuse(self):
        job = self.make_job()
        other = get_user_model().objects.create_user(
            username="targeted-other", email="other@example.com", password="test-password",
        )
        with self.assertRaises(CommandError):
            self.run_target(job, founder_id=other.pk)
        SyncAssistJob.objects.filter(pk=job.pk).update(created_at=timezone.now()-timedelta(hours=2))
        with self.assertRaises(CommandError):
            self.run_target(job)
        job.refresh_from_db()
        self.assertEqual(job.state, "QUEUED")

    def test_pause_and_cancel_refuse(self):
        job = self.make_job()
        set_paused(self.owner, True)
        with self.assertRaises(CommandError):
            self.run_target(job)
        set_paused(self.owner, False)
        SyncAssistJob.objects.filter(pk=job.pk).update(state="CANCELLED")
        with self.assertRaises(CommandError):
            self.run_target(job)
        self.assertFalse(AuditLog.objects.filter(actor=self.owner,
            action="sync_assist.workday.worker_receipt").exists())

    def test_missing_receipt_rolls_back_claim(self):
        job = self.make_job()
        with patch("user_accounts.management.commands.sydney_targeted_internal_worker.run_claimed",
                   return_value="WAITING"):
            with self.assertRaises(CommandError):
                self.run_target(job)
        job.refresh_from_db()
        self.assertEqual(job.state, "QUEUED")
        self.assertIsNone(job.lease_token)

    def test_repeated_scheduled_tick_is_a_receipt_backed_noop(self):
        job = self.make_job()
        self.run_target(job, scheduled=True)
        message = self.run_target(job, scheduled=True)
        self.assertIn("no jobs executed this tick", message)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner,
            action="sync_assist.workday.worker_receipt").count(), 1)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner,
            action="sync_assist.queue.targeted_pilot_receipt").count(), 1)
        AuditLog.objects.filter(actor=self.owner,
            action="sync_assist.queue.targeted_pilot_receipt").delete()
        with self.assertRaises(CommandError):
            self.run_target(job, scheduled=True)

    def test_verified_scheduled_status_is_distinct_from_general_scheduler(self):
        job = self.make_job()
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)):
            before = self.client.get(BASE + "jobs/").data
            self.assertEqual(before["targeted_pilot"]["status"], "not_verified")
            self.run_target(job, scheduled=True)
            after = self.client.get(BASE + "jobs/").data
            self.assertEqual(after["targeted_pilot"]["status"], "scheduled_receipt_verified")
            self.assertEqual(after["targeted_pilot"]["job_state"], "WAITING")
            self.assertFalse(after["worker_deployed"])
            self.assertFalse(after["scheduling_enabled"])
            AuditLog.objects.filter(actor=self.owner,
                action="sync_assist.workday.worker_receipt").delete()
            self.assertEqual(self.client.get(BASE + "jobs/").data["targeted_pilot"]["status"], "not_verified")

    def test_manual_receipt_is_not_scheduled_and_status_is_pinned(self):
        job = self.make_job()
        self.run_target(job)
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)):
            self.assertEqual(self.client.get(BASE + "jobs/").data["targeted_pilot"]["status"],
                             "manual_receipt_verified")
        with override_settings(FREELANCE_PILOT_USER_ID="invalid"):
            self.assertEqual(self.client.get(BASE + "jobs/").status_code, 403)

    def test_assignment_endpoints_fail_closed_without_pinned_founder(self):
        job = self.make_job()
        with override_settings(FREELANCE_PILOT_USER_ID="invalid"):
            self.assertEqual(self.client.get(BASE + "jobs/").status_code, 403)
            self.assertEqual(self.client.post(BASE + "jobs/", {"goal_id": str(job.goal_id), "allow_background_internal": True}, format="json").status_code, 403)
        job.refresh_from_db()
        self.assertEqual(job.state, "QUEUED")
        self.assertIsNone(job.last_receipt_id)
