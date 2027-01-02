"""Add LocationLayout geometry model and FilamentReel rfid_deferred_at / label_printed_at fields."""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("stock", "0130_delete_stockitemtracking"),
        ("tile_view_plugin", "0012_reel_no_rfid_tag"),
    ]

    operations = [
        migrations.AddField(
            model_name="filamentreel",
            name="rfid_deferred_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="filamentreel",
            name="label_printed_at",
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
                    ("rfid_deferred", "RFID deferred (sealed)"),
                    ("label_printed", "Label printed"),
                ],
                max_length=20,
            ),
        ),
        migrations.CreateModel(
            name="LocationLayout",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "layout_type",
                    models.CharField(
                        choices=[("shelf", "Shelf"), ("rack", "Rack"), ("bin", "Bin")],
                        default="shelf",
                        max_length=12,
                    ),
                ),
                ("width_in", models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
                ("depth_in", models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
                ("usable_height_in", models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
                ("rack_column_rows", models.JSONField(blank=True, default=list)),
                (
                    "orientation_mode",
                    models.CharField(
                        choices=[
                            ("auto", "Auto (on-edge, flat overflow)"),
                            ("on_edge", "On-edge (spine out)"),
                            ("flat", "Flat stacked"),
                            ("mixed", "Mixed"),
                        ],
                        default="auto",
                        max_length=12,
                    ),
                ),
                ("notes", models.CharField(blank=True, max_length=200)),
                ("cached_preview_hash", models.CharField(blank=True, default="", max_length=64)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "location",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="tileview_layout",
                        to="stock.stocklocation",
                    ),
                ),
            ],
            options={
                "ordering": ["location_id"],
            },
        ),
    ]
