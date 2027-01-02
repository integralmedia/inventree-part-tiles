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
        SEALED = "sealed", "Labelled while sealed"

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
    # Empty while the package is still sealed; sealed reels may be stored anywhere, opened ones live in the opened tree.
    opened_at = models.DateTimeField(null=True, blank=True)
    # A kg reel above 1 kg is flagged as possibly several packages until someone states it is one.
    single_package = models.BooleanField(default=False)
    # The shelf the reel was last put on, suggested when it next needs shelving.
    home_location = models.ForeignKey(
        "stock.StockLocation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    home_location_name = models.CharField(max_length=250, blank=True)
    # When the reel was last moved to the Unloaded queue; cleared once it is shelved or loaded.
    unloaded_at = models.DateTimeField(null=True, blank=True)
    unloaded_notified_at = models.DateTimeField(null=True, blank=True)
    # When a user explicitly cleared the "Unknown Remaining" alert while the reel had no readings.
    unknown_alert_dismissed_at = models.DateTimeField(null=True, blank=True)
    # Set when a user explicitly records that this reel has no RFID tag associated with it.
    no_rfid_tag_at = models.DateTimeField(null=True, blank=True)
    # Set when RFID is unreadable through sealed packaging; auto-cleared on link, open, or no_rfid_tag.
    rfid_deferred_at = models.DateTimeField(null=True, blank=True)
    # Stamped when a label print job succeeds for this reel.
    label_printed_at = models.DateTimeField(null=True, blank=True)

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

    @property
    def sealed(self):
        return self.opened_at is None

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
        TAGGED = "tagged", "Printer tag linked"
        UNTAGGED = "untagged", "Printer tag unlinked"
        SPLIT = "split", "Extra packages split off"
        CONFIRMED = "confirmed", "Confirmed as one package"
        STOCK_SPLIT = "stock_split", "Stock split in InvenTree"
        STOCK_MERGED = "stock_merged", "Stock merged in InvenTree"
        MOVED = "moved", "Moved"
        SHELVED = "shelved", "Shelved"
        SEALED = "sealed", "Marked sealed"
        QTY_ACCEPTED = "qty_accepted", "Quantity change accepted"
        NO_RFID = "no_rfid", "No RFID tag marked"
        RFID_DEFERRED = "rfid_deferred", "RFID deferred (sealed)"
        LABEL_PRINTED = "label_printed", "Label printed"

    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="events")
    action = models.CharField(max_length=20, choices=Action.choices)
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
    source = models.CharField(max_length=30, default="dashboard")
    observed_at = models.DateTimeField(null=True, blank=True)
    slot_label = models.CharField(max_length=200, blank=True)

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


# ── Bambu printer integration ────────────────────────────────────────────────
# Part Tiles owns the printer/AMS/slot registry and tag links. The external collector
# only reads configuration and reports observations; it never touches these tables directly.


