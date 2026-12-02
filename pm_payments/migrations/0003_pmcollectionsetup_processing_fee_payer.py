from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("pm_payments", "0003_alter_paymentmigrationplan_id_and_more")]
    operations = [migrations.AddField(model_name="pmcollectionsetup", name="processing_fee_payer", field=models.CharField(choices=[("BUSINESS", "Business absorbs processing fees"), ("TENANT", "Tenant pays eligible processing fees")], default="BUSINESS", max_length=8))]
