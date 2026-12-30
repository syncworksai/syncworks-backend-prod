from __future__ import annotations

from django.conf import settings
from django.db import models


def default_dict() -> dict:
    return {}


def default_list() -> list:
    return []


class CustomerHealthProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_health_profile",
    )

    profile_json = models.JSONField(default=default_dict, blank=True)
    snapshot_json = models.JSONField(default=default_dict, blank=True)
    workouts_json = models.JSONField(default=default_list, blank=True)
    history_json = models.JSONField(default=default_list, blank=True)
    progress_json = models.JSONField(default=default_list, blank=True)
    devices_json = models.JSONField(default=default_list, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Customer Health Profile"
        verbose_name_plural = "Customer Health Profiles"
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        email = getattr(self.user, "email", "") or getattr(self.user, "username", "")
        return f"Customer Health Profile - {email}"

class CustomerHealthFeedback(models.Model):
    STATUS_OPEN = "OPEN"
    STATUS_REVIEWED = "REVIEWED"
    STATUS_CLOSED = "CLOSED"

    STATUS_CHOICES = [
        (STATUS_OPEN, "Open"),
        (STATUS_REVIEWED, "Reviewed"),
        (STATUS_CLOSED, "Closed"),
    ]

    SEVERITY_CHOICES = [
        ("Low", "Low"),
        ("Medium", "Medium"),
        ("High", "High"),
        ("Blocking", "Blocking"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="customer_health_feedback",
    )

    client_feedback_id = models.CharField(
        max_length=128,
        blank=True,
        db_index=True,
    )
    area = models.CharField(max_length=64, blank=True, default="General")
    severity = models.CharField(
        max_length=32,
        choices=SEVERITY_CHOICES,
        default="Medium",
    )
    message = models.TextField()
    status = models.CharField(
        max_length=32,
        choices=STATUS_CHOICES,
        default=STATUS_OPEN,
        db_index=True,
    )
    source = models.CharField(
        max_length=64,
        blank=True,
        default="health_web_beta",
    )
    page_path = models.CharField(max_length=500, blank=True)
    runtime_json = models.JSONField(default=default_dict, blank=True)
    extra_json = models.JSONField(default=default_dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Customer Health Feedback"
        verbose_name_plural = "Customer Health Feedback"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["status", "-created_at"]),
            models.Index(fields=["severity", "-created_at"]),
        ]

    def __str__(self) -> str:
        email = getattr(self.user, "email", "") or getattr(self.user, "username", "")
        return f"Health Feedback - {self.area} - {email}"


class ForgePersonalProfile(models.Model):
    """Separate founder-only personal coaching preferences; no Chief of Staff sharing."""
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="forge_personal_profile"
    )
    focus_areas = models.JSONField(default=default_list, blank=True)
    coaching_style = models.CharField(max_length=24, default="balanced")
    personal_vision = models.TextField(blank=True, default="")
    current_challenge = models.TextField(blank=True, default="")
    daily_practice = models.TextField(blank=True, default="")
    memory_enabled = models.BooleanField(default=False)
    assessment_completed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Forge Personal Profile"


class ForgeConversationEntry(models.Model):
    """Opt-in, user-owned dialogue history, isolated from Sync Assist."""
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="forge_conversation_entries"
    )
    chapter_key = models.CharField(max_length=100, db_index=True)
    role = models.CharField(max_length=12)
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["user", "chapter_key", "created_at"], name="forge_msg_owner_chapter_idx")]


class HealthUsagePeriod(models.Model):
    """Server-owned spending ledger; amounts are integer millionths of USD."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    period_start = models.DateTimeField()
    period_end = models.DateTimeField()
    ai_micros = models.PositiveBigIntegerField(default=0)
    speech_micros = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "period_start"], name="health_usage_period_unique"),
            models.CheckConstraint(condition=models.Q(period_end__gt=models.F("period_start")), name="health_usage_period_order"),
        ]


class HealthUsageReservation(models.Model):
    period = models.ForeignKey(HealthUsagePeriod, on_delete=models.CASCADE)
    request_id = models.UUIDField(unique=True)
    channel = models.CharField(max_length=8, choices=[("ai", "AI"), ("speech", "Speech")])
    reserved_micros = models.PositiveBigIntegerField()
    settled_micros = models.PositiveBigIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)


class SyncCoachPractice(models.Model):
    """Separate opt-in coaching checkpoint; no Forge or health history sharing."""
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="synccoach_practice",
    )
    practice_id = models.UUIDField(unique=True, editable=False)
    consent_version = models.CharField(max_length=32)
    category = models.CharField(max_length=32)
    goal = models.CharField(max_length=500)
    question = models.CharField(max_length=1000)
    stage = models.CharField(max_length=24, default="guided")
    revision = models.PositiveIntegerField(default=1)
    attempts = models.JSONField(default=default_list, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
