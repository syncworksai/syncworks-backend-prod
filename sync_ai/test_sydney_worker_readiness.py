"""Safety and isolation checks for the operator-only readiness command."""
import json
from io import StringIO
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase, override_settings

from sync_ai.assist_pilot_views import PILOT_EMAIL
from sync_ai.workday_pause import set_paused
from user_accounts.models import AuditLog, SyncAssistJob


class SydneyWorkerReadinessTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            username="readiness-founder", email=PILOT_EMAIL, password="test-password",
        )
        self.owner.email_verified = True
        self.owner.save(update_fields=["email_verified"])
        self.other = User.objects.create_user(
            username="readiness-other", email="other@example.com", password="test-password",
        )

    def snapshot(self):
        output = StringIO()
        call_command("sydney_worker_readiness", stdout=output)
        return json.loads(output.getvalue())

    def test_unconfigured_identity_fails_closed(self):
        with override_settings(FREELANCE_PILOT_USER_ID=""), patch.dict(
            "os.environ", {"FREELANCE_PILOT_USER_ID": ""}
        ):
            report = self.snapshot()
        self.assertFalse(report["founder_identity_verified"])
        self.assertIsNone(report["founder_job_counts"])
        self.assertFalse(report["execution_authorized"])
        self.assertEqual(report["jobs_executed"], 0)

    def test_pinned_identity_and_global_pending_work_reported_without_writes(self):
        job = SyncAssistJob.objects.create(owner=self.owner, goal_id=uuid4())
        SyncAssistJob.objects.create(
            owner=self.other, goal_id=uuid4(), state=SyncAssistJob.State.RETRY,
        )
        SyncAssistJob.objects.create(
            owner=self.owner, goal_id=uuid4(), state=SyncAssistJob.State.WAITING,
        )
        before = list(SyncAssistJob.objects.order_by("pk").values())
        audit_before = AuditLog.objects.count()
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)), patch(
            "sync_ai.assist_job_queue.run_batch"
        ) as execute:
            report = self.snapshot()
        execute.assert_not_called()
        self.assertTrue(report["founder_identity_verified"])
        self.assertEqual(report["founder_job_counts"]["QUEUED"], 1)
        self.assertEqual(report["founder_job_counts"]["WAITING"], 1)
        self.assertEqual(report["active_job_count"], 2)
        self.assertEqual(report["due_job_count"], 2)
        self.assertEqual(report["other_active_job_count"], 1)
        self.assertFalse(report["queue_clear"])
        self.assertFalse(report["execution_authorized"])
        self.assertNotIn(str(job.pk), json.dumps(report))
        self.assertNotIn(PILOT_EMAIL, json.dumps(report))
        self.assertEqual(before, list(SyncAssistJob.objects.order_by("pk").values()))
        self.assertEqual(audit_before, AuditLog.objects.count())

    def test_wrong_or_unverified_identity_never_exposes_founder_counts(self):
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.other.pk)):
            self.assertFalse(self.snapshot()["founder_identity_verified"])
        self.owner.email_verified = False
        self.owner.save(update_fields=["email_verified"])
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)):
            self.assertIsNone(self.snapshot()["founder_job_counts"])

    def test_pause_and_flags_are_observations_not_authorization(self):
        audit_before = AuditLog.objects.count()
        with override_settings(FREELANCE_PILOT_USER_ID=""), patch.dict(
            "os.environ", {"FREELANCE_PILOT_USER_ID": ""}
        ):
            with self.assertRaises(PermissionError):
                set_paused(self.owner, True)
        self.assertEqual(audit_before, AuditLog.objects.count())
        with override_settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)), patch.dict(
            "os.environ", {
                "SYNC_ASSIST_PREFLIGHT_ONLY": "true",
                "SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true",
                "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "true",
            }
        ):
            set_paused(self.owner, True)
            report = self.snapshot()
        self.assertTrue(report["founder_workday_paused"])
        self.assertTrue(report["preflight_only"])
        self.assertTrue(report["worker_flag_enabled"])
        self.assertTrue(report["schedule_flag_enabled"])
        self.assertTrue(report["queue_clear"])
        self.assertFalse(report["execution_authorized"])
