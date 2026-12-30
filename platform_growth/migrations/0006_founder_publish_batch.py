from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies=[("platform_growth","0005_founder_business_mailbox"),migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations=[
        migrations.AddField(model_name="growthoauthtoken",name="encrypted_publishing_token",field=models.TextField(blank=True,default="")),
        migrations.AddField(model_name="growthoauthtoken",name="publishing_grant",field=models.JSONField(blank=True,default=dict)),
        migrations.CreateModel(name="FounderPublishBatch",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("created_at",models.DateTimeField(auto_now_add=True)),("updated_at",models.DateTimeField(auto_now=True)),
            ("manifest_hash",models.CharField(max_length=64)),("status",models.CharField(default="DRAFT",max_length=20)),
            ("approved_at",models.DateTimeField(blank=True,null=True)),("external_schedule_reviewed",models.BooleanField(default=False)),
            ("owner",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="+",to=settings.AUTH_USER_MODEL)),
        ]),
        migrations.CreateModel(name="FounderPublishEntry",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("created_at",models.DateTimeField(auto_now_add=True)),("updated_at",models.DateTimeField(auto_now=True)),
            ("platform",models.CharField(max_length=12)),("page_id",models.CharField(max_length=64)),("account_id",models.CharField(max_length=64)),
            ("run_at",models.DateTimeField()),("caption",models.TextField()),("asset_url",models.URLField(blank=True,max_length=500)),
            ("asset_sha256",models.CharField(blank=True,max_length=64)),("slot_key",models.CharField(max_length=64)),
            ("manual",models.BooleanField(default=False)),("manual_receipt",models.CharField(blank=True,max_length=180)),
            ("ai_generated",models.BooleanField(default=False)),("status",models.CharField(default="DRAFT",max_length=24)),
            ("attempt_id",models.UUIDField(blank=True,null=True,unique=True)),("attempted_at",models.DateTimeField(blank=True,null=True)),
            ("container_id",models.CharField(blank=True,max_length=180)),("external_id",models.CharField(blank=True,max_length=180)),
            ("reconciliation_receipt",models.CharField(blank=True,max_length=180)),("last_error",models.CharField(blank=True,max_length=180)),
            ("batch",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="entries",to="platform_growth.founderpublishbatch")),
            ("connection",models.ForeignKey(null=True,on_delete=django.db.models.deletion.SET_NULL,related_name="+",to="platform_growth.growthchannelconnection")),
            ("job",models.OneToOneField(blank=True,null=True,on_delete=django.db.models.deletion.SET_NULL,related_name="founder_publish_entry",to="platform_growth.growthscheduledpostjob")),
        ],options={"constraints":[models.UniqueConstraint(fields=("slot_key",),condition=~models.Q(status="CANCELED"),name="uniq_founder_pub_active_slot")]}),
    ]
