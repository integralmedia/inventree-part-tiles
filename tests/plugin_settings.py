from unittest.mock import patch

from tile_view_plugin.tile_view import PartTilePlugin


def plugin_settings(**values):
    """Patch PartTilePlugin settings by key, falling back to declared defaults."""
    def get_setting(key, *args, **kwargs):
        if key in values:
            return values[key]
        return PartTilePlugin.SETTINGS[key]["default"]

    return patch.object(PartTilePlugin, "get_setting", side_effect=get_setting)
