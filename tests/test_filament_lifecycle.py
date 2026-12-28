"""Web UI / backend unit test suite for the perpetual filament reel lifecycle."""

from decimal import Decimal

from part.models import Part
from stock.models import StockItem, StockLocation

from tile_view_plugin import dashboard, locations, printers, reels
from tile_view_plugin.api import (
    AttentionView,
    CollectorReaderDismissUnknownView,
    CollectorReaderMarkSealedView,
    DismissUnknownView,
    LookupView,
    MarkSealedView,
    VoidView,
)
from tile_view_plugin.models import (
    CollectorKey,
    FilamentReel,
    Printer,
    ReelEvent,
    RemainingReading,
    Slot,
)

from test_filament import FilamentBase


class FilamentLifecycleTests(FilamentBase):
    def setUp(self):
        super().setUp()
        self.sealed_alt = StockLocation.objects.create(name="Sealed Rack B")
        self.printer = Printer.objects.create(serial="SN-TEST-1", name="Workshop X1C", host="192.0.2.10")
        self.slot = Slot.objects.create(
            key="SN-TEST-1:ams:0:0",
            kind=Slot.Kind.AMS,
            printer=self.printer,
            tray=0,
            name="AMS 1 slot 1",
        )
        self.external_slot = Slot.objects.create(
            key="SN-TEST-1:ext:255",
            kind=Slot.Kind.EXTERNAL,
            printer=self.printer,
            tray=255,
            name="External Spool",
        )

    def _sealed_reel(self, part=None, qty="1", code=None):
        item = self.stock(part or self.spool, self.sealed, qty)
        return reels.register_reels(
            self.scope, self.user, stock_item=item.pk, expected_quantity=str(item.quantity),
            confirm_single=True, packages=[{"code": code}], quantity=qty, sealed=True,
        )[0]

    def test_open_reel_records_full_reading_timestamp_and_source(self):
        bulk = self.stock(self.spool, self.sealed, 3)
        reel = reels.open_reel(
            self.scope, self.user, stock_item=bulk.pk, location=self.drawer.pk,
            quantity="1", expected_quantity="3", confirm_single=True, source="pi_reader",
        )
        self.assertIsNotNone(reel.opened_at)
        reading = reel.readings.get()
        self.assertEqual(reading.mode, RemainingReading.Mode.KG)
        self.assertEqual(reading.entered_value, Decimal("1.00000"))
        self.assertEqual(reading.fraction, Decimal("1.00000"))
        self.assertEqual(reading.source, "pi_reader")
        self.assertIsNotNone(reading.recorded_at)
        ev = reel.events.get(action=ReelEvent.Action.REMAINING)
        self.assertEqual(ev.source, "pi_reader")
        self.assertIsNotNone(ev.created_at)

    def test_open_reel_percent_mode_records_100_percent(self):
        each_part = Part.objects.create(name="PLA Each", category=self.pla, units="ea")
        item = self.stock(each_part, self.sealed, 2)
        reel = reels.open_reel(
            self.scope, self.user, stock_item=item.pk, location=self.drawer.pk,
            quantity="1", expected_quantity="2", confirm_single=True, source="dashboard",
        )
        reading = reel.readings.get()
        self.assertEqual(reading.mode, RemainingReading.Mode.PERCENT)
        self.assertEqual(reading.entered_value, Decimal("100.00000"))
        self.assertEqual(reading.fraction, Decimal("1.00000"))
        self.assertEqual(reading.source, "dashboard")

    def test_open_sealed_reel_records_full_reading_when_none_exists(self):
        reel = self._sealed_reel()
        self.assertFalse(reel.readings.exists())
        opened = reels.open_sealed_reel(
            self.scope, self.user, code=reel.code, location=self.drawer.pk, source="pi_reader",
        )
        self.assertFalse(opened.sealed)
        self.assertIsNotNone(opened.opened_at)
        reading = opened.readings.get()
        self.assertEqual(reading.fraction, Decimal("1.00000"))
        self.assertEqual(reading.source, "pi_reader")

    def test_excluded_open_paths_do_not_fake_full_reading(self):
        # 1. Registering already-opened stock with no remaining reading
        opened_item = self.stock(self.refill, self.drawer, 1)
        reg = reels.register_reel(
            self.scope, self.user, stock_item=opened_item.pk,
            expected_quantity="1", confirm_single=True, source="dashboard",
        )
        self.assertFalse(reg.readings.exists())
        # 2. Printer auto-open via locations.to_slot
        sealed = self._sealed_reel()
        locations.to_slot(self.scope.layout, sealed, self.slot, user=self.user)
        sealed.refresh_from_db()
        self.assertFalse(sealed.sealed)
        self.assertFalse(sealed.readings.exists())

    def test_shelve_and_manual_remaining_record_timestamp_and_source(self):
        bulk = self.stock(self.spool, self.sealed, 1)
        reel = reels.open_reel(
            self.scope, self.user, stock_item=bulk.pk, location=self.drawer.pk,
            quantity="1", expected_quantity="1", confirm_single=True, source="dashboard",
        )
        reading = reels.record_remaining(self.scope, self.user, code=reel.code, value="0.65", source="pi_reader")
        self.assertEqual(reading.source, "pi_reader")
        self.assertIsNotNone(reading.recorded_at)
        ev = reel.events.filter(action=ReelEvent.Action.REMAINING).order_by("-pk").first()
        self.assertEqual(ev.source, "pi_reader")
        self.assertIsNotNone(ev.created_at)

        shelf = StockLocation.objects.create(name="Shelf A", parent=self.opened)
        locations.shelve(self.plugin, self.scope, self.user, reels=[reel.code], location=shelf.pk, source="pi_reader")
        shelved_ev = reel.events.get(action=ReelEvent.Action.SHELVED)
        self.assertEqual(shelved_ev.source, "pi_reader")
        self.assertIsNotNone(shelved_ev.created_at)

    def test_mark_sealed_keeps_id_returns_stock_and_flags_usage_warning(self):
        bulk = self.stock(self.spool, self.sealed, 2)
        reel = self.open(bulk, quantity="1")
        # Initially at 100% with no printer history -> no warning
        payload = dashboard.reel_payload(reel, self.scope, history=True)
        self.assertFalse(payload["mark_sealed_warning"]["warn"])
        self.assertEqual(payload["sealed_from"]["pk"], self.sealed.pk)

        # Lower remaining below 100% -> warning flagged (still non-blocking!)
        reels.record_remaining(self.scope, self.user, code=reel.code, value="0.8", source="dashboard")
        payload = dashboard.reel_payload(reel, self.scope, history=True)
        self.assertTrue(payload["mark_sealed_warning"]["warn"])

        # Mark sealed via API returns stock to sealed_from and keeps ID active
        resp = self.api(MarkSealedView, "post", {"reason": "Not actually opened"}, code=reel.code)
        self.assertEqual(resp.status_code, 200, resp.data)
        reel.refresh_from_db()
        self.assertEqual(reel.status, FilamentReel.Status.ACTIVE)
        self.assertTrue(reel.sealed)
        self.assertIsNone(reel.opened_at)
        self.assertEqual(reel.location_pk, self.sealed.pk)
        self.assertEqual(StockItem.objects.get(pk=reel.stock_item_id).location_id, self.sealed.pk)

    def test_mark_sealed_blocks_when_in_printer_slot(self):
        reel = self._sealed_reel()
        reels.open_sealed_reel(self.scope, self.user, code=reel.code, location=self.drawer.pk)
        self.slot.reel = reel
        self.slot.save()
        with self.assertRaises(reels.ReelConflict):
            reels.mark_sealed(self.scope, self.user, code=reel.code, location=self.sealed.pk)

    def test_retire_and_unretire_to_sealed_or_opened(self):
        bulk = self.stock(self.spool, self.sealed, 1)
        reel = self.open(bulk, quantity="1")
        retirement = self.retire(reel, reason="consumed")
        reel.refresh_from_db()
        self.assertEqual(reel.status, FilamentReel.Status.RETIRED)

        # Un-retire directly to sealed location syncs sealed state
        restored = reels.reverse_retirement(
            self.scope, self.user, retirement=retirement.pk, reason="Opened by mistake", location=self.sealed.pk,
        )
        self.assertEqual(restored.status, FilamentReel.Status.ACTIVE)
        self.assertTrue(restored.sealed)
        self.assertEqual(restored.location_pk, self.sealed.pk)

        # Printer slot destination must be rejected
        printer_loc = StockLocation.objects.create(name="Printer Slot Loc", parent=self.opened)
        self.slot.location = printer_loc
        self.slot.save()
        ret2 = self.retire(restored, reason="other", note="Test")
        with self.assertRaises(Exception):
            reels.reverse_retirement(
                self.scope, self.user, retirement=ret2.pk, reason="Retry", location=printer_loc.pk,
            )

    def test_void_reel_blocks_slot_requires_location_and_merges_split_safely(self):
        # Split 1 kg from 5 kg sealed stock
        bulk = self.stock(self.spool, self.sealed, 5)
        reel = self.open(bulk, quantity="1")
        self.assertEqual(StockItem.objects.get(pk=bulk.pk).quantity, Decimal("4"))
        self.assertEqual(StockItem.objects.get(pk=reel.stock_item_id).quantity, Decimal("1"))

        # Slot block
        self.slot.reel = reel
        self.slot.save()
        with self.assertRaises(reels.ReelConflict):
            reels.void_reel(self.scope, self.user, code=reel.code, reason="Duplicate", location=self.sealed.pk)
        self.slot.reel = None
        self.slot.save()

        # Live stock requires destination
        with self.assertRaises(Exception):
            reels.void_reel(self.scope, self.user, code=reel.code, reason="Duplicate")

        # Lookup payload exposes split_origin
        lookup = self.api(LookupView, code=reel.code)
        self.assertEqual(lookup.status_code, 200)
        self.assertEqual(lookup.data["void_info"]["split_origin"]["pk"], bulk.pk)

        # Invalid merge target (wrong location) rejected
        with self.assertRaises(Exception):
            reels.void_reel(
                self.scope, self.user, code=reel.code, reason="Duplicate",
                location=self.sealed_alt.pk, merge_into=bulk.pk,
            )

        # Valid merge back preserves exact total stock (5 kg) with zero imbalance
        resp = self.api(
            VoidView, "post",
            {"reason": "Duplicate ID", "location": self.sealed.pk, "merge_into": bulk.pk},
            code=reel.code,
        )
        self.assertEqual(resp.status_code, 200, resp.data)
        reel.refresh_from_db()
        self.assertEqual(reel.status, FilamentReel.Status.VOIDED)
        self.assertIsNone(reel.stock_item_id)
        self.assertEqual(StockItem.objects.get(pk=bulk.pk).quantity, Decimal("5"))

    def test_void_reel_without_live_stock_succeeds_without_location(self):
        item = self.stock(self.refill, self.drawer, 1)
        reel = self.register(item)
        item.delete()
        reel.refresh_from_db()
        voided = reels.void_reel(self.scope, self.user, code=reel.code, reason="Ghost record")
        self.assertEqual(voided.status, FilamentReel.Status.VOIDED)

    def test_unknown_remaining_alert_appears_and_clears_without_fake_reading(self):
        opened_item = self.stock(self.refill, self.drawer, 1)
        reel = self.register(opened_item)

        att = self.api(AttentionView)
        self.assertEqual(att.status_code, 200)
        self.assertIn(reel.code, [r["code"] for r in att.data["unknown_remaining"]])

        # Clear via API — no fake reading created
        cleared = self.api(DismissUnknownView, "post", {}, code=reel.code)
        self.assertEqual(cleared.status_code, 200, cleared.data)
        reel.refresh_from_db()
        self.assertIsNotNone(reel.unknown_alert_dismissed_at)
        self.assertFalse(reel.readings.exists())

        att_after = self.api(AttentionView)
        self.assertNotIn(reel.code, [r["code"] for r in att_after.data["unknown_remaining"]])

        # Reader alerts reflects cleared state too
        ralerts = printers.reader_alerts(self.plugin)
        self.assertNotIn(reel.code, [r["code"] for r in ralerts["unknown_remaining"]])

    def test_collector_reader_mark_sealed_and_dismiss_unknown_views(self):
        CollectorKey.objects.create(
            fingerprint="fp-test", public_key="PUBKEY", status=CollectorKey.Status.APPROVED,
        )
        # Note: verify service-layer reader wrappers directly (HTTP collector auth tested in test_reader_api)
        bulk = self.stock(self.spool, self.sealed, 1)
        reel = self.open(bulk, quantity="1")
        res = printers.reader_mark_sealed(self.plugin, self.user, reel.code, {"location": self.sealed.pk, "reason": "Pi mistake"})
        self.assertTrue(res["reel"]["sealed"])
        self.assertEqual(res["reel"]["events"][0]["source"], "pi_reader")

        opened_item = self.stock(self.refill, self.drawer, 1)
        reg = self.register(opened_item)
        res2 = printers.reader_dismiss_unknown(self.plugin, self.user, reg.code, {})
        self.assertEqual(res2["reel"]["unknown_remaining_alert"], "dismissed")
        self.assertFalse(reg.readings.exists())

    def test_reel_inventory_filters_retired_and_voided_hidden_from_all(self):
        ret_item = self.stock(self.refill, self.drawer, 1)
        retired = self.register(ret_item)
        self.retire(retired, reason="consumed")

        void_item = self.stock(self.refill, self.drawer, 1)
        voided = self.register(void_item)
        reels.void_reel(self.scope, self.user, code=voided.code, reason="Duplicate", location=self.sealed.pk)

        def codes(inv):
            return {
                (r["stock"]["reel"]["code"] if r["stock"] and r["stock"]["reel"] else r["unavailable_reel"]["code"])
                for g in inv["groups"] for s in g["sections"] for r in s["rows"]
                if (r["stock"] and r["stock"]["reel"]) or r["unavailable_reel"]
            }

        all_inv = dashboard.reel_inventory(self.scope, {"status": "all"})
        self.assertNotIn(retired.code, codes(all_inv))
        self.assertNotIn(voided.code, codes(all_inv))
        self.assertEqual(all_inv["counts"]["retired"], 1)
        self.assertEqual(all_inv["counts"]["voided"], 1)

        ret_inv = dashboard.reel_inventory(self.scope, {"status": "retired", "search": retired.code})
        self.assertEqual(codes(ret_inv), {retired.code})

        void_inv = dashboard.reel_inventory(self.scope, {"status": "voided", "search": voided.code})
        self.assertEqual(codes(void_inv), {voided.code})

    def test_reader_unlinked_tags_and_link_tag(self):
        from tile_view_plugin.models import ObservedTag, ReelTag

        bulk = self.stock(self.spool, self.sealed, 1)
        reel = self.open(bulk, quantity="1")
        ObservedTag.objects.create(
            namespace="bambu-uuid",
            identifier="AABBCCDD11223344",
            last_slot=self.slot,
            metadata={"material": "PLA", "sub_brand": "PLA Basic", "color": "000000FF"},
        )
        queue = printers.reader_unlinked_tags(self.plugin)
        self.assertEqual(queue["count"], 1)
        self.assertEqual(queue["tags"][0]["identifier"], "AABBCCDD11223344")

        ralerts = printers.reader_alerts(self.plugin)
        self.assertEqual(ralerts["counts"]["unlinked_tags"], 1)

        linked = printers.reader_link_tag(self.plugin, self.user, {
            "code": reel.code,
            "namespace": "bambu-uuid",
            "identifier": "AABBCCDD11223344",
        })
        self.assertEqual(linked["reel"]["code"], reel.code)
        self.assertTrue(ReelTag.objects.filter(reel=reel, identifier="AABBCCDD11223344", active=True).exists())
        self.assertEqual(printers.reader_unlinked_tags(self.plugin)["count"], 0)

        # Linking a second RFID tag to a reel that already has an active RFID tag must be rejected
        with self.assertRaises(Exception):
            printers.reader_link_tag(self.plugin, self.user, {
                "code": reel.code,
                "namespace": "bambu-uuid",
                "identifier": "9999888877776666",
            })

    def test_reader_unlinked_tags_stable_order_and_matching_stock(self):
        from datetime import timedelta
        from django.contrib.contenttypes.models import ContentType
        from django.utils import timezone
        from common.models import Parameter, ParameterTemplate
        from tile_view_plugin.models import ObservedTag, ReelTag

        part_type = ContentType.objects.get_for_model(Part)
        hex_tpl, _ = ParameterTemplate.objects.get_or_create(name="Filament HEX Code", model_type=part_type)
        code_tpl, _ = ParameterTemplate.objects.get_or_create(name="Filament Code", model_type=part_type)
        Parameter.objects.create(model_type=part_type, model_id=self.template.pk, template=hex_tpl, data="#000000")
        Parameter.objects.create(model_type=part_type, model_id=self.template.pk, template=code_tpl, data="10101")

        now = timezone.now()
        older = ObservedTag.objects.create(
            namespace="bambu-uuid",
            identifier="1111111111111111",
            first_seen_at=now - timedelta(minutes=10),
            last_seen_at=now,  # Even with newer last_seen_at, older first_seen_at stays first
            last_slot=self.slot,
            metadata={
                "material": "PLA",
                "sub_brand": "PLA Basic",
                "color": "000000FF",
                "colors": ["000000FF", "050505FF"],
                "tray_info_idx": "GFA00",
                "weight": 1000,
                "diameter": 1.75,
                "remain_g": 650,
                "nozzle_temp_min": 190,
                "nozzle_temp_max": 230,
                "tag_uid": "DEADBEEF0011",
            },
        )
        newer = ObservedTag.objects.create(
            namespace="bambu-uuid",
            identifier="2222222222222222",
            first_seen_at=now - timedelta(minutes=2),
            last_seen_at=now - timedelta(minutes=2),
            last_slot=self.slot,
            metadata={"material": "PLA", "sub_brand": "PLA Basic", "color": "000000FF"},
        )
        # Update older's last_seen_at forward; queue order must remain [older, newer]
        older.last_seen_at = now + timedelta(minutes=5)
        older.save(update_fields=["last_seen_at"])

        sealed_stock_item = self.stock(self.spool, self.sealed, 2)
        opened_unlabelled = self.stock(self.spool, self.opened, 1)
        opened_reel_stock = self.stock(self.spool, self.opened, 1)
        opened_reel = reels.register_reels(
            self.scope, self.user, stock_item=opened_reel_stock.pk,
            expected_quantity="1", confirm_single=True, packages=[{}],
        )[0]
        sealed_reel_stock = self.stock(self.spool, self.sealed, 1)
        sealed_reel = reels.register_reels(
            self.scope, self.user, stock_item=sealed_reel_stock.pk,
            expected_quantity="1", confirm_single=True, packages=[{}], sealed=True,
        )[0]

        queue = printers.reader_unlinked_tags(self.plugin)
        self.assertEqual([t["identifier"] for t in queue["tags"]], [older.identifier, newer.identifier])
        tag = queue["tags"][0]
        self.assertEqual(tag["tray_info_idx"], "GFA00")
        self.assertEqual(tag["weight"], 1000)
        self.assertEqual(tag["diameter"], 1.75)
        self.assertEqual(tag["remain_g"], 650)
        self.assertEqual(tag["nozzle_temp_min"], 190)
        self.assertEqual(tag["nozzle_temp_max"], 230)
        self.assertEqual(tag["tag_uid"], "DEADBEEF0011")
        self.assertEqual(tag["colors"], ["#000000", "#050505"])
        self.assertIsNotNone(tag["best_match"])
        self.assertEqual(tag["best_match"]["code"], "10101")
        # Active untagged candidates ordered opened first, then sealed
        self.assertEqual([c["code"] for c in tag["candidates"]], [opened_reel.code, sealed_reel.code])
        self.assertFalse(tag["candidates"][0]["sealed"])
        self.assertTrue(tag["candidates"][1]["sealed"])
        # Matching unlabelled opened & sealed stock items are returned
        self.assertEqual([s["stock_item_pk"] for s in tag["opened_stock"]], [opened_unlabelled.pk])
        self.assertEqual([s["stock_item_pk"] for s in tag["sealed_stock"]], [sealed_stock_item.pk])

        # Register & link the opened unlabelled stock item atomically
        reg_resp = printers.reader_register_and_link_tag(self.plugin, self.user, {
            "stock_item": opened_unlabelled.pk,
            "expected_quantity": "1",
            "namespace": "bambu-uuid",
            "identifier": older.identifier,
        })
        self.assertTrue(reg_resp["created_new"])
        new_code_1 = reg_resp["reel"]["code"]
        self.assertTrue(ReelTag.objects.filter(reel__code=new_code_1, identifier=older.identifier, active=True).exists())

        # Re-linking an already-linked tag must fail cleanly without creating a new reel
        reel_count_before = FilamentReel.objects.count()
        with self.assertRaises(Exception):
            printers.reader_open_and_link_tag(self.plugin, self.user, {
                "stock_item": sealed_stock_item.pk,
                "location": self.opened.pk,
                "quantity": "1",
                "expected_quantity": "2",
                "namespace": "bambu-uuid",
                "identifier": older.identifier,
            })
        self.assertEqual(FilamentReel.objects.count(), reel_count_before)

        # Open & link from sealed stock atomically for the second tag
        open_resp = printers.reader_open_and_link_tag(self.plugin, self.user, {
            "stock_item": sealed_stock_item.pk,
            "location": self.opened.pk,
            "quantity": "1",
            "expected_quantity": "2",
            "namespace": "bambu-uuid",
            "identifier": newer.identifier,
        })
        self.assertTrue(open_resp["created_new"])
        new_code_2 = open_resp["reel"]["code"]
        self.assertTrue(ReelTag.objects.filter(reel__code=new_code_2, identifier=newer.identifier, active=True).exists())
        self.assertEqual(printers.reader_unlinked_tags(self.plugin)["count"], 0)

    def test_reader_alerts_low_reels_sync_with_dashboard_attention(self):
        # Unloaded reel at/below threshold (20%) must appear in both web & Pi alerts
        unloaded_low = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=unloaded_low.code, value="0.15")

        # Loaded reel at/below threshold
        loaded_low = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=loaded_low.code, value="0.10")
        printers.place(self.slot, loaded_low, Slot.Source.MANUAL, self.slot.first_seen_at)
        self.slot.save()

        # Reel dismissed on web dashboard must NOT appear on Pi either
        dismissed_low = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=dismissed_low.code, value="0.10")
        reels.dismiss_alert(self.scope, self.user, code=dismissed_low.code)

        # Reel just above threshold (20.04% rounds to 20.0% in float display, but > 20% exact Decimal)
        barely_ok = self.open(self.stock(self.spool, self.sealed, 1), quantity="1")
        reels.record_remaining(self.scope, self.user, code=barely_ok.code, value="0.2004")

        web_low = {r["code"] for r in dashboard.attention(self.scope)["low_alerts"]}
        pi_alerts = printers.reader_alerts(self.plugin)
        pi_low = {r["code"] for r in pi_alerts["loaded_low"]}

        self.assertEqual(web_low, {unloaded_low.code, loaded_low.code})
        self.assertEqual(pi_low, web_low)
        self.assertEqual(pi_alerts["low_percent"], dashboard.attention(self.scope)["low_percent"])
