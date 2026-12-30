import uuid
from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):
    dependencies = [("user_accounts", "0146_prepared_business_invite")]
    operations = [
        migrations.CreateModel(
            name="PilotInterest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("email", models.EmailField(max_length=254)),
                ("email_key", models.CharField(db_index=True, max_length=64)),
                ("intent", models.CharField(choices=[("HOUSEHOLD", "Household"), ("BUSINESS", "Business")], max_length=12)),
                ("name", models.CharField(blank=True, default="", max_length=100)),
                ("company", models.CharField(blank=True, default="", max_length=120)),
                ("locality", models.CharField(blank=True, default="", max_length=100)),
                ("source", models.CharField(default="website", max_length=24)),
                ("campaign", models.CharField(blank=True, default="", max_length=64)),
                ("consent_version", models.CharField(max_length=24)),
                ("consented_at", models.DateTimeField(auto_now_add=True)),
                ("pilot_contact_allowed", models.BooleanField(default=True)),
                ("pilot_withdrawn_at", models.DateTimeField(blank=True, null=True)),
                ("marketing_opt_in", models.BooleanField(default=False)),
                ("marketing_consented_at", models.DateTimeField(blank=True, null=True)),
                ("marketing_withdrawn_at", models.DateTimeField(blank=True, null=True)),
                ("next_follow_up_at", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("stage", models.CharField(choices=[("NEW","New"),("CONTACTED","Contacted (manual)"),("QUALIFIED","Qualified"),("INVITED","Invited (manual)"),("ONBOARDED","Onboarded (manual)"),("CLOSED","Closed / declined")], db_index=True, default="NEW", max_length=16)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={"ordering": ["-consented_at", "-pk"]},
        ),
        migrations.AddConstraint(model_name="pilotinterest", constraint=models.UniqueConstraint(fields=("email","intent"), name="unique_pilot_interest_email_intent")),
        migrations.CreateModel(
            name="PilotInterestRateBucket",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("key", models.CharField(max_length=64, unique=True)),
                ("started_at", models.DateTimeField(db_index=True)),
                ("count", models.PositiveIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="PilotInterestSuppression",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("email_key", models.CharField(max_length=64, unique=True)),
                ("pilot_until", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("marketing_until", models.DateTimeField(blank=True, db_index=True, null=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.CreateModel(
            name="PilotInterestPrivacyReceipt",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(max_length=24)),
                ("affected", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
            ],
        ),
        migrations.CreateModel(
            name="PilotPrivacyChallenge",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("challenge_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("email_key", models.CharField(db_index=True, max_length=64)),
                ("action", models.CharField(max_length=24)),
                ("code_key", models.CharField(max_length=64)),
                ("created_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("expires_at", models.DateTimeField(db_index=True)),
                ("delivery_accepted_at", models.DateTimeField(blank=True, null=True)),
                ("consumed_at", models.DateTimeField(blank=True, null=True)),
                ("attempt_count", models.PositiveSmallIntegerField(default=0)),
            ],
        ),
        migrations.CreateModel(
            name="PilotPrivacyRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("request_id", models.UUIDField(default=uuid.uuid4, editable=False, unique=True)),
                ("email_key", models.CharField(blank=True, db_index=True, default="", max_length=64)),
                ("action", models.CharField(max_length=24)),
                ("status", models.CharField(db_index=True, default="PENDING", max_length=16)),
                ("verified_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("handled_at", models.DateTimeField(blank=True, db_index=True, null=True)),
            ],
            options={"ordering": ["verified_at", "pk"]},
        ),
        migrations.AddConstraint(model_name="pilotprivacyrequest", constraint=models.UniqueConstraint(fields=("email_key","action"), condition=Q(status="PENDING"), name="unique_pending_pilot_privacy_scope")),
    ]
