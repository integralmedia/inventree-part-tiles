from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from rest_framework.test import APIRequestFactory, force_authenticate

from common.models import Parameter, ParameterTemplate
from part.models import Part, PartCategory
from stock.models import StockItem, StockLocation

from tile_view_plugin.opened_filament import OpenedFilamentView
from tile_view_plugin.tile_view import PartTilePlugin, validate_opened_location


class OpenedFilamentTests(TestCase):
    def test_summary_includes_nested_locations_and_hidden_variants(self):
        root = StockLocation.objects.create(name="Tile test opened")
        child = StockLocation.objects.create(name="Child", parent=root)
        nested = StockLocation.objects.create(name="Nested", parent=child)
        unrelated = StockLocation.objects.create(name="Tile test sealed")
        filament = PartCategory.objects.create(name="Tile test filament")
        category = PartCategory.objects.create(name="Tile test filament child", parent=filament)
        ordinary = Part.objects.create(name="Tile test ordinary")
        parent = Part.objects.create(name="Tile test template", category=category, is_template=True)
        spool = Part.objects.create(name="Tile test spool", category=category, variant_of=parent)
        refill = Part.objects.create(name="Tile test refill", category=category, variant_of=parent)
        missing = Part.objects.create(name="Tile test missing parameter", category=category, variant_of=parent)
        part_type = ContentType.objects.get_for_model(Part)
        parameter, _ = ParameterTemplate.objects.get_or_create(
            name="With Spool", model_type=part_type, defaults={"checkbox": True},
        )
        for part, value in [(spool, "True"), (refill, "False")]:
            Parameter.objects.create(model_type=part_type, model_id=part.pk, template=parameter, data=value)
        for part, location, quantity in [
            (spool, root, "1.25"),
            (spool, nested, "0.5"),
            (refill, child, "2"),
            (missing, root, "0.3"),
            (parent, root, "0.2"),
            (spool, unrelated, "10"),
            (ordinary, root, "10"),
        ]:
            StockItem.objects.create(part=part, location=location, quantity=Decimal(quantity))

        request = APIRequestFactory().get(
            "/plugin/tileview/opened-filament/", {"part": [parent.pk, spool.pk, ordinary.pk]},
        )
        user = get_user_model().objects.create(username="tile-stock-admin", is_superuser=True)
        force_authenticate(request, user=user)
        with patch("tile_view_plugin.opened_filament.FILAMENT_CATEGORY", filament.pk), patch.object(
            PartTilePlugin, "get_setting", return_value=root.pk,
        ):
            response = OpenedFilamentView.as_view(plugin=PartTilePlugin())(request)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data, {
            parent.pk: {"spool": "1.75000", "refill": "2.50000", "total": "4.25000"},
            spool.pk: {"spool": "1.75000", "refill": "0", "total": "1.75000"},
        })

    def test_requires_inventory_read_permissions(self):
        user = get_user_model().objects.create(username="tile-no-stock")
        request = APIRequestFactory().get("/plugin/tileview/opened-filament/", {"part": [1]})
        force_authenticate(request, user=user)
        response = OpenedFilamentView.as_view(plugin=PartTilePlugin())(request)
        self.assertEqual(response.status_code, 403)

    def test_deleted_location_does_not_return_unfiltered_stock(self):
        location = StockLocation.objects.create(name="Tile test deleted location")
        pk = location.pk
        validate_opened_location(pk)
        location.delete()
        request = APIRequestFactory().get("/plugin/tileview/opened-filament/", {"part": [1]})
        user = get_user_model().objects.create(username="tile-admin-deleted", is_superuser=True)
        force_authenticate(request, user=user)
        with patch.object(PartTilePlugin, "get_setting", return_value=pk):
            response = OpenedFilamentView.as_view(plugin=PartTilePlugin())(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("does not exist", str(response.data))
