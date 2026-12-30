from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient
from user_accounts.models import Business, ServiceCategory, Ticket
from user_accounts.services.tickets import ticket_eligible_businesses, marketplace_tickets_for_business


class BusinessMarketplaceAcceptanceTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="beta-owner", email="owner-beta@example.test", password="testStrongPass123!")
        self.customer = User.objects.create_user(username="beta-customer", email="customer-beta@example.test", password="testStrongPass123!")
        self.outsider = User.objects.create_user(username="beta-outsider", email="outsider-beta@example.test", password="testStrongPass123!")
        self.category = ServiceCategory.objects.create(name="Beta Notary", key="beta-notary", is_active=True)
        self.other = ServiceCategory.objects.create(name="Beta Plumbing", key="beta-plumbing", is_active=True)
        self.alabama = Business.objects.create(owner=self.owner, name="Alabama Beta Notary", is_active=True, accepts_marketplace_tickets=True, base_zip="36117", state="AL", service_radius_miles=25)
        self.florida = Business.objects.create(owner=self.owner, name="Florida Beta Notary", is_active=True, accepts_marketplace_tickets=True, base_zip="33101", state="FL", service_radius_miles=25)
        self.wrong_service = Business.objects.create(owner=self.owner, name="Alabama Beta Plumber", is_active=True, accepts_marketplace_tickets=True, base_zip="36117", state="AL", service_radius_miles=25)
        self.alabama.services_offered.add(self.category)
        self.florida.services_offered.add(self.category)
        self.wrong_service.services_offered.add(self.other)

    def test_business_lookup_requires_membership(self):
        client = APIClient()
        client.force_authenticate(self.outsider)
        response = client.get(f"/api/v1/businesses/{self.alabama.id}/")
        self.assertIn(response.status_code, [403, 404])
        client.force_authenticate(self.owner)
        response = client.get(f"/api/v1/businesses/{self.alabama.id}/")
        self.assertEqual(response.status_code, 200)

    def test_category_directory_is_available_to_authenticated_user(self):
        client = APIClient()
        client.force_authenticate(self.customer)
        response = client.get("/api/v1/service-categories/")
        self.assertEqual(response.status_code, 200)
        items = response.data.get("results", []) if isinstance(response.data, dict) else response.data
        ids = [item["id"] for item in items]
        self.assertIn(self.category.id, ids)

    def test_marketplace_ticket_is_only_eligible_for_correct_area_and_category(self):
        ticket = Ticket.objects.create(customer=self.customer, category=self.category, service_zip="36117", is_marketplace=True, status=Ticket.Status.NEW)
        eligible = set(ticket_eligible_businesses(ticket).values_list("id", flat=True))
        self.assertIn(self.alabama.id, eligible)
        self.assertNotIn(self.florida.id, eligible)
        self.assertNotIn(self.wrong_service.id, eligible)
        visible = set(marketplace_tickets_for_business(self.alabama).values_list("id", flat=True))
        self.assertIn(ticket.id, visible)
        invisible = set(marketplace_tickets_for_business(self.florida).values_list("id", flat=True))
        self.assertNotIn(ticket.id, invisible)


class BusinessOnboardingFoundationTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="onboarding-owner", email="owner-onboarding@example.test", password="TestOnlyPassword123!")
        self.other = User.objects.create_user(username="onboarding-other", email="other-onboarding@example.test", password="TestOnlyPassword123!")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = "/api/v1/bootstrap/my-business/"

    def test_starter_dashboard_identity_and_retry(self):
        from user_accounts.models import BusinessMember
        created = self.client.post(self.url, {"name": "Synthetic HVAC"}, format="json")
        self.assertEqual(created.status_code, 201, created.data)
        pk = created.data["business_id"]
        business = Business.objects.get(pk=pk)
        self.assertEqual(business.owner_id, self.owner.pk)
        self.assertFalse(business.accepts_marketplace_tickets)
        member = BusinessMember.objects.get(business=business, user=self.owner)
        self.assertTrue(member.can_manage_settings)
        self.assertTrue(member.can_manage_schedule)
        self.assertTrue(member.can_manage_invoices)
        self.assertTrue(member.is_active)
        retry = self.client.post(self.url, {"name": "Do not recreate"}, format="json")
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(retry.data["business_id"], pk)
        self.assertEqual(Business.objects.filter(owner=self.owner).count(), 1)
        business.refresh_from_db()
        self.assertEqual(business.name, "Synthetic HVAC")
        self.assertEqual(BusinessMember.objects.filter(business=business).count(), 1)
        self.client.force_authenticate(self.other)
        foreign = self.client.get(f"/api/v1/businesses/{pk}/")
        self.assertIn(foreign.status_code, [403, 404])
        second = self.client.post(self.url, {"name": "Synthetic Plumbing"}, format="json")
        self.assertEqual(second.status_code, 201)
        self.assertNotEqual(second.data["business_id"], pk)

    def test_invalid_name_does_not_create_business(self):
        for value in (None, "", "   ", 123, "x"*181):
            response = self.client.post(self.url, {"name": value}, format="json")
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(Business.objects.filter(owner=self.owner).exists())

    def test_membership_failure_rolls_back_starter(self):
        from unittest.mock import patch
        from user_accounts.models import BusinessMember
        with patch.object(BusinessMember, "save", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError):
                self.client.post(self.url, {"name": "Rollback test"}, format="json")
        self.assertFalse(Business.objects.filter(owner=self.owner).exists())

    def test_existing_business_and_profile_are_preserved(self):
        business = Business.objects.create(owner=self.owner, name="Existing Business", accepts_marketplace_tickets=True, base_zip="36117")
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["business_id"], business.pk)
        business.refresh_from_db()
        self.assertTrue(business.accepts_marketplace_tickets)
        self.assertEqual(business.base_zip, "36117")


class BusinessCreationMarketplaceConsentTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(username="consent-owner", email="consent-owner@example.test", password="TestOnlyPassword123!")
        self.other = User.objects.create_user(username="consent-other", email="consent-other@example.test", password="TestOnlyPassword123!")
        self.client = APIClient()
        self.client.force_authenticate(self.owner)
        self.url = "/api/v1/businesses/"

    def test_create_omitted_or_explicit_false_is_not_enrolled(self):
        for i, extra in enumerate(({}, {"accepts_marketplace_tickets": False})):
            response = self.client.post(self.url, {"name": f"Synthetic private company {i}", **extra}, format="json")
            self.assertEqual(response.status_code, 201, response.data)
            self.assertFalse(response.data["accepts_marketplace_tickets"])
            business = Business.objects.get(pk=response.data["id"])
            self.assertEqual(business.owner_id, self.owner.pk)
            self.assertFalse(business.accepts_marketplace_tickets)

    def test_explicit_true_and_existing_patch_preserve_choice(self):
        response = self.client.post(self.url, {"name": "Synthetic opted-in company", "accepts_marketplace_tickets": True}, format="json")
        self.assertEqual(response.status_code, 201, response.data)
        pk = response.data["id"]
        self.assertTrue(Business.objects.get(pk=pk).accepts_marketplace_tickets)
        detail = f"{self.url}{pk}/"
        response = self.client.patch(detail, {"name": "Synthetic updated name"}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(Business.objects.get(pk=pk).accepts_marketplace_tickets)
        self.client.force_authenticate(self.other)
        response = self.client.patch(detail, {"accepts_marketplace_tickets": False}, format="json")
        self.assertIn(response.status_code, [403, 404])
        self.assertTrue(Business.objects.get(pk=pk).accepts_marketplace_tickets)
        self.client.force_authenticate(self.owner)
        response = self.client.patch(detail, {"accepts_marketplace_tickets": False}, format="json")
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(Business.objects.get(pk=pk).accepts_marketplace_tickets)


class BusinessLeadPreviewScopeTests(TestCase):
    def test_preview_is_owned_business_and_pipeline_scoped_even_for_platform_admin(self):
        from user_accounts.models.sales_os import SalesPipeline, Prospect, ProspectStage
        User = get_user_model()
        owner = User.objects.create_user(username="lead-preview-owner", email="lead-preview-owner@example.test", password="TestOnlyPassword123!", is_superuser=True)
        other = User.objects.create_user(username="lead-preview-other", email="lead-preview-other@example.test", password="TestOnlyPassword123!")
        business = Business.objects.create(owner=owner, name="Synthetic selected")
        second = Business.objects.create(owner=owner, name="Synthetic other business")
        foreign = Business.objects.create(owner=other, name="Synthetic foreign")
        main = SalesPipeline.objects.create(business=business, name="Own", created_by=owner)
        stage = ProspectStage.objects.create(pipeline=main, name="New")
        first = Prospect.objects.create(pipeline=main, name="First", stage=stage, status=Prospect.STATUS_OPEN)
        won = Prospect.objects.create(pipeline=main, name="Won", status=Prospect.STATUS_WON)
        other_row = Prospect.objects.create(pipeline=main, name="Other", status=Prospect.STATUS_LOST)
        for associated, creator in ((second, owner), (foreign, other), (None, owner), (business, other)):
            pipeline = SalesPipeline.objects.create(business=associated, name="Excluded", created_by=creator)
            Prospect.objects.create(pipeline=pipeline, name="Must not appear")
        client = APIClient()
        client.force_authenticate(owner)
        url = "/api/v1/sales/prospects/business-preview/"
        self.assertEqual(client.get(url).status_code, 400)
        denied = client.get(url, {"business_id": foreign.pk})
        self.assertEqual(denied.status_code, 403, denied.data)
        result = client.get(url, {"business_id": business.pk})
        self.assertEqual(result.status_code, 200, result.data)
        self.assertEqual(result.data["business_id"], business.pk)
        self.assertEqual(result.data["counts"], {"total":3,"new":1,"other":1,"won":1})
        self.assertEqual({r["id"] for r in result.data["rows"]}, {first.pk, won.pk, other_row.pk})
        self.assertEqual(Prospect.objects.count(), 7)
        self.assertEqual(client.post(url, {"business_id": business.pk}, format="json").status_code, 405)
        client.force_authenticate(other)
        self.assertEqual(client.get(url, {"business_id": business.pk}).status_code, 403)


class BusinessDestructiveDeleteGuardTests(TestCase):
    def test_generic_delete_never_removes_owner_member_admin_or_foreign_records(self):
        from user_accounts.models import BusinessMember
        User=get_user_model()
        owner=User.objects.create_user(username="delete-owner",email="delete-owner@example.test",password="TestOnlyPassword123!")
        member=User.objects.create_user(username="delete-member",email="delete-member@example.test",password="TestOnlyPassword123!")
        foreign=User.objects.create_user(username="delete-foreign",email="delete-foreign@example.test",password="TestOnlyPassword123!")
        admin=User.objects.create_superuser(username="delete-admin",email="delete-admin@example.test",password="TestOnlyPassword123!")
        business=Business.objects.create(owner=owner,name="Synthetic retained workspace")
        membership=BusinessMember.objects.create(business=business,user=member,role="MANAGER",is_active=True,can_manage_settings=True)
        url=f"/api/v1/businesses/{business.pk}/"
        client=APIClient()
        for actor in (owner,member,admin,foreign):
            client.force_authenticate(actor)
            self.assertEqual(client.delete(url).status_code,405)
            self.assertEqual(client.delete("/api/v1/businesses/99999999/").status_code,405)
            self.assertTrue(Business.objects.filter(pk=business.pk,owner=owner).exists())
            self.assertTrue(BusinessMember.objects.filter(pk=membership.pk).exists())
        client.force_authenticate(None)
        self.assertIn(client.delete(url).status_code,(401,403))
        client.force_authenticate(owner)
        self.assertEqual(client.get(url).status_code,200)


class WorkspaceHideTests(TestCase):
    def setUp(self):
        from user_accounts.models import BusinessMember
        User=get_user_model()
        self.owner=User.objects.create_user(username="hide-owner",email="hide-owner@example.test",password="TestOnlyPassword123!")
        self.other=User.objects.create_user(username="hide-member",email="hide-member@example.test",password="TestOnlyPassword123!")
        self.business=Business.objects.create(owner=self.owner,name="Synthetic cleanup test",accepts_marketplace_tickets=False)
        self.member=BusinessMember.objects.create(business=self.business,user=self.owner,role="OWNER",is_active=True)
        self.client=APIClient();self.client.force_authenticate(self.owner)
        self.url=f"/api/v1/me/businesses/{self.business.pk}/workspace-visibility/"
        self.payload={"action":"hide","confirm_name":self.business.name,"confirm_test_workspace":True}

    def test_owner_preview_hide_restore_preserve_business_and_membership(self):
        review=self.client.get(self.url);self.assertEqual(review.status_code,200,review.data);self.assertTrue(review.data["eligible"],review.data)
        self.assertEqual(self.client.post(self.url,{"action":"hide"},format="json").status_code,400)
        self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,200)
        self.member.refresh_from_db();self.business.refresh_from_db()
        self.assertTrue(self.member.workspace_hidden);self.assertTrue(self.member.is_active);self.assertTrue(self.business.is_active)
        self.assertEqual(self.client.get(f"/api/v1/businesses/{self.business.pk}/").status_code,200)
        rows=self.client.get("/api/v1/me/businesses/").data;self.assertTrue(next(row for row in rows if row["business_id"]==self.business.pk)["workspace_hidden"])
        self.assertEqual(self.client.post(self.url,{"action":"restore"},format="json").status_code,200)
        self.member.refresh_from_db();self.assertFalse(self.member.workspace_hidden)

    def test_other_member_and_platform_admin_cannot_hide_or_read_preview(self):
        from user_accounts.models import BusinessMember
        BusinessMember.objects.create(business=self.business,user=self.other,role="MANAGER",is_active=True,can_manage_settings=True)
        admin=get_user_model().objects.create_superuser(username="hide-admin",email="hide-admin@example.test",password="TestOnlyPassword123!")
        for actor in (self.other,admin):
            self.client.force_authenticate(actor)
            self.assertEqual(self.client.get(self.url).status_code,404)
            self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,404)
        self.client.force_authenticate(self.owner)
        self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,409)
        self.member.refresh_from_db();self.assertFalse(self.member.workspace_hidden)

    def test_marketplace_billing_and_linked_work_block_hide(self):
        from user_accounts.models.platform_billing import PlatformBillingProfile
        self.business.accepts_marketplace_tickets=True;self.business.save(update_fields=["accepts_marketplace_tickets"])
        self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,409)
        self.business.accepts_marketplace_tickets=False;self.business.save(update_fields=["accepts_marketplace_tickets"])
        billing,_=PlatformBillingProfile.objects.update_or_create(business=self.business,defaults={"stripe_subscription_id":"sub_synthetic"})
        self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,409)
        billing.stripe_subscription_id="";billing.save(update_fields=["stripe_subscription_id"])
        from user_accounts.models import Ticket
        category=ServiceCategory.objects.create(name="Synthetic cleanup service",key="cleanup-service")
        Ticket.objects.create(customer=self.other,assigned_business=self.business,category=category,status=Ticket.Status.NEW)
        review=self.client.get(self.url).data;self.assertGreater(review["linked_records"],0)
        self.assertEqual(self.client.post(self.url,self.payload,format="json").status_code,409)
        self.member.refresh_from_db();self.assertFalse(self.member.workspace_hidden)


