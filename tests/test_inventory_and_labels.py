"""Tests for batch sealed reels, native stock hooks, inventory walk-through, count, move & label bundle."""

from decimal import Decimal

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from stock.models import StockItem, StockLocation

from tile_view_plugin import inventory, labels_config, reels, stock_hooks
from tile_view_plugin.models import FilamentReel, LabelLayout, LabelPrinter, ReelTag
from tile_view_plugin.preferences import DashboardPreferencesView
from tile_view_plugin.scope import BLOCK_NATIVE_REEL_STOCK_EDITS, FilamentScope
from tile_view_plugin.stock_hooks import plugin_operation

from test_filament import FilamentBase


class InventoryAndLabelsTests(FilamentBase):
    def setUp(self):
        super().setUp()
        stock_hooks.install()
        self.sealed_alt = StockLocation.objects.create(name="Sealed Rack B")
        self.opened_alt = StockLocation.objects.create(name="Opened Shelf B", parent=self.opened)
        # Ensure clean default: block native reel stock edits is ON
        self.plugin.set_setting(BLOCK_NATIVE_REEL_STOCK_EDITS, True)

    def _scope(self):
        return FilamentScope(self.plugin)

    def test_batch_register_sealed_partial_multi_variant(self):
        spool_stock = self.make_stock(self.spool, 3, self.sealed)
        refill_stock = self.make_stock(self.refill, 7, self.sealed)
        created = reels.batch_register_sealed(
            self._scope(),
            self.user,
            batches=[
                {"stock_item": spool_stock.pk, "expected_quantity": "3", "count": 3},
                {"stock_item": refill_stock.pk, "expected_quantity": "7", "count": 1},
            ],
            source="dashboard",
        )
        self.assertEqual(len(created), 4)
        self.assertTrue(all(r.sealed for r in created))
        self.assertEqual(sum(1 for r in created if r.kind == "spool"), 3)
        self.assertEqual(sum(1 for r in created if r.kind == "refill"), 1)
        refill_stock.refresh_from_db()
        self.assertEqual(refill_stock.quantity, Decimal("6"))

    def test_stock_hooks_block_delete_part_change_and_native_qty_edits(self):
        stock = self.make_stock(self.spool, 1, self.opened)
        reel = reels.register_reel(
            self._scope(), self.user, stock_item=stock.pk, expected_quantity="1", confirm_single=True,
        )
        stock.refresh_from_db()

        # Delete blocked with clear reel ID message
        with self.assertRaises(DjangoValidationError) as ctx:
            stock.delete()
        self.assertIn(reel.code, str(ctx.exception))
        self.assertIn("Filament Dashboard", str(ctx.exception))

        # Part change blocked
        stock.part = self.refill
        with self.assertRaises(DjangoValidationError) as ctx2:
            stock.save()
        self.assertIn(reel.code, str(ctx2.exception))
        stock.refresh_from_db()

        # Native quantity edits blocked while default toggle is ON
        with self.assertRaises(DjangoValidationError):
            stock.stocktake(Decimal("2"), self.user, notes="oops")
        with self.assertRaises(DjangoValidationError):
            stock.add_stock(Decimal("1"), self.user, notes="oops")
        with self.assertRaises(DjangoValidationError):
            stock.take_stock(Decimal("1"), self.user, notes="oops")

        # plugin_operation bypasses guard cleanly
        with plugin_operation():
            self.assertTrue(stock.stocktake(Decimal("1"), self.user, notes="plugin ok"))

        # Turning toggle OFF permits native stocktake
        self.plugin.set_setting(BLOCK_NATIVE_REEL_STOCK_EDITS, False)
        self.assertTrue(stock.stocktake(Decimal("1"), self.user, notes="admin override"))

    def test_inventory_count_move_boundary_resolve_and_unlinked_rfid(self):
        sealed_item = self.make_stock(self.refill, 5, self.sealed)
        res = inventory.count_stock(
            self._scope(), self.user,
            stock_item=sealed_item.pk, expected_quantity="5", counted_quantity="4",
        )
        self.assertTrue(res["ok"])
        sealed_item.refresh_from_db()
        self.assertEqual(sealed_item.quantity, Decimal("4"))
        self.assertIsNotNone(sealed_item.stocktake_date)

        # Label one sealed reel and verify boundary-crossing guard
        reel = reels.register_reels(
            self._scope(), self.user, stock_item=sealed_item.pk, expected_quantity="4",
            confirm_single=True, packages=[{}], sealed=True,
        )[0]
        unlinked = inventory.unlinked_rfid_reels(self._scope(), {"sealed": "true"})
        self.assertIn(reel.code, [r["code"] for r in unlinked["reels"]])

        # Move within sealed locations succeeds
        mv = inventory.move_inventory(
            self._scope(), self.user, reel_codes=[reel.code], location=self.sealed_alt.pk,
        )
        self.assertEqual(mv["moved"], [reel.code])

        # Move sealed -> opened without transition raises BoundaryCrossingConflict
        with self.assertRaises(inventory.BoundaryCrossingConflict) as bctx:
            inventory.move_inventory(
                self._scope(), self.user, reel_codes=[reel.code], location=self.opened_alt.pk,
            )
        self.assertEqual(bctx.exception.detail["crossing"], "seal_to_open")

        # Move sealed -> opened WITH transition='open' opens the reel
        mv2 = inventory.move_inventory(
            self._scope(), self.user, reel_codes=[reel.code], location=self.opened_alt.pk, transition="open",
        )
        self.assertEqual(mv2["moved"], [reel.code])
        reel.refresh_from_db()
        self.assertFalse(reel.sealed)

        # Barcode resolution: reel + location
        r_res = inventory.resolve_barcode(self._scope(), f"REEL:{reel.code}")
        self.assertEqual(r_res["kind"], "reel")
        self.assertEqual(r_res["code"], reel.code)
        l_res = inventory.resolve_barcode(self._scope(), f"LOC:{self.opened_alt.pk}")
        self.assertEqual(l_res["kind"], "location")
        self.assertEqual(l_res["location"]["pk"], self.opened_alt.pk)

    def test_label_bundle_version_and_preferences_preservation(self):
        bundle1 = labels_config.build_label_bundle(self.plugin)
        self.assertIn("dymo_lw450_twin_turbo", bundle1["profiles"])
        self.assertIn("brother_ql_1110nwbc", bundle1["profiles"])

        LabelPrinter.objects.create(
            slug="test-dymo", name="Bench Dymo", profile_id="dymo_lw450_twin_turbo",
            transport="dymo_usb_pi", roll="right", is_default=True,
        )
        bundle2 = labels_config.build_label_bundle(self.plugin)
        self.assertNotEqual(bundle1["layout_version"], bundle2["layout_version"])

        # PATCH saves per-context labelPrintDefaults; PUT without it preserves them
        rf = APIRequestFactory()
        view = DashboardPreferencesView.as_view()
        req_patch = rf.patch(
            "/prefs/",
            {"labelPrintDefaults": {"sealed:dymo_lw450_twin_turbo:30252": 2}},
            format="json",
        )
        force_authenticate(req_patch, user=self.user)
        resp_p = view(req_patch)
        self.assertEqual(resp_p.status_code, 200)
        self.assertEqual(resp_p.data["labelPrintDefaults"]["sealed:dymo_lw450_twin_turbo:30252"], 2)

        req_put = rf.put(
            "/prefs/",
            {"filters": {}, "categoryFilters": [], "ordering": "urgency", "includeOnOrder": False, "period": 90},
            format="json",
        )
        force_authenticate(req_put, user=self.user)
        resp_put = view(req_put)
        self.assertEqual(resp_put.status_code, 200)
        self.assertEqual(resp_put.data["labelPrintDefaults"]["sealed:dymo_lw450_twin_turbo:30252"], 2)
