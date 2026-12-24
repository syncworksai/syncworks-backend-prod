from django.contrib.auth import get_user_model
from django.test import override_settings
from rest_framework.test import APITestCase

from user_accounts.models import AuditLog

BASE = "/api/v1/sync-ai/assist/pilot/workday/"

@override_settings(REST_FRAMEWORK={
    "DEFAULT_AUTHENTICATION_CLASSES": ["rest_framework.authentication.SessionAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
})
class WorkdayPilotTests(APITestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="workday-owner", email="jacoblord7@outlook.com", password="test12345", email_verified=True)
        self.enterContext(self.settings(FREELANCE_PILOT_USER_ID=str(self.owner.pk)))
        self.other = User.objects.create_user(username="workday-other", email="not-pilot@example.com", password="test12345")

    def _create(self):
        return self.client.post(BASE, {
            "goal": "Build a qualified prospect list",
            "steps": [
                {"role": "RESEARCH_ANALYST", "task": "Research business prospects"},
                {"role": "SALES_MANAGER", "task": "Prepare drafts for owner review"},
            ],
        }, format="json")

    def test_private_scope(self):
        self.assertIn(self.client.get(BASE).status_code, [401, 403])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(BASE).status_code, 403)
        self.assertEqual(self._create().status_code, 403)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.get(BASE).status_code, 200)

    def test_creates_assignments_but_does_not_claim_execution(self):
        self.client.force_authenticate(self.owner)
        response = self._create()
        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.data["execution_enabled"])
        self.assertFalse(response.data["background_execution_verified"])
        self.assertFalse(response.data["outbound_execution_enabled"])
        self.assertEqual(response.data["counts"]["planned"], 1)
        self.assertEqual(len(response.data["goals"][0]["steps"]), 2)
        self.assertEqual(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.goal_created").count(), 1
        )

    def test_completion_requires_real_owner_attestation(self):
        self.client.force_authenticate(self.owner)
        created = self._create().data["goals"][0]
        step = created["steps"][0]
        url = BASE + created["id"] + "/steps/" + step["id"] + "/"
        self.assertEqual(self.client.post(url, {"status": "COMPLETED", "evidence": "fine"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(url, {"status": "COMPLETED", "owner_attested": True, "evidence": "fine"}, format="json").status_code, 400)
        completed = self.client.post(url, {"status": "COMPLETED", "owner_attested": True, "evidence": "I checked the generated source documents."}, format="json")
        self.assertEqual(completed.status_code, 200)
        self.assertEqual(completed.data["goals"][0]["steps"][0]["verified_by"], "owner")
        self.assertEqual(completed.data["goals"][0]["status"], "IN_PROGRESS")
        self.assertEqual(self.client.post(url, {"status": "PLANNED"}, format="json").status_code, 409)

    def test_rejects_bad_roles_and_cross_account_mutation(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(BASE, {"goal": "a", "steps": [{"role": "UNRESTRICTED", "task": "Anything"}]}, format="json").status_code, 400)
        created = self._create().data["goals"][0]
        step = created["steps"][0]
        self.client.force_authenticate(self.other)
        url = BASE + created["id"] + "/steps/" + step["id"] + "/"
        self.assertEqual(self.client.post(url, {"status": "IN_PROGRESS"}, format="json").status_code, 403)

    def test_all_assignments_must_be_attested_for_goal_completion(self):
        self.client.force_authenticate(self.owner)
        goal = self._create().data["goals"][0]
        for step in goal["steps"]:
            response = self.client.post(BASE + goal["id"] + "/steps/" + step["id"] + "/", {
                "status": "COMPLETED", "owner_attested": True,
                "evidence": "I verified the completed output and supporting record.",
            }, format="json")
            self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["goals"][0]["status"], "COMPLETED")
        self.assertEqual(response.data["counts"]["completed"], 1)

    def test_internal_execution_produces_scoped_evidence_and_no_send(self):
        self.client.force_authenticate(self.owner)
        prospect = self.client.post("/api/v1/sync-ai/assist/pilot/growth/prospects/", {
            "company": "Local Example Services", "niche": "home_services",
            "website": "https://example.org", "observation": "A public service website.",
            "channel": "EMAIL",
        }, format="json")
        self.assertEqual(prospect.status_code, 201)
        goal = self.client.post(BASE, {
            "goal": "Research and draft outreach",
            "steps": [
                {"role": "RESEARCH_ANALYST", "task": "Report on explicitly entered companies"},
                {"role": "SALES_MANAGER", "task": "Prepare reviewed drafts"},
                {"role": "CHIEF_OF_STAFF", "task": "Summarize confirmed work"},
            ],
        }, format="json").data["goals"][0]
        url = BASE + goal["id"] + "/run/"
        first = self.client.post(url)
        self.assertEqual(first.status_code, 200)
        receipt = first.data["last_execution"]
        self.assertEqual(receipt["role"], "RESEARCH_ANALYST")
        self.assertEqual(receipt["status"], "AWAITING_APPROVAL")
        self.assertEqual(receipt["external_actions"], 0)
        self.assertEqual(receipt["model_calls"], 0)
        self.assertEqual(receipt["output"][0]["provenance"], "owner_entered_unverified")
        self.assertEqual(receipt["sources"][0]["type"], "syncworks_audit_event")
        # No duplicate run while research awaits owner review.
        self.assertEqual(self.client.post(url).status_code, 409)  # sales waits for approved research
        research_id = goal["steps"][0]["id"]
        confirmation = self.client.post(BASE + goal["id"] + "/steps/" + research_id + "/", {
            "status": "COMPLETED", "owner_attested": True,
            "evidence": "I checked this prospect report against my own records.",
        }, format="json")
        self.assertEqual(confirmation.status_code, 200)
        sales = self.client.post(url)
        self.assertEqual(sales.status_code, 200)
        self.assertEqual(sales.data["last_execution"]["role"], "SALES_MANAGER")
        self.assertFalse(sales.data["last_execution"]["output"][0]["sent"])
        self.assertEqual(sales.data["last_execution"]["messages_sent"], 0)
        self.assertEqual(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").count(), 2
        )

    def test_internal_execution_requires_pilot_and_source_evidence(self):
        self.client.force_authenticate(self.owner)
        goal = self._create().data["goals"][0]
        url = BASE + goal["id"] + "/run/"
        blocked = self.client.post(url)
        self.assertEqual(blocked.status_code, 200)
        self.assertEqual(blocked.data["last_execution"]["status"], "BLOCKED")
        self.assertEqual(blocked.data["last_execution"]["output"], [])
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(url).status_code, 403)

    def test_public_search_is_opt_in_and_disabled_by_default(self):
        from unittest.mock import patch
        self.client.force_authenticate(self.owner)
        payload = {
            "goal": "Find listed service companies",
            "steps": [{"role": "RESEARCH_ANALYST", "task": "Find public references"}],
            "source_mode": "PUBLIC_SEARCH",
            "public_search_query": "property management companies Alabama",
        }
        self.assertEqual(self.client.post(BASE, payload, format="json").status_code, 400)
        payload["allow_external_search"] = True
        created = self.client.post(BASE, payload, format="json")
        self.assertEqual(created.status_code, 201)
        goal = created.data["goals"][0]
        self.assertEqual(goal["source_mode"], "PUBLIC_SEARCH")
        with patch.dict("os.environ", {"SYNC_ASSIST_LIVE_RESEARCH_ENABLED": "false"}):
            blocked = self.client.post(BASE + goal["id"] + "/run/")
        self.assertEqual(blocked.status_code, 200)
        self.assertEqual(blocked.data["last_execution"]["status"], "BLOCKED")

    def test_public_search_requires_integrated_spend_guard_before_provider_request(self):
        from unittest.mock import patch
        self.client.force_authenticate(self.owner)
        payload = {
            "goal": "Research publicly listed businesses",
            "steps": [{"role": "RESEARCH_ANALYST", "task": "Collect public references"}],
            "source_mode": "PUBLIC_SEARCH",
            "public_search_query": "commercial property managers Alabama",
            "allow_external_search": True,
        }
        goal = self.client.post(BASE, payload, format="json").data["goals"][0]
        with patch.dict("os.environ", {
            "SYNC_ASSIST_LIVE_RESEARCH_ENABLED": "true",
            "SERPER_API_KEY": "placeholder-for-test",
        }), patch("sync_ai.assist_public_search.requests.post") as provider:
            run = self.client.post(BASE + goal["id"] + "/run/")
        self.assertEqual(run.status_code, 409)
        self.assertIn("$10", run.data["detail"])
        provider.assert_not_called()
        self.assertFalse(self.client.get(BASE).data["goals"][0]["steps"][0].get("worker_receipt"))

    def test_marketing_and_executive_assistant_require_real_approved_research(self):
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(
            "/api/v1/sync-ai/assist/pilot/growth/prospects/",
            {"company": "Example Workshop", "niche": "home_services",
             "website": "https://example.org", "channel": "EMAIL"},
            format="json",
        ).status_code, 201)
        created = self.client.post(BASE, {
            "goal": "Safe specialist coordination",
            "steps": [
                {"role": "RESEARCH_ANALYST", "task": "Compile owned records"},
                {"role": "MARKETING_MANAGER", "task": "Prepare an unsent campaign outline"},
                {"role": "EXECUTIVE_ASSISTANT", "task": "Summarize approved work"},
            ],
        }, format="json")
        self.assertEqual(created.status_code, 201)
        goal = created.data["goals"][0]
        run_url = BASE + goal["id"] + "/run/"

        research = self.client.post(run_url)
        self.assertEqual(research.status_code, 200)
        self.assertEqual(research.data["last_execution"]["role"], "RESEARCH_ANALYST")
        # Both downstream roles must not execute without owner source review.
        self.assertEqual(self.client.post(run_url).status_code, 409)
        research_step = goal["steps"][0]
        attested = self.client.post(
            BASE + goal["id"] + "/steps/" + research_step["id"] + "/",
            {"status": "COMPLETED", "owner_attested": True,
             "evidence": "I independently checked these owner-entered records."}, format="json")
        self.assertEqual(attested.status_code, 200)

        marketing = self.client.post(run_url)
        self.assertEqual(marketing.status_code, 200)
        draft = marketing.data["last_execution"]
        self.assertEqual(draft["role"], "MARKETING_MANAGER")
        self.assertEqual(draft["status"], "AWAITING_APPROVAL")
        self.assertEqual(draft["external_actions"], 0)
        self.assertEqual(draft["messages_sent"], 0)
        self.assertFalse(draft["output"][0]["sent"])
        self.assertEqual(draft["sources"][0]["receipt_id"], research.data["last_execution"]["receipt_id"])

        # Executive Assistant must still stop until marketing is attested.
        self.assertEqual(self.client.post(run_url).status_code, 200)
        # Research was already approved, so Executive Assistant may compile that
        # evidence without requiring marketing approval or claiming a delivery.
        executive = self.client.get(BASE).data["goals"][0]["steps"][2]["worker_receipt"]
        self.assertEqual(executive["status"], "AWAITING_APPROVAL")
        self.assertEqual(executive["messages_sent"], 0)
        self.assertEqual(executive["external_actions"], 0)
        self.assertGreaterEqual(len(executive["sources"]), 1)

        self.assertEqual(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").count(), 3
        )

    def test_marketing_only_goal_does_not_fabricate_approved_source(self):
        self.client.force_authenticate(self.owner)
        created = self.client.post(BASE, {
            "goal": "Marketing launch planning without a research receipt",
            "steps": [{"role": "MARKETING_MANAGER", "task": "Draft a campaign"}],
        }, format="json")
        self.assertEqual(created.status_code, 201)
        goal = created.data["goals"][0]
        self.assertEqual(self.client.post(BASE + goal["id"] + "/run/").status_code, 409)
        self.assertFalse(
            AuditLog.objects.filter(actor=self.owner, action="sync_assist.workday.worker_receipt").exists()
        )


    def test_pipeline_stage_priority_and_suppression(self):
        from sync_ai.assist_growth_prospects import CREATE, UPDATE
        from sync_ai.assist_workday_execution import _latest_prospects, _sales, WORKFLOW_VERSION
        from uuid import uuid4
        ids = {}
        for stage in ("RESPONDED", "READY_FOR_REVIEW", "TRIAL", "DO_NOT_CONTACT"):
            key = str(uuid4())
            ids[stage] = key
            AuditLog.objects.create(actor=self.owner, action=CREATE, metadata={
                "prospect_id":key, "company":stage, "stage":stage,
                "niche":"home_services", "draft":"Initial introduction",
            })
        self.assertEqual([p["stage"] for p in _latest_prospects(self.owner)],
                         ["RESPONDED", "TRIAL", "READY_FOR_REVIEW"])
        goal={"steps":[{"role":"RESEARCH_ANALYST","status":"COMPLETED","verified_by":"owner",
            "worker_receipt":{"status":"AWAITING_APPROVAL","workflow_version":WORKFLOW_VERSION,
                "step_id":"research","receipt_id":"receipt",
                "output":[{"prospect_id":v} for v in ids.values()]}}]}
        AuditLog.objects.create(actor=self.owner,action=UPDATE,metadata={
            "prospect_id":ids["TRIAL"],"stage":"DO_NOT_CONTACT"})
        result=_sales(self.owner,goal,None)
        self.assertEqual([p["stage"] for p in result["output"]],["RESPONDED","READY_FOR_REVIEW"])
        self.assertEqual(result["output"][0]["draft_kind"],"REVIEW_CHECKLIST")
        self.assertEqual(result["output"][1]["draft_kind"],"INTRODUCTION")
        self.assertTrue(all(not p["sent"] for p in result["output"]))


    def test_rebecca_triage_is_founder_only_and_read_only(self):
        from user_accounts.models.support_requests import SupportRequest
        from sync_ai.assist_workday_execution import _support
        billing=SupportRequest.objects.create(requester=self.other,kind="BILLING",title="Invoice question",body="Private customer details")
        feature=SupportRequest.objects.create(requester=self.other,kind="FEATURE",title="Feature")
        SupportRequest.objects.create(requester=self.other,kind="BUG",status="CLOSED")
        self.assertEqual(_support(self.other,{},None)["status"],"BLOCKED")
        report=_support(self.owner,{},None)
        self.assertEqual(report["status"],"AWAITING_APPROVAL")
        self.assertEqual([r["support_id"] for r in report["output"]],[billing.pk,feature.pk])
        self.assertTrue(all(not r["sent"] for r in report["output"]))
        self.assertNotIn("Private customer details",str(report))
        self.assertEqual(SupportRequest.objects.get(pk=billing.pk).status,"OPEN")
        self.client.force_authenticate(self.owner)
        goal=self.client.post(BASE,{"goal":"Review support","steps":[{"role":"CUSTOMER_SERVICE","task":"Triage support requests"},{"role":"CHIEF_OF_STAFF","task":"Review support results"}]},format="json").data["goals"][0]
        result=self.client.post(BASE+goal["id"]+"/run/")
        self.assertEqual(result.status_code,200)
        self.assertEqual(result.data["last_execution"]["role"],"CUSTOMER_SERVICE")
        self.assertEqual(result.data["last_execution"]["model_calls"],0)
        self.assertEqual(result.data["last_execution"]["messages_sent"],0)