class HeldBusinessLeadPlanTests(TestCase):
    def setUp(self):
        from django.utils import timezone
        from datetime import timedelta
        from user_accounts.models import BusinessLeadEntitlement, BusinessVerification
        User = get_user_model()
        self.owner = User.objects.create_user(username="lead-plan-owner", email="owner@example.test")
        self.customer = User.objects.create_user(username="lead-plan-customer", email="customer@example.test")
        self.business = Business.objects.create(owner=self.owner, name="Synthetic held plan", business_email="business@example.test")
        self.other = Business.objects.create(owner=self.customer, name="Other synthetic")
        self.ticket = Ticket.objects.create(customer=self.customer, status=Ticket.Status.NEW)
        self.entitlement = BusinessLeadEntitlement.objects.create(business=self.business)
        self.verification = BusinessVerification.objects.create(business=self.business, status="VERIFIED", email_verified=True)
        self.now = timezone.now()
        self.expiry = self.now + timedelta(days=2)

    def strict_fixture(self, business):
        # The strict Marketplace helper is deliberately not wired on this branch.
        return Ticket.objects.filter(pk=self.ticket.pk) if business.pk == self.business.pk else Ticket.objects.none()

    def synthetic_verified_entitlement(self, plan="LEADS"):
        item = self.entitlement
        item.plan = plan
        item.state = "VERIFIED"
        item.provider_subscription_id = "synthetic_sub"
        item.provider_price_id = "synthetic_price"
        item.verified_at = self.now
        item.verified_through = self.expiry
        item.alert_consent_owner_id = self.owner.pk
        item.alert_consent_address = self.business.business_email
        item.alert_consent_at = self.now
        return item

    def test_owned_review_never_activates_or_returns_unverified_count(self):
        from user_accounts.models import BusinessLeadEntitlement, BusinessLeadAlertOutbox
        from user_accounts.services.business_leads import held_marketplace_review
        from django.core import mail
        owner = APIClient()
        owner.force_authenticate(self.owner)
        url = "/api/v1/sales/prospects/business-preview/"
        data = owner.get(url, {"business_id": self.business.pk})
        self.assertEqual(data.status_code, 200)
        self.assertEqual(data.data["marketplace_review"], held_marketplace_review(self.business.pk))
        self.assertIsNone(data.data["marketplace_review"]["eligible_count"])
        self.assertEqual(owner.get(url, {"business_id": self.other.pk}).status_code, 403)
        self.assertEqual(owner.post(url, {"business_id": self.business.pk, "plan": "FULL"}, format="json").status_code, 405)
        self.assertEqual(BusinessLeadEntitlement.objects.get(business=self.business).state, "HELD")
        self.assertEqual(BusinessLeadAlertOutbox.objects.count(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_same_workspace_review_and_outbox_dedupe_schema(self):
        from django.db import IntegrityError, transaction
        from user_accounts.models import BusinessLeadEntitlement, BusinessLeadAlertOutbox
        self.entitlement.requested_plan = "FULL"
        self.entitlement.save(update_fields=["requested_plan"])
        self.assertEqual(BusinessLeadEntitlement.objects.get(business=self.business).plan, "")
        self.assertEqual(Business.objects.filter(pk=self.business.pk, owner=self.owner).count(), 1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessLeadEntitlement.objects.create(business=self.business)
        BusinessLeadAlertOutbox.objects.create(business=self.business, ticket=self.ticket)
        with self.assertRaises(IntegrityError), transaction.atomic():
            BusinessLeadAlertOutbox.objects.create(business=self.business, ticket=self.ticket)
        self.assertEqual(BusinessLeadAlertOutbox.objects.count(), 1)

    def test_offline_count_and_alert_requires_exact_entitlement_consent_and_match(self):
        from user_accounts.services.business_leads import eligible_count_preview, email_alert_preview
        from django.core import mail
        args = dict(business=self.business, entitlement=self.entitlement, strict_queryset=self.strict_fixture, now=self.now)
        self.assertIsNone(eligible_count_preview(**args))
        item = self.synthetic_verified_entitlement()
        args["entitlement"] = item
        self.assertEqual(eligible_count_preview(**args), 1)
        self.assertIsNone(eligible_count_preview(**{**args, "business": self.other}))
        alert_args = dict(**args, verification=self.verification, ticket_id=self.ticket.pk)
        preview = email_alert_preview(**alert_args)
        self.assertEqual(preview["subject"], "New eligible SyncWorks lead")
        self.assertNotIn(self.customer.email, str(preview))
        self.assertNotIn(str(self.ticket.pk), preview["body"])
        self.assertIsNone(email_alert_preview(**{**alert_args, "ticket_id": self.ticket.pk + 99999}))
        item.alert_consent_address = "stale@example.test"
        self.assertIsNone(email_alert_preview(**alert_args))
        item.alert_consent_address = self.business.business_email
        item.alert_consent_owner_id = self.customer.pk
        self.assertIsNone(email_alert_preview(**alert_args))
        item.alert_consent_owner_id = self.owner.pk
        self.verification.email_verified = False
        self.assertIsNone(email_alert_preview(**alert_args))
        self.verification.email_verified = True
        item.verified_through = self.now
        self.assertIsNone(eligible_count_preview(**args))
        self.assertIsNone(email_alert_preview(**alert_args))
        self.assertEqual(len(mail.outbox), 0)

    def test_accepted_provider_plan_badge_never_claims_unverified_plan(self):
        from user_accounts.services.business_leads import accepted_provider_preview
        self.ticket.assigned_business = self.business
        self.ticket.status = "ACCEPTED"
        self.ticket.accepted_at = self.now
        args = dict(customer_id=self.customer.pk, ticket=self.ticket, business=self.business, entitlement=self.entitlement, now=self.now)
        neutral = accepted_provider_preview(**args)
        self.assertEqual(neutral["ticket_number"], self.ticket.pk)
        self.assertEqual(neutral["business_name"], self.business.name)
        self.assertNotIn("SyncWorks Leads", neutral["provider_description"])
        args["entitlement"] = self.synthetic_verified_entitlement()
        self.assertIn("arrange service/payment directly", accepted_provider_preview(**args)["provider_description"])
        args["entitlement"] = self.synthetic_verified_entitlement("FULL")
        self.assertIn("Full Business", accepted_provider_preview(**args)["provider_description"])
        self.assertIsNone(accepted_provider_preview(**{**args, "customer_id": self.owner.pk}))
        self.ticket.customer_visible = False
        self.assertIsNone(accepted_provider_preview(**args))
        self.ticket.customer_visible = True
        self.ticket.accepted_at = None
        self.assertIsNone(accepted_provider_preview(**args))
        self.ticket.accepted_at = self.now
        self.ticket.status = "NEW"
        self.assertIsNone(accepted_provider_preview(**args))
