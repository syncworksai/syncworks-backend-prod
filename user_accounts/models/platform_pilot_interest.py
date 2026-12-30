"""Private, explicit opt-in pilot intake, separate from assigned customer leads."""
from django.db import models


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
    intent = models.CharField(max_length=12, choices=Intent.choices)
    name = models.CharField(max_length=100, blank=True, default="")
    company = models.CharField(max_length=120, blank=True, default="")
    locality = models.CharField(max_length=100, blank=True, default="")
    source = models.CharField(max_length=24, default="website")
    campaign = models.CharField(max_length=64, blank=True, default="")
    consent_version = models.CharField(max_length=24)
    consented_at = models.DateTimeField(auto_now_add=True)
    marketing_opt_in = models.BooleanField(default=False)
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
