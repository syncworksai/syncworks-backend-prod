from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    initial = True
    dependencies = [migrations.swappable_dependency(settings.AUTH_USER_MODEL)]
    operations = [
        migrations.CreateModel(
            name="AccessState",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True,
                                           serialize=False, verbose_name="ID")),
                ("pin_hash", models.CharField(blank=True, default="", max_length=255)),
                ("failures", models.PositiveSmallIntegerField(default=0)),
                ("blocked_until", models.DateTimeField(blank=True, null=True)),
                ("login_digest", models.CharField(blank=True, default="", max_length=64)),
                ("grant_digest", models.CharField(blank=True, default="", max_length=64)),
                ("idle_until", models.DateTimeField(blank=True, null=True)),
                ("account", models.OneToOneField(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name="secondary_access_state",
                    to=settings.AUTH_USER_MODEL)),
            ],
        ),
    ]
