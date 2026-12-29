from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from common.models import Parameter, ParameterTemplate
from company.models import Company, SupplierPart
from order.models import PurchaseOrder, PurchaseOrderLineItem
from order.status_codes import PurchaseOrderStatus
from part.models import Part, PartCategory
from stock.models import StockItem, StockLocation

from tile_view_plugin import dashboard, reels
from tile_view_plugin.api import (
    AcceptQuantityView, AttentionView, LookupView, OnePackageView, ReelInventoryView, RegisterView, RelinkView,
    RetireView, SplitView, SummaryView, VariantRetirementsView,
)
from tile_view_plugin.models import CODE_ALPHABET, FilamentReel, ReelEvent, ReelRetirement
from tile_view_plugin.scope import FilamentScope
from tile_view_plugin.tile_view import PartTilePlugin

from plugin_settings import plugin_settings


class FilamentBase(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create(username="filament-admin", is_superuser=True, is_staff=True)
        self.filament = PartCategory.objects.create(name="Filament")
        self.pla = PartCategory.objects.create(name="PLA", parent=self.filament)
        self.other_category = PartCategory.objects.create(name="Screws")
        self.opened = StockLocation.objects.create(name="Opened")
        self.drawer = StockLocation.objects.create(name="Drawer", parent=self.opened)
        self.shelf = StockLocation.objects.create(name="Opened shelf", parent=self.opened, structural=True)
        self.sealed = StockLocation.objects.create(name="Sealed")
        self.template = Part.objects.create(name="PLA Basic Black", category=self.pla, is_template=True, units="kg")
        self.spool = Part.objects.create(name="PLA Basic Black spool", category=self.pla, variant_of=self.template, units="kg")
        self.refill = Part.objects.create(name="PLA Basic Black refill", category=self.pla, variant_of=self.template, units="kg")
        part_type = ContentType.objects.get_for_model(Part)
        template, _ = ParameterTemplate.objects.get_or_create(name="With Spool", model_type=part_type, defaults={"checkbox": True})
        Parameter.objects.create(model_type=part_type, model_id=self.spool.pk, template=template, data="True")
        self.enterContext(plugin_settings(
            FILAMENT_CATEGORY=self.filament.pk, OPENED_FILAMENT_LOCATION=self.opened.pk,
            FORECAST_COVER_DAYS=30, LOW_REMAINING_PERCENT=20,
        ))
        self.plugin = PartTilePlugin()

    @property
    def scope(self):
        """A fresh scope per call, like each request: ingest can create opened locations in between."""
        return FilamentScope(self.plugin)

    def stock(self, part, location, quantity, **kwargs):
        return StockItem.objects.create(part=part, location=location, quantity=Decimal(str(quantity)), **kwargs)

    def open(self, item, quantity=None, code=None):
        return reels.open_reel(
            self.scope, self.user, stock_item=item.pk, location=self.drawer.pk, quantity=quantity,
            expected_quantity=str(item.quantity), confirm_single=True, code=code,
        )

    def register(self, item, code=None):
        return reels.register_reel(
            self.scope, self.user, stock_item=item.pk, expected_quantity=str(item.quantity), confirm_single=True, code=code,
        )

    def retire(self, reel, reason="consumed", note=""):
        item = StockItem.objects.get(pk=reel.stock_item_id)
        return reels.retire_reel(
            self.scope, self.user, code=reel.code, reason=reason, note=note,
            expected_quantity=str(item.quantity), expected_location=item.location_id,
        )

    def api(self, view, method="get", data=None, user=None, **kwargs):
        factory = APIRequestFactory()
        request = getattr(factory, method)("/plugin/tileview/filament/", data, format="json" if method == "post" else None)
        force_authenticate(request, user=user or self.user)
        return view.as_view(plugin=self.plugin)(request, **kwargs)


class ReelInventoryTests(FilamentBase):
    def inventory(self, **params):
        response = self.api(ReelInventoryView, data=params)
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def results(self, **params):
        data = self.inventory(**params)
        return [row for group in data["groups"] for section in group["sections"] for row in section["rows"]]

    def test_includes_each_current_stock_record_once_and_filters_by_state(self):
        bulk = self.stock(self.spool, self.sealed, 3)
        opened = self.open(bulk, quantity="1")
        sealed = reels.register_reels(
            self.scope, self.user, stock_item=bulk.pk, expected_quantity="2",
            confirm_single=True, packages=[{}], quantity="1", sealed=True,
        )[0]
        unidentified = self.stock(self.refill, self.drawer, 1)
        retired = self.register(self.stock(self.refill, self.drawer, 1))
        self.retire(retired)
        self.stock(Part.objects.create(name="Screw", category=self.other_category), self.sealed, 5)
        part_type = ContentType.objects.get_for_model(Part)
        code_template, _ = ParameterTemplate.objects.get_or_create(name="Filament Code", model_type=part_type)
        Parameter.objects.create(model_type=part_type, model_id=self.spool.pk, template=code_template, data="10200")

        def rows(**params):
            return {
                row["stock"]["pk"]: (row["state"], row["stock"]["reel"]["code"] if row["stock"]["reel"] else None)
                for row in self.results(**params)
            }

        expected = {
            bulk.pk: ("sealed", None), sealed.stock_item_id: ("sealed", sealed.code),
            unidentified.pk: ("opened", None), opened.stock_item_id: ("opened", opened.code),
        }
        data = self.inventory()
        self.assertEqual(data["entries"], 4)
        self.assertEqual(data["counts"], {"all": 4, "opened": 2, "sealed": 2, "unidentified": 1, "review": 0, "shelving": 0})
        self.assertEqual(rows(), expected)
        self.assertEqual(set(rows(status="sealed")), {bulk.pk, sealed.stock_item_id})
        self.assertEqual(set(rows(status="opened")), {unidentified.pk, opened.stock_item_id})
        self.assertEqual(set(rows(status="unidentified")), {unidentified.pk})
        self.assertEqual(set(rows(search=opened.code.lower())), {opened.stock_item_id})
        self.assertEqual(set(rows(search=f"black drawer #{unidentified.pk}")), {unidentified.pk})
        self.assertEqual(rows(search="10200"), expected)
        self.assertEqual(rows(search="pla"), expected)
        self.assertEqual(rows(status="unidentified", search="nothing-matches"), {})

    def test_groups_by_filament_type_then_status(self):
        petg = PartCategory.objects.create(name="PETG", parent=self.filament)
        petg_part = Part.objects.create(name="PETG Blue spool", category=petg, units="kg")
        sealed = self.stock(self.spool, self.sealed, 1)
        unidentified = self.stock(self.refill, self.drawer, 1)
        opened = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        review = self.stock(self.refill, self.drawer, 2)
        blue = self.stock(petg_part, self.sealed, 1)
        data = self.inventory()
        layout = {
            group["type"]["name"]: [
                (section["status"], [row["stock"]["pk"] for row in section["rows"]]) for section in group["sections"]
            ]
            for group in data["groups"]
        }
        tree = list(PartCategory.objects.filter(pk__in=[self.pla.pk, petg.pk]).order_by("tree_id", "lft").values_list("name", flat=True))
        self.assertEqual([group["type"]["name"] for group in data["groups"]], tree)
        self.assertEqual(layout["PLA"], [
            ("review", [review.pk]), ("unidentified", [unidentified.pk]),
            ("opened", [opened.stock_item_id]), ("sealed", [sealed.pk]),
        ])
        self.assertEqual(layout["PETG"], [("sealed", [blue.pk])])
        self.assertEqual({t["name"]: t["entries"] for t in data["types"]}, {"PLA": 4, "PETG": 1})
        only = self.inventory(type=petg.pk)
        self.assertEqual(only["counts"]["all"], 1)
        self.assertEqual(len(only["types"]), 2)
        self.assertEqual([group["type"]["pk"] for group in only["groups"]], [petg.pk])
        self.assertEqual(self.api(ReelInventoryView, data={"type": "x"}).status_code, 400)

    def test_review_keeps_live_location_state_and_includes_stock_exceptions(self):
        unlocated = self.stock(self.spool, None, 1)
        unsplit = self.stock(self.refill, self.drawer, 2)
        missing = self.register(self.stock(self.spool, self.drawer, 1))
        moved = self.register(self.stock(self.spool, self.drawer, 1))
        StockItem.objects.filter(pk=missing.stock_item_id).update(quantity=0)
        StockItem.objects.filter(pk=moved.stock_item_id).update(location=self.sealed)
        results = self.results(status="review")
        self.assertEqual(len(results), 4)
        stock = {row["stock"]["pk"]: row for row in results if row["stock"]}
        self.assertEqual(set(stock), {unlocated.pk, unsplit.pk, moved.stock_item_id})
        self.assertEqual(stock[unlocated.pk]["state"], "unlocated")
        self.assertEqual(stock[moved.stock_item_id]["state"], "sealed")
        self.assertEqual(stock[moved.stock_item_id]["stock"]["reel"]["code"], moved.code)
        self.assertEqual(self.results(status="sealed"), [stock[moved.stock_item_id]])
        unavailable = [row for row in results if row["unavailable_reel"]]
        self.assertEqual([row["unavailable_reel"]["code"] for row in unavailable], [missing.code])

    def test_inventory_requires_stock_and_part_view_and_valid_filters(self):
        viewer = get_user_model().objects.create(username="no-stock-view")
        self.assertEqual(self.api(ReelInventoryView, user=viewer).status_code, 403)
        self.assertEqual(self.api(ReelInventoryView, data={"status": "retired"}).status_code, 400)


class ReelIdentityTests(FilamentBase):
    def test_codes_use_readable_alphabet_and_normalize_case(self):
        self.assertEqual(set(CODE_ALPHABET) & set("IO01"), set())
        for _ in range(50):
            self.assertIsNotNone(reels.normalize_code(reels.generate_code()))
        self.assertEqual(reels.normalize_code("  m2sx "), "M2SX")
        for invalid in ("M2S", "M2SXX", "M0SX", "MISX", "M2S\u00df", 1234):
            self.assertIsNone(reels.normalize_code(invalid))

    def test_partial_open_splits_into_opened_location_with_custom_id(self):
        bulk = self.stock(self.spool, self.sealed, 3)
        reel = self.open(bulk, quantity="1", code=" 8ag3 ")
        bulk.refresh_from_db()
        opened = reel.stock_item
        self.assertEqual(reel.code, "8AG3")
        self.assertEqual((bulk.quantity, bulk.location_id), (2, self.sealed.pk))
        self.assertEqual((opened.quantity, opened.location_id, opened.parent_id), (1, self.drawer.pk, bulk.pk))
        self.assertEqual((reel.kind, reel.origin, reel.registered_quantity), ("spool", "opened", 1))
        self.assertTrue(ReelEvent.objects.filter(reel=reel, action="opened").exists())

    def test_whole_open_moves_entry_and_count_units_open_one(self):
        single = self.stock(self.refill, self.sealed, 1)
        reel = self.open(single, quantity="1")
        self.assertEqual(reel.stock_item_id, single.pk)
        self.assertEqual(reel.kind, "refill")
        counted = Part.objects.create(name="Sample pack", category=self.pla, units="ea")
        bag = self.stock(counted, self.sealed, 3)
        with self.assertRaises(ValidationError):
            self.open(bag, quantity="2")
        reel = self.open(bag)
        self.assertEqual(reel.stock_item.quantity, 1)

    def test_open_guards_leave_stock_unchanged(self):
        item = self.stock(self.spool, self.sealed, 2)
        with self.assertRaises(reels.ReelConflict):
            reels.open_reel(self.scope, self.user, stock_item=item.pk, location=self.drawer.pk, quantity="1",
                            expected_quantity="3", confirm_single=True)
        with self.assertRaises(ValidationError):
            reels.open_reel(self.scope, self.user, stock_item=item.pk, location=self.shelf.pk, quantity="1",
                            expected_quantity="2", confirm_single=True)
        with self.assertRaises(ValidationError):
            reels.open_reel(self.scope, self.user, stock_item=item.pk, location=self.drawer.pk, quantity="1",
                            expected_quantity="2", confirm_single=False)
        screws = self.stock(Part.objects.create(name="Screw", category=self.other_category), self.sealed, 5)
        with self.assertRaises(ValidationError):
            self.open(screws, quantity="1")
        item.refresh_from_db()
        self.assertEqual((item.quantity, item.location_id), (2, self.sealed.pk))
        self.assertFalse(FilamentReel.objects.exists())

    def test_register_does_not_move_stock_and_ids_are_never_reused(self):
        item = self.stock(self.spool, self.drawer, 1)
        reel = self.register(item, code="M2SX")
        item.refresh_from_db()
        self.assertEqual((item.quantity, item.location_id, reel.origin), (1, self.drawer.pk, "registered"))
        with self.assertRaises(reels.ReelConflict):
            self.register(item)
        reels.void_reel(self.scope, self.user, code="m2sx", reason="Registered the wrong spool")
        with self.assertRaises(ValidationError):
            self.register(item, code="M2SX")
        self.assertNotEqual(self.register(item).code, "M2SX")

    def test_sealed_stock_cannot_be_registered(self):
        with self.assertRaises(ValidationError):
            self.register(self.stock(self.spool, self.sealed, 1))

    def counted(self):
        return Part.objects.create(name="PLA Marble refill", category=self.pla)

    def test_register_splits_one_package_off_counted_stock_with_remaining(self):
        pool = self.stock(self.counted(), self.drawer, 2)
        reel = reels.register_reel(self.scope, self.user, stock_item=pool.pk, expected_quantity="2",
                                   confirm_single=True, remaining="40")
        pool.refresh_from_db()
        self.assertEqual((pool.quantity, pool.location_id), (1, self.drawer.pk))
        self.assertEqual((reel.stock_item.quantity, reel.stock_item.parent_id, reel.registered_quantity), (1, pool.pk, 1))
        self.assertEqual(reel.readings.get().fraction, Decimal("0.4"))
        self.assertEqual(ReelEvent.objects.get(reel=reel, action="registered").after["split_from"], pool.pk)
        last = self.register(pool)
        self.assertEqual(last.stock_item_id, pool.pk)
        self.assertFalse(last.readings.exists())
        self.assertEqual(StockItem.objects.filter(part=pool.part).count(), 2)

    def test_bulk_register_kg_packages_to_chosen_location(self):
        pool = self.stock(self.spool, self.drawer, 3)
        other = self.opened
        created = reels.register_reels(
            self.scope, self.user, stock_item=pool.pk, expected_quantity="3", confirm_single=True, quantity="1",
            location=other.pk, packages=[{"code": "M2SX", "remaining": "0.5"}, {}, {"remaining": "1"}],
        )
        self.assertEqual(created[0].code, "M2SX")
        self.assertEqual(created[2].stock_item_id, pool.pk)
        self.assertEqual(
            [(r.stock_item.quantity, r.stock_item.location_id) for r in created], [(1, other.pk)] * 3)
        self.assertEqual(created[0].readings.get().fraction, Decimal("0.5"))

    def test_register_rejects_too_many_packages_and_rolls_back_bad_remaining(self):
        pool = self.stock(self.counted(), self.drawer, 2)
        with self.assertRaises(ValidationError):
            reels.register_reels(self.scope, self.user, stock_item=pool.pk, expected_quantity="2",
                                 confirm_single=True, packages=[{}, {}, {}])
        with self.assertRaises(ValidationError):
            reels.register_reels(self.scope, self.user, stock_item=pool.pk, expected_quantity="2",
                                 confirm_single=True, packages=[{}, {"remaining": "150"}])
        with self.assertRaises(ValidationError):
            reels.register_reels(self.scope, self.user, stock_item=self.stock(self.spool, self.drawer, 2).pk,
                                 expected_quantity="2", confirm_single=True, packages=[{}, {}])
        pool.refresh_from_db()
        self.assertEqual(pool.quantity, 2)
        self.assertEqual(StockItem.objects.filter(part=pool.part).count(), 1)
        self.assertFalse(FilamentReel.objects.exists())

    def test_split_reel_keeps_one_package_and_records_no_usage(self):
        pool = self.stock(self.counted(), self.drawer, 2)
        reel = reels._create_reel(pool, self.user, FilamentReel.Origin.REGISTERED, None, "dashboard")
        self.assertEqual([p["code"] for p in reels.reel_exceptions(reel, pool, self.scope.opened_ids, True)], ["multiple"])
        with self.assertRaises(reels.ReelConflict):
            self.retire(reel)
        reel, split = reels.split_reel(self.scope, self.user, code=reel.code, expected_quantity="2", remaining="70")
        pool.refresh_from_db()
        self.assertEqual((pool.quantity, reel.registered_quantity, reel.stock_item_id), (1, 1, pool.pk))
        self.assertEqual((split.quantity, split.location_id), (1, self.drawer.pk))
        self.assertEqual(reels.reel_exceptions(reel, pool, self.scope.opened_ids, True), [])
        self.assertEqual(list(reel.events.filter(action__in=["split", "stock_split"]).values_list("action", flat=True)), ["split"])
        self.assertEqual(reel.readings.get().fraction, Decimal("0.7"))
        self.assertFalse(ReelRetirement.objects.exists())
        self.assertEqual(self.register(split).stock_item_id, split.pk)

    def test_split_kg_reel_needs_amount_kept_and_remaining(self):
        reel = self.register(self.stock(self.spool, self.drawer, 3))
        for kwargs in ({"remaining": "1"}, {"quantity": "3", "remaining": "1"}, {"quantity": "1"}):
            with self.assertRaises(ValidationError):
                reels.split_reel(self.scope, self.user, code=reel.code, expected_quantity="3", **kwargs)
        reel, split = reels.split_reel(self.scope, self.user, code=reel.code, expected_quantity="3",
                                       quantity="1", remaining="0.25")
        self.assertEqual((reel.registered_quantity, split.quantity), (1, 2))
        self.assertEqual(reel.readings.get().fraction, Decimal("0.25"))

    def test_register_and_split_api(self):
        pool = self.stock(self.counted(), self.drawer, 4)
        response = self.api(RegisterView, "post", {
            "stock_item": pool.pk, "expected_quantity": "4", "confirm_single": True, "packages": [{"remaining": "100"}] * 2,
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(len(response.data["reels"]), 2)
        pool.refresh_from_db()
        legacy = reels._create_reel(pool, self.user, FilamentReel.Origin.REGISTERED, None, "dashboard")
        response = self.api(SplitView, "post", {"expected_quantity": "2", "remaining": "50"}, code=legacy.code)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["exceptions"], response.data["split_stock"]["quantity"]), ([], "1"))

    def test_kg_reel_above_one_kg_needs_split_or_confirmation(self):
        flagged = self.register(self.stock(self.spool, self.drawer, 3))
        codes = lambda reel: [p["code"] for p in reels.reel_exceptions(reel, reel.stock_item, self.scope.opened_ids, True)]
        self.assertEqual(codes(flagged), ["multiple"])
        with self.assertRaises(reels.ReelConflict):
            self.retire(flagged)
        response = self.api(OnePackageView, "post", {"expected_quantity": "3"}, code=flagged.code)
        self.assertEqual((response.status_code, response.data["exceptions"]), (200, []), response.data)
        self.assertTrue(ReelEvent.objects.filter(reel=flagged, action="confirmed").exists())
        stated = reels.register_reel(self.scope, self.user, stock_item=self.stock(self.spool, self.drawer, 2).pk,
                                     expected_quantity="2", confirm_single=True, quantity="2")
        self.assertEqual(codes(stated), [])
        with self.assertRaises(ValidationError):
            reels.confirm_single_package(self.scope, self.user, code=self.register(self.stock(self.spool, self.drawer, 1)).code,
                                         expected_quantity="1")

    def test_open_records_optional_remaining(self):
        reel = reels.open_reel(self.scope, self.user, stock_item=self.stock(self.spool, self.sealed, 2).pk,
                               location=self.drawer.pk, quantity="1", expected_quantity="2", confirm_single=True,
                               remaining="0.9")
        self.assertEqual(reel.readings.get().fraction, Decimal("0.9"))


class SealedReelTests(FilamentBase):
    def label_sealed(self, item, count=1, quantity="1"):
        return reels.register_reels(
            self.scope, self.user, stock_item=item.pk, expected_quantity=str(item.quantity), confirm_single=True,
            packages=[{} for _ in range(count)], quantity=quantity, sealed=True,
        )

    def test_sealed_packages_get_ids_in_place_and_count_as_sealed(self):
        bulk = self.stock(self.spool, self.sealed, 3)
        first, second = self.label_sealed(bulk, count=2)
        for reel in (first, second):
            reel.refresh_from_db()
            self.assertTrue(reel.sealed)
            self.assertEqual((reel.origin, reel.stock_item.location_id, reel.stock_item.quantity), ("sealed", self.sealed.pk, 1))
            self.assertEqual(reels.reel_exceptions(reel, reel.stock_item, self.scope.opened_ids, True), [])
        self.assertEqual(StockItem.objects.get(pk=bulk.pk).quantity, 1)
        detail = dashboard.group_detail(self.scope, self.template.pk)
        labelled = [row for row in detail["stock"] if row["reel"]]
        self.assertEqual({row["state"] for row in labelled}, {"sealed"})
        self.assertTrue(all(row["reel"]["sealed"] and row["reel"]["opened_at"] is None for row in labelled))
        with self.assertRaises(ValidationError):
            self.label_sealed(self.stock(self.spool, self.drawer, 1))
        with self.assertRaises(reels.ReelConflict):
            reels.open_reel(self.scope, self.user, stock_item=first.stock_item_id, location=self.drawer.pk, quantity="1",
                            expected_quantity="1", confirm_single=True)

    def test_open_sealed_reel_then_mark_it_sealed_again(self):
        reel = self.label_sealed(self.stock(self.refill, self.sealed, 1))[0]
        reel = reels.open_sealed_reel(self.scope, self.user, code=reel.code, location=self.drawer.pk, remaining="0.8")
        reel.refresh_from_db()
        self.assertFalse(reel.sealed)
        self.assertEqual((reel.code, reel.stock_item.location_id, reel.location_pk), (reel.code, self.drawer.pk, self.drawer.pk))
        self.assertEqual(reel.events.get(action="opened").before["location"], self.sealed.pk)
        self.assertEqual(reel.readings.get().fraction, Decimal("0.8"))
        with self.assertRaises(reels.ReelConflict):
            reels.open_sealed_reel(self.scope, self.user, code=reel.code, location=self.drawer.pk)

        with self.assertRaises(ValidationError):
            reels.mark_sealed(self.scope, self.user, code=reel.code, location=self.drawer.pk)
        reels.mark_sealed(self.scope, self.user, code=reel.code, reason="Never opened")
        reel.refresh_from_db()
        self.assertTrue(reel.sealed)
        self.assertEqual((reel.stock_item.location_id, reel.location_pk), (self.sealed.pk, self.sealed.pk))
        self.assertTrue(reel.events.filter(action="sealed", reason="Never opened").exists())
        self.assertEqual(reels.reel_exceptions(reel, reel.stock_item, self.scope.opened_ids, True), [])

    def test_mark_sealed_returns_an_opened_reel_to_where_it_came_from(self):
        reel = self.open(self.stock(self.spool, self.sealed, 2), quantity="1")
        payload = dashboard.reel_payload(reel, self.scope, history=True)
        self.assertEqual(payload["sealed_from"], {"pk": self.sealed.pk, "name": "Sealed"})
        self.assertFalse(payload["sealed"])
        reels.mark_sealed(self.scope, self.user, code=reel.code)
        reel.refresh_from_db()
        self.assertEqual((reel.sealed, reel.stock_item.location_id), (True, self.sealed.pk))

    def test_sealed_reel_stored_in_the_opened_location_needs_review(self):
        reel = self.label_sealed(self.stock(self.spool, self.sealed, 1))[0]
        FilamentReel.objects.filter(pk=reel.pk).update(location_pk=self.drawer.pk)
        StockItem.objects.filter(pk=reel.stock_item_id).update(location=self.drawer)
        reel.refresh_from_db()
        codes = [p["code"] for p in reels.reel_exceptions(reel, reel.stock_item, self.scope.opened_ids, True)]
        self.assertEqual(codes, ["sealed_opened"])

    def test_native_move_into_the_opened_location_opens_a_sealed_reel(self):
        from plugin.registry import registry

        # The stock hook may run a reloaded copy of the locations module, so patch the registry it asks.
        self.enterContext(mock.patch.object(registry, "get_plugin", return_value=self.plugin))
        reel = self.label_sealed(self.stock(self.spool, self.sealed, 1))[0]
        other = StockLocation.objects.create(name="Garage")
        StockItem.objects.get(pk=reel.stock_item_id).move(other, "Reorganised", self.user)
        reel.refresh_from_db()
        self.assertTrue(reel.sealed)
        StockItem.objects.get(pk=reel.stock_item_id).move(self.drawer, "Opened it", self.user)
        reel.refresh_from_db()
        self.assertFalse(reel.sealed)
        self.assertTrue(reel.events.filter(action="opened", source="inventree").exists())


class RetirementTests(FilamentBase):
    def test_reel_lookup_prefers_variant_colour_and_inherits_template_descriptors(self):
        part_type = ContentType.objects.get_for_model(Part)
        for name, part, value in (
            ("Filament Colour", self.template, "Black"),
            ("Filament Colour", self.refill, "Graphite"),
            ("Filament Brand", self.template, "Example Brand"),
            ("Filament HEX Code", self.template, "#000000"),
            ("Filament HEX Code", self.refill, "#333333"),
        ):
            parameter, _ = ParameterTemplate.objects.get_or_create(name=name, model_type=part_type)
            Parameter.objects.create(model_type=part_type, model_id=part.pk, template=parameter, data=value)
        reel = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")

        response = self.api(LookupView, code=reel.code)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["filament"], {
            "type": "PLA", "colour": "Graphite", "brand": "Example Brand", "hex": "#333333",
        })
        self.assertEqual(response.data["hex"], "#333333")
        inherited = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        detail = dashboard.group_detail(self.scope, self.template.pk)
        colours = {stock["reel"]["code"]: stock["reel"]["hex"] for stock in detail["stock"]}
        self.assertEqual(colours, {reel.code: "#333333", inherited.code: "#000000"})

    def test_retirement_removes_stock_and_lookup_survives_deletion(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1, delete_on_deplete=True), quantity="1")
        stock_pk = reel.stock_item_id
        retirement = self.retire(reel)
        self.assertFalse(StockItem.objects.filter(pk=stock_pk).exists())
        reel.refresh_from_db()
        self.assertEqual((reel.status, reel.stock_item_id, retirement.stock_deleted), ("retired", None, True))
        self.assertEqual((retirement.quantity, retirement.unit, retirement.kind), (1, "kg", "spool"))

        response = self.api(LookupView, code=reel.code.lower())
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual((response.data["code"], response.data["rfid_uuid"]), (reel.code, None))
        self.assertEqual(response.data["retirements"][0]["reason_label"], "Fully consumed")
        with self.assertRaises(reels.ReelConflict):
            reels.retire_reel(self.scope, self.user, code=reel.code, reason="consumed",
                              expected_quantity="1", expected_location=self.drawer.pk)

    def test_retirement_validation_and_stale_requests_do_not_mutate(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        with self.assertRaises(ValidationError):
            self.retire(reel, reason="other")
        with self.assertRaises(ValidationError):
            self.retire(reel, reason="used")
        with self.assertRaises(reels.ReelConflict):
            reels.retire_reel(self.scope, self.user, code=reel.code, reason="consumed",
                              expected_quantity="1", expected_location=self.sealed.pk)
        reel.refresh_from_db()
        self.assertEqual((reel.status, reel.stock_item.quantity), ("active", 1))
        self.assertFalse(ReelRetirement.objects.exists())

    def test_native_quantity_change_is_flagged_and_reel_can_still_be_retired(self):
        reel = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        StockItem.objects.filter(pk=reel.stock_item_id).update(quantity=Decimal("0.4"))
        attention = dashboard.attention(self.scope)
        self.assertEqual([r["code"] for r in attention["exceptions"]], [reel.code])
        self.assertEqual(attention["exceptions"][0]["exceptions"][0]["code"], "quantity_changed")
        StockItem.objects.filter(pk=reel.stock_item_id).update(location=self.sealed)
        with self.assertRaises(reels.ReelConflict):
            self.retire(reel)
        StockItem.objects.filter(pk=reel.stock_item_id).update(location=self.drawer)
        self.assertEqual(self.retire(reel).quantity, Decimal("0.4"))
        self.assertFalse(StockItem.objects.filter(pk=reel.stock_item_pk, quantity__gt=0).exists())

    def test_reel_whose_stock_is_gone_retires_without_touching_stock(self):
        deleted = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        StockItem.objects.get(pk=deleted.stock_item_id).delete()
        deleted.refresh_from_db()
        response = self.api(RetireView, "post", {"reason": "consumed"}, code=deleted.code)
        self.assertEqual(response.status_code, 200, response.data)
        record = ReelRetirement.objects.get(reel=deleted)
        self.assertEqual((record.quantity, record.stock_deleted, record.stock_item_pk), (1, True, deleted.stock_item_pk))
        emptied = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        StockItem.objects.filter(pk=emptied.stock_item_id).update(quantity=0)
        self.assertEqual(self.retire(emptied).quantity, 1)
        self.assertEqual(FilamentReel.objects.filter(status="active").count(), 0)

    def test_retire_api_requires_stock_change_permission(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        viewer = get_user_model().objects.create(username="viewer")
        response = self.api(RetireView, "post", {"reason": "consumed"}, user=viewer, code=reel.code)
        self.assertEqual(response.status_code, 403)


class NativeStockOperationTests(FilamentBase):
    """Splits and merges done in InvenTree itself keep every reel ID attached to stock."""

    def counted_reel(self, quantity):
        part = Part.objects.filter(name="PLA Marble refill").first() or Part.objects.create(name="PLA Marble refill", category=self.pla)
        item = self.stock(part, self.drawer, quantity)
        return item, reels._create_reel(item, self.user, FilamentReel.Origin.REGISTERED, None, "dashboard")

    def problems(self, reel):
        reel.refresh_from_db()
        opened_ids = FilamentScope(self.plugin).opened_ids
        return [p["code"] for p in reels.reel_exceptions(reel, reel.stock_item, opened_ids, True)]

    def test_recounted_kg_reel_can_be_split_or_confirmed_as_one_reel(self):
        for action in ("split", "confirm"):
            item = self.stock(self.spool, self.drawer, 1)
            reel = self.register(item)
            StockItem.objects.filter(pk=item.pk).update(quantity=Decimal(2))
            self.assertEqual(self.problems(reel), ["multiple", "quantity_changed"])
            if action == "split":
                reels.split_reel(self.scope, self.user, code=reel.code, expected_quantity="2", quantity="1", remaining="0.6")
            else:
                reels.confirm_single_package(self.scope, self.user, code=reel.code, expected_quantity="2")
            self.assertEqual(self.problems(reel), [])

    def test_accept_quantity_clears_recounted_single_reel(self):
        item = self.stock(self.spool, self.drawer, 2)
        reel = self.register(item)
        StockItem.objects.filter(pk=item.pk).update(quantity=Decimal(1))
        self.assertEqual(self.problems(reel), ["quantity_changed"])

        response = self.api(AcceptQuantityView, "post", {"expected_quantity": "2"}, code=reel.code)
        self.assertEqual(response.status_code, 409)

        response = self.api(AcceptQuantityView, "post", {"expected_quantity": "1", "reason": "Only one physical reel"}, code=reel.code)
        self.assertEqual(response.status_code, 200, response.content)
        reel.refresh_from_db()
        self.assertEqual(self.problems(reel), [])
        self.assertEqual((reel.registered_quantity, reel.single_package), (Decimal(1), False))
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal(1))
        event = reel.events.get(action=ReelEvent.Action.QTY_ACCEPTED)
        self.assertEqual(event.reason, "Only one physical reel")
        self.assertEqual((event.before["registered_quantity"], event.after["registered_quantity"]), ("2", "1"))

    def test_accept_quantity_handles_single_package_recount_and_blocks_multiple(self):
        big = self.stock(self.spool, self.drawer, 3)
        big_reel = self.register(big)
        reels.confirm_single_package(self.scope, self.user, code=big_reel.code, expected_quantity="3")
        StockItem.objects.filter(pk=big.pk).update(quantity=Decimal("2.5"))
        self.assertEqual(self.problems(big_reel), ["quantity_changed"])
        reels.accept_quantity(self.scope, self.user, code=big_reel.code, expected_quantity="2.5")
        big_reel.refresh_from_db()
        self.assertEqual((big_reel.registered_quantity, big_reel.single_package, self.problems(big_reel)), (Decimal("2.5"), True, []))

        item = self.stock(self.spool, self.drawer, 1)
        reel = self.register(item)
        StockItem.objects.filter(pk=item.pk).update(quantity=Decimal(2))
        with self.assertRaises(ValidationError):
            reels.accept_quantity(self.scope, self.user, code=reel.code, expected_quantity="2")

        counted_item, counted_reel = self.counted_reel(1)
        StockItem.objects.filter(pk=counted_item.pk).update(quantity=Decimal(2))
        with self.assertRaises(ValidationError):
            reels.accept_quantity(self.scope, self.user, code=counted_reel.code, expected_quantity="2")

        wrong_part = self.stock(self.spool, self.drawer, 2)
        wrong_reel = self.register(wrong_part)
        StockItem.objects.filter(pk=wrong_part.pk).update(quantity=Decimal(1), part=self.refill)
        with self.assertRaises(reels.ReelConflict):
            reels.accept_quantity(self.scope, self.user, code=wrong_reel.code, expected_quantity="1")

    def test_native_split_keeps_reel_on_original_stock_and_syncs_quantity(self):
        item, reel = self.counted_reel(3)
        child = item.splitStock(Decimal(2), self.drawer, self.user)
        self.assertEqual(self.problems(reel), [])
        self.assertEqual((reel.stock_item_id, reel.registered_quantity), (item.pk, 1))
        self.assertFalse(FilamentReel.objects.filter(stock_item=child).exists())
        event = reel.events.get(action="stock_split")
        self.assertEqual((event.source, event.after["split_to"]), ("inventree", child.pk))
        self.assertFalse(ReelRetirement.objects.exists())

    def test_native_merge_moves_reel_to_surviving_stock(self):
        item, reel = self.counted_reel(1)
        item_pk = item.pk
        survivor = self.stock(item.part, self.drawer, 1)
        survivor.merge_stock_items([item], user=self.user)
        self.assertFalse(StockItem.objects.filter(pk=item_pk).exists())
        self.assertEqual(self.problems(reel), ["multiple"])
        self.assertEqual((reel.status, reel.stock_item_id, reel.stock_item_pk, reel.registered_quantity), ("active", survivor.pk, survivor.pk, 2))
        self.assertEqual(reel.events.get(action="stock_merged").after["merged_from"], item_pk)
        reels.split_reel(self.scope, self.user, code=reel.code, expected_quantity="2", remaining="100")
        self.assertEqual(self.problems(reel), [])

    def test_native_merge_into_reel_stock_and_transfer_merge_follow_the_reel(self):
        item, reel = self.counted_reel(1)
        item.merge_stock_items([self.stock(item.part, self.drawer, 1)], user=self.user)
        self.assertEqual((self.problems(reel), reel.stock_item_id, reel.registered_quantity), (["multiple"], item.pk, 2))
        other_drawer = StockLocation.objects.create(name="Drawer B", parent=self.opened)
        target = self.stock(item.part, other_drawer, 1)
        self.client.force_login(self.user)
        response = self.client.post("/api/stock/transfer/", {
            "items": [{"pk": item.pk, "quantity": "2", "merge": True}], "location": other_drawer.pk,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        self.assertFalse(StockItem.objects.filter(pk=item.pk).exists())
        reel.refresh_from_db()
        self.assertEqual((reel.stock_item_id, reel.registered_quantity, reel.location_pk), (target.pk, 3, other_drawer.pk))

    def test_stock_with_two_reel_ids_cannot_be_merged(self):
        first, reel_a = self.counted_reel(1)
        second, reel_b = self.counted_reel(1)
        self.assertFalse(first.can_merge(second))
        first.merge_stock_items([second], user=self.user)
        self.assertEqual(StockItem.objects.filter(pk__in=[first.pk, second.pk]).count(), 2)
        self.client.force_login(self.user)
        response = self.client.post("/api/stock/merge/", {
            "items": [{"item": first.pk}, {"item": second.pk}], "location": self.drawer.pk,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 400, response.content)
        self.assertIn(reel_a.code, response.content.decode())
        other_drawer = StockLocation.objects.create(name="Drawer B", parent=self.opened)
        second.location = other_drawer
        second.save()
        response = self.client.post("/api/stock/transfer/", {
            "items": [{"pk": first.pk, "quantity": "1", "merge": True}], "location": other_drawer.pk,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 201, response.content)
        for reel, item in ((reel_a, first), (reel_b, second)):
            self.assertEqual((self.problems(reel), reel.stock_item_id), ([], item.pk))


class CorrectionTests(FilamentBase):
    def test_relink_is_staff_only_and_keeps_quantities(self):
        reel = self.register(self.stock(self.spool, self.drawer, 1))
        right = self.stock(self.refill, self.drawer, Decimal("0.75"))
        manager = get_user_model().objects.create(username="not-staff", is_superuser=True)
        response = self.api(RelinkView, "post", {"stock_item": right.pk, "reason": "Wrong entry"}, user=manager, code=reel.code)
        self.assertEqual(response.status_code, 403)
        response = self.api(RelinkView, "post", {"stock_item": right.pk, "reason": "Wrong entry"}, code=reel.code)
        self.assertEqual(response.status_code, 200, response.data)
        reel.refresh_from_db()
        right.refresh_from_db()
        self.assertEqual((reel.stock_item_id, reel.kind, reel.registered_quantity, right.quantity),
                         (right.pk, "refill", Decimal("0.75"), Decimal("0.75")))
        self.assertEqual(reel.events.get(action="relinked").before["stock_item"], reel.events.first().after["stock_item"])

    def test_reverse_restores_original_depleted_item_once(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1, delete_on_deplete=False), quantity="1")
        item_pk = reel.stock_item_id
        retirement = self.retire(reel)
        reels.reverse_retirement(self.scope, self.user, retirement=retirement.pk, reason="Retired by mistake")
        reel.refresh_from_db()
        self.assertEqual((reel.status, reel.stock_item_id), ("active", item_pk))
        self.assertEqual(StockItem.objects.get(pk=item_pk).quantity, 1)
        with self.assertRaises(reels.ReelConflict):
            reels.reverse_retirement(self.scope, self.user, retirement=retirement.pk, reason="Again")
        summary = self.summary()
        self.assertEqual(summary["results"][0]["buckets"][0]["consumed"]["reels"], 0)

    def test_reverse_creates_replacement_when_item_was_deleted(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1, delete_on_deplete=True), quantity="1")
        retirement = self.retire(reel)
        reels.reverse_retirement(self.scope, self.user, retirement=retirement.pk, reason="Retired by mistake")
        reel.refresh_from_db()
        self.assertEqual((reel.status, reel.stock_item.quantity, reel.stock_item.location_id), ("active", 1, self.drawer.pk))
        self.assertTrue(retirement.reversal.replacement)

    def test_reverse_rejects_stock_restored_separately(self):
        reel = self.open(self.stock(self.spool, self.sealed, 1, delete_on_deplete=False), quantity="1")
        retirement = self.retire(reel)
        StockItem.objects.filter(pk=retirement.stock_item_pk).update(quantity=1)
        with self.assertRaises(reels.ReelConflict):
            reels.reverse_retirement(self.scope, self.user, retirement=retirement.pk, reason="Mistake")

    def summary(self, **params):
        response = self.api(SummaryView, data={"category": self.filament.pk, **params})
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.data


class RemainingAlertTests(FilamentBase):
    def test_dismissal_only_reopens_for_strictly_lower_reading(self):
        reel = self.register(self.stock(self.spool, self.drawer, 1))
        state = lambda: dashboard.reel_payload(FilamentReel.objects.get(pk=reel.pk), self.scope)["alert"]
        self.assertEqual(state(), "unknown")
        reels.record_remaining(self.scope, self.user, code=reel.code, value="0.5")
        self.assertEqual(state(), "ok")
        reels.record_remaining(self.scope, self.user, code=reel.code, value="0.15")
        self.assertEqual(state(), "open")
        reels.dismiss_alert(self.scope, self.user, code=reel.code)
        for value, expected in [("0.15", "dismissed"), ("0.18", "dismissed"), ("0.16", "dismissed"), ("0.1", "open")]:
            reels.record_remaining(self.scope, self.user, code=reel.code, value=value)
            self.assertEqual(state(), expected, value)
        with self.assertRaises(ValidationError):
            reels.record_remaining(self.scope, self.user, code=reel.code, value="1.5")
        item = StockItem.objects.get(pk=reel.stock_item_id)
        self.assertEqual(item.quantity, 1)

    def test_percent_mode_for_unitless_stock(self):
        part = Part.objects.create(name="Unitless refill", category=self.pla)
        reel = self.register(self.stock(part, self.drawer, 1))
        reading = reels.record_remaining(self.scope, self.user, code=reel.code, value="25")
        self.assertEqual((reading.mode, reading.fraction), ("percent", Decimal("0.25")))


class SummaryTests(FilamentBase):
    def summary(self, **params):
        response = self.api(SummaryView, data={"category": self.filament.pk, **params})
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.data

    def backdate_tracking(self, days):
        ReelEvent.objects.update(created_at=timezone.now() - timedelta(days=days))

    def test_variant_summary_separates_sealed_entries_estimates_and_review(self):
        self.stock(self.spool, self.sealed, 4)
        self.refill.units = "ea"
        self.refill.save()
        self.stock(self.refill, self.sealed, 3)
        estimated = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=estimated.code, value="0.2")
        self.register(self.stock(self.spool, self.drawer, 1))
        self.stock(self.spool, self.drawer, 2)
        changed = self.register(self.stock(self.spool, self.drawer, 1))
        StockItem.objects.filter(pk=changed.stock_item_id).update(quantity=Decimal("0.9"))

        parts = {part["pk"]: part for part in self.summary()["results"][0]["parts"]}
        spool, refill = parts[self.spool.pk], parts[self.refill.pk]
        self.assertEqual((spool["sealed_stock_entries"], Decimal(spool["sealed"])), (1, Decimal("4")))
        self.assertEqual((refill["unit_bucket"], refill["sealed_stock_entries"], Decimal(refill["sealed"])),
                         ("count", 1, Decimal("3")))
        self.assertEqual((spool["in_use_loads"], spool["in_use_nominal"], Decimal(spool["in_use_remaining"])),
                         (2, 1, Decimal("1.2")))
        self.assertEqual((spool["unidentified_entries"], spool["review_loads"]), (1, 1))
        self.assertFalse(refill["in_use_loads"])

    def test_unsplit_opened_stock_needs_review_and_filters(self):
        self.stock(self.spool, self.sealed, 5)
        self.stock(self.refill, self.drawer, 1)
        other = Part.objects.create(name="PLA Basic White", category=self.pla, units="kg")
        self.stock(other, self.drawer, 1)
        self.assertEqual(self.summary()["review_count"], 0)
        pool = self.stock(self.refill, self.drawer, 3)
        data = self.summary()
        group = next(g for g in data["results"] if g["key"] == self.template.pk)
        refill = next(p for p in group["parts"] if p["pk"] == self.refill.pk)
        self.assertEqual((data["review_count"], group["needs_review"], group["unsplit_entries"], refill["unsplit_entries"]),
                         (1, True, 1, 1))
        self.assertEqual([g["key"] for g in self.summary(needs_review="true")["results"]], [self.template.pk])
        self.assertEqual([entry["pk"] for entry in self.api(AttentionView).data["unsplit"]], [pool.pk])

    def test_variant_retired_list_pages_current_loads_and_keeps_exact_lookup(self):
        oldest = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        self.retire(oldest)
        recent = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        self.retire(recent)
        restored = self.open(self.stock(self.refill, self.sealed, 1, delete_on_deplete=False), quantity="1")
        record = self.retire(restored)
        reels.reverse_retirement(self.scope, self.user, retirement=record.pk, reason="Retired by mistake")
        self.retire(self.open(self.stock(self.spool, self.sealed, 1), quantity="1"))

        with mock.patch.object(dashboard, "RETIRED_PAGE_SIZE", 1):
            first = self.api(VariantRetirementsView, part=self.refill.pk)
            self.assertEqual(first.status_code, 200, first.data)
            self.assertEqual([row["code"] for row in first.data["results"]], [recent.code])
            self.assertEqual(first.data["next_offset"], 1)
            second = self.api(VariantRetirementsView, part=self.refill.pk, data={"offset": first.data["next_offset"]})
            self.assertEqual([row["code"] for row in second.data["results"]], [oldest.code])
            self.assertIsNone(second.data["next_offset"])

        found = self.api(LookupView, code=oldest.code.lower())
        self.assertEqual((found.status_code, found.data["code"], found.data["status"]), (200, oldest.code, "retired"))
        invalid = self.api(VariantRetirementsView, part=self.refill.pk, data={"offset": -1})
        self.assertEqual(invalid.status_code, 400)

    def test_segments_group_variants_and_forecast_with_on_order_toggle(self):
        self.stock(self.spool, self.sealed, 2)
        self.stock(self.refill, None, 1)
        consumed = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        self.retire(consumed)
        estimated = self.register(self.stock(self.spool, self.drawer, 1))
        reels.record_remaining(self.scope, self.user, code=estimated.code, value="0.5")
        self.stock(self.refill, self.drawer, 1)
        self.backdate_tracking(9)
        company = Company.objects.create(name="Bambu", is_supplier=True)
        supplier_part = SupplierPart.objects.create(part=self.refill, supplier=company, SKU="R1", pack_quantity="2")
        for reference, quantity, received, status in (
            ("PO-9001", 40, 1, PurchaseOrderStatus.PLACED), ("PO-9002", 50, 0, PurchaseOrderStatus.COMPLETE),
        ):
            order = PurchaseOrder.objects.create(supplier=company, reference=reference)
            PurchaseOrderLineItem.objects.create(order=order, part=supplier_part, quantity=quantity, received=received)
            PurchaseOrder.objects.filter(pk=order.pk).update(status=status.value)

        data = self.summary(start=(dashboard.local_date() - timedelta(days=9)).isoformat())
        self.assertEqual(data["count"], 1)
        group = data["results"][0]
        self.assertEqual((group["key"], group["variants"]), (self.template.pk, 2))
        kg = group["buckets"][0]
        self.assertEqual(kg["unit"], "kg")
        self.assertEqual(kg["sealed"], {"quantity": "2", "spool": "2", "refill": "0", "entries": 2 - 1})
        self.assertEqual(kg["opened"]["quantity"], "2")
        self.assertEqual((kg["opened"]["identified"], kg["opened"]["unidentified"]), (1, 1))
        self.assertEqual(kg["unlocated"]["quantity"], "1")
        self.assertEqual(kg["on_order"], "78")
        self.assertEqual((kg["consumed"]["quantity"], kg["consumed"]["reels"]), ("1", 1))
        forecast = kg["forecast"]
        self.assertEqual(data["range"]["covered_days"], 10)
        self.assertEqual(forecast["burn_per_day"], "0.1")
        self.assertEqual((forecast["available"], forecast["estimated_reels"], forecast["nominal_reels"]), ("3.5", 1, 1))
        self.assertEqual(forecast["cover_days"], "35")
        self.assertFalse(forecast["reorder"])
        self.assertTrue(forecast["preliminary"])

        StockItem.objects.filter(part=self.spool, location=self.sealed).update(quantity=1)
        data = self.summary(start=(dashboard.local_date() - timedelta(days=9)).isoformat())
        group = data["results"][0]
        self.assertTrue(group["reorder"])
        self.assertTrue(group["on_order_changed"])
        data = self.summary(start=(dashboard.local_date() - timedelta(days=9)).isoformat(), include_on_order="true")
        self.assertFalse(data["results"][0]["reorder"])

    def test_filament_descriptors_variant_rows_and_last_order(self):
        from djmoney.money import Money

        part_type = ContentType.objects.get_for_model(Part)
        values = {self.template: {"Filament Brand": "Bambu Lab", "Filament Colour": "Black", "Filament Code": "10101"},
                  self.refill: {"Filament HEX Code": "#000000", "Filament Code": "10199"}}
        for part, params in values.items():
            for name, data in params.items():
                template, _ = ParameterTemplate.objects.get_or_create(name=name, model_type=part_type)
                Parameter.objects.create(model_type=part_type, model_id=part.pk, template=template, data=data)
        self.stock(self.spool, self.sealed, 2)
        company = Company.objects.create(name="Bambu", is_supplier=True)
        supplier_part = SupplierPart.objects.create(part=self.refill, supplier=company, SKU="R1")
        today = dashboard.local_date()
        for reference, days_ago, price, status in (
            ("PO-1", 30, "9.99", PurchaseOrderStatus.COMPLETE), ("PO-2", 10, "12.50", PurchaseOrderStatus.PLACED),
            ("PO-3", 1, "1.00", PurchaseOrderStatus.CANCELLED), ("PO-4", 0, "2.00", PurchaseOrderStatus.PENDING),
        ):
            order = PurchaseOrder.objects.create(supplier=company, reference=reference)
            PurchaseOrderLineItem.objects.create(order=order, part=supplier_part, quantity=1, purchase_price=Money(price, "USD"))
            PurchaseOrder.objects.filter(pk=order.pk).update(status=status.value, issue_date=today - timedelta(days=days_ago))

        group = self.summary()["results"][0]
        self.assertEqual(group["filament"], {"brand": "Bambu Lab", "colour": "Black", "code": "10101", "hex": "#000000",
                                             "type": "PLA", "title": "Bambu Lab - PLA - Black"})
        rows = {row["pk"]: row for row in group["parts"]}
        self.assertEqual(list(rows), [self.spool.pk, self.refill.pk])
        self.assertEqual((rows[self.spool.pk]["sealed"], rows[self.spool.pk]["sealed_entries"]), ("2", 1))
        self.assertEqual((rows[self.refill.pk]["in_stock"], rows[self.refill.pk]["sealed_entries"]), ("0", 0))
        self.assertIsNone(rows[self.spool.pk]["last_order"])
        last = rows[self.refill.pk]["last_order"]
        self.assertEqual((last["reference"], last["price"], last["currency"]), ("PO-2", "12.5", "USD"))
        self.assertEqual((group["last_order"]["part"], group["last_order"]["date"]),
                         (self.refill.pk, (today - timedelta(days=10)).isoformat()))

    def test_images_fall_back_to_first_group_member_with_an_image(self):
        self.stock(self.refill, self.sealed, 1)
        self.assertIsNone(self.summary()["results"][0]["head"]["thumbnail"])
        images = {self.spool.pk: "/media/spool.png"}
        with mock.patch.object(dashboard, "thumbnails", side_effect=lambda pks: {pk: images[pk] for pk in pks if pk in images}):
            self.assertEqual(self.summary()["results"][0]["head"]["thumbnail"], "/media/spool.png")
            detail = dashboard.group_detail(self.scope, self.template.pk)
        self.assertEqual(detail["thumbnail"], "/media/spool.png")
        self.assertEqual({part["pk"]: part["thumbnail"] for part in detail["parts"]}[self.refill.pk], "/media/spool.png")

    def test_reel_image_falls_back_to_template_image(self):
        images = {self.template.pk: "/media/template.png"}
        with mock.patch.object(dashboard, "thumbnails", side_effect=lambda pks: {pk: images[pk] for pk in pks if pk in images}):
            self.assertEqual(dashboard.lineage_thumbnail(self.refill.pk), "/media/template.png")
            images[self.refill.pk] = "/media/refill.png"
            self.assertEqual(dashboard.lineage_thumbnail(self.refill.pk), "/media/refill.png")

    def test_mixed_units_minimum_stock_and_unknown_rate(self):
        self.refill.minimum_stock = 5
        self.refill.save()
        unitless = Part.objects.create(name="Unknown unit refill", category=self.pla, variant_of=self.template)
        self.stock(unitless, self.sealed, 3)
        self.stock(self.refill, self.sealed, 1)
        group = self.summary()["results"][0]
        self.assertEqual([b["unit"] for b in group["buckets"]], ["kg", "unspecified"])
        self.assertIsNone(group["buckets"][1]["forecast"])
        self.assertEqual(group["buckets"][0]["forecast"]["state"], "no_history")
        self.assertTrue(group["reorder_minimum"])
        self.assertEqual(group["below_minimum"][0]["pk"], self.refill.pk)

    def test_filters_search_sorting_and_date_validation(self):
        other = Part.objects.create(name="PETG Blue", category=self.pla, units="kg")
        self.stock(other, self.sealed, 1)
        self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        self.stock(Part.objects.create(name="PLA screw", category=self.other_category), self.sealed, 1)
        self.assertEqual([g["key"] for g in self.summary(ordering="name")["results"]], [other.pk, self.template.pk])
        self.assertEqual([g["key"] for g in self.summary(search="PETG")["results"]], [other.pk])
        self.assertEqual([g["key"] for g in self.summary(opened_filament="true")["results"]], [self.template.pk])
        self.assertEqual([g["key"] for g in self.summary(search="Black spool")["results"]], [self.template.pk])
        self.assertEqual(self.summary(is_template="true")["count"], 1)
        future = (dashboard.local_date() + timedelta(days=1)).isoformat()
        self.assertEqual(self.api(SummaryView, data={"category": self.filament.pk, "end": future}).status_code, 400)
        self.assertEqual(self.api(SummaryView, data={
            "category": self.filament.pk, "start": "2026-02-02", "end": "2026-02-01",
        }).status_code, 400)
        self.assertEqual(self.api(SummaryView, data={"category": self.other_category.pk}).status_code, 400)

    def test_panel_only_registers_for_filament_categories(self):
        request = APIRequestFactory().get("/")
        request.user = self.user
        panels = lambda pk: [p["key"] for p in self.plugin.get_ui_panels(request, {"target_model": "partcategory", "target_id": pk})]
        self.assertIn("filament-dashboard-panel", panels(self.pla.pk))
        self.assertNotIn("filament-dashboard-panel", panels(self.other_category.pk))

    def test_missing_scope_fails_closed(self):
        with plugin_settings(FILAMENT_CATEGORY=999999, OPENED_FILAMENT_LOCATION=self.opened.pk):
            with self.assertRaises(ValidationError):
                FilamentScope(PartTilePlugin())
        with self.assertRaises(NotFound):
            dashboard.lookup(self.scope, "ZZZZ")


class SpectrumTests(FilamentBase):
    def summary(self, **params):
        response = self.api(SummaryView, data={"category": self.filament.pk, **params})
        self.assertEqual(response.status_code, 200, getattr(response, "data", None))
        return response.data

    def set_info(self, part, **values):
        part_ct = ContentType.objects.get_for_model(Part)
        names = {"brand": "Filament Brand", "colour": "Filament Colour", "hex": "Filament HEX Code"}
        for key, value in values.items():
            tpl, _ = ParameterTemplate.objects.get_or_create(name=names[key], model_type=part_ct)
            Parameter.objects.update_or_create(model_type=part_ct, model_id=part.pk, template=tpl, defaults={"data": value})

    def test_spectrum_spans_all_pages_and_uses_remaining_estimates(self):
        self.set_info(self.template, brand="Bambu Lab", colour="Black", hex="#000000")
        self.stock(self.spool, self.sealed, 2)
        opened = self.open(self.stock(self.refill, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=opened.code, value="0.4")

        red = Part.objects.create(name="PLA Red", category=self.pla, units="kg")
        self.set_info(red, brand="Bambu Lab", colour="Red", hex="#E03131")
        # Zero stock part

        data = self.summary(limit=1, ordering="name")
        self.assertEqual(len(data["results"]), 1)
        self.assertEqual(data["total_count"], 2)
        by_key = {item["key"]: item for item in data["spectrum"]}
        self.assertEqual(set(by_key), {self.template.pk, red.pk})

        black = by_key[self.template.pk]
        self.assertEqual((black["brand"], black["colour"], black["hex"], black["type"]),
                         ("Bambu Lab", "Black", "#000000", "PLA"))
        self.assertEqual((Decimal(black["sealed"]), Decimal(black["opened"]), Decimal(black["opened_nominal"])),
                         (Decimal("2"), Decimal("0.4"), Decimal("1")))
        self.assertEqual((black["open_reels"], black["has_stock"]), (1, True))

        self.assertEqual((by_key[red.pk]["has_stock"], Decimal(by_key[red.pk]["sealed"])), (False, Decimal("0")))

    def test_head_filter_keeps_kpis_and_full_spectrum(self):
        self.stock(self.spool, self.sealed, 2)
        blue = Part.objects.create(name="PLA Blue", category=self.pla, units="kg")
        self.stock(blue, self.sealed, 1)

        data = self.summary(head=blue.pk)
        self.assertEqual([g["key"] for g in data["results"]], [blue.pk])
        self.assertEqual((data["count"], data["total_count"], data["selected_head"]), (1, 2, blue.pk))
        self.assertEqual({item["key"] for item in data["spectrum"]}, {self.template.pk, blue.pk})

        bad = self.api(SummaryView, data={"category": self.filament.pk, "head": "abc"})
        self.assertEqual(bad.status_code, 400)

    def test_include_zero_stock_expands_only_spectrum(self):
        self.stock(self.spool, self.sealed, 1)
        oos = Part.objects.create(name="PLA Green", category=self.pla, units="kg")

        strict = self.summary(has_stock="true")
        self.assertEqual({item["key"] for item in strict["spectrum"]}, {self.template.pk})

        expanded = self.summary(has_stock="true", include_zero_stock="true")
        self.assertEqual([g["key"] for g in expanded["results"]], [self.template.pk])
        self.assertEqual(expanded["total_count"], 1)
        self.assertEqual({item["key"] for item in expanded["spectrum"]}, {self.template.pk, oos.pk})

    def test_multi_hex_parameter_normalization(self):
        from tile_view_plugin.api import GroupParametersView

        self.stock(self.spool, self.sealed, 1)
        resp = self.api(GroupParametersView, method="post", data={"hex": "#7f3696, #006ec9"}, head=self.template.pk)
        self.assertEqual(resp.status_code, 200, getattr(resp, "data", None))
        self.assertEqual(resp.data["values"]["hex"], "#7F3696 + #006EC9")

        resp2 = self.api(GroupParametersView, method="post", data={"hex": "#7f3696 + #006ec9ff"}, head=self.template.pk)
        self.assertEqual(resp2.status_code, 200, getattr(resp2, "data", None))
        self.assertEqual(resp2.data["values"]["hex"], "#7F3696 + #006EC9")

        bad = self.api(GroupParametersView, method="post", data={"hex": "#00000000"}, head=self.template.pk)
        self.assertEqual(bad.status_code, 400)
