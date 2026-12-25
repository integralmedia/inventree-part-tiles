from django.core.exceptions import ValidationError
from django.http import JsonResponse
from django.urls import path, re_path
from django.views.decorators.csrf import csrf_exempt

from plugin import InvenTreePlugin
from plugin.mixins import AppMixin, SettingsMixin, UrlsMixin, UserInterfaceMixin

from .scope import (
    FILAMENT_CATEGORY,
    FORECAST_COVER_DAYS,
    LOW_REMAINING_PERCENT,
    OPENED_LOCATION,
    app_ready,
    filament_category,
)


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
    VERSION = "2.1.0"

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
    }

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
            path("filament/variants/<int:part>/retirements/", self.filament_view("variant-retirements"), name="filament-variant-retirements"),
            path("filament/attention/", self.filament_view("attention"), name="filament-attention"),
            path("filament/locations/", self.filament_view("locations"), name="filament-locations"),
            path("filament/reels/open/", self.filament_view("open"), name="filament-open"),
            path("filament/reels/register/", self.filament_view("register"), name="filament-register"),
            path("filament/reels/<str:code>/", self.filament_view("reel"), name="filament-reel"),
            path("filament/reels/<str:code>/retire/", self.filament_view("retire"), name="filament-retire"),
            path("filament/reels/<str:code>/remaining/", self.filament_view("remaining"), name="filament-remaining"),
            path("filament/reels/<str:code>/dismiss/", self.filament_view("dismiss"), name="filament-dismiss"),
            path("filament/reels/<str:code>/relink/", self.filament_view("relink"), name="filament-relink"),
            path("filament/reels/<str:code>/void/", self.filament_view("void"), name="filament-void"),
            path("filament/retirements/<int:pk>/reverse/", self.filament_view("reverse"), name="filament-reverse"),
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
