"""Held-only schema foundation. No public writers, checkout hook, or delivery worker."""
from django.conf import settings
from django.db import models


class BusinessLeadEntitlement(models.Model):
    class Plan(models.TextChoices):
        LEADS = "LEADS", "Leads"
        FULL = "FULL", "Full Business"

    class State(models.TextChoices):
        HELD = "HELD", "No verified entitlement"
        VERIFIED = "VERIFIED", "Provider-verified"

    business = models.OneToOneField("user_accounts.Business", on_delete=models.CASCADE, related_name="lead_entitlement")
    plan = models.CharField(max_length=12, choices=Plan.choices, blank=True, default="")
    state = models.CharField(max_length=12, choices=State.choices, default=State.HELD)
    requested_plan = models.CharField(max_length=12, choices=Plan.choices, blank=True, default="")
    provider_subscription_id = models.CharField(max_length=255, unique=True, null=True, blank=True)
    provider_price_id = models.CharField(max_length=255, blank=True, default="")
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_through = models.DateTimeField(null=True, blank=True)
    alert_consent_owner = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="business_lead_alert_consents")
    alert_consent_address = models.EmailField(blank=True, default="")
    alert_consent_at = models.DateTimeField(null=True, blank=True)


class BusinessLeadAlertOutbox(models.Model):
    """No delivery implementation. One held row per business/ticket/channel."""
    business = models.ForeignKey("user_accounts.Business", on_delete=models.CASCADE, related_name="lead_alert_outbox")
    ticket = models.ForeignKey("user_accounts.Ticket", on_delete=models.CASCADE, related_name="lead_alert_outbox")
    channel = models.CharField(max_length=12, default="EMAIL")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["business", "ticket", "channel"], name="uniq_business_ticket_lead_alert_channel"),
        ]
