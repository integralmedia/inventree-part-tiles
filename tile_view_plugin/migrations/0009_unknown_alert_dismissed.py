from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tile_view_plugin", "0008_collector_commands"),
    ]

    operations = [
        migrations.AddField(
            model_name="filamentreel",
            name="unknown_alert_dismissed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
