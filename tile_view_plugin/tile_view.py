from django.core.exceptions import ValidationError
from django.urls import path

from plugin import InvenTreePlugin
from plugin.mixins import SettingsMixin, UrlsMixin, UserInterfaceMixin

OPENED_LOCATION = "OPENED_FILAMENT_LOCATION"


def validate_opened_location(value):
    from stock.models import StockLocation

    if not StockLocation.objects.filter(pk=int(value)).exists():
        raise ValidationError({"value": "Select an existing stock location."})


class PartTilePlugin(SettingsMixin, UrlsMixin, UserInterfaceMixin, InvenTreePlugin):
    NAME = "Part Tile View"
    SLUG = "tileview"
    TITLE = "Part Tile View"
    AUTHOR = "Integral Media Inc."
    DESCRIPTION = "A dedicated gallery view with scalable part images and configurable display options."
    VERSION = "2.0.0"

    SETTINGS = {
        OPENED_LOCATION: {
            "name": "Opened filament location",
            "description": "Root stock location for opened filament totals, including child locations.",
            "default": 875,
            "validator": [int, validate_opened_location],
        },
    }

    def setup_urls(self):
        from .opened_filament import OpenedFilamentPartList, OpenedFilamentView
        from .preferences import TilePreferencesView

        return [
            path("opened-filament/", OpenedFilamentView.as_view(plugin=self), name="opened-filament"),
            path("opened-filament/parts/", OpenedFilamentPartList.as_view(plugin=self), name="opened-filament-parts"),
            path("preferences/", TilePreferencesView.as_view(), name="preferences"),
        ]

    def get_ui_panels(self, request, context, **kwargs):
        target_model = context.get('target_model', None)

        if target_model == 'partcategory':
            return [
                {
                    'key': 'tile-view-panel',
                    'title': 'Tile View',
                    'icon': 'ti:layout-grid:outline',
                    'source': self.plugin_static_file('tile_panel.js'),
                }
            ]

        return []