from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies=[("user_accounts","0145_businessmember_workspace_hidden")]
    operations=[migrations.CreateModel(name="PreparedBusinessInvite",fields=[
        ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
        ("token_hash",models.CharField(max_length=64,unique=True)),("intended_email_hash",models.CharField(max_length=64)),
        ("expires_at",models.DateTimeField()),("revoked_at",models.DateTimeField(blank=True,null=True)),("claimed_at",models.DateTimeField(blank=True,null=True)),("created_at",models.DateTimeField(auto_now_add=True)),
        ("prospect",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="prepared_invites",to="user_accounts.platformbusinessprospect")),
        ("claimed_by",models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.SET_NULL,related_name="prepared_business_invites",to=settings.AUTH_USER_MODEL)),
        ("created_by",models.ForeignKey(blank=True,null=True,on_delete=django.db.models.deletion.SET_NULL,related_name="prepared_business_invites_created",to=settings.AUTH_USER_MODEL)),
    ],options={"ordering":["-created_at"]})]
