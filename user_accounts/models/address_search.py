"""Dedicated held-only provider attempt quota. No automatic scope provisioning."""
from django.db import models


class AddressSearchQuotaScope(models.Model):
    scope = models.CharField(max_length=40, primary_key=True)
    enabled = models.BooleanField(default=False)
    canonical_service_id = models.CharField(max_length=80)
    database_binding_hash = models.CharField(max_length=64)
    credential_hash = models.CharField(max_length=64)
    scope_secret_hash = models.CharField(max_length=64)
    verified_plan = models.CharField(max_length=16, default="")
    verified_free_daily_credits = models.PositiveIntegerField(default=0)
    isolated_account_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    approval_expires_at = models.DateTimeField(null=True, blank=True)
    max_attempts = models.PositiveIntegerField(default=500)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(max_attempts__gte=1, max_attempts__lte=500), name="addr_quota_max_500"),
            models.CheckConstraint(condition=models.Q(scope="geoapify-address-v1"), name="addr_quota_single_scope"),
        ]


class AddressSearchAttempt(models.Model):
    """Only attempt identity/digests/time; never store addresses or response bodies."""
    scope = models.ForeignKey(AddressSearchQuotaScope, on_delete=models.PROTECT)
    request_id = models.UUIDField(unique=True)
    account_digest = models.CharField(max_length=64)
    session_digest = models.CharField(max_length=64)
    reserved_at = models.DateTimeField()

    class Meta:
        indexes = [
            models.Index(fields=["scope", "reserved_at"], name="addr_attempt_scope_time"),
            models.Index(fields=["scope", "account_digest", "reserved_at"], name="addr_attempt_account_time"),
            models.Index(fields=["scope", "session_digest", "reserved_at"], name="addr_attempt_session_time"),
        ]
