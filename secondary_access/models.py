"""Isolated access-control state; deliberately not registered with admin."""
from django.conf import settings
from django.db import models


class AccessState(models.Model):
    account = models.OneToOneField(settings.AUTH_USER_MODEL,
                                   on_delete=models.CASCADE,
                                   related_name="secondary_access_state")
    pin_hash = models.CharField(max_length=255, blank=True, default="")
    failures = models.PositiveSmallIntegerField(default=0)
    blocked_until = models.DateTimeField(null=True, blank=True)
    login_digest = models.CharField(max_length=64, blank=True, default="")
    grant_digest = models.CharField(max_length=64, blank=True, default="")
    idle_until = models.DateTimeField(null=True, blank=True)
