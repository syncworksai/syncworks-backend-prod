from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("customer_health", "0003_forge_personal_profile"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="HealthUsagePeriod",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("period_start", models.DateTimeField()),
                ("period_end", models.DateTimeField()),
                ("ai_micros", models.PositiveBigIntegerField(default=0)),
                ("speech_micros", models.PositiveBigIntegerField(default=0)),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
            options={"constraints": [
                models.UniqueConstraint(fields=["user", "period_start"], name="health_usage_period_unique"),
                models.CheckConstraint(condition=models.Q(period_end__gt=models.F("period_start")), name="health_usage_period_order"),
            ]},
        ),
        migrations.CreateModel(
            name="HealthUsageReservation",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("request_id", models.UUIDField(unique=True)),
                ("channel", models.CharField(max_length=8, choices=[("ai", "AI"), ("speech", "Speech")])),
                ("reserved_micros", models.PositiveBigIntegerField()),
                ("settled_micros", models.PositiveBigIntegerField(null=True, blank=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("period", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to="customer_health.healthusageperiod")),
            ],
        ),
    ]
