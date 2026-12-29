"""Synthetic fixture only: prove existing business lock + independent PM ownership."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from pm_workspace.models import PMWorkspace
from pm_workspace.communication_models import PMConversation, PMConversationMessage
from pm_workspace.lifecycle_models import PMOccupancy
from user_accounts.models.business import Business
from user_accounts.models.platform_billing import PlatformBillingProfile


class PMInboxIndependentReadTests(TestCase):
    def test_locked_sbo_header_blocks_but_omission_never_bypasses_pm_ownership(self):
        User = get_user_model()
        owner = User.objects.create_user(username="pm-fixture-owner", email="pm-fixture-owner@example.test")
        outsider = User.objects.create_user(username="pm-fixture-outsider", email="pm-fixture-outsider@example.test")
        active = PMWorkspace.objects.create(owner=owner, name="Synthetic owner workspace")
        other = PMWorkspace.objects.create(owner=outsider, name="Synthetic other workspace")
        inactive = PMWorkspace.objects.create(owner=owner, name="Inactive fixture", is_active=False)
        first = PMConversation.objects.create(workspace=active, category="INTERNAL", subject="Owner fixture", internal_only=True)
        PMConversation.objects.create(workspace=other, category="INTERNAL", subject="Private other fixture")
        PMConversationMessage.objects.create(conversation=first, sender=owner, sender_role="INTERNAL", body="Synthetic only")
        business = Business.objects.create(owner=owner, name="Synthetic locked SBO")
        PlatformBillingProfile.objects.update_or_create(business=business, defaults={"is_locked": True, "lock_reason":"SYNTHETIC_LOCK"})
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.get_or_create(user=owner)[0].key}")
        before = (PMConversation.objects.count(), PMConversationMessage.objects.count(), PMOccupancy.objects.count())
        for resource in ("messages", "occupancies"):
            route = f"/api/v1/pm-hub/{resource}/"
            headers = {"HTTP_X_PM_WORKSPACE_ID": str(active.pk)}
            blocked = client.get(route, **headers, HTTP_X_BUSINESS_ID=str(business.pk))
            self.assertEqual(blocked.status_code, 423, resource)
            self.assertEqual(blocked.json()["lock_reason"], "SYNTHETIC_LOCK")
            allowed = client.get(route, **headers)
            self.assertEqual(allowed.status_code, 200, resource)
            if resource == "messages":
                self.assertEqual([row["id"] for row in allowed.json()], [first.pk])
            for ws in (other, inactive):
                denied = client.get(route, HTTP_X_PM_WORKSPACE_ID=str(ws.pk))
                self.assertEqual(denied.status_code, 403, (resource, ws.pk))
            # Do not send an unblocked write: the unchanged SBO lock must deny one.
            self.assertEqual(client.post(route, {}, format="json", **headers, HTTP_X_BUSINESS_ID=str(business.pk)).status_code, 423)
        self.assertEqual(before, (PMConversation.objects.count(), PMConversationMessage.objects.count(), PMOccupancy.objects.count()))
        client.credentials(HTTP_AUTHORIZATION=f"Token {Token.objects.get_or_create(user=outsider)[0].key}")
        self.assertEqual(client.get("/api/v1/pm-hub/messages/", HTTP_X_PM_WORKSPACE_ID=str(active.pk)).status_code, 403)
