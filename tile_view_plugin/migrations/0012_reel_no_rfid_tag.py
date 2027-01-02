"""Track explicit 'no RFID tag' flag and event action on FilamentReel."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tile_view_plugin", "0011_label_printers"),
    ]

    operations = [
        migrations.AddField(
            model_name="filamentreel",
            name="no_rfid_tag_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="reelevent",
            name="action",
            field=models.CharField(
                choices=[
                    ("opened", "Opened"),
                    ("registered", "Registered"),
                    ("retired", "Retired"),
                    ("reversed", "Retirement reversed"),
                    ("relinked", "Stock link corrected"),
                    ("voided", "Voided"),
                    ("remaining", "Remaining estimate"),
                    ("dismissed", "Low alert dismissed"),
                    ("tagged", "Printer tag linked"),
                    ("untagged", "Printer tag unlinked"),
                    ("split", "Extra packages split off"),
                    ("confirmed", "Confirmed as one package"),
                    ("stock_split", "Stock split in InvenTree"),
                    ("stock_merged", "Stock merged in InvenTree"),
                    ("moved", "Moved"),
                    ("shelved", "Shelved"),
                    ("sealed", "Marked sealed"),
                    ("qty_accepted", "Quantity change accepted"),
                    ("no_rfid", "No RFID tag marked"),
                ],
                max_length=12,
            ),
        ),
    ]
