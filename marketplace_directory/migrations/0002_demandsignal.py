from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion

class Migration(migrations.Migration):
    dependencies = [("marketplace_directory","0001_initial"), migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(name="DemandSignal",fields=[
            ("id",models.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name="ID")),
            ("day",models.DateField(db_index=True)),
            ("category_key",models.SlugField(max_length=140)),
            ("city",models.CharField(max_length=80)),
            ("state",models.CharField(max_length=2)),
            ("user",models.ForeignKey(on_delete=django.db.models.deletion.CASCADE,related_name="+",to=settings.AUTH_USER_MODEL)),
        ],options={"constraints":[models.UniqueConstraint(fields=["user","day","category_key","city","state"],name="md_demand_daily_unique")]}),
    ]
