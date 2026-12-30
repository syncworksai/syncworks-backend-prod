"""Private, explicit opt-in pilot intake, separate from assigned customer leads."""
import uuid
from django.db import models
from django.db.models import Q


class PilotInterest(models.Model):
    class Intent(models.TextChoices):
        HOUSEHOLD = "HOUSEHOLD", "Household"
        BUSINESS = "BUSINESS", "Business"

    class Stage(models.TextChoices):
        NEW = "NEW", "New"
        CONTACTED = "CONTACTED", "Contacted (manual)"
        QUALIFIED = "QUALIFIED", "Qualified"
        INVITED = "INVITED", "Invited (manual)"
        ONBOARDED = "ONBOARDED", "Onboarded (manual)"
        CLOSED = "CLOSED", "Closed / declined"

    email = models.EmailField()
    email_key = models.CharField(max_length=64, db_index=True)
    intent = models.CharField(max_length=12, choices=Intent.choices)
    name = models.CharField(max_length=100, blank=True, default="")
    company = models.CharField(max_length=120, blank=True, default="")
    locality = models.CharField(max_length=100, blank=True, default="")
    source = models.CharField(max_length=24, default="website")
    campaign = models.CharField(max_length=64, blank=True, default="")
    consent_version = models.CharField(max_length=24)
    consented_at = models.DateTimeField(auto_now_add=True)
    pilot_contact_allowed = models.BooleanField(default=True)
    pilot_withdrawn_at = models.DateTimeField(null=True, blank=True)
    marketing_opt_in = models.BooleanField(default=False)
    marketing_consented_at = models.DateTimeField(null=True, blank=True)
    marketing_withdrawn_at = models.DateTimeField(null=True, blank=True)
    next_follow_up_at = models.DateTimeField(null=True, blank=True, db_index=True)
    stage = models.CharField(max_length=16, choices=Stage.choices, default=Stage.NEW, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-consented_at", "-pk"]
        constraints = [models.UniqueConstraint(fields=["email", "intent"], name="unique_pilot_interest_email_intent")]


class PilotInterestRateBucket(models.Model):
    key = models.CharField(max_length=64, unique=True)
    started_at = models.DateTimeField(db_index=True)
    count = models.PositiveIntegerField(default=0)


class PilotInterestSuppression(models.Model):
    """Time-limited keyed email digest only, never the address or contact details."""
    email_key = models.CharField(max_length=64, unique=True)
    pilot_until = models.DateTimeField(null=True, blank=True, db_index=True)
    marketing_until = models.DateTimeField(null=True, blank=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)


class PilotInterestPrivacyReceipt(models.Model):
    """Non-identifying operational receipt; no email, digest, or record ID."""
    action = models.CharField(max_length=24)
    affected = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)


class PilotPrivacyChallenge(models.Model):
    """Scoped one-time verification; no plaintext email, code, IP or agent."""
    challenge_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    email_key = models.CharField(max_length=64, db_index=True)
    action = models.CharField(max_length=24)
    code_key = models.CharField(max_length=64)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    expires_at = models.DateTimeField(db_index=True)
    delivery_accepted_at = models.DateTimeField(null=True, blank=True)
    consumed_at = models.DateTimeField(null=True, blank=True)
    attempt_count = models.PositiveSmallIntegerField(default=0)


class PilotPrivacyRequest(models.Model):
    """Verified privacy review queue, never a second prospect or outreach dataset."""
    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    email_key = models.CharField(max_length=64, blank=True, default="", db_index=True)
    action = models.CharField(max_length=24)
    status = models.CharField(max_length=16, default="PENDING", db_index=True)
    verified_at = models.DateTimeField(auto_now_add=True, db_index=True)
    handled_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["verified_at", "pk"]
        constraints = [models.UniqueConstraint(fields=["email_key", "action"], condition=Q(status="PENDING"), name="unique_pending_pilot_privacy_scope")]
