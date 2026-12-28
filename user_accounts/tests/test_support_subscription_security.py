from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from user_accounts.models.business import Business, BusinessMember
from user_accounts.models.support_requests import SupportRequest
from user_accounts.models.platform_billing import PlatformBillingProfile
from user_accounts.models.user_billing import UserBillingProfile

User=get_user_model()
SUPPORT="/api/v1/support/requests/"
STATUS="/api/v1/billing/subscription/status/"
CANCEL="/api/v1/billing/subscription/cancel/"

def user(name):
    return User.objects.create_user(username=name,email=f"{name}@example.test",password="SyntheticOnly123!",email_verified=True)

class SupportAttachmentTests(TestCase):
    def setUp(self):
        self.owner=user("support-owner")
        self.employee=user("support-employee")
        self.other=user("support-outsider")
        self.business=Business.objects.create(name="Synthetic support",owner=self.owner)
        self.member=BusinessMember.objects.create(business=self.business,user=self.employee,role="TECHNICIAN",is_active=True)
        self.client=APIClient()

    def post(self,who,**kwargs):
        self.client.force_authenticate(who)
        return self.client.post(SUPPORT,{"title":"Synthetic ticket","body":"Test only",**kwargs},format="json")

    def test_owner_and_active_member_can_attach_only_explicit_workspace(self):
        for who in (self.owner,self.employee):
            r=self.post(who,business_id=self.business.id,kind="BUG")
            self.assertEqual(r.status_code,201,r.data)
            self.assertEqual(r.data["business_id"],self.business.id)
            self.assertEqual(r.data["requester"],who.id)

    def test_foreign_and_revoked_member_denied_without_create_or_disclosure(self):
        r=self.post(self.other,business_id=self.business.id,kind="BUG")
        self.assertEqual(r.status_code,403,r.data)
        self.member.is_active=False
        self.member.save(update_fields=["is_active"])
        r=self.post(self.employee,business_id=self.business.id,kind="BILLING")
        self.assertEqual(r.status_code,403,r.data)
        self.assertEqual(self.post(self.other,business_id=999999,kind="BUG").status_code,403)
        self.assertEqual(SupportRequest.objects.count(),0)

    def test_personal_support_ignores_workspace_header_and_kind_is_validated(self):
        self.client.force_authenticate(self.other)
        r=self.client.post(SUPPORT,{"body":"Need account access","kind":"ACCOUNT"},format="json",HTTP_X_BUSINESS_ID=str(self.business.id))
        self.assertEqual(r.status_code,201,r.data)
        self.assertIsNone(r.data["business_id"])
        self.assertEqual(r.data["kind"],"OTHER")
        for payload in ({"kind":"ADMIN"},{"kind":True},{"business_id":True},{"business_id":"BAD"},{"business_id":0},{"body":True},{"body":"x"*10001}):
            self.assertEqual(self.post(self.other,**payload).status_code,400,payload)
        self.assertEqual(SupportRequest.objects.count(),1)

    def test_locked_workspace_owner_can_request_unlock_once_and_personal_support(self):
        self.business.is_active=False
        self.business.save(update_fields=["is_active"])
        r=self.post(self.owner,kind="UNLOCK",business_id=self.business.id)
        self.assertEqual(r.status_code,201,r.data)
        repeated=self.post(self.owner,kind="UNLOCK",business_id=self.business.id)
        self.assertEqual(repeated.status_code,200,repeated.data)
        self.assertEqual(r.data["id"],repeated.data["id"])
        self.assertEqual(self.post(self.owner,kind="BILLING").status_code,201)

    def test_own_ticket_list_and_retrieve_never_expose_anothers_ticket(self):
        a=self.post(self.owner,kind="BUG")
        self.client.force_authenticate(self.other)
        r=self.client.get(SUPPORT)
        self.assertEqual(r.status_code,200,r.data)
        self.assertNotIn("Synthetic ticket",str(r.data))
        self.assertEqual(self.client.get(f"{SUPPORT}{a.data['id']}/").status_code,404)

