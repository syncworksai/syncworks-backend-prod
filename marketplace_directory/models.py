from django.conf import settings
from django.db import models
from django.core.validators import RegexValidator

class DirectoryListing(models.Model):
    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Research draft"
        VERIFIED = "VERIFIED", "Reviewed"
        PUBLISHED = "PUBLISHED", "Published"
        REMOVED = "REMOVED", "Removed"

    name = models.CharField(max_length=180)
    category = models.CharField(max_length=100)
    city = models.CharField(max_length=80)
    state = models.CharField(max_length=2, validators=[RegexValidator(r"^[A-Z]{2}$")])
    website = models.URLField(max_length=300, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    source_url = models.URLField(max_length=500)
    source_basis = models.CharField(max_length=24, choices=[("OWNER_SITE","Business website"),("OWNER_SUBMISSION","Owner submission"),("LICENSED","Licensed source")])
    identity_key = models.CharField(max_length=64, unique=True, editable=False)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.DRAFT, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    published_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        indexes = [models.Index(fields=["status", "state", "city", "category"], name="md_status_area_cat_idx")]

class ListingEvent(models.Model):
    listing = models.ForeignKey(DirectoryListing, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=24)
    created_at = models.DateTimeField(auto_now_add=True)


class DemandSignal(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL,on_delete=models.CASCADE,related_name="+")
    day = models.DateField(db_index=True)
    category_key = models.SlugField(max_length=140)
    city = models.CharField(max_length=80)
    state = models.CharField(max_length=2)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["user","day","category_key","city","state"],name="md_demand_daily_unique")]
