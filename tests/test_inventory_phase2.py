"""Phase 2 Django integration tests for tile_view_plugin.inventory & LocationLayout endpoints.

Runs inside `inventree-stable-server` against an isolated SQLite database via DiscoverRunner
(see inventory_implementation_log.md).
"""

from __future__ import annotations

from decimal import Decimal
import unittest

try:
    import django  # noqa: F401
    from django.contrib.auth import get_user_model
    from django.test import TestCase
    from django.utils import timezone
    from rest_framework.exceptions import ValidationError

    from company.models import Company, SupplierPart
    from InvenTree.helpers import hash_barcode
    from part.models import Part, PartCategory
    from stock.models import StockItem, StockLocation

    from tile_view_plugin import inventory, printers, reels
    from tile_view_plugin.models import FilamentReel, LocationLayout, Printer, ReelEvent, ReelTag, Slot
    from tile_view_plugin.scope import FilamentScope

    _HAS_DJANGO = True
except Exception:
    _HAS_DJANGO = False


class _DummyPlugin:
    """Minimal plugin stub backing FilamentScope without needing full PluginConfig rows."""

    def __init__(self, settings_map):
        self._settings = dict(settings_map)

    def get_setting(self, key):
        return self._settings.get(key)

    def set_setting(self, key, value):
        self._settings[key] = value


