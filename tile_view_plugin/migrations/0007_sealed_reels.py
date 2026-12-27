from django.db import migrations, models
from django.db.models import F


def existing_reels_are_opened(apps, schema_editor):
    apps.get_model("tile_view_plugin", "FilamentReel").objects.update(opened_at=F("registered_at"))


class Migration(migrations.Migration):

    dependencies = [
        ('tile_view_plugin', '0006_slot_locations'),
    ]

    operations = [
        migrations.AddField(
            model_name='filamentreel',
            name='opened_at',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name='filamentreel',
            name='origin',
            field=models.CharField(choices=[('opened', 'Opened from sealed stock'), ('registered', 'Registered from opened stock'), ('sealed', 'Labelled while sealed')], max_length=12),
        ),
        migrations.AlterField(
            model_name='reelevent',
            name='action',
            field=models.CharField(choices=[('opened', 'Opened'), ('registered', 'Registered'), ('retired', 'Retired'), ('reversed', 'Retirement reversed'), ('relinked', 'Stock link corrected'), ('voided', 'Voided'), ('remaining', 'Remaining estimate'), ('dismissed', 'Low alert dismissed'), ('tagged', 'Printer tag linked'), ('untagged', 'Printer tag unlinked'), ('split', 'Extra packages split off'), ('confirmed', 'Confirmed as one package'), ('stock_split', 'Stock split in InvenTree'), ('stock_merged', 'Stock merged in InvenTree'), ('moved', 'Moved'), ('shelved', 'Shelved'), ('sealed', 'Marked sealed')], max_length=12),
        ),
        migrations.RunPython(existing_reels_are_opened, migrations.RunPython.noop),
    ]
