"""Held named-business advance ride pilot. No booking, dispatch or payment model."""
from uuid import uuid4
from django.conf import settings
from django.db import models


class AdvanceRidePolicy(models.Model):
    business = models.OneToOneField("user_accounts.Business", on_delete=models.CASCADE, related_name="advance_ride_policy")
    public_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    # An operator cannot turn this on solely by choosing a service in onboarding.
    pilot_approved = models.BooleanField(default=False)
    enabled = models.BooleanField(default=False)
    network_opt_in = models.BooleanField(default=False)
    timezone_name = models.CharField(max_length=80, blank=True, default="")
    preceding_day_cutoff = models.TimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(enabled=False) | (models.Q(pilot_approved=True, preceding_day_cutoff__isnull=False) & ~models.Q(timezone_name="")), name="ua_ride_enabled_requires_approval"), models.CheckConstraint(condition=models.Q(network_opt_in=False) | models.Q(enabled=True,pilot_approved=True),name="ua_ride_network_requires_opt_in")]


class AdvanceRideRequest(models.Model):
    class Status(models.TextChoices):
        REQUESTED = "REQUESTED", "Requested"
        ACCEPTED = "ACCEPTED", "Accepted by business"
        DECLINED = "DECLINED", "Declined by business"

    public_id = models.UUIDField(default=uuid4, unique=True, editable=False)
    policy = models.ForeignKey(AdvanceRidePolicy, on_delete=models.PROTECT, related_name="requests")
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="advance_ride_requests")
    submission_key = models.UUIDField()
    fingerprint = models.CharField(max_length=64)
    pickup_address = models.CharField(max_length=240)
    pickup_zip = models.CharField(max_length=5,blank=True,default="")
    destination_zip = models.CharField(max_length=5,blank=True,default="")
    source = models.CharField(max_length=8,choices=[("SAVED","Saved provider"),("NETWORK","Opted-in named network provider")],blank=True,default="")
    policy_revision_snapshot = models.DateTimeField(null=True,blank=True)
    dropoff_address = models.CharField(max_length=240)
    luggage_count = models.PositiveSmallIntegerField(null=True, blank=True)
    contact_phone = models.CharField(max_length=20, blank=True, default="")
    contact_share_consent = models.BooleanField(default=False)
    requested_date = models.DateField()
    requested_time = models.TimeField()
    requested_start = models.DateTimeField()
    timezone_name = models.CharField(max_length=80)
    preceding_day_cutoff = models.TimeField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.REQUESTED, db_index=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="advance_ride_decisions")
    decided_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["customer", "submission_key"], name="ua_ride_customer_submission_key"), models.CheckConstraint(condition=(models.Q(status="REQUESTED",decided_at__isnull=True,decided_by__isnull=True) | models.Q(status__in=["ACCEPTED","DECLINED"],decided_at__isnull=False)), name="ua_ride_decision_state_valid"), models.CheckConstraint(condition=(models.Q(contact_phone="",contact_share_consent=False) | (~models.Q(contact_phone="") & models.Q(contact_share_consent=True))), name="ua_ride_contact_consent_valid"), models.CheckConstraint(condition=(models.Q(source="",pickup_zip="",destination_zip="",policy_revision_snapshot__isnull=True) | (models.Q(source__in=["SAVED","NETWORK"],policy_revision_snapshot__isnull=False) & ~models.Q(pickup_zip="") & ~models.Q(destination_zip=""))), name="ua_ride_reviewed_scope_valid"), models.CheckConstraint(condition=models.Q(luggage_count__isnull=True) | models.Q(luggage_count__gte=0,luggage_count__lte=20),name="ua_ride_luggage_count_range")]
        indexes = [models.Index(fields=["policy", "status", "requested_start"], name="ua_ride_owner_queue_idx"), models.Index(fields=["customer", "created_at"], name="ua_ride_customer_history_idx")]
