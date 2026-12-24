from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from user_accounts.models import SyncAssistJob

BASE = "/api/v1/sync-ai/assist/pilot/workday/"


@override_settings(REST_FRAMEWORK={
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
})
class DurableWorkdayTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="queue-pilot", email="jacoblord7@outlook.com", password="test12345", email_verified=True)
        self.enterContext(self.settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)))
        self.other = User.objects.create_user(username="queue-outside", email="outside@example.com", password="test12345")
        self.client.force_authenticate(self.owner)

    def make_goal(self, mode="INTERNAL_ONLY"):
        payload = {
            "goal": "Prepare a documented prospect briefing",
            "steps": [{"role": "RESEARCH_ANALYST", "task": "Compile owner-entered business records"}],
            "source_mode": mode,
        }
        if mode == "PUBLIC_SEARCH":
            payload.update(public_search_query="plumbers Birmingham Alabama", allow_external_search=True)
        response = self.client.post(BASE, payload, format="json")
        self.assertEqual(response.status_code, 201)
        return response.data["created_goal_id"]

    def enroll(self, goal_id):
        return self.client.post(BASE + "jobs/", {
            "goal_id": goal_id, "allow_background_internal": True,
        }, format="json")

    def test_requires_explicit_consent_and_internal_sources(self):
        goal_id = self.make_goal()
        no_consent = self.client.post(BASE + "jobs/", {"goal_id": goal_id}, format="json")
        self.assertEqual(no_consent.status_code, 400)
        enrolled = self.enroll(goal_id)
        self.assertEqual(enrolled.status_code, 201)
        self.assertEqual(enrolled.data["job"]["state"], "QUEUED")
        self.assertEqual(self.enroll(goal_id).status_code, 200)
        self.assertEqual(SyncAssistJob.objects.filter(owner=self.owner).count(), 1)
        external = self.make_goal("PUBLIC_SEARCH")
        self.assertEqual(self.enroll(external).status_code, 400)

    def test_worker_runs_unattended_internal_step_with_receipt(self):
        from sync_ai.assist_job_queue import run_batch
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.enroll(goal_id)
        results = run_batch(limit=1)
        self.assertEqual(results, ["WAITING"])
        job = SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)
        self.assertEqual(job.state, SyncAssistJob.State.WAITING)
        self.assertIsNotNone(job.last_receipt_id)
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").count(), 1)
        self.assertEqual(run_batch(limit=1), [])

    def test_cancel_and_cross_account_isolation(self):
        goal_id = self.make_goal()
        self.enroll(goal_id)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(BASE + "jobs/").status_code, 403)
        self.assertEqual(self.client.post(BASE + "jobs/" + goal_id + "/cancel/").status_code, 403)
        self.client.force_authenticate(self.owner)
        response = self.client.post(BASE + "jobs/" + goal_id + "/cancel/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["job"]["state"], "CANCELLED")
        from sync_ai.assist_job_queue import run_batch
        self.assertEqual(run_batch(limit=1), [])
        self.assertEqual(self.enroll(goal_id).status_code, 409)

    def test_worker_command_requires_explicit_enablement(self):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command, CommandError
        self.enroll(self.make_goal())
        out = StringIO()
        call_command("sync_assist_queue_worker", "--dry-run", stdout=out)
        self.assertIn("Eligible persisted jobs: 1", out.getvalue())
        with patch.dict("os.environ", {"SYNC_ASSIST_DURABLE_WORKER_ENABLED": "false"}):
            with self.assertRaises(CommandError):
                call_command("sync_assist_queue_worker", "--once", stdout=StringIO())

    def test_owner_attestation_finishes_persisted_job(self):
        from sync_ai.assist_job_queue import run_batch
        prospect = self.client.post("/api/v1/sync-ai/assist/pilot/growth/prospects/", {
            "company": "Sample Mechanical", "niche": "home_services",
            "website": "https://example.org", "channel": "EMAIL",
        }, format="json")
        self.assertEqual(prospect.status_code, 201)
        goal_id = self.make_goal()
        self.enroll(goal_id)
        self.assertEqual(run_batch(limit=1), ["WAITING"])
        goal = next(g for g in self.client.get(BASE).data["goals"] if g["id"] == goal_id)
        step = goal["steps"][0]
        self.assertEqual(step["worker_receipt"]["status"], "AWAITING_APPROVAL")
        confirmed = self.client.post(BASE + goal_id + "/steps/" + step["id"] + "/", {
            "status": "COMPLETED",
            "owner_attested": True,
            "evidence": "I reviewed the prospect source and the report output.",
        }, format="json")
        self.assertEqual(confirmed.status_code, 200)
        job = SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)
        self.assertEqual(job.state, SyncAssistJob.State.SUCCEEDED)
        self.assertEqual(run_batch(limit=1), [])

    def test_exclusive_claim_and_retry_state(self):
        from sync_ai.assist_job_queue import claim_one, run_claimed
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        self.assertIsNotNone(claimed)
        self.assertIsNone(claim_one())
        self.assertEqual(run_claimed(*claimed), "WAITING")
        self.assertEqual(SyncAssistJob.objects.get(goal_id=goal_id).state, "WAITING")

    def test_worker_health_requires_recorded_runs(self):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        self.assertEqual(self.client.get(BASE + "jobs/").data["worker_status"], "not_verified")
        with patch.dict("os.environ", {"SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true",
                         "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "true"}):
            call_command("sync_assist_queue_worker", "--once", stdout=StringIO())
            self.assertEqual(self.client.get(BASE + "jobs/").data["worker_status"], "not_verified")
            call_command("sync_assist_queue_worker", "--once", "--scheduled", stdout=StringIO())
            call_command("sync_assist_queue_worker", "--once", "--scheduled", stdout=StringIO())
        status = self.client.get(BASE + "jobs/").data
        self.assertTrue(status["worker_deployed"])
        self.assertEqual(status["worker_status"], "recent_runs_observed")
        self.assertIsNotNone(status["last_worker_run"])

    def test_scheduled_command_processes_one_real_job_and_emits_receipt(self):
        """Exercise the management-command entrypoint, not just the helper."""
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.assertEqual(self.enroll(goal_id).status_code, 201)

        flags = {
            "SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true",
            "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "true",
        }
        with patch.dict("os.environ", flags):
            output = StringIO()
            call_command("sync_assist_queue_worker", "--once", "--scheduled",
                         "--max-jobs", "1", stdout=output)
            self.assertIn("Processed 1 job(s):", output.getvalue())

        job = SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)
        self.assertEqual(job.state, SyncAssistJob.State.WAITING)
        self.assertIsNotNone(job.last_receipt_id)
        receipts = AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt")
        self.assertEqual(receipts.count(), 1)
        self.assertEqual(str(job.last_receipt_id), receipts.first().metadata["receipt_id"])
        self.assertEqual(receipts.first().metadata["external_actions"], 0)
        self.assertEqual(receipts.first().metadata["messages_sent"], 0)
        self.assertEqual(receipts.first().metadata["provider_requests"], 0)
        self.assertEqual(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.queue.worker_tick").count(), 1
        )

        # Idempotency: a second scheduled run cannot generate a second receipt.
        with patch.dict("os.environ", flags):
            output = StringIO()
            call_command("sync_assist_queue_worker", "--once", "--scheduled",
                         "--max-jobs", "1", stdout=output)
            self.assertIn("Processed 0 job(s): []", output.getvalue())
        self.assertEqual(receipts.count(), 1)

        # Owner must still attest the result; scheduling never self-approves.
        step = next(g for g in self.client.get(BASE).data["goals"] if g["id"] == goal_id)["steps"][0]
        self.assertEqual(step["status"], "BLOCKED")
        self.assertEqual(step["worker_receipt"]["status"], "BLOCKED")
        self.assertEqual(self.client.get(BASE + "jobs/").data["jobs"][0]["state"], "WAITING")

    def test_scheduled_worker_refuses_unapproved_public_research(self):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command
        from user_accounts.models import AuditLog
        external_id = self.make_goal("PUBLIC_SEARCH")
        self.assertEqual(self.enroll(external_id).status_code, 400)
        with patch.dict("os.environ", {
            "SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true",
            "SYNC_ASSIST_DURABLE_SCHEDULED_ENABLED": "true",
            "SYNC_ASSIST_LIVE_RESEARCH_ENABLED": "true",
        }):
            call_command("sync_assist_queue_worker", "--once", "--scheduled",
                         stdout=StringIO())
        self.assertFalse(SyncAssistJob.objects.filter(owner=self.owner).exists())
        self.assertFalse(AuditLog.objects.filter(
            actor=self.owner, action="sync_assist.workday.worker_receipt"
        ).exists())

    def test_multi_employee_background_handoff_requires_owner_approval_each_step(self):
        from sync_ai.assist_job_queue import run_batch
        from user_accounts.models import AuditLog
        self.assertEqual(self.client.post(
            "/api/v1/sync-ai/assist/pilot/growth/prospects/",
            {"company": "Safe Demo Company", "niche": "home_services",
             "website": "https://example.org", "channel": "EMAIL"}, format="json"
        ).status_code, 201)
        created = self.client.post(BASE, {
            "goal": "Safe sequential team handoff",
            "steps": [
                {"role": "RESEARCH_ANALYST", "task": "Research owner-entered prospects"},
                {"role": "MARKETING_MANAGER", "task": "Draft unsent internal campaign"},
                {"role": "EXECUTIVE_ASSISTANT", "task": "Report reviewed outputs"},
            ],
        }, format="json")
        self.assertEqual(created.status_code, 201)
        goal_id = created.data["created_goal_id"]
        goal = next(g for g in created.data["goals"] if g["id"] == goal_id)
        self.assertEqual(self.enroll(goal_id).status_code, 201)

        for index, role in enumerate(["RESEARCH_ANALYST", "MARKETING_MANAGER", "EXECUTIVE_ASSISTANT"]):
            self.assertEqual(run_batch(limit=1), ["WAITING"])
            step = next(s for s in self.client.get(BASE).data["goals"] if s["id"] == goal_id)["steps"][index]
            self.assertEqual(step["worker_receipt"]["role"], role)
            self.assertEqual(step["worker_receipt"]["status"], "AWAITING_APPROVAL")
            self.assertEqual(step["worker_receipt"]["external_actions"], 0)
            self.assertEqual(step["worker_receipt"]["messages_sent"], 0)
            self.assertEqual(run_batch(limit=1), [])
            attestation = self.client.post(
                BASE + goal_id + "/steps/" + goal["steps"][index]["id"] + "/",
                {"status": "COMPLETED", "owner_attested": True,
                 "evidence": "I verified the result and its source receipts."}, format="json",
            )
            self.assertEqual(attestation.status_code, 200)

        job = SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)
        self.assertEqual(job.state, SyncAssistJob.State.SUCCEEDED)
        self.assertEqual(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").count(), 3
        )
        self.assertEqual(run_batch(limit=1), [])

    def test_expired_claim_cannot_execute_and_consumes_retry(self):
        from datetime import timedelta
        from django.utils import timezone
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        SyncAssistJob.objects.filter(pk=claimed[0]).update(lease_expires_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(run_claimed(*claimed), "lost_lease")
        self.assertIsNone(claim_one())
        job = SyncAssistJob.objects.get(pk=claimed[0])
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.state, SyncAssistJob.State.RETRY)
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())

    def test_deactivated_owner_cannot_run_queued_work(self):
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        get_user_model().objects.filter(pk=self.owner.pk).update(is_active=False)
        self.assertEqual(run_claimed(*claimed), "FAILED")
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())

    def test_cancelled_claim_never_invokes_internal_handler(self):
        from unittest.mock import patch
        from sync_ai.assist_job_queue import claim_one, run_claimed, cancel_goal_job
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        cancel_goal_job(self.owner, goal_id)
        with patch("sync_ai.assist_workday_execution.execute_one") as execute:
            self.assertEqual(run_claimed(*claimed), "lost_lease")
            execute.assert_not_called()

    def test_receipt_rolls_back_if_job_transition_fails(self):
        from unittest.mock import patch
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        with patch.object(SyncAssistJob, "save", side_effect=RuntimeError("synthetic transition failure")):
            with self.assertRaises(RuntimeError):
                run_claimed(*claimed)
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())
        job = SyncAssistJob.objects.get(pk=claimed[0])
        self.assertEqual(job.state, SyncAssistJob.State.RUNNING)
        self.assertIsNone(job.last_receipt_id)
        self.assertEqual(run_claimed(*claimed), "WAITING")
        self.assertEqual(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").count(), 1)

    def test_pause_blocks_claimed_and_manual_execution_and_preserves_job(self):
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from sync_ai.assist_workday_execution import execute_one
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.enroll(goal_id)
        claimed = claim_one()
        self.assertEqual(self.client.post(BASE+"pause/", {"paused": True}, format="json").status_code, 200)
        self.assertEqual(run_claimed(*claimed), "lost_lease")
        self.assertEqual(SyncAssistJob.objects.get(pk=claimed[0]).state, SyncAssistJob.State.WAITING)
        self.assertEqual(execute_one(self.owner, goal_id)["code"], "execution_paused")
        self.assertEqual(self.enroll(goal_id).status_code, 400)
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())
        self.assertEqual(self.client.post(BASE+"pause/", {"paused": False}, format="json").status_code, 200)
        self.assertIsNone(claim_one())
        self.assertEqual(self.enroll(goal_id).status_code, 200)
        self.assertEqual(run_claimed(*claim_one()), "WAITING")

    def test_pause_requires_owner_and_explicit_boolean(self):
        self.assertEqual(self.client.post(BASE+"pause/", {"paused":"false"}, format="json").status_code, 400)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(BASE+"pause/", {"paused":True}, format="json").status_code, 403)

    def test_worker_heartbeat_does_not_enable_scheduling_during_pause(self):
        from user_accounts.models import AuditLog
        for _ in range(2):
            AuditLog.objects.create(actor=self.owner, action="sync_assist.queue.worker_tick",
                                    metadata={"run_source": "independent_worker"})
        self.assertTrue(self.client.get(BASE + "jobs/").data["scheduling_enabled"])
        self.assertEqual(self.client.post(BASE + "pause/", {"paused": True}, format="json").status_code, 200)
        state = self.client.get(BASE + "jobs/").data
        self.assertTrue(state["worker_deployed"])
        self.assertTrue(state["workday_execution_paused"])
        self.assertFalse(state["scheduling_enabled"])
        self.assertFalse(state["external_actions_enabled"])
        self.assertEqual(self.client.post(BASE + "pause/", {"paused": False}, format="json").status_code, 200)
        self.assertTrue(self.client.get(BASE + "jobs/").data["scheduling_enabled"])


    def test_duplicate_enrollment_preserves_retry_backoff(self):
        from datetime import timedelta
        from django.utils import timezone
        goal_id = self.make_goal()
        self.assertEqual(self.enroll(goal_id).status_code, 201)
        job = SyncAssistJob.objects.get(owner=self.owner, goal_id=goal_id)
        future = timezone.now() + timedelta(minutes=10)
        job.state = SyncAssistJob.State.RETRY
        job.next_run_at = future
        job.attempts = 1
        job.last_error = "Synthetic retry diagnostic"
        job.save()
        repeated = self.enroll(goal_id)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.data["result"], "already_enrolled")
        job.refresh_from_db()
        self.assertEqual(job.state, SyncAssistJob.State.RETRY)
        self.assertEqual(job.next_run_at, future)
        self.assertEqual(job.attempts, 1)
        self.assertEqual(job.last_error, "Synthetic retry diagnostic")
        from sync_ai.assist_job_queue import run_batch
        self.assertEqual(run_batch(limit=1), [])


    def test_orphaned_running_lease_recovers_without_execution(self):
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from user_accounts.models import AuditLog
        goal_id = self.make_goal()
        self.assertEqual(self.enroll(goal_id).status_code, 201)
        claimed = claim_one()
        SyncAssistJob.objects.filter(pk=claimed[0]).update(lease_expires_at=None)
        self.assertEqual(run_claimed(*claimed), "lost_lease")
        self.assertIsNone(claim_one())
        job = SyncAssistJob.objects.get(pk=claimed[0])
        self.assertEqual(job.state, SyncAssistJob.State.RETRY)
        self.assertEqual(job.attempts, 1)
        self.assertIsNone(job.lease_token)
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())

    def test_missing_lease_token_respects_retry_limit(self):
        from sync_ai.assist_job_queue import claim_one
        goal_id = self.make_goal()
        self.assertEqual(self.enroll(goal_id).status_code, 201)
        claimed = claim_one()
        job = SyncAssistJob.objects.get(pk=claimed[0])
        job.lease_token = None
        job.attempts = job.max_attempts - 1
        job.save()
        self.assertIsNone(claim_one())
        job.refresh_from_db()
        self.assertEqual(job.state, SyncAssistJob.State.FAILED)
        self.assertEqual(job.attempts, job.max_attempts)
        self.assertIsNone(job.lease_expires_at)


    def test_pause_suspends_unclaimed_jobs_until_explicit_enrollment(self):
        from sync_ai.assist_job_queue import claim_one
        from django.utils import timezone
        from datetime import timedelta
        queued_id = self.make_goal()
        retry_id = self.make_goal()
        self.assertEqual(self.enroll(queued_id).status_code, 201)
        self.assertEqual(self.enroll(retry_id).status_code, 201)
        SyncAssistJob.objects.filter(owner=self.owner, goal_id=retry_id).update(
            state=SyncAssistJob.State.RETRY, attempts=1,
            next_run_at=timezone.now()+timedelta(minutes=10))
        self.assertEqual(self.client.post(BASE+"pause/", {"paused": True}, format="json").status_code, 200)
        jobs = SyncAssistJob.objects.filter(owner=self.owner)
        self.assertEqual(jobs.filter(state=SyncAssistJob.State.WAITING).count(), 2)
        self.assertEqual(jobs.get(goal_id=retry_id).attempts, 1)
        self.assertIsNone(claim_one())
        self.assertEqual(self.client.post(BASE+"pause/", {"paused": False}, format="json").status_code, 200)
        self.assertIsNone(claim_one())
        self.assertEqual(self.enroll(queued_id).status_code, 200)
        self.assertIsNotNone(claim_one())
        self.assertEqual(jobs.get(goal_id=retry_id).state, SyncAssistJob.State.WAITING)

    def test_worker_revalidates_verified_identity_at_execution(self):
        from unittest.mock import patch
        from sync_ai.assist_job_queue import claim_one, run_claimed
        from user_accounts.models import AuditLog
        self.assertEqual(self.enroll(self.make_goal()).status_code, 201)
        claimed = claim_one()
        self.assertIsNotNone(claimed)
        get_user_model().objects.filter(pk=self.owner.pk).update(email_verified=False)
        with patch("sync_ai.assist_workday_execution.execute_one") as execute:
            self.assertEqual(run_claimed(*claimed), "FAILED")
            execute.assert_not_called()
        self.assertFalse(AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists())

    def test_worker_command_does_not_claim_jobs_with_missing_identity_pin(self):
        from io import StringIO
        from unittest.mock import patch
        from django.core.management import call_command, CommandError
        self.assertEqual(self.enroll(self.make_goal()).status_code, 201)
        before = list(SyncAssistJob.objects.values())
        with self.settings(FREELANCE_PILOT_USER_ID=""), patch.dict("os.environ", {
            "FREELANCE_PILOT_USER_ID": "", "SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true",
        }):
            with self.assertRaises(CommandError):
                call_command("sync_assist_queue_worker", "--once", stdout=StringIO())
        self.assertEqual(list(SyncAssistJob.objects.values()), before)

    def test_worker_command_only_claims_pinned_founder_jobs(self):
        from io import StringIO
        from uuid import uuid4
        from unittest.mock import patch
        from django.core.management import call_command
        other_job = SyncAssistJob.objects.create(owner=self.other, goal_id=uuid4())
        self.assertEqual(self.enroll(self.make_goal()).status_code, 201)
        before = SyncAssistJob.objects.filter(pk=other_job.pk).values().get()
        with patch.dict("os.environ", {"SYNC_ASSIST_DURABLE_WORKER_ENABLED": "true"}):
            call_command("sync_assist_queue_worker", "--once", "--max-jobs", "2", stdout=StringIO())
        self.assertEqual(SyncAssistJob.objects.filter(pk=other_job.pk).values().get(), before)
        self.assertEqual(SyncAssistJob.objects.get(owner=self.owner).state, SyncAssistJob.State.WAITING)
