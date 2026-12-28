from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [("user_accounts", "0144_business_outreach_classification")]
    operations = [migrations.AddField(model_name="businessmember", name="workspace_hidden", field=models.BooleanField(default=False))]
