from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import customer_health.models


class Migration(migrations.Migration):
    dependencies = [
        ("customer_health", "0004_health_usage"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="SyncCoachPractice",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("practice_id", models.UUIDField(editable=False, unique=True)),
                ("consent_version", models.CharField(max_length=32)),
                ("category", models.CharField(max_length=32)),
                ("goal", models.CharField(max_length=500)),
                ("question", models.CharField(max_length=1000)),
                ("stage", models.CharField(default="guided", max_length=24)),
                ("revision", models.PositiveIntegerField(default=1)),
                ("attempts", models.JSONField(blank=True, default=customer_health.models.default_list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="synccoach_practice", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
