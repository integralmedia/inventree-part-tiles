import logging

from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.urls import path, re_path
from django.views.decorators.csrf import csrf_exempt

from plugin import InvenTreePlugin
from plugin.mixins import AppMixin, SettingsMixin, UrlsMixin, UserInterfaceMixin

from .scope import (
    AUTO_SLOT_LOCATIONS,
    PRINTERS_LOCATION,
    UNLOADED_LOCATION,
    UNLOADED_REMINDER_HOURS,
    AUTO_REMAINING,
    COLLECTOR_USER,
    DISCOVERY,
    FRESH_MINUTES,
    NOTIFY_GROUP,
    PUSHALL_MINUTES,
    READER_ALLOW_DEREGISTER,
    READER_ALLOW_FACTORY_RESET,
    BLOCK_NATIVE_REEL_STOCK_EDITS,
    LABEL_SCAN_VERIFY_SINGLE,
    LABEL_SCAN_VERIFY_BATCH,
    REMINDER_HOURS,
    RETENTION_DAYS,
    RETIRE_PERCENT,
    FILAMENT_CATEGORY,
    FORECAST_COVER_DAYS,
    LOW_REMAINING_PERCENT,
    OPENED_LOCATION,
    REFILL_BOX_DIMS_IN,
    SPOOL_BOX_DIMS_IN,
    app_ready,
    filament_category,
)

logger = logging.getLogger("inventree")


def validate_opened_location(value):
    from stock.models import StockLocation

    if not StockLocation.objects.filter(pk=int(value)).exists():
        raise ValidationError({"value": "Select an existing stock location."})


def validate_filament_category(value):
    from part.models import PartCategory

    if not PartCategory.objects.filter(pk=int(value)).exists():
        raise ValidationError({"value": "Select an existing part category."})


def validate_cover_days(value):
    if not 1 <= int(value) <= 365:
        raise ValidationError({"value": "Enter a number of days from 1 to 365."})


def validate_low_percent(value):
    if not 1 <= int(value) <= 99:
        raise ValidationError({"value": "Enter a percentage from 1 to 99."})


def range_validator(low, high, label):
    def validate(value):
        if not low <= int(value) <= high:
            raise ValidationError({"value": f"Enter {label} from {low} to {high}."})
    return validate


validate_fresh_minutes = range_validator(1, 240, "minutes")
validate_pushall_minutes = range_validator(5, 1440, "minutes")
validate_reminder_hours = range_validator(0, 720, "hours")
validate_retire_percent = range_validator(0, 50, "a percentage")
validate_retention_days = range_validator(7, 3650, "days")


def validate_box_dims(value):
    from .shelf_layout import parse_box_dims

    parsed = parse_box_dims(value, (0.0, 0.0, 0.0))
    if any(v <= 0 or v > 48.0 for v in parsed):
        raise ValidationError({"value": "Enter three positive numbers in inches as L,H,T (e.g. 8.5,8.5,2.75)."})


def install_stock_hooks():
    """Keep reel IDs attached when stock is split or merged in InvenTree (see stock_hooks)."""
    try:
        from .stock_hooks import install

        install()
    except Exception:
        logger.exception("tileview: could not install the reel stock hooks")


def dashboard_unavailable(request, *args, **kwargs):
    if app_ready():
        return JsonResponse({"detail": "Not found."}, status=404)
    return JsonResponse({
        "detail": "The Filament Dashboard needs the plugin app integration. Enable app integration, "
                  "restart InvenTree and run migrations.",
    }, status=503)


