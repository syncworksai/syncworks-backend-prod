from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("user_accounts", "0143_invoice_postgres_empty_legacy_alignment")]
    operations = [
        migrations.CreateModel(
            name="PlatformBusinessOutreachClassification",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("kind", models.CharField(choices=[("UNCLASSIFIED", "Unclassified"), ("REAL_BUSINESS", "Real business"), ("PILOT", "Pilot business"), ("TEST", "Test business"), ("INTERNAL", "Internal"), ("DEMO", "Demo"), ("EXCLUDED", "Excluded")], default="UNCLASSIFIED", max_length=32)),
                ("note", models.TextField(blank=True)),
                ("classified_at", models.DateTimeField(blank=True, null=True)),
                ("business", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="outreach_classification", to="user_accounts.business")),
                ("classified_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="platform_business_outreach_classifications_made", to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
