"""Give each existing sync state a starting publication revision."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("quote_sync", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="quotesyncstate",
            name="revision",
            field=models.PositiveBigIntegerField(default=0, editable=False),
        ),
    ]
