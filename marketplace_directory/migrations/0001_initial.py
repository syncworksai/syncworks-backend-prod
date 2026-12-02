from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.core.validators

class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="DirectoryListing", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("name", models.CharField(max_length=180)),
            ("category", models.CharField(max_length=100)),
            ("city", models.CharField(max_length=80)),
            ("state", models.CharField(max_length=2, validators=[django.core.validators.RegexValidator("^[A-Z]{2}$")])),
            ("website", models.URLField(blank=True, max_length=300)),
            ("phone", models.CharField(blank=True, max_length=32)),
            ("source_url", models.URLField(max_length=500)),
            ("source_basis", models.CharField(max_length=24, choices=[("OWNER_SITE","Business website"),("OWNER_SUBMISSION","Owner submission"),("LICENSED","Licensed source")])),
            ("identity_key", models.CharField(max_length=64, unique=True, editable=False)),
            ("status", models.CharField(max_length=16, db_index=True, default="DRAFT", choices=[("DRAFT","Research draft"),("VERIFIED","Reviewed"),("PUBLISHED","Published"),("REMOVED","Removed")])),
            ("reviewed_at", models.DateTimeField(blank=True, null=True)),
            ("published_at", models.DateTimeField(blank=True, null=True)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("updated_at", models.DateTimeField(auto_now=True)),
            ("created_by", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ("reviewed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
        ], options={"ordering":["name","id"],"indexes":[models.Index(fields=["status","state","city","category"], name="md_status_area_cat_idx")]}),
        migrations.CreateModel(name="ListingEvent", fields=[
            ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
            ("action", models.CharField(max_length=24)),
            ("created_at", models.DateTimeField(auto_now_add=True)),
            ("actor", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL)),
            ("listing", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="events", to="marketplace_directory.directorylisting")),
        ]),
    ]
