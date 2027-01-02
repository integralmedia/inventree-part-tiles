"""Shared filament scope: category tree, opened location tree, spool/refill and unit rules."""

from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from rest_framework.exceptions import ValidationError

APP_NAME = "tile_view_plugin"
FILAMENT_CATEGORY = "FILAMENT_CATEGORY"
OPENED_LOCATION = "OPENED_FILAMENT_LOCATION"
FORECAST_COVER_DAYS = "FORECAST_COVER_DAYS"
LOW_REMAINING_PERCENT = "LOW_REMAINING_PERCENT"
COLLECTOR_USER = "BAMBU_COLLECTOR_USER"
AUTO_REMAINING = "BAMBU_AUTO_REMAINING"
FRESH_MINUTES = "BAMBU_FRESH_MINUTES"
RETENTION_DAYS = "BAMBU_RETENTION_DAYS"
RETIRE_PERCENT = "BAMBU_RETIRE_PERCENT"
NOTIFY_GROUP = "BAMBU_NOTIFY_GROUP"
REMINDER_HOURS = "BAMBU_REMINDER_HOURS"
DISCOVERY = "BAMBU_DISCOVERY"
PUSHALL_MINUTES = "BAMBU_PUSHALL_MINUTES"
READER_ALLOW_FACTORY_RESET = "READER_ALLOW_FACTORY_RESET"
READER_ALLOW_DEREGISTER = "READER_ALLOW_DEREGISTER"
BLOCK_NATIVE_REEL_STOCK_EDITS = "BLOCK_NATIVE_REEL_STOCK_EDITS"
LABEL_SCAN_VERIFY_SINGLE = "LABEL_SCAN_VERIFY_SINGLE"
LABEL_SCAN_VERIFY_BATCH = "LABEL_SCAN_VERIFY_BATCH"
AUTO_SLOT_LOCATIONS = "AUTO_SLOT_LOCATIONS"
PRINTERS_LOCATION = "PRINTERS_LOCATION"
UNLOADED_LOCATION = "UNLOADED_LOCATION"
UNLOADED_REMINDER_HOURS = "UNLOADED_REMINDER_HOURS"
SPOOL_BOX_DIMS_IN = "SPOOL_BOX_DIMS_IN"
REFILL_BOX_DIMS_IN = "REFILL_BOX_DIMS_IN"
SPOOL_PARAMETER = "With Spool"
INFO_PARAMETERS = {
    "code": ("Filament Code",),
    "colour": ("Filament Colour", "Filament Color"),
    "brand": ("Filament Brand",),
    "hex": ("Filament HEX Code", "Filament Hex Code", "Filament HEX"),
}

KG_UNITS = {"kg", "kilogram", "kilograms"}
COUNT_UNITS = {"ea", "each", "pcs", "pc", "piece", "pieces"}


def thumbnails(pks):
    """Thumbnail URL per part pk; parts without an image are omitted."""
    from part.models import Part

    result = {}
    for part in Part.objects.filter(pk__in=pks).exclude(image="").exclude(image__isnull=True).only("pk", "image"):
        try:
            result[part.pk] = part.get_thumbnail_url()
        except Exception:  # noqa: BLE001 - a broken image file must not break the dashboard
            continue
    return result


def group_thumbnail(members, images):
    """The first image in the group, preferring the head, so templates without a photo still show a variant's."""
    return next((images[pk] for pk in members if pk in images), None)


class ScopeError(ValidationError):
    """Raised when the configured filament scope is missing or invalid."""


def app_ready():
    return apps.is_installed(APP_NAME)


def setting_int(plugin, key):
    try:
        return int(plugin.get_setting(key))
    except (TypeError, ValueError):
        return None


def box_dims_settings(plugin):
    """Return configured (spool_dims_in, refill_dims_in) tuples from plugin settings."""
    from .shelf_layout import DEFAULT_REFILL_BOX_IN, DEFAULT_SPOOL_BOX_IN, parse_box_dims

    raw_spool = None
    raw_refill = None
    if plugin is not None:
        try:
            raw_spool = plugin.get_setting(SPOOL_BOX_DIMS_IN)
        except Exception:
            raw_spool = None
        try:
            raw_refill = plugin.get_setting(REFILL_BOX_DIMS_IN)
        except Exception:
            raw_refill = None
    return (
        parse_box_dims(raw_spool, DEFAULT_SPOOL_BOX_IN),
        parse_box_dims(raw_refill, DEFAULT_REFILL_BOX_IN),
    )