if _HAS_DJANGO:

    class Phase2InventoryBackendTests(TestCase):
        def setUp(self):
            User = get_user_model()
            self.user = User.objects.create_superuser("phase2admin", "p2@example.com", "pw123456")

            # Part categories: Filament -> PLA Basic
            self.cat_root = PartCategory.objects.create(name="Filament")
            self.cat_pla = PartCategory.objects.create(name="PLA Basic", parent=self.cat_root)

            # Parts
            self.part_red_spool = Part.objects.create(
                name="Bambu Lab PLA Basic Red (Spool)",
                category=self.cat_pla,
                units="ea",
                trackable=False,
                purchaseable=True,
            )
            self.part_blue_refill = Part.objects.create(
                name="Bambu Lab PLA Basic Blue (Refill)",
                category=self.cat_pla,
                units="ea",
                trackable=False,
                purchaseable=True,
            )

            # Suppliers & SupplierParts
            self.supplier = Company.objects.create(name="Bambu Lab", is_supplier=True)
            self.supplier2 = Company.objects.create(name="Micro Center", is_supplier=True)
            self.sp_red = SupplierPart.objects.create(
                part=self.part_red_spool, supplier=self.supplier, SKU="BBL-RED-SPOOL", active=True,
            )
            self.sp_blue_1 = SupplierPart.objects.create(
                part=self.part_blue_refill, supplier=self.supplier, SKU="BBL-BLUE-1", active=True,
            )
            self.sp_blue_2 = SupplierPart.objects.create(
                part=self.part_blue_refill, supplier=self.supplier2, SKU="MC-BLUE-2", active=True,
            )

            # Locations: Storage -> SS4 (sealed), SS5 (empty sealed); Opened -> Rack A, Printers -> Slot 1
            self.loc_storage = StockLocation.objects.create(name="Storage", structural=True)
            self.loc_ss4 = StockLocation.objects.create(name="SS4", parent=self.loc_storage)
            self.loc_ss5 = StockLocation.objects.create(name="SS5", parent=self.loc_storage)
            self.loc_opened = StockLocation.objects.create(name="Opened Filament", parent=self.loc_storage)
            self.loc_rack = StockLocation.objects.create(name="Rack A", parent=self.loc_opened)
            self.loc_printers = StockLocation.objects.create(name="Printers", parent=self.loc_opened, structural=True)
            self.loc_slot1 = StockLocation.objects.create(name="Slot 1", parent=self.loc_printers)

            self.printer_obj = Printer.objects.create(
                serial="01P00A000000001", name="X1C", host="192.168.1.50", location=self.loc_printers,
            )
            self.slot_obj = Slot.objects.create(
                key="01P00A000000001:0:0", printer=self.printer_obj, tray=0, location=self.loc_slot1,
            )

            self.plugin = _DummyPlugin({
                "FILAMENT_CATEGORY": self.cat_root.pk,
                "OPENED_FILAMENT_LOCATION": self.loc_opened.pk,
                "PRINTERS_LOCATION": self.loc_printers.pk,
                "AUTO_SLOT_LOCATIONS": True,
                "FORECAST_COVER_DAYS": 30,
                "LOW_REMAINING_PERCENT": 20,
                "RETIRE_PERCENT": 0,
                "SPOOL_BOX_DIMS_IN": "8.5,8.5,2.75",
                "REFILL_BOX_DIMS_IN": "7.25,7.25,2.5",
            })

            # Configure LocationLayouts
            self.layout_ss4 = LocationLayout.objects.create(
                location=self.loc_ss4,
                layout_type=LocationLayout.LayoutType.SHELF,
                width_in=Decimal("48.00"),
                depth_in=Decimal("24.00"),
                usable_height_in=Decimal("12.00"),
                orientation_mode=LocationLayout.OrientationMode.AUTO,
            )
            self.layout_rack = LocationLayout.objects.create(
                location=self.loc_rack,
                layout_type=LocationLayout.LayoutType.RACK,
                rack_column_rows=[10, 8, 5],
            )

        def _scope(self):
            return FilamentScope(self.plugin)

        def _make_stock_and_reel(self, part, loc, *, code, sealed=True, counted=True, deferred=False, no_rfid=False, tag=None):
            item = StockItem.objects.create(part=part, location=loc, quantity=Decimal("1"))
            if counted:
                item.stocktake_date = timezone.now().date()
                item.save(update_fields=["stocktake_date"])
            reel = FilamentReel.objects.create(
                code=code,
                stock_item=item,
                stock_item_pk=item.pk,
                part=part,
                part_pk=part.pk,
                part_name=part.full_name,
                kind="spool" if "Spool" in part.name else "refill",
                registered_quantity=Decimal("1"),
                unit="ea",
                origin=FilamentReel.Origin.SEALED if sealed else FilamentReel.Origin.OPENED,
                opened_at=None if sealed else timezone.now(),
                location_pk=loc.pk,
                location_name=loc.name,
                rfid_deferred_at=timezone.now() if deferred else None,
                no_rfid_tag_at=timezone.now() if no_rfid else None,
            )
            if tag:
                ReelTag.objects.create(reel=reel, namespace="bambu-uuid", identifier=tag, active=True)
            return item, reel

        def test_inventory_locations_excludes_printers_and_computes_compliance(self):
            # Put one compliant deferred sealed reel on SS4, one counted+linked opened reel on Rack A,
            # and one uncounted stock item inside printer Slot 1.
            self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="S2A3", sealed=True, counted=True, deferred=True)
            self._make_stock_and_reel(self.part_red_spool, self.loc_rack, code="R4B5", sealed=False, counted=True, tag="AABBCCDD")
            StockItem.objects.create(part=self.part_red_spool, location=self.loc_slot1, quantity=Decimal("1"))

            res = inventory.inventory_locations(self._scope())
            pks = {row["pk"] for row in res["locations"]}
            self.assertNotIn(self.loc_slot1.pk, pks)
            self.assertIn(self.loc_ss4.pk, pks)
            self.assertIn(self.loc_rack.pk, pks)

            ss4_row = next(r for r in res["locations"] if r["pk"] == self.loc_ss4.pk)
            self.assertTrue(ss4_row["compliant"])
            self.assertEqual(ss4_row["rfid_deferred"], 1)
            self.assertEqual(ss4_row["missing_rfid"], 0)
            self.assertEqual(ss4_row["layout"]["volume_in3"], Decimal("13824.000000"))
            self.assertEqual(ss4_row["fit_summary"]["status"], "fits")

            rack_row = next(r for r in res["locations"] if r["pk"] == self.loc_rack.pk)
            self.assertTrue(rack_row["compliant"])
            self.assertEqual(rack_row["rfid_linked"], 1)
            self.assertEqual(rack_row["fit_summary"]["column_rows"], [10, 8, 5])
            self.assertEqual(rack_row["fit_summary"]["capacity"], 23)

            # Totals exclude printer slot stock
            self.assertEqual(res["totals"]["total_items"], 2)

            # include_printers=True brings back printer slot
            res_with_p = inventory.inventory_locations(self._scope(), include_printers=True)
            self.assertIn(self.loc_slot1.pk, {row["pk"] for row in res_with_p["locations"]})

        def test_inventory_items_returns_shelf_map_and_rack_grid(self):
            self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="S2A3", sealed=True, counted=True, deferred=True)
            self._make_stock_and_reel(self.part_blue_refill, self.loc_rack, code="R4B5", sealed=False, counted=False)

            shelf_data = inventory.inventory_items(self._scope(), {"location": self.loc_ss4.pk})
            self.assertIsNotNone(shelf_data["shelf_map"])
            self.assertEqual(shelf_data["shelf_map"]["layout_type"], "shelf")
            self.assertEqual(len(shelf_data["shelf_map"]["placements"]), 1)
            self.assertEqual(shelf_data["shelf_map"]["placements"][0]["reel_code"], "S2A3")
            self.assertEqual(shelf_data["items"][0]["type"], "PLA Basic")
            self.assertEqual(shelf_data["items"][0]["rfid_state"], "deferred")

            # Gap filter rfid_deferred works
            def_only = inventory.inventory_items(self._scope(), {"location": self.loc_ss4.pk, "gap": "rfid_deferred"})
            self.assertEqual(len(def_only["items"]), 1)

            rack_data = inventory.inventory_items(self._scope(), {"location": self.loc_rack.pk})
            self.assertEqual(rack_data["shelf_map"]["layout_type"], "rack")
            self.assertEqual(rack_data["shelf_map"]["rack_grid"]["column_rows"], [10, 8, 5])
            self.assertEqual(rack_data["shelf_map"]["rack_grid"]["used_slots"], 1)

        def test_supplier_part_direct_link_choice_collision_and_resolve(self):
            # Unlabelled stock on SS4 for part_red_spool (1 active SupplierPart -> auto-selects)
            unlabelled = StockItem.objects.create(part=self.part_red_spool, location=self.loc_ss4, quantity=Decimal("3"))

            res = inventory.link_supplier_barcode_direct(
                self._scope(), self.user, barcode="6975337035817", stock_item=unlabelled.pk,
            )
            self.assertTrue(res["ok"])
            self.assertFalse(res["needs_supplier_part_choice"])
            self.assertEqual(res["supplier_part"]["pk"], self.sp_red.pk)

            # resolve_barcode now matches via SupplierPart.lookup_barcode
            resolved = inventory.resolve_barcode(self._scope(), "6975337035817")
            self.assertEqual(resolved["kind"], "supplier_part")
            self.assertEqual(resolved["part_pk"], self.part_red_spool.pk)
            self.assertEqual(resolved["supplier_part"]["pk"], self.sp_red.pk)
            self.assertEqual(len(resolved["matching_stock"]), 1)

            # part_blue_refill has 2 active SupplierParts -> returns needs_supplier_part_choice
            res_multi = inventory.link_supplier_barcode_direct(
                self._scope(), self.user, barcode="6975337039999", part_pk=self.part_blue_refill.pk,
            )
            self.assertFalse(res_multi["ok"])
            self.assertTrue(res_multi["needs_supplier_part_choice"])
            self.assertEqual(len(res_multi["supplier_parts"]), 2)

            # Collision with sp_red raises 409 unless force_reassign=True
            with self.assertRaises(reels.ReelConflict):
                inventory.link_supplier_barcode_direct(
                    self._scope(), self.user, barcode="6975337035817", supplier_part_pk=self.sp_blue_1.pk,
                )

            reassigned = inventory.link_supplier_barcode_direct(
                self._scope(),
                self.user,
                barcode="6975337035817",
                supplier_part_pk=self.sp_blue_1.pk,
                force_reassign=True,
            )
            self.assertTrue(reassigned["ok"])
            self.assertEqual(reassigned["reassigned_from_pk"], self.sp_red.pk)
            self.sp_red.refresh_from_db()
            self.assertEqual(self.sp_red.barcode_data, "")

        def test_rfid_deferred_auto_clears_and_mark_label_printed(self):
            _, reel1 = self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="D2A3", sealed=True)
            _, reel2 = self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="D4B5", sealed=True)
            _, reel3 = self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="D6C7", sealed=True)

            inventory.set_rfid_deferred(self.user, "D2A3", deferred=True, reason="thick box")
            inventory.set_rfid_deferred(self.user, "D4B5", deferred=True)
            inventory.set_rfid_deferred(self.user, "D6C7", deferred=True)
            reel1.refresh_from_db()
            self.assertIsNotNone(reel1.rfid_deferred_at)

            # 1) Auto-clears on link_tag
            printers.link_tag(self.plugin, self.user, {"namespace": "bambu-uuid", "identifier": "1122334455", "code": "D2A3"})
            reel1.refresh_from_db()
            self.assertIsNone(reel1.rfid_deferred_at)

            # 2) Auto-clears on set_no_rfid
            printers.set_no_rfid(self.user, "D4B5", no_rfid=True)
            reel2.refresh_from_db()
            self.assertIsNone(reel2.rfid_deferred_at)
            self.assertIsNotNone(reel2.no_rfid_tag_at)

            # 3) Auto-clears on open_sealed_reel
            reels.open_sealed_reel(self._scope(), self.user, code="D6C7", location=self.loc_rack.pk)
            reel3.refresh_from_db()
            self.assertIsNone(reel3.rfid_deferred_at)
            self.assertFalse(reel3.sealed)

            # Mark label printed
            marked = inventory.mark_label_printed(self.user, ["D2A3", "D4B5", "ZZZZ"])
            self.assertEqual(marked["marked"], ["D2A3", "D4B5"])
            self.assertEqual(marked["not_found"], ["ZZZZ"])
            reel1.refresh_from_db()
            self.assertIsNotNone(reel1.label_printed_at)
            self.assertTrue(ReelEvent.objects.filter(reel=reel1, action=ReelEvent.Action.LABEL_PRINTED).exists())

        def test_location_layouts_crud_reparent_and_preview_png(self):
            # SS5 is initially empty/unconfigured -> appears in available_locations
            initial = inventory.list_location_layouts(self._scope())
            self.assertIn(self.loc_ss5.pk, {a["pk"] for a in initial["available_locations"]})

            # Configure SS5 + update box dims + move SS5 into Opened tree
            saved = inventory.save_location_layouts(self._scope(), self.user, {
                "box_dims": {"spool": "8.6,8.6,2.8", "refill": "7.3,7.3,2.5"},
                "layouts": [{
                    "location_pk": self.loc_ss5.pk,
                    "layout_type": "shelf",
                    "width_in": "48",
                    "depth_in": "18",
                    "usable_height_in": "12",
                    "is_opened": True,
                    "notes": "Converted shelf",
                }],
            })
            self.assertEqual(saved["box_dims"]["spool"], [8.6, 8.6, 2.8])
            self.loc_ss5.refresh_from_db()
            self.assertEqual(self.loc_ss5.parent_id, self.loc_opened.pk)
            ss5_entry = next(l for l in saved["locations"] if l["pk"] == self.loc_ss5.pk)
            self.assertTrue(ss5_entry["is_opened"])
            self.assertEqual(ss5_entry["layout"]["depth_in"], 18.0)

            # Move SS5 back to Sealed under Storage
            saved2 = inventory.save_location_layouts(self._scope(), self.user, {
                "location_pk": self.loc_ss5.pk,
                "is_opened": False,
                "sealed_parent_pk": self.loc_storage.pk,
            })
            self.loc_ss5.refresh_from_db()
            self.assertEqual(self.loc_ss5.parent_id, self.loc_storage.pk)
            self.assertFalse(next(l for l in saved2["locations"] if l["pk"] == self.loc_ss5.pk)["is_opened"])

            # Cannot toggle root Opened Filament location
            with self.assertRaises(ValidationError):
                inventory.save_location_layouts(self._scope(), self.user, {
                    "location_pk": self.loc_opened.pk,
                    "is_opened": False,
                })

            # Render cached isometric PNG preview
            self._make_stock_and_reel(self.part_red_spool, self.loc_ss4, code="P2N3", sealed=True)
            png_bytes, prev_hash = inventory.render_location_preview_png(self._scope(), self.loc_ss4.pk, width=600, height=320)
            self.assertTrue(png_bytes.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(len(prev_hash), 64)
            self.layout_ss4.refresh_from_db()
            self.assertEqual(self.layout_ss4.cached_preview_hash, prev_hash)
else:
    class Phase2InventoryBackendTests(unittest.TestCase):
        @unittest.skip("Django / InvenTree environment not available on host")
        def test_django_placeholder(self):
            pass
