from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import uuid


class Migration(migrations.Migration):
    dependencies = [
        ("platform_growth", "0004_growth_oauth_expiry_state_sync"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(
            name="FounderBusinessMailbox",
            fields=[
                ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
                ("revision",models.UUIDField(default=uuid.uuid4)),
                ("pending_verifier",models.TextField(blank=True,default="")),
                ("pending_until",models.DateTimeField(blank=True,null=True)),
                ("encrypted_credentials",models.TextField(blank=True,default="")),
                ("verified_at",models.DateTimeField(blank=True,null=True)),
                ("updated_at",models.DateTimeField(auto_now=True)),
                ("owner",models.OneToOneField(on_delete=django.db.models.deletion.CASCADE,related_name="+",to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