class PartTilePlugin(AppMixin, SettingsMixin, UrlsMixin, UserInterfaceMixin, InvenTreePlugin):
    NAME = "Part Tile View"
    SLUG = "tileview"
    TITLE = "Part Tile View"
    AUTHOR = "Integral Media Inc."
    DESCRIPTION = "A dedicated gallery view with scalable part images, plus a filament inventory dashboard."
    VERSION = "2.27.0"

    SETTINGS = {
        OPENED_LOCATION: {
            "name": "Opened filament location",
            "description": "Root stock location for opened filament totals, including child locations.",
            "default": 875,
            "validator": [int, validate_opened_location],
        },
        FILAMENT_CATEGORY: {
            "name": "Filament category",
            "description": "Root part category for filament, including child categories.",
            "default": 120,
            "validator": [int, validate_filament_category],
        },
        FORECAST_COVER_DAYS: {
            "name": "Reorder cover (days)",
            "description": "Flag a filament for reorder when its forecast cover is below this many days.",
            "default": 30,
            "validator": [int, validate_cover_days],
        },
        LOW_REMAINING_PERCENT: {
            "name": "Low reel alert (%)",
            "description": "Alert when an opened reel's latest remaining estimate is at or below this percentage.",
            "default": 20,
            "validator": [int, validate_low_percent],
        },
        AUTO_REMAINING: {
            "name": "Printer remaining estimates",
            "description": "Save remaining estimates reported by Bambu printers for RFID-linked reels. "
                           "Off = observation only (slots and tags are still tracked).",
            "default": False,
            "validator": bool,
        },
        COLLECTOR_USER: {
            "name": "Printer collector user",
            "description": "The service user whose API token the Bambu collector uses. It needs no roles.",
            "model": "auth.user",
        },
        NOTIFY_GROUP: {
            "name": "Printer notification group",
            "description": "Notify this group about unlinked tags, tag conflicts and certificate changes. "
                           "Empty = all staff users.",
            "model": "auth.group",
        },
        FRESH_MINUTES: {
            "name": "Printer data freshness (minutes)",
            "description": "Printer observations older than this are shown as stale and never saved as estimates.",
            "default": 15,
            "validator": [int, validate_fresh_minutes],
        },
        PUSHALL_MINUTES: {
            "name": "Printer full refresh (minutes)",
            "description": "How often the collector asks each printer for a full status report (minimum 5).",
            "default": 15,
            "validator": [int, validate_pushall_minutes],
        },
        REMINDER_HOURS: {
            "name": "Unlinked tag reminder (hours)",
            "description": "Repeat unlinked-tag and conflict notifications after this many hours. 0 = notify once per insertion.",
            "default": 0,
            "validator": [int, validate_reminder_hours],
        },
        RETIRE_PERCENT: {
            "name": "Suggest retiring at (%)",
            "description": "Suggest retiring a reel when its printer estimate is at or below this percentage. "
                           "Reels are never retired automatically.",
            "default": 0,
            "validator": [int, validate_retire_percent],
        },
        RETENTION_DAYS: {
            "name": "Printer history retention (days)",
            "description": "Delete routine printer observation events after this many days. Audit events are kept.",
            "default": 90,
            "validator": [int, validate_retention_days],
        },
        AUTO_SLOT_LOCATIONS: {
            "name": "Move reels with printer slots",
            "description": "Keep a stock location for every printer, AMS and slot under the opened filament location, "
                           "move reels there when they are loaded and to the Unloaded location when they leave.",
            "default": True,
            "validator": bool,
        },
        PRINTERS_LOCATION: {
            "name": "Printers location",
            "description": "Structural location holding the printer, AMS and slot locations. Empty = create \"Printers\" "
                           "inside the opened filament location.",
            "model": "stock.stocklocation",
        },
        UNLOADED_LOCATION: {
            "name": "Unloaded location",
            "description": "Where reels go when they leave a printer, until they are shelved. Empty = create "
                           "\"Unloaded \u2013 needs shelving\" inside the opened filament location.",
            "model": "stock.stocklocation",
        },
        UNLOADED_REMINDER_HOURS: {
            "name": "Shelving reminder (hours)",
            "description": "Notify when reels have waited this long in the Unloaded location, and repeat every this many hours. "
                           "0 = never.",
            "default": 24,
            "validator": [int, validate_reminder_hours],
        },
        DISCOVERY: {
            "name": "Printer discovery",
            "description": "Let the collector report Bambu printers it discovers on the local network.",
            "default": True,
            "validator": bool,
        },
        READER_ALLOW_FACTORY_RESET: {
            "name": "Allow Pi reader factory reset",
            "description": "Permit Pi RFID readers to show and use the Factory Reset option to wipe local settings and cache.",
            "default": False,
            "validator": bool,
        },
        READER_ALLOW_DEREGISTER: {
            "name": "Allow Pi reader self-deregister",
            "description": "Permit approved Pi RFID readers to deregister themselves from their touchscreen UI.",
            "default": False,
            "validator": bool,
        },
        BLOCK_NATIVE_REEL_STOCK_EDITS: {
            "name": "Block native stock edits on active reels",
            "description": "Prevent stocktake, add, and remove adjustments on active-reel stock items outside Filament Dashboard or Pi Reader.",
            "default": True,
            "validator": bool,
        },
        LABEL_SCAN_VERIFY_SINGLE: {
            "name": "Require Scan-to-Verify for single labels",
            "description": "Require scanning the displayed single-reel barcode on Pi Reader before printing.",
            "default": True,
            "validator": bool,
        },
        LABEL_SCAN_VERIFY_BATCH: {
            "name": "Require Scan-to-Verify for batch labels",
            "description": "Require scanning barcodes on Pi Reader before printing batch reel labels.",
            "default": False,
            "validator": bool,
        },
        SPOOL_BOX_DIMS_IN: {
            "name": "Default spool box dimensions (in)",
            "description": "Physical box dimensions (Length,Height,Thickness in inches) for sealed spools.",
            "default": "8.5,8.5,2.75",
            "validator": [str, validate_box_dims],
        },
        REFILL_BOX_DIMS_IN: {
            "name": "Default refill box dimensions (in)",
            "description": "Physical box dimensions (Length,Height,Thickness in inches) for sealed refills.",
            "default": "7.25,7.25,2.5",
            "validator": [str, validate_box_dims],
        },
    }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        install_stock_hooks()

    def setup_urls(self):
        from .opened_filament import OpenedFilamentPartList, OpenedFilamentView
        from .preferences import DashboardPreferencesView, TilePreferencesView

        urls = [
            path("opened-filament/", OpenedFilamentView.as_view(plugin=self), name="opened-filament"),
            path("opened-filament/parts/", OpenedFilamentPartList.as_view(plugin=self), name="opened-filament-parts"),
            path("preferences/", TilePreferencesView.as_view(), name="preferences"),
        ]
        return urls + [
            path("filament/preferences/", DashboardPreferencesView.as_view(), name="filament-preferences"),
            path("filament/summary/", self.filament_view("summary"), name="filament-summary"),
            path("filament/groups/<int:head>/", self.filament_view("group"), name="filament-group"),
            path("filament/groups/<int:head>/parameters/", self.filament_view("group-parameters"), name="filament-group-parameters"),
            path("filament/variants/<int:part>/retirements/", self.filament_view("variant-retirements"), name="filament-variant-retirements"),
            path("filament/attention/", self.filament_view("attention"), name="filament-attention"),
            path("filament/locations/", self.filament_view("locations"), name="filament-locations"),
            path("filament/reels/open/", self.filament_view("open"), name="filament-open"),
            path("filament/reels/register/", self.filament_view("register"), name="filament-register"),
            path("filament/reels/batch-register-sealed/", self.filament_view("batch-register-sealed"), name="filament-batch-register-sealed"),
            path("filament/reels/unlinked-rfid/", self.filament_view("unlinked-rfid"), name="filament-unlinked-rfid"),
            path("filament/reels/choices/", self.filament_view("reel-choices"), name="filament-reel-choices"),
            path("filament/reel-inventory/", self.filament_view("reel-inventory"), name="filament-reel-inventory"),
            path("filament/inventory/locations/", self.filament_view("inventory-locations"), name="filament-inventory-locations"),
            path("filament/inventory/items/", self.filament_view("inventory-items"), name="filament-inventory-items"),
            path("filament/inventory/count/", self.filament_view("inventory-count"), name="filament-inventory-count"),
            path("filament/inventory/move/", self.filament_view("inventory-move"), name="filament-inventory-move"),
            path("filament/inventory/resolve-barcode/", self.filament_view("inventory-resolve-barcode"), name="filament-inventory-resolve-barcode"),
            path("filament/inventory/supplier-barcodes/link/", self.filament_view("supplier-barcode-link"), name="filament-supplier-barcode-link"),
            path("filament/inventory/location-layouts/", self.filament_view("inventory-location-layouts"), name="filament-inventory-location-layouts"),
            path("filament/inventory/location-layouts/<int:pk>/preview.png", self.filament_view("inventory-location-layout-preview"), name="filament-inventory-location-layout-preview"),
            path("filament/reels/mark-label-printed/", self.filament_view("mark-label-printed"), name="filament-mark-label-printed"),
            path("filament/labels/bundle/", self.filament_view("labels-bundle"), name="filament-labels-bundle"),
            path("filament/labels/render/", self.filament_view("labels-render"), name="filament-labels-render"),
            path("filament/labels/print/", self.filament_view("labels-print"), name="filament-labels-print"),
            path("filament/labels/jobs/<int:pk>/", self.filament_view("labels-job-status"), name="filament-labels-job-status"),
            path("filament/settings/label-printers/", self.filament_view("label-printers"), name="filament-label-printers"),
            path("filament/settings/label-printers/<int:pk>/delete/", self.filament_view("label-printer-delete"), name="filament-label-printer-delete"),
            path("filament/settings/label-layouts/", self.filament_view("label-layout-save"), name="filament-label-layout-save"),
            path("filament/settings/label-layouts/reset/", self.filament_view("label-layout-reset"), name="filament-label-layout-reset"),
            path("filament/shelving/", self.filament_view("shelving"), name="filament-shelving"),
            path("filament/shelving/shelve/", self.filament_view("shelve"), name="filament-shelve"),
            path("filament/shelving/shelves/", self.filament_view("shelf-create"), name="filament-shelf-create"),
            path("filament/reels/live-remaining/", self.filament_view("live-remaining"), name="filament-live-remaining"),
            path("filament/reels/<str:code>/", self.filament_view("reel"), name="filament-reel"),
            path("filament/reels/<str:code>/open/", self.filament_view("open-sealed"), name="filament-open-sealed"),
            path("filament/reels/<str:code>/mark-sealed/", self.filament_view("mark-sealed"), name="filament-mark-sealed"),
            path("filament/reels/<str:code>/retire/", self.filament_view("retire"), name="filament-retire"),
            path("filament/reels/<str:code>/split/", self.filament_view("split"), name="filament-split"),
            path("filament/reels/<str:code>/one-package/", self.filament_view("one-package"), name="filament-one-package"),
            path("filament/reels/<str:code>/accept-quantity/", self.filament_view("accept-quantity"), name="filament-accept-quantity"),
            path("filament/reels/<str:code>/remaining/", self.filament_view("remaining"), name="filament-remaining"),
            path("filament/reels/<str:code>/dismiss/", self.filament_view("dismiss"), name="filament-dismiss"),
            path("filament/reels/<str:code>/dismiss-unknown/", self.filament_view("dismiss-unknown"), name="filament-dismiss-unknown"),
            path("filament/reels/<str:code>/no-rfid/", self.filament_view("no-rfid"), name="filament-no-rfid"),
            path("filament/reels/<str:code>/rfid-deferred/", self.filament_view("rfid-deferred"), name="filament-rfid-deferred"),
            path("filament/reels/<str:code>/relink/", self.filament_view("relink"), name="filament-relink"),
            path("filament/reels/<str:code>/void/", self.filament_view("void"), name="filament-void"),
            path("filament/reels/<str:code>/to-slot/", self.filament_view("reel-to-slot"), name="filament-reel-to-slot"),
            path("filament/retirements/<int:pk>/reverse/", self.filament_view("reverse"), name="filament-reverse"),
            path("filament/reels/<str:code>/auto-remaining/", self.filament_view("reel-auto"), name="filament-reel-auto"),
            path("filament/parts/<int:part>/auto-remaining/", self.filament_view("part-auto"), name="filament-part-auto"),
            path("filament/printers/", self.filament_view("printers"), name="filament-printers"),
            path("filament/printers/add/", self.filament_view("printer-create"), name="filament-printer-create"),
            path("filament/printers/collector/approve/", self.filament_view("collector-approve"), name="filament-collector-approve"),
            path("filament/printers/collector/revoke/", self.filament_view("collector-revoke"), name="filament-collector-revoke"),
            path("filament/printers/discovered/<str:serial>/dismiss/", self.filament_view("discovered-dismiss"), name="filament-discovered-dismiss"),
            path("filament/printers/ams/<int:pk>/", self.filament_view("ams-update"), name="filament-ams-update"),
            path("filament/printers/slots/<int:pk>/", self.filament_view("slot-update"), name="filament-slot-update"),
            path("filament/printers/slots/<int:pk>/assign/", self.filament_view("slot-assign"), name="filament-slot-assign"),
            path("filament/printers/slots/<int:pk>/clear/", self.filament_view("slot-clear"), name="filament-slot-clear"),
            path("filament/printers/tags/link/", self.filament_view("tag-link"), name="filament-tag-link"),
            path("filament/printers/tags/unlink/", self.filament_view("tag-unlink"), name="filament-tag-unlink"),
            path("filament/printers/locations/sync/", self.filament_view("location-sync"), name="filament-location-sync"),
            path("filament/settings/", self.filament_view("settings"), name="filament-settings"),
            path("filament/settings/collector/", self.filament_view("collector-settings-update"), name="filament-collector-settings-update"),
            path("filament/settings/collector/command/", self.filament_view("collector-command"), name="filament-collector-command"),
            path("filament/settings/readers/approve/", self.filament_view("reader-approve"), name="filament-reader-approve"),
            path("filament/settings/readers/revoke/", self.filament_view("reader-revoke"), name="filament-reader-revoke"),
            path("filament/settings/readers/delete/", self.filament_view("reader-delete"), name="filament-reader-delete"),
            path("filament/settings/readers/rename/", self.filament_view("reader-rename"), name="filament-reader-rename"),
            path("filament/settings/readers/create/", self.filament_view("reader-create"), name="filament-reader-create"),
            path("filament/printers/<str:serial>/", self.filament_view("printer-update"), name="filament-printer-update"),
            path("filament/printers/<str:serial>/delete/", self.filament_view("printer-delete"), name="filament-printer-delete"),
            path("filament/printers/<str:serial>/test/", self.filament_view("printer-test"), name="filament-printer-test"),
            path("filament/printers/<str:serial>/certificate/", self.filament_view("printer-certificate"), name="filament-printer-certificate"),
            path("filament/collector/enroll/", self.filament_view("collector-enroll"), name="filament-collector-enroll"),
            path("filament/collector/config/", self.filament_view("collector-config"), name="filament-collector-config"),
            path("filament/collector/heartbeat/", self.filament_view("collector-heartbeat"), name="filament-collector-heartbeat"),
            path("filament/collector/discovered/", self.filament_view("collector-discovered"), name="filament-collector-discovered"),
            path("filament/collector/certificate/", self.filament_view("collector-certificate"), name="filament-collector-certificate"),
            path("filament/collector/observations/", self.filament_view("collector-observations"), name="filament-collector-observations"),
            path("filament/collector/reader/lookup/", self.filament_view("collector-reader-lookup"), name="filament-collector-reader-lookup"),
            path("filament/collector/reader/alerts/", self.filament_view("collector-reader-alerts"), name="filament-collector-reader-alerts"),
            path("filament/collector/reader/locations/", self.filament_view("collector-reader-locations"), name="filament-collector-reader-locations"),
            path("filament/collector/reader/reels/open/", self.filament_view("collector-reader-open-stock"), name="filament-collector-reader-open-stock"),
            path("filament/collector/reader/reels/register/", self.filament_view("collector-reader-register-sealed"), name="filament-collector-reader-register-sealed"),
            path("filament/collector/reader/reels/batch-register-sealed/", self.filament_view("collector-reader-batch-register-sealed"), name="filament-collector-reader-batch-register-sealed"),
            path("filament/collector/reader/reels/unlinked-rfid/", self.filament_view("collector-reader-unlinked-rfid"), name="filament-collector-reader-unlinked-rfid"),
            path("filament/collector/reader/inventory/locations/", self.filament_view("collector-reader-inventory-locations"), name="filament-collector-reader-inventory-locations"),
            path("filament/collector/reader/inventory/items/", self.filament_view("collector-reader-inventory-items"), name="filament-collector-reader-inventory-items"),
            path("filament/collector/reader/inventory/count/", self.filament_view("collector-reader-inventory-count"), name="filament-collector-reader-inventory-count"),
            path("filament/collector/reader/inventory/move/", self.filament_view("collector-reader-inventory-move"), name="filament-collector-reader-inventory-move"),
            path("filament/collector/reader/inventory/resolve-barcode/", self.filament_view("collector-reader-inventory-resolve-barcode"), name="filament-collector-reader-inventory-resolve-barcode"),
            path("filament/collector/reader/inventory/location-layouts/<int:pk>/preview.png", self.filament_view("collector-reader-location-preview"), name="filament-collector-reader-location-preview"),
            path("filament/collector/reader/supplier-barcodes/link/", self.filament_view("collector-reader-supplier-barcode-link"), name="filament-collector-reader-supplier-barcode-link"),
            path("filament/collector/reader/reels/mark-label-printed/", self.filament_view("collector-reader-mark-label-printed"), name="filament-collector-reader-mark-label-printed"),
            path("filament/collector/reader/reels/<str:code>/remaining/", self.filament_view("collector-reader-remaining"), name="filament-collector-reader-remaining"),
            path("filament/collector/reader/reels/<str:code>/retire/", self.filament_view("collector-reader-retire"), name="filament-collector-reader-retire"),
            path("filament/collector/reader/reels/<str:code>/unretire/", self.filament_view("collector-reader-unretire"), name="filament-collector-reader-unretire"),
            path("filament/collector/reader/reels/<str:code>/shelve/", self.filament_view("collector-reader-shelve"), name="filament-collector-reader-shelve"),
            path("filament/collector/reader/reels/<str:code>/open-sealed/", self.filament_view("collector-reader-open-sealed"), name="filament-collector-reader-open-sealed"),
            path("filament/collector/reader/reels/<str:code>/mark-sealed/", self.filament_view("collector-reader-mark-sealed"), name="filament-collector-reader-mark-sealed"),
            path("filament/collector/reader/reels/<str:code>/dismiss-unknown/", self.filament_view("collector-reader-dismiss-unknown"), name="filament-collector-reader-dismiss-unknown"),
            path("filament/collector/reader/reels/<str:code>/no-rfid/", self.filament_view("collector-reader-no-rfid"), name="filament-collector-reader-no-rfid"),
            path("filament/collector/reader/reels/<str:code>/rfid-deferred/", self.filament_view("collector-reader-rfid-deferred"), name="filament-collector-reader-rfid-deferred"),
            path("filament/collector/reader/reels/<str:code>/supplier-barcode/", self.filament_view("collector-reader-supplier-barcode"), name="filament-collector-reader-supplier-barcode"),
            path("filament/collector/reader/reels/<str:code>/accept-quantity/", self.filament_view("collector-reader-accept-quantity"), name="filament-collector-reader-accept-quantity"),
            path("filament/collector/reader/tags/unlinked/", self.filament_view("collector-reader-unlinked-tags"), name="filament-collector-reader-unlinked-tags"),
            path("filament/collector/reader/tags/link/", self.filament_view("collector-reader-link-tag"), name="filament-collector-reader-link-tag"),
            path("filament/collector/reader/tags/register-and-link/", self.filament_view("collector-reader-register-and-link-tag"), name="filament-collector-reader-register-and-link-tag"),
            path("filament/collector/reader/tags/open-and-link/", self.filament_view("collector-reader-open-and-link-tag"), name="filament-collector-reader-open-and-link-tag"),
            path("filament/collector/reader/thumbnail/<int:part_pk>/", self.filament_view("collector-reader-thumbnail"), name="filament-collector-reader-thumbnail"),
            re_path(r"^filament/", dashboard_unavailable, name="filament-unknown"),
        ]

    def filament_view(self, name):
        """Resolve the dashboard view per request.

        InvenTree builds plugin URLs when the plugin is constructed, before AppMixin installs
        this app, so the model-backed views can only be imported once the app is ready.
        """
        views = {}

        @csrf_exempt
        def dispatch(request, *args, **kwargs):
            if not app_ready():
                return dashboard_unavailable(request)
            if name not in views:
                from .api import VIEWS

                views[name] = VIEWS[name].as_view(plugin=self)
            return views[name](request, *args, **kwargs)

        return dispatch

    def filament_category_ids(self):
        category = filament_category(self, required=False)
        return set(category.getUniqueChildren().values_list('pk', flat=True)) if category else set()

    def get_ui_panels(self, request, context, **kwargs):
        if context.get('target_model', None) != 'partcategory':
            return []

        panels = [
            {
                'key': 'tile-view-panel',
                'title': 'Tile View',
                'icon': 'ti:layout-grid:outline',
                'source': self.plugin_static_file('tile_panel.js'),
            }
        ]
        try:
            target = int(context.get('target_id'))
        except (TypeError, ValueError):
            return panels
        if target in self.filament_category_ids():
            panels.append({
                'key': 'filament-dashboard-panel',
                'title': 'Filament Dashboard',
                'icon': 'ti:chart-bar:outline',
                'source': self.plugin_static_file('filament_dashboard.js'),
                'context': {
                    'app_ready': app_ready(),
                    'is_staff': bool(getattr(request.user, 'is_staff', False)),
                },
            })
        return panels
