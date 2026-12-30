from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("user_accounts", "0146_prepared_business_invite")]
    operations = [
        migrations.CreateModel(
            name="BusinessLeadEntitlement",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("plan", models.CharField(blank=True, choices=[("LEADS", "Leads"), ("FULL", "Full Business")], default="", max_length=12)),
                ("state", models.CharField(choices=[("HELD", "No verified entitlement"), ("VERIFIED", "Provider-verified")], default="HELD", max_length=12)),
                ("requested_plan", models.CharField(blank=True, choices=[("LEADS", "Leads"), ("FULL", "Full Business")], default="", max_length=12)),
                ("provider_subscription_id", models.CharField(blank=True, max_length=255, null=True, unique=True)),
                ("provider_price_id", models.CharField(blank=True, default="", max_length=255)),
                ("verified_at", models.DateTimeField(blank=True, null=True)),
                ("verified_through", models.DateTimeField(blank=True, null=True)),
                ("alert_consent_address", models.EmailField(blank=True, default="", max_length=254)),
                ("alert_consent_at", models.DateTimeField(blank=True, null=True)),
                ("business", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="lead_entitlement", to="user_accounts.business")),
                ("alert_consent_owner", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="business_lead_alert_consents", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="BusinessLeadAlertOutbox",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("channel", models.CharField(default="EMAIL", max_length=12)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("business", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="lead_alert_outbox", to="user_accounts.business")),
                ("ticket", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="lead_alert_outbox", to="user_accounts.ticket")),
            ],
            options={"constraints": [models.UniqueConstraint(fields=("business", "ticket", "channel"), name="uniq_business_ticket_lead_alert_channel")]},
        ),
    ]
