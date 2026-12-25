"""Plugin-owned filament reel identity, retirement and estimate records.

Rows are never deleted. Stock and part links use SET_NULL with snapshots so history
outlives InvenTree stock items.
"""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_LENGTH = 4
CODE_PATTERN = r"^[A-HJ-NP-Z2-9]{4}$"


class Kind(models.TextChoices):
    SPOOL = "spool", "Spool"
    REFILL = "refill", "Refill"


class AppendOnly(models.Model):
    """Records that may be created but never changed or deleted."""

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if self.pk is not None and not self._state.adding:
            raise ValidationError("This filament history record cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("This filament history record cannot be deleted.")


class FilamentReel(models.Model):
    class Status(models.TextChoices):
        ACTIVE = "active", "Active"
        RETIRED = "retired", "Retired"
        VOIDED = "voided", "Voided"

    class Origin(models.TextChoices):
        OPENED = "opened", "Opened from sealed stock"
        REGISTERED = "registered", "Registered from opened stock"

    code = models.CharField(max_length=CODE_LENGTH, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE, db_index=True)
    stock_item = models.ForeignKey(
        "stock.StockItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="filament_reels",
    )
    stock_item_pk = models.PositiveIntegerField()
    part = models.ForeignKey("part.Part", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    part_pk = models.PositiveIntegerField(db_index=True)
    part_name = models.CharField(max_length=250)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    unit = models.CharField(max_length=50, blank=True)
    registered_quantity = models.DecimalField(max_digits=15, decimal_places=5)
    location_pk = models.PositiveIntegerField(null=True, blank=True)
    location_name = models.CharField(max_length=250, blank=True)
    origin = models.CharField(max_length=12, choices=Origin.choices)
    source = models.CharField(max_length=30, default="dashboard")
    registered_at = models.DateTimeField(default=timezone.now)
    registered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    registered_by_name = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["code"]
        constraints = [
            models.UniqueConstraint(
                fields=["stock_item"], condition=Q(status="active"), name="tileview_one_active_reel_per_stock",
            ),
            models.CheckConstraint(condition=Q(code__regex=CODE_PATTERN), name="tileview_reel_code_format"),
        ]

    def __str__(self):
        return self.code

    def delete(self, *args, **kwargs):
        raise ValidationError("Filament reel IDs are never deleted. Void the reel instead.")


class ReelEvent(AppendOnly):
    class Action(models.TextChoices):
        OPENED = "opened", "Opened"
        REGISTERED = "registered", "Registered"
        RETIRED = "retired", "Retired"
        REVERSED = "reversed", "Retirement reversed"
        RELINKED = "relinked", "Stock link corrected"
        VOIDED = "voided", "Voided"
        REMAINING = "remaining", "Remaining estimate"
        DISMISSED = "dismissed", "Low alert dismissed"

    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="events")
    action = models.CharField(max_length=12, choices=Action.choices)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    user_name = models.CharField(max_length=150, blank=True)
    source = models.CharField(max_length=30, default="dashboard")
    reason = models.TextField(blank=True)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["created_at", "pk"]


class ReelRetirement(AppendOnly):
    class Reason(models.TextChoices):
        CONSUMED = "consumed", "Fully consumed"
        DAMAGED = "damaged", "Damaged/unusable"
        OTHER = "other", "Other"

    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="retirements")
    retired_at = models.DateTimeField(default=timezone.now, db_index=True)
    retired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    retired_by_name = models.CharField(max_length=150, blank=True)
    source = models.CharField(max_length=30, default="dashboard")
    reason = models.CharField(max_length=10, choices=Reason.choices)
    note = models.TextField(blank=True)
    quantity = models.DecimalField(max_digits=15, decimal_places=5)
    unit = models.CharField(max_length=50, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    part = models.ForeignKey("part.Part", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    part_pk = models.PositiveIntegerField(db_index=True)
    part_name = models.CharField(max_length=250)
    stock_item = models.ForeignKey(
        "stock.StockItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    stock_item_pk = models.PositiveIntegerField()
    location_pk = models.PositiveIntegerField(null=True, blank=True)
    location_name = models.CharField(max_length=250, blank=True)
    stock_deleted = models.BooleanField(default=False)

    class Meta:
        ordering = ["-retired_at", "-pk"]


class RetirementReversal(AppendOnly):
    retirement = models.OneToOneField(ReelRetirement, on_delete=models.PROTECT, related_name="reversal")
    reversed_at = models.DateTimeField(default=timezone.now)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    reversed_by_name = models.CharField(max_length=150, blank=True)
    reason = models.TextField()
    stock_item_pk = models.PositiveIntegerField()
    replacement = models.BooleanField(default=False)


class RemainingReading(AppendOnly):
    class Mode(models.TextChoices):
        KG = "kg", "Remaining kg"
        PERCENT = "percent", "Remaining percent"

    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="readings")
    recorded_at = models.DateTimeField(default=timezone.now)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    recorded_by_name = models.CharField(max_length=150, blank=True)
    mode = models.CharField(max_length=8, choices=Mode.choices)
    entered_value = models.DecimalField(max_digits=15, decimal_places=5)
    fraction = models.DecimalField(max_digits=6, decimal_places=5)

    class Meta:
        ordering = ["recorded_at", "pk"]


class LowAlertDismissal(AppendOnly):
    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="dismissals")
    reading = models.ForeignKey(RemainingReading, on_delete=models.PROTECT, related_name="+")
    fraction = models.DecimalField(max_digits=6, decimal_places=5)
    dismissed_at = models.DateTimeField(default=timezone.now)
    dismissed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    dismissed_by_name = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["dismissed_at", "pk"]
