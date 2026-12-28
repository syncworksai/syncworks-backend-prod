from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies=[("feature_entitlements","0001_initial"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.CreateModel(name="PersonalAIBudget",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("period",models.CharField(max_length=7)),("ceiling_cents",models.PositiveIntegerField()),("reserved_cents",models.PositiveIntegerField(default=0)),("spent_cents",models.PositiveIntegerField(default=0)),
            ("user",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="personal_ai_budgets",to=settings.AUTH_USER_MODEL)),
        ],options={"constraints":[models.UniqueConstraint(fields=("user","period"),name="unique_personal_ai_month")]}),
        migrations.CreateModel(name="PersonalAIRequest",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("request_id",models.UUIDField()),("question_hash",models.CharField(max_length=64)),("model",models.CharField(max_length=120)),
            ("input_rate",models.DecimalField(max_digits=12,decimal_places=6)),("output_rate",models.DecimalField(max_digits=12,decimal_places=6)),
            ("reserved_cents",models.PositiveIntegerField()),("settled_cents",models.PositiveIntegerField(default=0)),
            ("state",models.CharField(max_length=16,default="RESERVED",choices=[("RESERVED","Reserved"),("COMPLETE","Complete"),("UNCERTAIN","Uncertain")])),
            ("question",models.TextField(blank=True)),("answer",models.TextField(blank=True)),("created_at",models.DateTimeField(auto_now_add=True)),("completed_at",models.DateTimeField(blank=True,null=True)),
            ("user",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="personal_ai_requests",to=settings.AUTH_USER_MODEL)),
            ("budget",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="requests",to="feature_entitlements.personalaibudget")),
        ],options={"constraints":[models.UniqueConstraint(fields=("user","request_id"),name="unique_personal_ai_request")]}),
    ]
