from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm_payments", "0002_paymentmigrationplan")]
    operations = [migrations.AddField(model_name="pmcollectionsetup", name="processing_fee_payer", field=models.CharField(choices=[("BUSINESS", "Business absorbs processing fees"), ("TENANT", "Tenant pays eligible processing fees")], default="BUSINESS", max_length=8))]
