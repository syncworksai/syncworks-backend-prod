from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from user_accounts.models.user_classification import PlatformUserClassification, PlatformBusinessOutreachClassification
from rest_framework.test import APIClient

from user_accounts.models import AuditLog, Business, BusinessCustomer, BusinessMember, BusinessVerification, CommunicationPreference, Notification, Ticket
from user_accounts.viewsets.customer_connection import invitation_token
from user_accounts.services.god_mode import FOUNDER_GOD_MODE_EMAIL

User = get_user_model()
URL = "/api/v1/platform/broadcasts/"
DIRECTORY = URL + "audience/"


class FounderOutreachTests(TestCase):
    def setUp(self):
        self.founder = self.user("founder", email=FOUNDER_GOD_MODE_EMAIL)
        self.owner = self.user("owner")
        self.other = self.user("other")
        self.member = self.user("member")
        self.optout = self.user("optout")
        self.inactive = self.user("inactive", is_active=False)
        self.unverified = self.user("unverified", email_verified=False)
        self.test_account = self.user("test-account", is_test_account=True)
        self.admin = self.user("ordinary-admin", is_platform_admin=True, is_superuser=True)
        CommunicationPreference.objects.create(user=self.optout, scope="PERSONAL", internal_inbox_enabled=False)
        self.first = Business.objects.create(name="Sample North", owner=self.owner, business_email="office@example.test")
        self.second = Business.objects.create(name="Sample South", owner=self.owner)
        self.third = Business.objects.create(name="Separate Company", owner=self.other)
        self.demo = Business.objects.create(name="Demo Company", owner=self.other, is_demo=True)
        self.disabled = Business.objects.create(name="Disabled owner inbox", owner=self.optout)
        BusinessMember.objects.create(business=self.first, user=self.member, role="TECHNICIAN")
        BusinessVerification.objects.create(business=self.first, email_verified=True, status="IN_REVIEW")
        for user in User.objects.all():
            PlatformUserClassification.objects.create(user=user, kind="REAL_USER", note="Synthetic verified fixture", classified_by=self.founder, classified_at=timezone.now())
        for business in Business.objects.all():
            PlatformBusinessOutreachClassification.objects.create(business=business, kind="REAL_BUSINESS", note="Synthetic business fixture", classified_by=self.founder, classified_at=timezone.now())
        self.client = APIClient()
        self.client.force_authenticate(self.founder)

    def user(self, username, email=None, **kwargs):
        kwargs.setdefault("email_verified", True)
        return User.objects.create_user(username=username, email=email or f"{username}@example.test", password="SyntheticPassword123!", **kwargs)

    def payload(self, audience="USERS", ids=None, selection="SELECTED"):
        return {"audience": audience, "selection": selection, "ids": ids or [],
                "title": "Synthetic service update", "body": "Isolated test only.", "purpose": "OPERATIONAL"}

    def preview(self, data):
        response = self.client.post(URL, {**data, "operation": "PREVIEW"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(response.data["sent"])
        self.assertEqual(Notification.objects.count(), 0)
        self.assertFalse(AuditLog.objects.filter(action="FOUNDER_INBOX_BROADCAST").exists())
        return response.data

    def send(self, data, token, **extra):
        return self.client.post(URL, {**data, "operation": "SEND", "preview_token": token, "confirm": True, **extra}, format="json")

    def test_founder_only_directory_and_send_permissions_including_admin_flags(self):
        for actor in [self.member, self.admin]:
            self.client.force_authenticate(actor)
            self.assertEqual(self.client.get(DIRECTORY + "?audience=USERS").status_code, 403)
            self.assertEqual(self.client.post(URL, {**self.payload(ids=[self.owner.pk]), "operation": "PREVIEW"}, format="json").status_code, 403)
            self.assertEqual(self.client.post(URL, {"title": "Old", "body": "Direct"}, format="json").status_code, 403)
        self.client.force_authenticate(None)
        self.assertIn(self.client.get(DIRECTORY + "?audience=BUSINESSES").status_code, (401, 403))
        self.assertEqual(Notification.objects.count(), 0)

    def test_real_directory_counts_and_distinct_contact_verification(self):
        users = self.client.get(DIRECTORY + "?audience=USERS")
        self.assertEqual(users.status_code, 200, users.data)
        self.assertEqual(users.data["total"], User.objects.count())
        lookup = {row["id"]: row for row in users.data["results"]}
        self.assertEqual(lookup[self.owner.pk]["owned_businesses_count"], 2)
        self.assertEqual(lookup[self.member.pk]["active_memberships_count"], 1)
        self.assertFalse(lookup[self.optout.pk]["eligible"])
        self.assertFalse(lookup[self.unverified.pk]["email_verified"])
        self.assertNotIn("phone", lookup[self.owner.pk])
        rows = self.client.get(DIRECTORY + "?audience=BUSINESSES&q=Sample")
        self.assertEqual(rows.status_code, 200, rows.data)
        self.assertEqual(rows.data["total"], Business.objects.count())
        self.assertEqual(rows.data["count"], 2)
        lookup = {row["id"]: row for row in rows.data["results"]}
        self.assertEqual(lookup[self.first.pk]["active_members_count"], 1)
        self.assertTrue(lookup[self.first.pk]["business_email_verified"])
        self.assertTrue(lookup[self.second.pk]["owner_email_verified"])
        self.assertFalse(lookup[self.second.pk]["business_email_verified"])

    def test_one_reviewed_send_and_retry_are_exact_and_audited(self):
        data = self.payload(ids=[self.owner.pk])
        receipt = self.preview(data)
        self.assertEqual(receipt["recipient_count"], 1)
        self.assertEqual(self.send(data, receipt["preview_token"], confirm=False).status_code, 400)
        result = self.send(data, receipt["preview_token"])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["recipients"], 1)
        self.assertEqual(list(Notification.objects.values_list("recipient_id", flat=True)), [self.owner.pk])
        audit = AuditLog.objects.get(action="FOUNDER_INBOX_BROADCAST")
        self.assertEqual(audit.actor_id, self.founder.pk)
        self.assertEqual(audit.metadata["campaign_id"], result.data["campaign_id"])
        retry = self.send(data, receipt["preview_token"])
        self.assertEqual(retry.status_code, 200)
        self.assertTrue(retry.data["already_sent"])
        self.assertEqual(Notification.objects.count(), 1)

    def test_business_selection_dedupes_owners_never_sends_to_member_or_optout(self):
        data = self.payload("BUSINESSES", [self.first.pk, self.second.pk, self.disabled.pk, self.first.pk])
        receipt = self.preview(data)
        self.assertEqual(receipt["target_count"], 3)
        self.assertEqual(receipt["recipient_count"], 1)
        self.assertEqual(receipt["duplicate_owner_count"], 1)
        self.assertEqual(receipt["excluded_count"], 1)
        result = self.send(data, receipt["preview_token"])
        self.assertEqual(result.status_code, 201)
        self.assertEqual(list(Notification.objects.values_list("recipient_id", flat=True)), [self.owner.pk])
        self.assertFalse(Notification.objects.filter(recipient=self.member).exists())

    def test_all_eligible_business_owners_respects_per_business_preference(self):
        CommunicationPreference.objects.create(user=self.owner, business=self.first, scope="BUSINESS", internal_inbox_enabled=False)
        data = self.payload("BUSINESSES", selection="ALL")
        receipt = self.preview(data)
        self.assertEqual(receipt["target_count"], 5)
        self.assertEqual(receipt["recipient_count"], 2)
        self.assertEqual(receipt["excluded_count"], 3)
        self.assertEqual(self.send(data, receipt["preview_token"]).status_code, 201)
        self.assertEqual(set(Notification.objects.values_list("recipient_id", flat=True)), {self.owner.pk, self.other.pk})

    def test_all_users_excludes_optouts_unverified_inactive_and_test_accounts(self):
        data = self.payload(selection="ALL")
        receipt = self.preview(data)
        self.assertEqual(receipt["excluded_count"], 4)
        self.assertEqual(receipt["recipient_count"], User.objects.count() - 4)
        self.assertEqual(self.send(data, receipt["preview_token"]).status_code, 201)
        recipients = set(Notification.objects.values_list("recipient_id", flat=True))
        self.assertFalse(recipients & {self.optout.pk, self.inactive.pk, self.unverified.pk, self.test_account.pk})

    def test_preview_rejects_changed_content_or_recipient_eligibility(self):
        data = self.payload(ids=[self.owner.pk, self.other.pk])
        receipt = self.preview(data)
        self.assertEqual(self.send({**data, "body": "Changed"}, receipt["preview_token"]).status_code, 400)
        CommunicationPreference.objects.create(user=self.owner, scope="PERSONAL", internal_inbox_enabled=False)
        self.assertEqual(self.send(data, receipt["preview_token"]).status_code, 409)
        self.assertEqual(Notification.objects.count(), 0)

    def test_invalid_selections_and_legacy_direct_owner_send_fail_closed(self):
        for data in [
            {"title": "Legacy", "body": "Legacy", "send_to": "ALL"},
            {**self.payload(ids=[self.owner.pk]), "operation": "SEND", "confirm": True},
            {**self.payload(ids=[self.owner.pk], selection="ALL"), "operation": "PREVIEW"},
            {**self.payload(ids=[999999]), "operation": "PREVIEW"},
            {**self.payload(ids=[True]), "operation": "PREVIEW"},
            {**self.payload("WRONG", [self.owner.pk]), "operation": "PREVIEW"},
        ]:
            self.assertEqual(self.client.post(URL, data, format="json").status_code, 400, data)
        old = self.client.post(f"/api/v1/platform/businesses/{self.first.pk}/message-owner/", {"title":"Old","body":"No"}, format="json")
        self.assertEqual(old.status_code, 409)
        self.assertEqual(Notification.objects.count(), 0)

    def test_business_onboarded_with_owner_membership_and_no_cross_account_access(self):
        self.client.force_authenticate(self.member)
        created = self.client.post("/api/v1/businesses/", {"name": "Onboarding example", "business_email": "separate@example.test"}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        pk = created.data["id"]
        self.assertTrue(BusinessMember.objects.filter(business_id=pk, user=self.member, role="OWNER", is_active=True).exists())
        self.assertEqual(Business.objects.get(pk=pk).owner_id, self.member.pk)
        self.assertEqual(self.client.get(f"/api/v1/businesses/{self.third.pk}/").status_code, 404)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(f"/api/v1/businesses/{pk}/").status_code, 404)
        self.client.force_authenticate(self.founder)
        directory = self.client.get(DIRECTORY + "?audience=BUSINESSES&q=Onboarding")
        self.assertEqual(directory.status_code, 200, directory.data)
        row = directory.data["results"][0]
        self.assertEqual(row["id"], pk)
        self.assertEqual(row["owner_id"], self.member.pk)
        self.assertEqual(row["active_members_count"], 1)
        self.assertFalse(row["business_email_verified"])
        self.assertTrue(row["owner_email_verified"])
        self.assertEqual(Notification.objects.count(), 0)

    def test_manual_business_review_is_founder_only_evidence_gated_and_reads_are_safe(self):
        review = f"/api/v1/identity/platform/businesses/{self.second.pk}/trust/"
        queue = "/api/v1/identity/platform/verifications/?status=ALL"
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.get(queue).status_code, 403)
        self.assertEqual(self.client.patch(review, {"status": "VERIFIED"}, format="json").status_code, 403)
        self.client.force_authenticate(self.founder)
        self.assertEqual(self.client.get(review).status_code, 200)
        self.assertFalse(BusinessVerification.objects.filter(business=self.second).exists())
        self.assertEqual(self.client.patch(review, {"status": "VERIFIED"}, format="json").status_code, 400)
        self.assertFalse(BusinessVerification.objects.filter(business=self.second).exists())

        self.second.business_email = "reviewed-contact@example.test"
        self.second.save()
        evidence = {"status": "VERIFIED", "email_verified": True, "identity_verified": True,
                    "business_details_verified": True, "review_notes": "Synthetic manual review evidence."}
        result = self.client.patch(review, evidence, format="json")
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["status"], "VERIFIED")
        self.assertTrue(result.data["owner_account_email_verified"])
        self.assertEqual(result.data["business_email_review_method"], "MANUAL_REVIEW")
        self.assertTrue(AuditLog.objects.filter(actor=self.founder, action="FOUNDER_BUSINESS_MANUAL_REVIEW", metadata__business_id=self.second.pk).exists())

        self.client.force_authenticate(self.owner)
        changed = self.client.patch(f"/api/v1/businesses/{self.second.pk}/", {"business_email": "new-contact@example.test"}, format="json")
        self.assertEqual(changed.status_code, 200, changed.data)
        verification = BusinessVerification.objects.get(business=self.second)
        self.assertFalse(verification.email_verified)
        self.assertEqual(verification.status, "IN_REVIEW")
        self.assertIsNone(verification.verified_at)
        self.assertEqual(Notification.objects.count(), 0)

    def test_legacy_verified_badge_without_required_proof_is_not_reported_as_verified(self):
        BusinessVerification.objects.create(business=self.third, status="VERIFIED")
        self.client.force_authenticate(self.founder)
        directory = self.client.get(DIRECTORY + "?audience=BUSINESSES&q=Separate")
        self.assertEqual(directory.status_code, 200)
        row = directory.data["results"][0]
        self.assertEqual(row["recorded_verification_status"], "VERIFIED")
        self.assertEqual(row["verification_status"], "REVIEW_REQUIRED")
        self.assertEqual(row["business_email_review_method"], "NOT_REVIEWED")
        self.assertEqual(BusinessVerification.objects.get(business=self.third).status, "VERIFIED")

    def test_customer_connection_requires_matching_verified_email_and_is_idempotent(self):
        contact = BusinessCustomer.objects.create(business=self.first, name="Customer contact", email=self.member.email)
        ticket = Ticket.objects.create(assigned_business=self.first, customer=self.owner, customer_visible=False, business_customer=contact, work_title="Synthetic visit")
        sibling = Ticket.objects.create(assigned_business=self.first, customer=self.owner, customer_visible=False, business_customer=contact, work_title="Synthetic second visit")
        conflict = Ticket.objects.create(assigned_business=self.first, customer=self.other, customer_visible=True, business_customer=contact, work_title="Already attached elsewhere")
        other_contact = BusinessCustomer.objects.create(business=self.third, name="Same email, separate business", email=self.member.email)
        foreign = Ticket.objects.create(assigned_business=self.third, customer=self.other, customer_visible=False, business_customer=other_contact)
        url = "/api/v1/customer/connection/claim/"
        signed = invitation_token(ticket, contact)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.post(url, {"token": signed}, format="json").status_code, 403)
        self.member.email_verified = False
        self.member.save(update_fields=["email_verified"])
        self.client.force_authenticate(self.member)
        self.assertEqual(self.client.post(url, {"token": signed}, format="json").status_code, 403)
        self.member.mark_email_verified()
        connected = self.client.post(url, {"token": signed}, format="json")
        self.assertEqual(connected.status_code, 200, connected.data)
        self.assertEqual(connected.data["connected_tickets"], 2)
        self.assertEqual(connected.data["newly_connected_tickets"], 2)
        ticket.refresh_from_db(); sibling.refresh_from_db(); foreign.refresh_from_db(); conflict.refresh_from_db()
        self.assertEqual(ticket.customer_id, self.member.pk)
        self.assertEqual(sibling.customer_id, self.member.pk)
        self.assertFalse(foreign.customer_visible)
        self.assertEqual(conflict.customer_id, self.other.pk)
        replay = self.client.post(url, {"token": signed}, format="json")
        self.assertEqual(replay.status_code, 200, replay.data)
        self.assertEqual(replay.data["newly_connected_tickets"], 0)
        self.assertEqual(replay.data["already_connected_tickets"], 2)
        self.assertEqual(Notification.objects.filter(title="Connected with "+self.first.name, recipient=self.member).count(), 1)
        self.assertEqual(AuditLog.objects.filter(action="business.customer_connection_claimed", actor=self.member).count(), 1)
        self.assertEqual(self.client.post(url, {"token": invitation_token(conflict, contact)}, format="json").status_code, 409)

    def test_business_owner_can_request_review_but_cannot_self_verify_or_review_other_business(self):
        url = f"/api/v1/identity/businesses/{self.second.pk}/trust/"
        self.client.force_authenticate(self.other)
        status = self.client.get(url)
        self.assertEqual(status.status_code, 200)
        self.assertFalse(status.data["can_submit_review"])
        self.assertFalse(BusinessVerification.objects.filter(business=self.second).exists())
        self.assertEqual(self.client.patch(url, {"action": "SUBMIT"}, format="json").status_code, 403)
        self.client.force_authenticate(self.owner)
        self.assertTrue(self.client.get(url).data["can_submit_review"])
        self.assertEqual(self.client.patch(url, {"action":"VERIFY"}, format="json").status_code, 400)
        submitted = self.client.patch(url, {"action":"SUBMIT", "email_verified": True, "identity_verified": True}, format="json")
        self.assertEqual(submitted.status_code, 200, submitted.data)
        verification = BusinessVerification.objects.get(business=self.second)
        self.assertEqual(verification.status, "IN_REVIEW")
        self.assertFalse(verification.email_verified)
        self.assertFalse(verification.identity_verified)
        self.assertEqual(Notification.objects.count(), 0)

    def test_classification_endpoint_is_explicit_versioned_and_audited(self):
        url = URL + f"classification/USERS/{self.owner.pk}/"
        old = self.owner.platform_classification
        payload = {"classification": "INTERNAL", "expected_classification": old.kind,
                   "expected_revision": old.classified_at.isoformat(), "note": "Synthetic owner is internal", "confirm": True}
        self.client.force_authenticate(self.admin)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 403)
        self.client.force_authenticate(self.founder)
        self.assertEqual(self.client.post(url, {**payload, "confirm": False}, format="json").status_code, 400)
        self.assertEqual(self.client.post(url, {**payload, "note": "short"}, format="json").status_code, 400)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 200)
        self.assertEqual(self.client.post(url, payload, format="json").status_code, 409)
        old.refresh_from_db()
        self.assertEqual(old.kind, "INTERNAL")
        self.owner.refresh_from_db()
        self.assertTrue(self.owner.is_active)
        self.assertFalse(self.owner.is_test_account)
        self.assertEqual(self.first.owner_id, self.owner.pk)
        self.assertEqual(AuditLog.objects.filter(action="FOUNDER_OUTREACH_CLASSIFICATION", actor=self.founder).count(), 1)
        self.assertEqual(self.preview(self.payload(ids=[self.owner.pk]))["recipient_count"], 0)
        self.assertEqual(Notification.objects.count(), 0)

    def test_unreviewed_and_noncustomer_labels_fail_closed_for_all_and_selected(self):
        PlatformUserClassification.objects.filter(user=self.owner).delete()
        for kind in ("TEST_ACCOUNT", "INTERNAL", "DEMO", "SUSPENDED", "BILLING_RESTRICTED", "UNCLASSIFIED"):
            PlatformUserClassification.objects.filter(user=self.other).update(kind=kind)
            receipt = self.preview(self.payload(ids=[self.owner.pk, self.other.pk]))
            self.assertEqual(receipt["recipient_count"], 0)
            all_receipt = self.preview(self.payload(selection="ALL"))
            self.assertNotIn(self.owner.pk, [row["id"] for row in all_receipt["recipient_sample"]])
            self.assertNotIn(self.other.pk, [row["id"] for row in all_receipt["recipient_sample"]])
        data = self.payload(ids=[self.owner.pk])
        self.assertEqual(self.client.post(URL,{**data, "purpose":"MARKETING", "operation":"PREVIEW"},format="json").status_code,400)

    def test_business_classification_is_separate_from_kpi_and_demo_flags(self):
        PlatformBusinessOutreachClassification.objects.filter(business=self.first).delete()
        data = self.payload("BUSINESSES", [self.first.pk])
        self.assertEqual(self.preview(data)["recipient_count"], 0)
        url = URL + f"classification/BUSINESSES/{self.first.pk}/"
        response = self.client.post(url, {"classification":"PILOT","expected_classification":"UNCLASSIFIED",
            "expected_revision":None,"note":"Synthetic pilot confirmed by founder","confirm":True},format="json")
        self.assertEqual(response.status_code,200,response.data)
        self.first.refresh_from_db()
        self.assertFalse(self.first.is_demo)
        self.assertEqual(self.first.owner_id,self.owner.pk)
        self.assertEqual(self.preview(data)["recipient_count"],1)
        self.assertEqual(Notification.objects.count(),0)

    def test_selected_multiple_users_sends_exact_eligible_recipients_once(self):
        data = self.payload(ids=[self.owner.pk, self.other.pk, self.owner.pk,
                                 self.optout.pk, self.test_account.pk])
        receipt = self.preview(data)
        self.assertEqual(receipt["target_count"], 4)
        self.assertEqual(receipt["recipient_count"], 2)
        self.assertEqual(receipt["excluded_count"], 2)
        expected = {self.owner.pk, self.other.pk}
        self.assertEqual({row["id"] for row in receipt["recipient_sample"]}, expected)
        self.assertEqual({row["id"] for row in receipt["excluded_sample"]},
                         {self.optout.pk, self.test_account.pk})
        changed = {**data, "ids": data["ids"] + [self.member.pk]}
        self.assertEqual(self.send(changed, receipt["preview_token"]).status_code, 400)
        self.assertEqual(Notification.objects.count(), 0)
        result = self.send(data, receipt["preview_token"])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["recipients"], 2)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(set(Notification.objects.values_list("recipient_id", flat=True)), expected)
        retry = self.send({**data, "ids": list(reversed(data["ids"]))}, receipt["preview_token"])
        self.assertEqual(retry.status_code, 200)
        self.assertTrue(retry.data["already_sent"])
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(AuditLog.objects.filter(action="FOUNDER_INBOX_BROADCAST").count(), 1)

    def test_selected_multiple_businesses_dedupes_owners_and_excludes_demo(self):
        data = self.payload("BUSINESSES", [self.first.pk, self.second.pk,
                            self.third.pk, self.demo.pk, self.disabled.pk, self.first.pk])
        receipt = self.preview(data)
        self.assertEqual(receipt["target_count"], 5)
        self.assertEqual(receipt["recipient_count"], 2)
        self.assertEqual(receipt["duplicate_owner_count"], 1)
        self.assertEqual(receipt["excluded_count"], 2)
        expected = {self.owner.pk, self.other.pk}
        self.assertEqual({row["id"] for row in receipt["recipient_sample"]}, expected)
        self.assertEqual({row["id"] for row in receipt["excluded_sample"]},
                         {self.demo.pk, self.disabled.pk})
        result = self.send(data, receipt["preview_token"])
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data["recipients"], 2)
        self.assertEqual(Notification.objects.count(), 2)
        self.assertEqual(set(Notification.objects.values_list("recipient_id", flat=True)), expected)
        self.assertFalse(Notification.objects.filter(recipient=self.member).exists())
        retry = self.send(data, receipt["preview_token"])
        self.assertEqual(retry.status_code, 200)
        self.assertTrue(retry.data["already_sent"])
        self.assertEqual(Notification.objects.count(), 2)

    def test_no_eligible_targets_refuses_even_confirmed_send(self):
        data = self.payload(ids=[self.optout.pk, self.test_account.pk, self.unverified.pk])
        receipt = self.preview(data)
        self.assertEqual(receipt["recipient_count"], 0)
        self.assertEqual(receipt["excluded_count"], 3)
        result = self.send(data, receipt["preview_token"])
        self.assertEqual(result.status_code, 400, result.data)
        self.assertEqual(Notification.objects.count(), 0)
        self.assertFalse(AuditLog.objects.filter(action="FOUNDER_INBOX_BROADCAST").exists())
