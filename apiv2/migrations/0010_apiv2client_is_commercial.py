from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("apiv2", "0009_apiv2client_require_pkce"),
    ]

    operations = [
        migrations.AddField(
            model_name="apiv2client",
            name="is_commercial",
            field=models.BooleanField(default=False),
        ),
    ]
