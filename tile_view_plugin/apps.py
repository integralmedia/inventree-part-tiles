from django.apps import AppConfig


class TileViewPluginConfig(AppConfig):
    name = "tile_view_plugin"
    verbose_name = "Part Tile View"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self):
        from .stock_hooks import install

        install()