def remaining_thresholds(plugin):
    low = setting_int(plugin, LOW_REMAINING_PERCENT)
    return {
        "low_percent": low if low is not None and 0 < low < 100 else 20,
        "retire_percent": max(0, min(50, setting_int(plugin, RETIRE_PERCENT) or 0)),
    }


def filament_category(plugin, required=True):
    from part.models import PartCategory

    category = PartCategory.objects.filter(pk=setting_int(plugin, FILAMENT_CATEGORY)).first()
    if category is None and required:
        raise ScopeError({"detail": "The filament category does not exist. Update the Part Tile View plugin settings."})
    return category


def opened_location(plugin, required=True):
    from stock.models import StockLocation

    location = StockLocation.objects.filter(pk=setting_int(plugin, OPENED_LOCATION)).first()
    if location is None and required:
        raise ScopeError({"detail": "The opened filament stock location does not exist. Update Tile View settings."})
    return location


class FilamentScope:
    """Resolved category and opened-location trees for one request."""

    def __init__(self, plugin):
        self.plugin = plugin
        self.category = filament_category(plugin)
        self.location = opened_location(plugin)
        self.category_ids = set(self.category.getUniqueChildren().values_list("pk", flat=True))
        self.opened_ids = set(self.location.getUniqueChildren().values_list("pk", flat=True))
        cover = setting_int(plugin, FORECAST_COVER_DAYS)
        self.cover_days = cover if cover and cover > 0 else 30
        self.remaining_thresholds = remaining_thresholds(plugin)
        self.low_percent = self.remaining_thresholds["low_percent"]

    @property
    def layout(self):
        """Printer, Unloaded and shelf roles of opened locations, resolved once per request."""
        if getattr(self, "_layout", None) is None:
            from .locations import Layout

            self._layout = Layout(self.plugin, root=self.location, opened_ids=self.opened_ids)
        return self._layout

    def part_in_scope(self, part):
        return part is not None and part.category_id in self.category_ids

    def is_opened(self, location_id):
        return location_id in self.opened_ids


def spool_template():
    from common.models import ParameterTemplate
    from part.models import Part

    templates = ParameterTemplate.objects.filter(name__iexact=SPOOL_PARAMETER, checkbox=True)
    part_type = ContentType.objects.get_for_model(Part)
    return templates.filter(model_type=part_type).first() or templates.filter(model_type__isnull=True).first()


def spool_part_ids(part_ids):
    """Return the part IDs whose With Spool checkbox is set. Unset or unchecked means refill."""
    from common.models import Parameter
    from part.models import Part

    template = spool_template()
    if template is None or not part_ids:
        return set()
    return set(Parameter.objects.filter(
        model_type=ContentType.objects.get_for_model(Part),
        model_id__in=list(part_ids),
        template=template,
        data__iexact="True",
    ).values_list("model_id", flat=True))


def info_parameters(part_ids):
    """Filament descriptor parameters per part: {pk: {"code", "colour", "brand", "hex"}} (blank values omitted)."""
    from common.models import Parameter
    from part.models import Part

    names = {name.lower(): key for key, aliases in INFO_PARAMETERS.items() for name in aliases}
    result = {}
    if not part_ids:
        return result
    rows = Parameter.objects.filter(
        model_type=ContentType.objects.get_for_model(Part),
        model_id__in=list(part_ids),
        template__name__in=[name for aliases in INFO_PARAMETERS.values() for name in aliases],
    ).values_list("model_id", "template__name", "data")
    for pk, name, data in rows:
        key = names.get(name.lower())
        if key and (data or "").strip():
            result.setdefault(pk, {}).setdefault(key, data.strip())
    return result


def unit_key(units):
    """Bucket a part's stock unit: kg, count, unspecified, or the raw unit."""
    value = (units or "").strip()
    if not value:
        return "unspecified"
    if value.lower() in KG_UNITS:
        return "kg"
    if value.lower() in COUNT_UNITS:
        return "count"
    return value


def comparable(bucket):
    """Projections are only made for kg and explicit each-tracked stock."""
    return bucket in ("kg", "count")
