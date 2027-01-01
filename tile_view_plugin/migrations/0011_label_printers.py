"""Add centralized LabelPrinter and LabelLayout models."""

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tile_view_plugin", "0010_reel_qty_accepted_event"),
    ]

    operations = [
        migrations.CreateModel(
            name="LabelPrinter",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("slug", models.CharField(max_length=48, unique=True)),
                ("name", models.CharField(max_length=100)),
                ("profile_id", models.CharField(default="dymo_lw450_twin_turbo", max_length=64)),
                (
                    "transport",
                    models.CharField(
                        choices=[
                            ("deferred", "Deferred (preview only)"),
                            ("dymo_usb", "Dymo USB (collector host)"),
                            ("dymo_usb_pi", "Dymo USB (Pi Reader relay)"),
                            ("brother_ql_net", "Brother QL Network (TCP/9100)"),
                            ("ipp_cups", "IPP / CUPS Queue"),
                        ],
                        default="deferred",
                        max_length=24,
                    ),
                ),
                ("address", models.CharField(blank=True, max_length=255)),
                ("roll", models.CharField(blank=True, default="left", max_length=12)),
                ("enabled", models.BooleanField(default=True)),
                ("is_default", models.BooleanField(default=False)),
                ("barcode_format", models.CharField(default="reel_prefix", max_length=24)),
                ("label_assignments", models.JSONField(blank=True, default=dict)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
            options={
                "ordering": ["-is_default", "name", "slug"],
            },
        ),
        migrations.CreateModel(
            name="LabelLayout",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("profile_id", models.CharField(max_length=64)),
                ("label_id", models.CharField(max_length=48)),
                ("name", models.CharField(blank=True, max_length=120)),
                ("definition", models.JSONField(default=dict)),
                ("enabled", models.BooleanField(default=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("updated_by_name", models.CharField(blank=True, max_length=150)),
            ],
            options={
                "ordering": ["profile_id", "label_id"],
                "constraints": [
                    models.UniqueConstraint(fields=("profile_id", "label_id"), name="tileview_unique_label_layout"),
                ],
            },
        ),
    ]
