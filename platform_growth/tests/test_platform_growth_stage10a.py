import hashlib
import hmac
import json

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from platform_growth.models import GrowthChannelConnection, PlatformAutomationExecution, PlatformAutomationRule, PlatformLead
from platform_growth.services.automation_engine import evaluate_rules

User = get_user_model()


class TestPlatformGrowthStage10A(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.god = User.objects.create_user(username="jacoblord7@outlook.com", email="jacoblord7@outlook.com", password="Password123!")
        self.normal = User.objects.create_user(username="user@example.com", email="user@example.com", password="Password123!")

    def test_can_create_automation_rule_as_god_mode(self):
        self.client.force_authenticate(user=self.god)
        res = self.client.post(
            "/api/v1/platform-growth/automation-rules/",
            {
                "name": "Lead Created Rule",
                "trigger_type": "lead_created",
                "action_type": "generate_message_draft",
                "status": "ACTIVE",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)

    def test_non_god_mode_blocked(self):
        self.client.force_authenticate(user=self.normal)
        res = self.client.get("/api/v1/platform-growth/automation-rules/")
        self.assertEqual(res.status_code, 403)

    def test_evaluate_rules_creates_execution_for_active_matching_rule(self):
        rule = PlatformAutomationRule.objects.create(
            name="Active Rule",
            trigger_type="lead_created",
            action_type="generate_message_draft",
            status=PlatformAutomationRule.Status.ACTIVE,
            created_by=self.god,
        )
        executions = evaluate_rules("lead_created", {"lead_id": 1}, user=self.god)
        self.assertEqual(len(executions), 1)
        self.assertEqual(executions[0].rule_id, rule.id)
        self.assertTrue(PlatformAutomationExecution.objects.filter(rule=rule).exists())

    def test_paused_rule_does_not_execute(self):
        PlatformAutomationRule.objects.create(
            name="Paused Rule",
            trigger_type="lead_created",
            action_type="generate_message_draft",
            status=PlatformAutomationRule.Status.PAUSED,
            created_by=self.god,
        )
        executions = evaluate_rules("lead_created", {"lead_id": 2}, user=self.god)
        self.assertEqual(executions, [])
        self.assertEqual(PlatformAutomationExecution.objects.count(), 0)

    def test_no_outbound_api_call_is_made(self):
        rule = PlatformAutomationRule.objects.create(
            name="No Outbound",
            trigger_type="lead_created",
            action_type="generate_social_post_draft",
            status=PlatformAutomationRule.Status.ACTIVE,
            created_by=self.god,
        )
        evaluate_rules("lead_created", {"lead_id": 3}, user=self.god)
        self.assertTrue(PlatformAutomationExecution.objects.filter(rule=rule).exists())
        execution = PlatformAutomationExecution.objects.get(rule=rule)
        self.assertTrue(execution.result.get("no_outbound_sent"))

    def test_lead_create_endpoint_triggers_automation_rule(self):
        self.client.force_authenticate(user=self.god)
        rule = PlatformAutomationRule.objects.create(
            name="Lead Create Hook",
            trigger_type=PlatformAutomationRule.TriggerType.LEAD_CREATED,
            action_type=PlatformAutomationRule.ActionType.LOG_ACTIVATION_EVENT,
            status=PlatformAutomationRule.Status.ACTIVE,
            created_by=self.god,
        )
        res = self.client.post(
            "/api/v1/platform-growth/leads/",
            {"source": "MANUAL", "full_name": "Hook Test Lead", "email": "hook@example.com", "status": PlatformLead.Status.NEW},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        self.assertTrue(PlatformAutomationExecution.objects.filter(rule=rule).exists())

    def test_lead_status_change_triggers_automation_rule(self):
        self.client.force_authenticate(user=self.god)
        lead = PlatformLead.objects.create(source="MANUAL", full_name="Status Hook Lead", email="status@example.com", status=PlatformLead.Status.NEW)
        rule = PlatformAutomationRule.objects.create(
            name="Lead Status Hook",
            trigger_type=PlatformAutomationRule.TriggerType.LEAD_STATUS_CHANGED,
            action_type=PlatformAutomationRule.ActionType.GENERATE_MESSAGE_DRAFT,
            status=PlatformAutomationRule.Status.ACTIVE,
            created_by=self.god,
        )
        res = self.client.patch(f"/api/v1/platform-growth/leads/{lead.id}/", {"status": PlatformLead.Status.QUALIFIED}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertTrue(PlatformAutomationExecution.objects.filter(rule=rule).exists())

    @override_settings(META_APP_SECRET="fictional-meta-test-secret")
    def test_meta_webhook_inbound_message_triggers_automation_rule(self):
        rule = PlatformAutomationRule.objects.create(
            name="Inbound Message Hook",
            trigger_type=PlatformAutomationRule.TriggerType.INBOUND_MESSAGE_RECEIVED,
            action_type=PlatformAutomationRule.ActionType.LOG_ACTIVATION_EVENT,
            status=PlatformAutomationRule.Status.ACTIVE,
            created_by=self.god,
        )
        outsider_rule = PlatformAutomationRule.objects.create(name="Other owner hook", trigger_type=PlatformAutomationRule.TriggerType.INBOUND_MESSAGE_RECEIVED, action_type=PlatformAutomationRule.ActionType.LOG_ACTIVATION_EVENT, status=PlatformAutomationRule.Status.ACTIVE, created_by=self.normal)
        GrowthChannelConnection.objects.create(provider=GrowthChannelConnection.Provider.META, external_account_id="entry-1", status=GrowthChannelConnection.Status.CONNECTED, created_by=self.god)
        payload = {"object": "page", "entry": [{"id": "entry-1", "changes": [{"field": "messages", "value": {"messages": [{"from": "sender-123", "id": "msg-123", "text": {"body": "Interested in SyncWorks"}}]}}]}]}
        body = json.dumps(payload).encode()
        sig = "sha256=" + hmac.new(b"fictional-meta-test-secret", body, hashlib.sha256).hexdigest()
        res = self.client.post("/api/v1/platform-growth/meta/webhook/", body, content_type="application/json", HTTP_X_HUB_SIGNATURE_256=sig)
        self.assertEqual(res.status_code, 202)
        self.assertTrue(PlatformAutomationExecution.objects.filter(rule=rule).exists())
        self.assertFalse(PlatformAutomationExecution.objects.filter(rule=outsider_rule).exists())