class CollectorKey(models.Model):
    """A collector's public key. Access codes are encrypted to the single approved key."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for approval"
        APPROVED = "approved", "Approved"
        REVOKED = "revoked", "Revoked"

    fingerprint = models.CharField(max_length=64, unique=True)
    public_key = models.TextField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    collector_version = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    approved_at = models.DateTimeField(null=True, blank=True)
    approved_by_name = models.CharField(max_length=150, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    heartbeat = models.JSONField(default=dict, blank=True)
    last_pruned_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["status"], condition=Q(status="approved"), name="tileview_one_approved_collector"),
        ]


class CollectorCommand(models.Model):
    """Audited command queued by staff for the approved collector to execute on its next heartbeat."""

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        DISPATCHED = "dispatched", "Dispatched"
        DONE = "done", "Done"
        FAILED = "failed", "Failed"

    collector_key = models.ForeignKey(CollectorKey, on_delete=models.CASCADE, related_name="commands")
    kind = models.CharField(max_length=32, db_index=True)
    payload = models.JSONField(default=dict, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING, db_index=True)
    result = models.JSONField(default=dict, blank=True)
    error = models.CharField(max_length=250, blank=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_by_name = models.CharField(max_length=150, blank=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


class Printer(models.Model):
    serial = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100)
    model = models.CharField(max_length=20, blank=True)
    host = models.CharField(max_length=255)
    enabled = models.BooleanField(default=True)
    access_code_ciphertext = models.TextField(blank=True)
    access_code_key = models.ForeignKey(CollectorKey, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    access_code_set_at = models.DateTimeField(null=True, blank=True)
    tls_pinned_pem = models.TextField(blank=True)
    tls_pinned_sha256 = models.CharField(max_length=64, blank=True)
    tls_pinned_subject = models.CharField(max_length=200, blank=True)
    tls_pinned_at = models.DateTimeField(null=True, blank=True)
    tls_pinned_by_name = models.CharField(max_length=150, blank=True)
    tls_offered_pem = models.TextField(blank=True)
    tls_offered_sha256 = models.CharField(max_length=64, blank=True)
    tls_offered_subject = models.CharField(max_length=200, blank=True)
    tls_offered_issuer = models.CharField(max_length=200, blank=True)
    tls_offered_at = models.DateTimeField(null=True, blank=True)
    test_requested_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, default="unknown")
    status_detail = models.CharField(max_length=250, blank=True)
    status_at = models.DateTimeField(null=True, blank=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    observed_at = models.DateTimeField(null=True, blank=True)
    firmware = models.CharField(max_length=40, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    created_by_name = models.CharField(max_length=150, blank=True)
    location = models.ForeignKey(
        "stock.StockLocation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    # False once staff choose the location by hand; the plugin then never renames or moves it.
    location_managed = models.BooleanField(default=True)

    class Meta:
        ordering = ["name", "serial"]

    def __str__(self):
        return self.name or self.serial


class DiscoveredPrinter(models.Model):
    serial = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=20, blank=True)
    host = models.CharField(max_length=255)
    firmware = models.CharField(max_length=40, blank=True)
    connect_mode = models.CharField(max_length=20, blank=True)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    dismissed = models.BooleanField(default=False)

    class Meta:
        ordering = ["-last_seen_at"]


class AmsUnit(models.Model):
    """An AMS, keyed by its serial so it (and its slots) follows it between printers."""

    key = models.CharField(max_length=80, unique=True)
    serial = models.CharField(max_length=40, blank=True)
    kind = models.CharField(max_length=20, blank=True)
    name = models.CharField(max_length=100, blank=True)
    printer = models.ForeignKey(Printer, on_delete=models.SET_NULL, null=True, blank=True, related_name="ams_units")
    ams_index = models.IntegerField(null=True, blank=True)
    position_identified = models.BooleanField(default=False)
    retired = models.BooleanField(default=False)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    humidity = models.IntegerField(null=True, blank=True)
    temperature = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    # Set while the AMS is missing from its printer's reports; its slots then read as unknown.
    missing_since = models.DateTimeField(null=True, blank=True)
    location = models.ForeignKey(
        "stock.StockLocation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    # False once staff choose the location by hand; the plugin then never renames or moves it.
    location_managed = models.BooleanField(default=True)

    class Meta:
        ordering = ["printer_id", "ams_index", "pk"]


class AmsAttachment(models.Model):
    unit = models.ForeignKey(AmsUnit, on_delete=models.CASCADE, related_name="attachments")
    printer = models.ForeignKey(Printer, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    printer_serial = models.CharField(max_length=40)
    ams_index = models.IntegerField(null=True, blank=True)
    attached_at = models.DateTimeField(default=timezone.now)
    detached_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-attached_at", "-pk"]


class Slot(models.Model):
    """One AMS tray or external spool holder, with its last observation and current reel."""

    class Kind(models.TextChoices):
        AMS = "ams", "AMS tray"
        EXTERNAL = "external", "External spool"

    class Source(models.TextChoices):
        NONE = "", "None"
        RFID = "rfid", "RFID"
        MANUAL = "manual", "Manual assignment"

    key = models.CharField(max_length=120, unique=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    printer = models.ForeignKey(Printer, on_delete=models.SET_NULL, null=True, blank=True, related_name="slots")
    ams = models.ForeignKey(AmsUnit, on_delete=models.CASCADE, null=True, blank=True, related_name="slots")
    tray = models.IntegerField()
    name = models.CharField(max_length=100, blank=True)
    verified = models.BooleanField(default=False)
    excluded = models.BooleanField(default=False)
    first_seen_at = models.DateTimeField(default=timezone.now)
    observed_at = models.DateTimeField(null=True, blank=True)
    present = models.BooleanField(null=True)
    identity_ns = models.CharField(max_length=20, blank=True)
    identity = models.CharField(max_length=64, blank=True, db_index=True)
    material = models.CharField(max_length=40, blank=True)
    sub_brand = models.CharField(max_length=80, blank=True)
    color = models.CharField(max_length=12, blank=True)
    remain = models.IntegerField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)
    inserted_at = models.DateTimeField(null=True, blank=True)
    reel = models.ForeignKey(FilamentReel, on_delete=models.SET_NULL, null=True, blank=True, related_name="slots")
    reel_source = models.CharField(max_length=10, choices=Source.choices, blank=True, default="")
    reel_since = models.DateTimeField(null=True, blank=True)
    session_remain = models.IntegerField(null=True, blank=True)
    notified_identity = models.CharField(max_length=64, blank=True)
    notified_at = models.DateTimeField(null=True, blank=True)
    # Tray still present but its tag read blank: the previous identity is kept until this times out.
    identity_pending_since = models.DateTimeField(null=True, blank=True)
    location = models.ForeignKey(
        "stock.StockLocation", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    # False once staff choose the location by hand; the plugin then never renames or moves it.
    location_managed = models.BooleanField(default=True)

    class Meta:
        ordering = ["printer_id", "ams_id", "tray"]


class ReelTag(models.Model):
    """An audited link from a physical tag identity to a reel. Unlinked rows are kept as history."""

    namespace = models.CharField(max_length=20)
    identifier = models.CharField(max_length=64)
    reel = models.ForeignKey(FilamentReel, on_delete=models.PROTECT, related_name="tags")
    active = models.BooleanField(default=True)
    linked_at = models.DateTimeField(default=timezone.now)
    linked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    linked_by_name = models.CharField(max_length=150, blank=True)
    unlinked_at = models.DateTimeField(null=True, blank=True)
    unlinked_by_name = models.CharField(max_length=150, blank=True)
    unlink_reason = models.TextField(blank=True)

    class Meta:
        ordering = ["-linked_at", "-pk"]
        constraints = [
            models.UniqueConstraint(fields=["namespace", "identifier"], condition=Q(active=True), name="tileview_one_active_tag_link"),
        ]


class ObservedTag(models.Model):
    """Every tag identity the printers have reported; those without an active link form the unlinked queue."""

    namespace = models.CharField(max_length=20)
    identifier = models.CharField(max_length=64)
    first_seen_at = models.DateTimeField(default=timezone.now)
    last_seen_at = models.DateTimeField(default=timezone.now)
    last_slot = models.ForeignKey(Slot, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-last_seen_at"]
        constraints = [
            models.UniqueConstraint(fields=["namespace", "identifier"], name="tileview_observed_tag_unique"),
        ]


class AutoRemainingExclusion(models.Model):
    """Blocks printer-reported remaining estimates for one part or one reel. Removing the row re-enables them."""

    part = models.ForeignKey("part.Part", on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    reel = models.ForeignKey(FilamentReel, on_delete=models.CASCADE, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(default=timezone.now)
    created_by_name = models.CharField(max_length=150, blank=True)
    reason = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["part"], condition=Q(part__isnull=False), name="tileview_one_part_exclusion"),
            models.UniqueConstraint(fields=["reel"], condition=Q(reel__isnull=False), name="tileview_one_reel_exclusion"),
            models.CheckConstraint(condition=Q(part__isnull=True) ^ Q(reel__isnull=True), name="tileview_exclusion_target"),
        ]


class PrinterEvent(models.Model):
    """Registry audit and meaningful observation changes. Non-audit rows are pruned after the retention period."""

    kind = models.CharField(max_length=30, db_index=True)
    audit = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    user_name = models.CharField(max_length=150, blank=True)
    printer = models.ForeignKey(Printer, on_delete=models.SET_NULL, null=True, blank=True, related_name="events")
    slot = models.ForeignKey(Slot, on_delete=models.SET_NULL, null=True, blank=True, related_name="events")
    reel = models.ForeignKey(FilamentReel, on_delete=models.SET_NULL, null=True, blank=True, related_name="printer_events")
    message = models.CharField(max_length=250, blank=True)
    detail = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at", "-pk"]


# ── Centralized label printers & declarative layouts ────────────────────────


class LabelPrinter(models.Model):
    """Thermal label printer configuration synced from InvenTree to bambu_collector & Pi Readers."""

    class Transport(models.TextChoices):
        DEFERRED = "deferred", "Deferred (preview only)"
        DYMO_USB = "dymo_usb", "Dymo USB (collector host)"
        DYMO_USB_PI = "dymo_usb_pi", "Dymo USB (Pi Reader relay)"
        BROTHER_QL_NET = "brother_ql_net", "Brother QL Network (TCP/9100)"
        IPP_CUPS = "ipp_cups", "IPP / CUPS Queue"

    slug = models.CharField(max_length=48, unique=True)
    name = models.CharField(max_length=100)
    profile_id = models.CharField(max_length=64, default="dymo_lw450_twin_turbo")
    transport = models.CharField(max_length=24, choices=Transport.choices, default=Transport.DEFERRED)
    address = models.CharField(max_length=255, blank=True)
    roll = models.CharField(max_length=12, blank=True, default="left")
    enabled = models.BooleanField(default=True)
    is_default = models.BooleanField(default=False)
    barcode_format = models.CharField(max_length=24, default="reel_prefix")
    label_assignments = models.JSONField(default=dict, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_default", "name", "slug"]

    def __str__(self):
        return self.name or self.slug


class LabelLayout(models.Model):
    """Custom declarative label layout override layered on top of built-in profile JSON."""

    profile_id = models.CharField(max_length=64)
    label_id = models.CharField(max_length=48)
    name = models.CharField(max_length=120, blank=True)
    definition = models.JSONField(default=dict)
    enabled = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by_name = models.CharField(max_length=150, blank=True)

    class Meta:
        ordering = ["profile_id", "label_id"]
        constraints = [
            models.UniqueConstraint(fields=["profile_id", "label_id"], name="tileview_unique_label_layout"),
        ]

    def __str__(self):
        return f"{self.profile_id}:{self.label_id}"


# ── Physical shelf / rack / bin geometry for virtual inventory maps ──────────


class LocationLayout(models.Model):
    """Physical shelf, rack, or bin dimensions for a StockLocation used by the 3D packing engine."""

    class LayoutType(models.TextChoices):
        SHELF = "shelf", "Shelf"
        RACK = "rack", "Rack"
        BIN = "bin", "Bin"

    class OrientationMode(models.TextChoices):
        AUTO = "auto", "Auto (on-edge, flat overflow)"
        ON_EDGE = "on_edge", "On-edge (spine out)"
        FLAT = "flat", "Flat stacked"
        MIXED = "mixed", "Mixed"

    location = models.OneToOneField(
        "stock.StockLocation",
        on_delete=models.CASCADE,
        related_name="tileview_layout",
    )
    layout_type = models.CharField(
        max_length=12, choices=LayoutType.choices, default=LayoutType.SHELF,
    )
    width_in = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    depth_in = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    usable_height_in = models.DecimalField(max_digits=6, decimal_places=2, null=True, blank=True)
    rack_column_rows = models.JSONField(default=list, blank=True)
    orientation_mode = models.CharField(
        max_length=12, choices=OrientationMode.choices, default=OrientationMode.AUTO,
    )
    notes = models.CharField(max_length=200, blank=True)
    cached_preview_hash = models.CharField(max_length=64, blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["location_id"]

    def __str__(self):
        return f"{self.location_id}:{self.layout_type}"

    @property
    def volume_in3(self):
        if self.width_in is None or self.depth_in is None or self.usable_height_in is None:
            return None
        return self.width_in * self.depth_in * self.usable_height_in

    @property
    def normalized_rack_column_rows(self) -> list[int]:
        raw = self.rack_column_rows
        if not isinstance(raw, list):
            return [10]
        out: list[int] = []
        for entry in raw:
            try:
                val = int(entry)
            except (TypeError, ValueError):
                continue
            if val > 0:
                out.append(val)
        return out or [10]
