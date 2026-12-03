from types import SimpleNamespace
from unittest.mock import patch

from django.test import TestCase
from django.contrib.auth import get_user_model
from rest_framework.test import APIRequestFactory, force_authenticate
from .models import DirectoryListing, ListingEvent
from .views import CandidateList, ListingDecision, DirectorySearch, identity_key

class DirectoryWorkflowTests(TestCase):
    def setUp(self):
        self.factory = APIRequestFactory()
        User = get_user_model()
        self.user = User.objects.create(email="directory-test@example.invalid")
        self.payload = dict(name="Example Test Cleaning", category="Cleaning",
                            city="Montgomery", state="AL",
                            website="https://example.invalid",
                            source_url="https://example.invalid/contact",
                            source_basis="OWNER_SITE")

    def call(self, view, method="get", data=None, founder=True, **kwargs):
        req = getattr(self.factory, method)("/", data or {}, format="json")
        force_authenticate(req, user=self.user)
        with patch("marketplace_directory.views.is_god_mode", return_value=founder):
            return view.as_view()(req, **kwargs)

    def test_review_publication_and_removal(self):
        created = self.call(CandidateList, "post", self.payload)
        self.assertEqual(created.status_code, 201)
        pk = created.data["id"]
        def decision(action, **extra):
            return self.call(ListingDecision, "post", dict(action=action, **extra), pk=pk)
        def visible():
            response = self.call(DirectorySearch, founder=False)
            return response.data["results"] if isinstance(response.data, dict) else response.data
        self.assertEqual(visible(), [])
        self.assertEqual(decision("PUBLISH").status_code, 409)
        self.assertEqual(decision("VERIFY").status_code, 400)
        self.assertEqual(decision("VERIFY", source_checked=True, publication_permitted=True).status_code, 200)
        self.assertEqual(visible(), [])
        self.assertEqual(decision("PUBLISH").status_code, 200)
        self.assertEqual(len(visible()), 1)
        self.assertEqual(visible()[0]["participation"], "EXTERNAL_UNCLAIMED")
        self.assertNotIn("source_url", visible()[0])
        self.assertEqual(decision("REMOVE").status_code, 200)
        self.assertEqual(visible(), [])
        self.assertEqual(ListingEvent.objects.filter(listing_id=pk).count(), 4)

    def test_nonfounder_cannot_create_or_review(self):
        self.assertEqual(self.call(CandidateList, "post", self.payload, founder=False).status_code, 403)
        created = self.call(CandidateList, "post", self.payload)
        self.assertEqual(created.status_code, 201)
        self.assertEqual(self.call(ListingDecision, "post", {"action":"PUBLISH"}, founder=False, pk=created.data["id"]).status_code, 403)

    def test_duplicate_and_invalid_contact(self):
        self.assertEqual(self.call(CandidateList, "post", self.payload).status_code, 201)
        self.assertEqual(self.call(CandidateList, "post", dict(self.payload, name="EXAMPLE TEST CLEANING")).status_code, 409)
        self.assertEqual(self.call(CandidateList, "post", dict(self.payload, name="Bad URL", website="javascript:alert(1)")).status_code, 400)
        self.assertEqual(DirectoryListing.objects.count(), 1)


from .demand import RecordDemand, DemandSummary
from .models import DemandSignal
from user_accounts.models.categories import ServiceCategory
from django.utils import timezone

class DemandTests(DirectoryWorkflowTests):
    def test_demand_consent_deduplication_and_aggregation(self):
        ServiceCategory.objects.create(name="Test Cleaning",key="test-cleaning")
        payload = dict(category_key="test-cleaning",city="Montgomery",state="AL",consent=True)
        self.assertEqual(self.call(RecordDemand,"post",dict(payload,consent=False)).status_code,400)
        self.assertEqual(self.call(RecordDemand,"post",dict(payload,category_key="unknown")).status_code,400)
        self.assertEqual(self.call(RecordDemand,"post",payload).status_code,201)
        self.assertEqual(self.call(RecordDemand,"post",dict(payload,city=" MONTGOMERY ")).status_code,200)
        self.assertEqual(DemandSignal.objects.count(),1)
        self.assertEqual(self.call(DemandSummary,founder=False).status_code,403)
        self.assertEqual(self.call(DemandSummary).data["results"],[])
        for i in range(4):
            user = get_user_model().objects.create(email=f"demand-{i}@example.invalid")
            DemandSignal.objects.create(user=user,day=timezone.localdate(),category_key="test-cleaning",city="montgomery",state="AL")
        rows = self.call(DemandSummary).data["results"]
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["unique_customers"],5)
        self.assertNotIn("user",rows[0])


from .research import ResearchIntake

class ResearchIntakeTests(DirectoryWorkflowTests):
    def test_research_intake_is_bounded_and_requires_approval(self):
        from uuid import uuid4
        key = str(uuid4())
        assignment = {"assignment_id":key,"role":"RESEARCH_ANALYST","kind":"TASK",
                      "description":"[Marketplace acquisition] Research cleaning businesses",
                      "state":"ACKNOWLEDGED"}
        payload = {"assignment_id":key,"candidates":[self.payload]}
        with patch("marketplace_directory.research._snapshot",return_value={"assignments":[assignment]}):
            self.assertEqual(self.call(ResearchIntake,"post",payload,founder=False).status_code,403)
            self.assertEqual(self.call(ResearchIntake,"post",dict(payload,candidates=[self.payload]*21)).status_code,400)
            result=self.call(ResearchIntake,"post",payload)
            self.assertEqual(result.status_code,200)
            self.assertEqual(result.data["created_count"],1)
            self.assertEqual(self.call(ResearchIntake,"post",payload).data["created_count"],0)
            self.assertEqual(DirectoryListing.objects.get().status,"DRAFT")
        with patch("marketplace_directory.research._snapshot",return_value={"assignments":[dict(assignment,state="AWAITING_REVIEW")]}):
            self.assertEqual(self.call(ResearchIntake,"post",payload).status_code,403)


from datetime import timedelta
from .reporting import SalesEvidence

class SalesEvidenceTests(DirectoryWorkflowTests):
    def test_report_filters_privacy_and_source_labels(self):
        today=timezone.localdate()
        ServiceCategory.objects.create(name="Test Plumbing",key="test-plumbing")
        for i in range(5):
            user=get_user_model().objects.create(email=f"sales-evidence-{i}@example.invalid")
            for offset in (0,10):
                DemandSignal.objects.create(user=user,day=today-timedelta(days=offset),category_key="test-plumbing",city="montgomery",state="AL")
        filters={"days":30,"city":"Montgomery","state":"AL","category_key":"test-plumbing"}
        self.assertEqual(self.call(SalesEvidence,data=filters,founder=False).status_code,403)
        self.assertEqual(self.call(SalesEvidence,data={"days":2}).status_code,400)
        response=self.call(SalesEvidence,data=filters)
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.data["external_sources"]["count"],None)
        self.assertEqual(len(response.data["results"]),1)
        row=response.data["results"][0]
        self.assertEqual(row["accounts"],5)
        self.assertIn("not a confirmed lead",row["sales_copy"])
        self.assertNotIn("user",row)
        self.assertEqual(self.call(SalesEvidence,data=dict(filters,city="Other")).data["results"],[])