@override_settings(STRIPE_SECRET_KEY="sk_test_synthetic")
class SubscriptionScopeTests(TestCase):
    def setUp(self):
        self.owner=user("sub-owner")
        self.ordinary=user("sub-member")
        self.other=user("sub-outsider")
        self.business=Business.objects.create(name="Synthetic billing",owner=self.owner)
        self.member=BusinessMember.objects.create(business=self.business,user=self.ordinary,role="ACCOUNTING",is_active=True,can_view_financials=True,can_manage_invoices=True)
        self.profile,_=PlatformBillingProfile.objects.get_or_create(business=self.business)
        self.profile.stripe_subscription_id="sub_business_synthetic"
        self.profile.stripe_customer_id="cus_business_synthetic"
        self.profile.subscription_status="active"
        self.profile.save()
        self.client=APIClient()
        self.payload={"scope":"business","business_id":self.business.id,"expected_subscription_id":self.profile.stripe_subscription_id,"cancel_entire_subscription":True,"confirm_cancel_at_period_end":True}
        self.remote={"id":self.profile.stripe_subscription_id,"customer":self.profile.stripe_customer_id,"status":"active","cancel_at_period_end":False,"current_period_end":int(timezone.now().timestamp())+3600}

    def test_status_is_read_only_without_profile_and_explicit_personal_ignores_business_header(self):
        UserBillingProfile.objects.filter(user=self.owner).delete()
        self.client.force_authenticate(self.owner)
        r=self.client.get(STATUS+"?scope=user",HTTP_X_BUSINESS_ID=str(self.business.id))
        self.assertEqual(r.status_code,200,r.data)
        self.assertEqual(r.data["scope"],"user")
        self.assertIsNone(r.data["subscription_active"])
        self.assertFalse(r.data["provider_verified"])
        self.assertFalse(r.data["next_invoice_verified"])
        self.assertFalse(UserBillingProfile.objects.filter(user=self.owner).exists())
        self.assertEqual(self.client.get(STATUS,HTTP_X_BUSINESS_ID="invalid").status_code,400)

    def test_billing_status_requires_owner_or_read_financials_but_not_cancel_right(self):
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(STATUS,HTTP_X_BUSINESS_ID=str(self.business.id)).status_code,403)
        self.client.force_authenticate(self.ordinary)
        r=self.client.get(STATUS,HTTP_X_BUSINESS_ID=str(self.business.id))
        self.assertEqual(r.status_code,200,r.data)
        self.assertFalse(r.data["can_manage_subscription"])
        self.assertFalse(r.data["supports_module_cancellation"])
        self.member.can_view_financials=False
        self.member.save(update_fields=["can_view_financials"])
        self.assertEqual(self.client.get(STATUS,HTTP_X_BUSINESS_ID=str(self.business.id)).status_code,403)

    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_ordinary_member_and_outsider_never_call_provider(self,modify,retrieve):
        for who in (self.ordinary,self.other):
            self.client.force_authenticate(who)
            r=self.client.post(CANCEL,self.payload,format="json")
            self.assertEqual(r.status_code,403,r.data)
        retrieve.assert_not_called()
        modify.assert_not_called()

    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_missing_confirmation_stale_id_malformed_context_and_module_cancel_fail_closed(self,modify,retrieve):
        self.client.force_authenticate(self.owner)
        for updates,status in (({"scope":None},400),({"confirm_cancel_at_period_end":False},400),({"cancel_entire_subscription":False},400),({"module_key":"FINANCE"},400),({"expected_subscription_id":"sub_wrong"},409),({"business_id":"bad"},400)):
            r=self.client.post(CANCEL,{**self.payload,**updates},format="json")
            self.assertEqual(r.status_code,status,r.data)
        r=self.client.post(CANCEL,self.payload,format="json",HTTP_X_BUSINESS_ID="999")
        self.assertEqual(r.status_code,400,r.data)
        retrieve.assert_not_called()
        modify.assert_not_called()

    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_owner_verified_receipt_only_updates_exact_existing_snapshot(self,modify,retrieve):
        self.client.force_authenticate(self.owner)
        retrieve.return_value=self.remote
        modify.return_value={**self.remote,"cancel_at_period_end":True}
        r=self.client.post(CANCEL,self.payload,format="json")
        self.assertEqual(r.status_code,200,r.data)
        self.assertTrue(r.data["provider_verified"])
        self.assertTrue(r.data["cancel_at_period_end"])
        self.assertFalse(r.data["next_invoice_verified"])
        self.assertFalse(r.data["supports_module_cancellation"])
        retrieve.assert_called_once_with(self.profile.stripe_subscription_id)
        modify.assert_called_once_with(self.profile.stripe_subscription_id,cancel_at_period_end=True)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.subscription_cancel_at_period_end)

    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_remote_mismatch_and_missing_confirmation_never_claim_success(self,modify,retrieve):
        self.client.force_authenticate(self.owner)
        retrieve.return_value={**self.remote,"customer":"cus_foreign"}
        self.assertEqual(self.client.post(CANCEL,self.payload,format="json").status_code,409)
        modify.assert_not_called()
        retrieve.return_value=self.remote
        modify.return_value=self.remote
        self.assertEqual(self.client.post(CANCEL,self.payload,format="json").status_code,502)
        self.profile.refresh_from_db()
        self.assertFalse(self.profile.subscription_cancel_at_period_end)

    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.retrieve")
    @patch("user_accounts.viewsets.subscriptions.stripe.Subscription.modify")
    def test_explicit_user_scope_requires_own_existing_profile(self,modify,retrieve):
        self.client.force_authenticate(self.owner)
        UserBillingProfile.objects.filter(user=self.owner).delete()
        payload={"scope":"user","expected_subscription_id":self.profile.stripe_subscription_id,"cancel_entire_subscription":True,"confirm_cancel_at_period_end":True}
        r=self.client.post(CANCEL,payload,format="json",HTTP_X_BUSINESS_ID=str(self.business.id))
        self.assertEqual(r.status_code,409,r.data)
        self.assertFalse(UserBillingProfile.objects.filter(user=self.owner).exists())
        retrieve.assert_not_called()
        modify.assert_not_called()
