import base64
from datetime import timedelta
from unittest import mock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from django.contrib.auth import get_user_model
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.test import APIRequestFactory, force_authenticate

from part.models import PartCategory
from stock.models import StockItem, StockLocation

from tile_view_plugin import dashboard, locations, printers, reels
from tile_view_plugin.scope import FilamentScope
from tile_view_plugin.api import (
    CollectorConfigView, CollectorObservationView, LiveRemainingView, OpenView, PrintersView, ReelChoicesView, RegisterView,
    SlotUpdateView,
)
from tile_view_plugin.models import (
    AmsAttachment,
    AmsUnit,
    CollectorKey,
    FilamentReel,
    Printer,
    ReelEvent,
    ReelTag,
    RemainingReading,
    Slot,
)

from plugin_settings import plugin_settings
from test_filament import FilamentBase

UUID_A = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
UUID_B = "0F1E2D3C4B5A69788796A5B4C3D2E1F0"


def private_key():
    return rsa.generate_private_key(public_exponent=65537, key_size=3072)


def public_pem(key):
    return key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def decrypt(key, ciphertext):
    return key.decrypt(
        base64.b64decode(ciphertext),
        padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    ).decode()


class PrinterBase(FilamentBase):
    keys = None

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if PrinterBase.keys is None:
            PrinterBase.keys = [private_key(), private_key()]

    def setUp(self):
        super().setUp()
        self.collector = get_user_model().objects.create(username="collector")
        self.settings = {
            "FILAMENT_CATEGORY": self.filament.pk, "OPENED_FILAMENT_LOCATION": self.opened.pk,
            "BAMBU_COLLECTOR_USER": self.collector.pk, "BAMBU_AUTO_REMAINING": True,
        }
        self.use_settings()
        self.clock = timezone.now() - timedelta(minutes=5)
        self.notify = self.enterContext(mock.patch.object(printers, "notify"))
        self.printer = Printer.objects.create(serial="PRINTER0001", name="X1C", host="10.0.0.5", model="BL-P001")
        self.other = Printer.objects.create(serial="PRINTER0002", name="H2C", host="10.0.0.6", model="O1C")

    def use_settings(self, **changes):
        self.settings.update(changes)
        self.enterContext(plugin_settings(**self.settings))

    def reel(self):
        return self.open(self.stock(self.spool, self.sealed, 1), quantity="1")

    def ingest(self, printer=None, slots=(), ams=None, seconds=1):
        self.clock += timedelta(seconds=seconds)
        printer = printer or self.printer
        if ams is None:
            ams = [{"index": 0, "serial": "AMS0001", "kind": "ams"}]
        return printers.ingest(self.plugin, {
            "schema": 1, "printer": printer.serial, "observed_at": self.clock.isoformat(), "ams": ams, "slots": list(slots),
        })

    @staticmethod
    def tray(tray=0, uuid=UUID_A, remain=80, present=True, **extra):
        return {"kind": "ams", "ams_index": 0, "tray": tray, "present": present, "tray_uuid": uuid,
                "material": "PLA", "remain": remain, **extra}

    def link(self, reel, identifier=UUID_A):
        return printers.link_tag(self.plugin, self.user, {"namespace": "bambu-uuid", "identifier": identifier, "code": reel.code})

    def slot(self, tray=0, unit="sn:AMS0001"):
        return Slot.objects.get(key=f"ams:{unit}:{tray}")

    def printer_readings(self, reel):
        return list(RemainingReading.objects.filter(reel=reel, source="printer").values_list("entered_value", flat=True))


class CollectorTrustTests(PrinterBase):
    def enroll(self, key):
        return printers.enroll({"public_key": public_pem(key), "version": "test"})["fingerprint"]

    def test_access_codes_only_reach_the_approved_key_and_never_read_back(self):
        first = self.enroll(self.keys[0])
        with self.assertRaises(ValidationError):
            printers.update_printer(self.plugin, self.user, self.printer.serial, {"access_code": "12345678"})
        printers.approve_key(self.user, first)
        printers.update_printer(self.plugin, self.user, self.printer.serial, {"access_code": "12345678"})
        key = CollectorKey.objects.get(fingerprint=first)
        config, _ = printers.collector_config(self.plugin, key)
        entry = next(item for item in config["printers"] if item["serial"] == self.printer.serial)
        self.assertEqual(decrypt(self.keys[0], entry["access_code"]), "12345678")
        self.assertIsNone(printers.collector_config(self.plugin, None)[0]["printers"][0]["access_code"])
        overview = printers.overview(self.plugin, self.user)
        self.assertNotIn("12345678", str(overview))
        self.assertNotIn(entry["access_code"], str(overview))
        self.assertEqual(overview["printers"][1]["access_code"], "set")

        second = self.enroll(self.keys[1])
        printers.approve_key(self.user, second)
        self.printer.refresh_from_db()
        self.assertEqual(self.printer.access_code_ciphertext, "")
        self.assertEqual(CollectorKey.objects.get(fingerprint=first).status, "revoked")
        with self.assertRaises(PermissionDenied):
            self.enroll(self.keys[0])

    def test_collector_endpoints_require_the_collector_user_and_support_etags(self):
        factory = APIRequestFactory()

        def get(user, **headers):
            request = factory.get("/plugin/tileview/filament/collector/config/", **headers)
            force_authenticate(request, user=user)
            return CollectorConfigView.as_view(plugin=self.plugin)(request)

        self.assertEqual(get(self.user).status_code, 403)
        response = get(self.collector)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(get(self.collector, HTTP_IF_NONE_MATCH=response["ETag"]).status_code, 304)
        observation = factory.post("/x/", {"schema": 1}, format="json")
        force_authenticate(observation, user=self.collector)
        self.assertEqual(CollectorObservationView.as_view(plugin=self.plugin)(observation).status_code, 403)

    def test_discovery_follows_dhcp_changes_by_serial(self):
        printers.report_discovered({"printers": [
            {"serial": "printer0001", "host": "10.0.0.99", "name": "X1C"},
            {"serial": "NEWPRINTER9", "host": "10.0.0.50", "name": "New", "model": "N6"},
        ]})
        self.printer.refresh_from_db()
        self.assertEqual(self.printer.host, "10.0.0.99")
        discovered = printers.overview(self.plugin, self.user)["discovered"]
        self.assertEqual([item["serial"] for item in discovered], ["NEWPRINTER9"])
        self.assertEqual(printers.create_printer(self.user, {"serial": "NEWPRINTER9"}).host, "10.0.0.50")

    def test_admin_views_are_staff_only(self):
        clerk = get_user_model().objects.create(username="clerk", is_superuser=True)
        self.ingest(slots=[self.tray()])
        response = self.api(SlotUpdateView, "post", {"excluded": True}, user=clerk, pk=self.slot().pk)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.api(PrintersView, user=clerk).status_code, 200)
        self.assertNotIn("collector", self.api(PrintersView, user=clerk).data)


class IngestTests(PrinterBase):
    def test_live_remaining_tracks_saved_estimates_and_fresh_slot_placement(self):
        reel = self.reel()
        other = self.reel()
        self.link(reel)

        def view():
            response = self.api(LiveRemainingView, data={"codes": f"{reel.code.lower()},{other.code}"})
            self.assertEqual(response.status_code, 200, response.data)
            self.assertNotIn("history", response.data[reel.code])
            self.assertIsNone(response.data[other.code]["placement"])
            return response.data[reel.code]

        self.assertIsNone(view()["placement"])
        self.ingest(slots=[self.tray(remain=80)])
        loaded = view()
        self.assertEqual(loaded["latest_reading"]["percent"], "80")
        self.assertTrue(loaded["placement"]["seen"])
        self.assertEqual(loaded["placement"]["label"], "X1C \u203a AMS 1 slot 1")
        self.ingest(slots=[self.tray(remain=75)])
        self.assertEqual(view()["latest_reading"]["percent"], "75")

        with mock.patch.object(printers.timezone, "now", return_value=self.clock + timedelta(hours=1)):
            stale = view()
        self.assertFalse(stale["placement"]["seen"])
        self.assertEqual(stale["latest_reading"]["percent"], "75")

        self.ingest(slots=[self.tray(present=False)])
        removed = view()
        self.assertIsNone(removed["placement"])
        self.assertEqual(removed["latest_reading"]["percent"], "75")

    def test_live_remaining_preserves_low_alert_dismissals_and_consumed_retirements(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(remain=15)])

        def view():
            return self.api(LiveRemainingView, data={"codes": reel.code}).data[reel.code]

        self.assertTrue(view()["low"])
        reels.dismiss_alert(self.scope, self.user, code=reel.code)
        self.ingest(slots=[self.tray(remain=18)])
        self.assertFalse(view()["low"])
        self.ingest(slots=[self.tray(remain=14)])
        self.assertTrue(view()["low"])

        self.retire(reel)
        self.assertTrue(view()["consumed"])
        self.assertFalse(view()["low"])

    def test_live_remaining_includes_thresholds_location_and_current_stock_warnings(self):
        self.use_settings(LOW_REMAINING_PERCENT=20, BAMBU_RETIRE_PERCENT=5)
        reel = self.reel()
        self.link(reel)

        def view():
            response = self.api(LiveRemainingView, data={"codes": reel.code})
            self.assertEqual(response.status_code, 200, response.data)
            return response.data[reel.code]

        self.ingest(slots=[self.tray(remain=21)])
        self.assertFalse(view()["low"])
        self.ingest(slots=[self.tray(remain=20)])
        at_threshold = view()
        self.assertTrue(at_threshold["low"])
        self.assertTrue(at_threshold["location"])
        self.assertEqual(at_threshold["remaining_thresholds"], {"low_percent": 20, "retire_percent": 5})
        self.assertEqual(at_threshold["exceptions"], [])
        self.assertEqual(self.api(PrintersView).data["remaining_thresholds"], at_threshold["remaining_thresholds"])

        StockItem.objects.filter(pk=reel.stock_item_id).update(quantity=0)
        self.assertIn("depleted", [problem["code"] for problem in view()["exceptions"]])

    def test_linked_tag_places_reel_and_saves_estimates_only_on_change(self):
        reel = self.reel()
        quantity = reel.stock_item.quantity
        self.link(reel)
        self.ingest(slots=[self.tray(remain=80)])
        slot = self.slot()
        self.assertEqual((slot.reel_id, slot.reel_source), (reel.pk, "rfid"))
        self.ingest(slots=[self.tray(remain=80)])
        self.ingest(slots=[self.tray(remain=75)])
        self.assertEqual(self.printer_readings(reel), [80, 75])
        reading = RemainingReading.objects.filter(reel=reel).last()
        self.assertEqual((reading.mode, reading.slot_label), ("percent", "X1C \u203a AMS 1 slot 1"))
        self.assertEqual(StockItem.objects.get(pk=reel.stock_item_id).quantity, quantity)
        payload = dashboard.reel_payload(reel, self.scope)
        self.assertEqual(payload["rfid_uuid"], UUID_A)
        self.assertEqual(payload["printer"]["placement"]["label"], "X1C \u203a AMS 1 slot 1")

    def test_stale_and_out_of_order_snapshots_are_ignored(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(remain=80)])
        self.assertEqual(self.ingest(slots=[self.tray(remain=10)], seconds=-30), {"status": "stale"})
        self.clock = timezone.now() - timedelta(hours=1)
        self.printer.observed_at = None
        self.printer.save()
        self.assertFalse(self.ingest(slots=[self.tray(remain=60)])["fresh"])
        self.assertEqual(self.printer_readings(reel), [80])
        with self.assertRaises(ValidationError):
            self.clock = timezone.now() + timedelta(minutes=10)
            self.ingest(slots=[self.tray()])

    def test_reel_history_excludes_automatic_estimates_before_applying_limit(self):
        reel = self.reel()
        self.link(reel)
        reels.record_remaining(self.scope, self.user, code=reel.code, value="0.5")
        self.ingest(slots=[self.tray(remain=40)])
        reel.events.bulk_create([
            ReelEvent(reel=reel, action=ReelEvent.Action.REMAINING, source="printer")
            for _ in range(dashboard.HISTORY_LIMIT)
        ])

        payload = dashboard.reel_payload(reel, self.scope, history=True)

        self.assertEqual(payload["latest_reading"]["source"], "printer")
        self.assertEqual(
            [(event["action"], event["source"]) for event in payload["events"]],
            [("moved", "printers"), ("remaining", "dashboard"), ("tagged", "printers"), ("opened", "dashboard")],
        )

    def test_manual_estimate_holds_until_the_reel_is_reinserted(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(remain=80)])
        reels.record_remaining(self.scope, self.user, code=reel.code, value="0.5")
        self.ingest(slots=[self.tray(remain=80)])
        self.assertEqual(RemainingReading.objects.filter(reel=reel).last().source, "dashboard")
        self.ingest(slots=[self.tray(present=False, uuid="", remain=None)])
        self.assertIsNone(self.slot().reel_id)
        self.ingest(slots=[self.tray(remain=80)])
        self.assertEqual(self.printer_readings(reel), [80, 80])

    def test_global_switch_and_exclusions_track_without_writing_until_enabled(self):
        reel = self.reel()
        self.link(reel)
        self.use_settings(BAMBU_AUTO_REMAINING=False)
        self.ingest(slots=[self.tray(remain=80)])
        self.assertEqual(self.slot().reel_id, reel.pk)
        self.use_settings(BAMBU_AUTO_REMAINING=True)
        self.ingest(slots=[self.tray(remain=80)])
        self.ingest(slots=[self.tray(remain=80)])
        self.assertEqual(self.printer_readings(reel), [80])
        printers.set_part_auto(self.user, self.scope, self.spool.pk, {"enabled": False})
        self.ingest(slots=[self.tray(remain=70)])
        printers.set_part_auto(self.user, self.scope, self.spool.pk, {"enabled": True})
        printers.set_reel_auto(self.user, reel.code, {"enabled": False})
        self.ingest(slots=[self.tray(remain=60)])
        self.assertEqual(self.printer_readings(reel), [80])
        printers.set_reel_auto(self.user, reel.code, {"enabled": True})
        self.ingest(slots=[self.tray(remain=55)])
        self.assertEqual(self.printer_readings(reel), [80, 55])

    def test_opening_a_reel_can_link_the_tag_atomically(self):
        self.ingest(slots=[self.tray(remain=90)])
        bulk = self.stock(self.spool, self.sealed, 2)
        payload = {"stock_item": bulk.pk, "location": self.opened.pk, "quantity": "1", "expected_quantity": "2",
                   "confirm_single": True, "tag": {"namespace": "bambu-uuid", "identifier": UUID_A}}
        response = self.api(OpenView, "post", payload)
        self.assertEqual(response.status_code, 201)
        reel = FilamentReel.objects.get(code=response.data["code"])
        self.assertEqual(self.slot().reel_id, reel.pk)
        self.assertEqual(self.printer_readings(reel), [90])

        response = self.api(OpenView, "post", {**payload, "expected_quantity": "1"})
        self.assertEqual(response.status_code, 409)
        bulk.refresh_from_db()
        self.assertEqual((bulk.quantity, bulk.location_id), (1, self.sealed.pk))
        self.assertEqual(FilamentReel.objects.count(), 1)

    def test_new_reel_can_be_assigned_to_an_untagged_slot_atomically(self):
        self.ingest(slots=[self.tray(uuid="", tag_uid="0000000000000000")])
        sealed = self.stock(self.refill, self.sealed, 1)
        payload = {"stock_item": sealed.pk, "location": self.opened.pk, "quantity": "1", "expected_quantity": "1",
                   "confirm_single": True, "slot": self.slot().pk}
        response = self.api(OpenView, "post", payload)
        self.assertEqual(response.status_code, 201)
        slot = self.slot()
        self.assertEqual((slot.reel.code, slot.reel_source), (response.data["code"], "manual"))

        opened = self.stock(self.spool, self.drawer, 1)
        response = self.api(RegisterView, "post", {"stock_item": opened.pk, "expected_quantity": "1", "confirm_single": True,
                                                   "slot": self.slot().pk})
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.slot().reel.code, response.data["code"])

        self.ingest(slots=[self.tray()])  # the slot now reads a tag, so manual assignment is refused
        another = self.stock(self.spool, self.drawer, 1)
        response = self.api(RegisterView, "post", {"stock_item": another.pk, "expected_quantity": "1", "confirm_single": True,
                                                   "slot": self.slot().pk})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(FilamentReel.objects.count(), 2)
        response = self.api(OpenView, "post", {**payload, "tag": {"namespace": "bambu-uuid", "identifier": UUID_A}})
        self.assertEqual(response.status_code, 400)

    def test_registering_opened_stock_can_generate_a_reel_id_and_link_the_tag_atomically(self):
        self.ingest(slots=[self.tray(remain=75)])
        bulk = self.stock(self.refill, self.drawer, 3)
        payload = {"stock_item": bulk.pk, "location": self.drawer.pk, "quantity": "1", "expected_quantity": "3",
                   "confirm_single": True, "packages": [{"remaining": "1"}],
                   "tag": {"namespace": "bambu-uuid", "identifier": UUID_A}}

        response = self.api(RegisterView, "post", payload)
        self.assertEqual(response.status_code, 201)
        reel = FilamentReel.objects.get(code=response.data["code"])
        self.assertEqual(reel.part_pk, self.refill.pk)
        self.assertNotEqual(reel.stock_item_id, bulk.pk)
        self.assertEqual((self.slot().reel_id, self.slot().reel_source), (reel.pk, "rfid"))
        self.assertEqual(self.printer_readings(reel), [75])

        response = self.api(RegisterView, "post", {**payload, "expected_quantity": "2"})
        self.assertEqual(response.status_code, 409)
        bulk.refresh_from_db()
        self.assertEqual((bulk.quantity, bulk.location_id), (2, self.drawer.pk))
        self.assertEqual(FilamentReel.objects.count(), 1)

    def test_reel_choices_group_variants_with_open_reels_and_unidentified_stock(self):
        tagged = self.reel()
        self.link(tagged)
        self.ingest(slots=[self.tray()])
        plain = self.open(self.stock(self.refill, self.sealed, 2), quantity="1")
        unidentified = self.stock(self.spool, self.drawer, 1)
        self.stock(self.spool, None, 1)  # no location: cannot be opened from the slot dialog
        response = self.api(ReelChoicesView)
        self.assertEqual(response.status_code, 200)
        [group] = response.data["groups"]
        self.assertEqual(group["head"], self.template.pk)
        spool, refill = group["variants"]
        self.assertEqual((spool["pk"], spool["kind"], refill["pk"], refill["kind"]),
                         (self.spool.pk, "spool", self.refill.pk, "refill"))
        self.assertEqual([reel["code"] for reel in spool["reels"]], [tagged.code])
        self.assertEqual((spool["reels"][0]["tagged"], spool["reels"][0]["placement"]["source"]), (True, "rfid"))
        self.assertEqual([(item["pk"], item["state"]) for item in spool["stock"]], [(unidentified.pk, "opened")])
        self.assertEqual([reel["code"] for reel in refill["reels"]], [plain.code])
        self.assertEqual([(item["state"], item["quantity"]) for item in refill["stock"]], [("sealed", "1")])

    def test_unlinked_tags_queue_notify_once_and_link_in_place(self):
        self.ingest(slots=[self.tray()])
        self.ingest(slots=[self.tray()])
        self.assertEqual(self.notify.call_count, 1)
        overview = printers.overview(self.plugin, self.user)
        self.assertEqual([(tag["identifier"], tag["in_slot"]) for tag in overview["unlinked"]], [(UUID_A, True)])
        self.assertEqual(overview["printers"][1]["ams"][0]["slots"][0]["state"], "unlinked")
        reel = self.reel()
        self.link(reel)
        self.assertEqual(self.slot().reel_id, reel.pk)
        self.assertEqual(self.printer_readings(reel), [80])
        self.ingest(slots=[self.tray()])
        self.assertEqual(self.printer_readings(reel), [80])
        self.assertEqual(printers.overview(self.plugin, self.user)["unlinked"], [])

    def test_tag_reuse_requires_unlink_and_relink(self):
        first, second = self.reel(), self.reel()
        self.link(first)
        self.ingest(slots=[self.tray()])
        with self.assertRaises(reels.ReelConflict):
            self.link(second)
        with self.assertRaises(ValidationError):
            printers.unlink_tag(self.user, {"namespace": "bambu-uuid", "identifier": UUID_A})
        printers.unlink_tag(self.user, {"namespace": "bambu-uuid", "identifier": UUID_A, "reason": "Respooled"})
        self.assertIsNone(self.slot().reel_id)
        self.link(second)
        self.assertEqual(self.slot().reel_id, second.pk)
        self.assertEqual(ReelTag.objects.filter(identifier=UUID_A).count(), 2)

    def test_same_tag_in_two_live_slots_is_a_conflict(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(remain=80)])
        self.ingest(self.other, slots=[self.tray(remain=40)], ams=[{"index": 0, "serial": "AMS0002", "kind": "ams_2_pro"}])
        conflicted = self.slot(unit="sn:AMS0002")
        self.assertIsNone(conflicted.reel_id)
        self.assertEqual(self.slot().reel_id, reel.pk)
        self.assertEqual(self.printer_readings(reel), [80])
        states = {slot["label"]: slot["state"] for row in printers.overview(self.plugin, self.user)["printers"]
                  for unit in row["ams"] for slot in unit["slots"]}
        self.assertEqual(set(states.values()), {"conflict"})
        self.notify.assert_called_once()

    def test_retired_reel_tag_is_flagged_not_placed(self):
        reel = self.reel()
        self.link(reel)
        self.retire(reel)
        self.ingest(slots=[self.tray()])
        self.assertIsNone(self.slot().reel_id)
        self.assertEqual(self.notify.call_args[0][2], "Retired reel loaded")

    def test_ams_follows_its_serial_between_printers(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        self.ingest(slots=[], ams=[])  # AMS unplugged or not reporting: its slots are unknown, not emptied
        self.assertEqual(self.slot().reel_id, reel.pk)
        self.assertIsNotNone(AmsUnit.objects.get(key="sn:AMS0001").missing_since)
        self.ingest(self.other, slots=[self.tray(ams_index=1)], ams=[{"index": 1, "serial": "AMS0001", "kind": "ams"}])
        unit = AmsUnit.objects.get(key="sn:AMS0001")
        self.assertEqual((unit.printer_id, unit.ams_index), (self.other.pk, 1))
        self.assertEqual(AmsAttachment.objects.filter(unit=unit).count(), 2)
        self.assertEqual(printers.slot_label(self.slot()), "H2C \u203a AMS 2 slot 1")

    def test_excluded_slots_and_manual_assignment(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        printers.update_slot(self.plugin, self.user, self.slot().pk, {"excluded": True})
        self.ingest(slots=[self.tray(remain=50)])
        self.assertIsNone(self.slot().reel_id)
        self.assertEqual(self.printer_readings(reel), [80])
        printers.update_slot(self.plugin, self.user, self.slot().pk, {"excluded": False})

        plain = self.reel()
        self.ingest(slots=[self.tray(tray=1, uuid="", tag_uid="0000000000000000")])
        with self.assertRaises(reels.ReelConflict):
            printers.assign_slot(self.plugin, self.user, self.slot().pk, plain.code)
        printers.assign_slot(self.plugin, self.user, self.slot(1).pk, plain.code)
        self.ingest(slots=[self.tray(tray=1, uuid="", remain=30)])
        slot = self.slot(1)
        self.assertEqual((slot.reel_id, slot.reel_source), (plain.pk, "manual"))
        self.assertEqual(self.printer_readings(plain), [])
        self.ingest(slots=[self.tray(tray=1, present=False, uuid="", remain=None)])
        self.assertIsNone(self.slot(1).reel_id)


class MatchingTests(PrinterBase):
    def setUp(self):
        super().setUp()
        from common.models import Parameter, ParameterTemplate
        from django.contrib.contenttypes.models import ContentType
        from part.models import Part, PartCategory

        part_type = ContentType.objects.get_for_model(Part)

        def describe(part, code, hex_code):
            for name, value in (("Filament Code", code), ("Filament HEX Code", hex_code)):
                template, _ = ParameterTemplate.objects.get_or_create(name=name, model_type=part_type)
                Parameter.objects.create(model_type=part_type, model_id=part.pk, template=template, data=value)

        describe(self.template, "10101", "#000000")
        basic = PartCategory.objects.create(name="PLA Basic", parent=self.filament)
        matte = PartCategory.objects.create(name="PLA Matte", parent=self.filament)
        white = Part.objects.create(name="Jade White", category=basic, is_template=True, units="kg")
        self.white_spool = Part.objects.create(name="Jade White spool", category=basic, variant_of=white, units="kg")
        describe(white, "10100", "#FCFCFC")
        describe(Part.objects.create(name="Matte Ivory White", category=matte, is_template=True, units="kg"), "11100", "#FFFFFF")

    def test_unidentified_spools_suggest_the_product_line_colour_and_untagged_reels(self):
        open_white = self.open(self.stock(self.white_spool, self.sealed, 1), quantity="1")
        tagged_white = self.open(self.stock(self.white_spool, self.sealed, 1), quantity="1")
        self.link(tagged_white, UUID_B)
        white = {"material": "PLA", "sub_brand": "PLA Basic", "color": "FFFFFFFF"}
        self.ingest(slots=[self.tray(0, **white), self.tray(1, uuid="", **white), self.tray(2, uuid="", color="00000000")])
        overview = printers.overview(self.plugin, self.user)
        slots = overview["printers"][1]["ams"][0]["slots"]
        self.assertEqual([slot["state"] for slot in slots[:3]], ["unlinked", "no_identity", "no_identity"])
        for suggestions in (slots[0]["suggestions"], slots[1]["suggestions"], overview["unlinked"][0]["suggestions"]):
            self.assertEqual(suggestions[0]["code"], "10100")
            self.assertTrue(suggestions[0]["close"])
            self.assertEqual([reel["code"] for reel in suggestions[0]["reels"]], [open_white.code])
        self.assertNotIn("11100", [item["code"] for item in slots[0]["suggestions"]])
        self.assertEqual(slots[2]["suggestions"], [])

    def test_linked_reel_in_a_different_colour_is_flagged(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(color="000000FF")])
        slot = printers.overview(self.plugin, self.user)["printers"][1]["ams"][0]["slots"][0]
        self.assertEqual((slot["state"], slot["mismatch"]), ("linked", None))
        self.ingest(slots=[self.tray(color="FFFFFFFF", remain=79)])
        slot = printers.overview(self.plugin, self.user)["printers"][1]["ams"][0]["slots"][0]
        self.assertEqual(slot["mismatch"]["code"], "10101")

    def test_matching_thumbnail_prefers_the_template_and_falls_back_to_a_variant_without_stock(self):
        from tile_view_plugin import matching

        head, variant = self.white_spool.variant_of_id, self.white_spool.pk
        images = {head: "/media/white.png", variant: "/media/white-spool.png"}
        for expected in ("/media/white.png", "/media/white-spool.png"):
            with mock.patch.object(matching, "thumbnails", return_value=images):
                match = matching.Matcher(self.plugin).suggest("PLA", "PLA Basic", "FFFFFFFF")[0]
                self.assertEqual((match["part"], match["thumbnail"], match["reels"]), (head, expected, []))
            images.pop(head, None)

    def test_linked_slot_uses_the_reels_filament_even_when_the_printer_reports_another_colour(self):
        from tile_view_plugin import matching

        reel = self.open(self.stock(self.white_spool, self.sealed, 1), quantity="1")
        self.link(reel)
        self.ingest(slots=[self.tray(color="000000FF")])
        with mock.patch.object(matching, "thumbnails", return_value={self.white_spool.pk: "/media/white-spool.png"}):
            slot = printers.overview(self.plugin, self.user)["printers"][1]["ams"][0]["slots"][0]
        self.assertEqual(slot["state"], "linked")
        filament = slot["filament"]
        self.assertEqual((filament["code"], filament["hex"], filament["thumbnail"]),
                         ("10100", "#FCFCFC", "/media/white-spool.png"))


class SlotLocationTests(PrinterBase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(locations, "active_plugin", return_value=self.plugin))

    def item_location(self, reel):
        return StockItem.objects.get(pk=reel.stock_item_id).location

    def unloaded(self):
        return locations.tagged("unloaded").get()

    def test_loading_moves_stock_into_the_slot_and_unloading_queues_it(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        slot_location = self.item_location(reel)
        self.assertEqual(slot_location.pk, self.slot().location_id)
        self.assertEqual(slot_location.pathstring, "Opened/Printers/X1C/AMS 1/Slot 1")
        self.assertTrue(slot_location.parent.structural)
        self.assertFalse(slot_location.structural)

        self.ingest(slots=[self.tray(present=False, uuid="", remain=None)])
        reel.refresh_from_db()
        self.assertEqual(self.item_location(reel), self.unloaded())
        self.assertIsNotNone(reel.unloaded_at)
        self.assertEqual(reel.home_location_id, self.drawer.pk)
        payload = dashboard.reel_payload(reel, self.scope)
        self.assertTrue(payload["shelving"]["needed"])
        self.assertEqual(payload["shelving"]["home"], {"pk": self.drawer.pk, "name": "Opened/Drawer"})

    def test_shelving_inventory_filters_and_moves_numbered_reels_and_loose_stock(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        self.stock(self.refill, self.item_location(reel), 1)
        loose = self.stock(self.refill, self.opened, 1)
        self.stock(self.refill, self.drawer, 1)
        self.stock(self.refill, self.sealed, 1)
        other_type = PartCategory.objects.create(name="PETG", parent=self.filament)

        def results(**params):
            data = dashboard.reel_inventory(self.scope, {"status": "shelving", **params})
            rows = [row for group in data["groups"] for section in group["sections"] for row in section["rows"]]
            self.assertTrue(all(row["needs_shelving"] for row in rows))
            self.assertEqual(data["counts"]["shelving"], len(rows))
            self.assertIn(self.drawer.pk, [shelf["pk"] for shelf in data["shelving"]["shelves"]])
            return {row["stock"]["pk"] for row in rows}

        self.assertEqual(results(), {loose.pk})
        self.ingest(slots=[self.tray(present=False, uuid="", remain=None)])
        self.assertEqual(results(), {reel.stock_item_id, loose.pk})
        self.assertEqual(results(search=reel.code, type=self.pla.pk), {reel.stock_item_id})
        self.assertEqual(results(search="refill"), {loose.pk})
        self.assertEqual(results(type=other_type.pk), set())
        self.assertEqual(dashboard.attention(self.scope)["reels_needing_attention"], 1)

        locations.shelve(self.plugin, self.scope, self.user, reels=[reel.code],
                         stock_items=[loose.pk], location=self.drawer.pk)
        self.assertEqual(results(), set())
        self.assertEqual(dashboard.attention(self.scope)["reels_needing_attention"], 0)

    def test_attention_count_deduplicates_low_remaining_retirement_and_shelving(self):
        self.use_settings(BAMBU_RETIRE_PERCENT=5)
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray(remain=None)])
        printers.write_printer_reading(self.plugin, self.slot(), reel, 4, self.clock)
        self.ingest(slots=[self.tray(present=False, uuid="", remain=None)])
        missing = self.reel()
        StockItem.objects.filter(pk=missing.stock_item_id).update(quantity=0)

        alerts = dashboard.attention(self.scope)
        self.assertEqual([row["code"] for row in alerts["low_alerts"]], [reel.code])
        self.assertEqual([row["code"] for row in alerts["retire_suggestions"]], [reel.code])
        self.assertEqual([row["code"] for row in alerts["exceptions"]], [missing.code])
        self.assertEqual((alerts["to_shelve"], alerts["reels_needing_attention"]), (1, 2))

    def test_loading_a_sealed_reel_opens_it(self):
        item = self.stock(self.spool, self.sealed, 1)
        reel = reels.register_reels(self.scope, self.user, stock_item=item.pk, expected_quantity="1", confirm_single=True,
                                    packages=[{}], sealed=True)[0]
        self.link(reel)
        reel.refresh_from_db()
        self.assertTrue(reel.sealed)
        self.ingest(slots=[self.tray()])
        reel.refresh_from_db()
        self.assertFalse(reel.sealed)
        self.assertEqual(self.item_location(reel).pk, self.slot().location_id)
        self.assertIn("slot 1", reel.events.get(action="opened").reason)

    def test_turned_off_moves_nothing(self):
        self.use_settings(AUTO_SLOT_LOCATIONS=False)
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        self.assertEqual(self.item_location(reel), self.drawer)
        self.assertFalse(locations.tagged("printers").exists())

    def test_missing_ams_keeps_its_reels_and_its_location_follows_it(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        slot_location = self.item_location(reel)
        self.ingest(slots=[], ams=[])
        self.assertEqual(self.item_location(reel), slot_location)
        self.assertEqual(printers.slot_state(self.slot(), {}, {}, timezone.now(), timedelta(minutes=15)), "unknown")
        self.ingest(self.other, slots=[self.tray(ams_index=1)], ams=[{"index": 1, "serial": "AMS0001", "kind": "ams"}])
        slot_location.refresh_from_db()
        self.assertEqual(self.item_location(reel), slot_location)
        self.assertEqual(slot_location.pathstring, "Opened/Printers/H2C/AMS 2/Slot 1")
        self.assertEqual(self.slot().reel_id, reel.pk)

    def test_blank_tag_read_is_pending_for_one_freshness_window(self):
        self.use_settings(BAMBU_FRESH_MINUTES=1)
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        slot_location = self.item_location(reel)
        self.ingest(slots=[self.tray(uuid="")], seconds=10)
        slot = self.slot()
        self.assertEqual((slot.reel_id, slot.identity), (reel.pk, UUID_A))
        self.assertIsNotNone(slot.identity_pending_since)
        self.ingest(slots=[self.tray()], seconds=10)
        self.assertIsNone(self.slot().identity_pending_since)
        self.assertEqual(self.item_location(reel), slot_location)

        self.ingest(slots=[self.tray(uuid="")], seconds=10)
        self.ingest(slots=[self.tray(uuid="")], seconds=90)
        self.assertIsNone(self.slot().reel_id)
        self.assertEqual(self.item_location(reel), self.unloaded())

    def test_native_move_clears_manual_assignment_but_only_flags_rfid(self):
        manual = self.reel()
        self.ingest(slots=[self.tray(tray=1, uuid="")])
        printers.assign_slot(self.plugin, self.user, self.slot(1).pk, manual.code)
        self.assertEqual(self.item_location(manual).pk, self.slot(1).location_id)
        StockItem.objects.get(pk=manual.stock_item_id).move(self.drawer, "Back to the drawer", self.user)
        self.assertIsNone(self.slot(1).reel_id)
        manual.refresh_from_db()
        self.assertEqual((manual.location_pk, manual.home_location_id), (self.drawer.pk, self.drawer.pk))
        self.assertTrue(manual.events.filter(action="moved", source="inventree").exists())

        tagged = self.reel()
        self.link(tagged)
        self.ingest(slots=[self.tray()])
        StockItem.objects.get(pk=tagged.stock_item_id).move(self.drawer, "Wrong place", self.user)
        self.assertEqual(self.slot().reel_id, tagged.pk)
        tagged.refresh_from_db()
        self.assertTrue(dashboard.reel_payload(tagged, self.scope)["shelving"]["slot_mismatch"])
        self.assertEqual(dashboard.attention(self.scope)["reels_needing_attention"], 1)
        locations.return_to_slot(self.plugin, self.user, tagged.code)
        self.assertEqual(self.item_location(tagged).pk, self.slot().location_id)
        self.assertEqual(dashboard.attention(self.scope)["reels_needing_attention"], 0)

    def test_shelving_refuses_loaded_reels_and_non_shelves(self):
        reel = self.reel()
        self.link(reel)
        self.ingest(slots=[self.tray()])
        with self.assertRaises(reels.ReelConflict):
            locations.shelve(self.plugin, self.scope, self.user, reels=[reel.code], location=self.drawer.pk)
        self.ingest(slots=[self.tray(present=False, uuid="", remain=None)])
        for bad in (self.shelf.pk, self.unloaded().pk, self.opened.pk, self.sealed.pk):
            with self.assertRaises(ValidationError):
                locations.shelve(self.plugin, self.scope, self.user, reels=[reel.code], location=bad)

        bin_ = locations.create_shelf(self.plugin, self.user, {"name": "Bin A", "parent": self.opened.pk})
        result = locations.shelve(self.plugin, self.scope, self.user, reels=[reel.code], location=bin_["pk"])
        self.assertEqual(result["moved"], [reel.code])
        reel.refresh_from_db()
        self.assertEqual((reel.home_location_id, reel.unloaded_at), (bin_["pk"], None))
        self.assertTrue(reel.events.filter(action="shelved").exists())
        self.assertFalse(dashboard.reel_payload(reel, self.scope)["shelving"]["needed"])
        self.assertEqual(StockLocation.objects.get(pk=bin_["pk"]).location_type.name, "Filament shelf")

    def test_sync_backfills_slots_and_queues_loose_stock(self):
        self.use_settings(AUTO_SLOT_LOCATIONS=False)
        placed = self.reel()
        self.link(placed)
        self.ingest(slots=[self.tray()])
        loose = self.stock(self.spool, self.opened, 1)
        self.use_settings(AUTO_SLOT_LOCATIONS=True)

        preview = locations.sync(self.plugin, self.user, dry_run=True)
        self.assertTrue(any(placed.code in action["text"] for action in preview["actions"]))
        self.assertFalse(locations.tagged("printers").exists())
        self.assertEqual(self.item_location(placed), self.drawer)

        locations.sync(self.plugin, self.user)
        self.assertEqual(self.item_location(placed).pk, self.slot().location_id)
        loose.refresh_from_db()
        self.assertEqual(loose.location, self.unloaded())
        self.assertEqual(locations.sync(self.plugin, self.user)["actions"], [])

    def test_multicolor_colors_stored_exposed_and_matched(self):
        from django.contrib.contenttypes.models import ContentType
        from common.models import Parameter, ParameterTemplate
        from part.models import Part
        from tile_view_plugin.matching import Matcher
        from tile_view_plugin.models import ObservedTag

        silk = PartCategory.objects.create(name="PLA Silk", parent=self.filament)
        single = Part.objects.create(name="PLA Silk Purple", category=silk, units="kg")
        dual = Part.objects.create(name="PLA Silk Purple Blue", category=silk, units="kg")
        part_ct = ContentType.objects.get_for_model(Part)
        hex_tpl, _ = ParameterTemplate.objects.get_or_create(name="Filament HEX Code", model_type=part_ct)
        Parameter.objects.create(model_type=part_ct, model_id=single.pk, template=hex_tpl, data="#7F3696")
        Parameter.objects.create(model_type=part_ct, model_id=dual.pk, template=hex_tpl, data="#7F3696 + #006EC9")

        self.ingest(slots=[self.tray(
            uuid=UUID_B, sub_brand="PLA Silk", color="7F3696FF",
            colors=["7F3696FF", "006EC9FF", "00000000"],
        )])
        slot = self.slot()
        self.assertEqual(slot.metadata["colors"], ["7F3696FF", "006EC9FF"])
        tag = ObservedTag.objects.get(namespace="bambu-uuid", identifier=UUID_B)
        self.assertEqual(tag.metadata["colors"], ["7F3696FF", "006EC9FF"])

        data = self.api(PrintersView).data
        printer_data = next(p for p in data["printers"] if p["serial"] == self.printer.serial)
        slot_data = printer_data["ams"][0]["slots"][0]
        self.assertEqual(slot_data["colors"], ["7F3696FF", "006EC9FF"])
        self.assertEqual(slot_data["suggestions"][0]["part"], dual.pk)

        matcher = Matcher(self.plugin)
        self.assertEqual(matcher.suggest("PLA", "PLA Silk", ["7F3696FF", "006EC9FF"])[0]["part"], dual.pk)

    def test_reader_lookup_prefers_uuid_falls_back_to_tag_and_suggests_unlinked(self):
        from tile_view_plugin.models import ObservedTag

        reel = self.reel()
        self.link(reel)
        res = printers.reader_lookup(self.plugin, {
            "tray_uuid": UUID_A,
            "tag_uid": "DEADBEEF",
            "material": "PLA",
            "sub_brand": "PLA Basic",
            "colors": ["00AE42FF"],
        })
        self.assertEqual(res["match_state"], "linked")
        self.assertEqual(res["reel"]["code"], reel.code)

        # Fallback to bambu-tag when tray_uuid missing
        tag_reel = self.reel()
        printers.link_tag(self.plugin, self.user, {"namespace": "bambu-tag", "identifier": "CAFEBABE", "code": tag_reel.code})
        res_uid = printers.reader_lookup(self.plugin, {"tag_uid": "cafebabe"})
        self.assertEqual(res_uid["match_state"], "linked")
        self.assertEqual(res_uid["reel"]["code"], tag_reel.code)

        # Direct code lookup
        res_code = printers.reader_lookup(self.plugin, {"code": reel.code})
        self.assertEqual(res_code["match_state"], "code")
        self.assertEqual(res_code["reel"]["code"], reel.code)

        # Unlinked tag does not write ObservedTag (read-only MVP)
        before_count = ObservedTag.objects.count()
        res_unlinked = printers.reader_lookup(self.plugin, {"tray_uuid": "1122334455667788", "material": "PLA", "colors": ["FFFFFF"]})
        self.assertEqual(res_unlinked["match_state"], "unlinked")
        self.assertIsNone(res_unlinked["reel"])
        self.assertEqual(ObservedTag.objects.count(), before_count)

    def test_heartbeat_syncs_readers_dispatches_commands_and_applies_results(self):
        import hashlib
        from tile_view_plugin.models import CollectorCommand, PrinterEvent

        fp = printers.enroll({"public_key": public_pem(self.keys[0]), "version": "test"})["fingerprint"]
        key = CollectorKey.objects.get(fingerprint=fp)
        printers.approve_key(self.user, key.fingerprint)
        key.refresh_from_db()
        viewer = get_user_model().objects.create(username="reader-viewer", is_staff=False)

        # Heartbeat stores sanitized reader metadata (drops any secret/hash fields)
        res = printers.heartbeat(self.plugin, key, {
            "version": "1.1.0",
            "queue_depth": 0,
            "readers": [{
                "reader_id": "pi-lab-1",
                "name": "Lab Scanner",
                "status": "pending",
                "pairing_code": "ABC-DEF",
                "token_hash": "should-never-be-stored",
                "claim_secret_hash": "should-never-be-stored",
                "token_claimed": False,
                "app_version": "0.1.0",
                "last_seen_at": timezone.now().isoformat(),
                "last_ip": "10.0.0.55",
            }],
        })
        self.assertEqual(res["commands"], [])
        key.refresh_from_db()
        stored = key.heartbeat["readers"]
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["pairing_code"], "ABC-DEF")
        self.assertNotIn("token_hash", stored[0])
        self.assertNotIn("claim_secret_hash", stored[0])
        self.assertEqual(PrinterEvent.objects.filter(kind="reader_registered").count(), 1)

        # Repeating heartbeat with same pending reader does not spam duplicate audit event
        printers.heartbeat(self.plugin, key, {"version": "1.1.0", "queue_depth": 0, "readers": stored})
        self.assertEqual(PrinterEvent.objects.filter(kind="reader_registered").count(), 1)

        # Pending attention counts visible only to staff
        self.assertEqual(printers.pending_settings_counts(self.user)["pending_readers"], 1)
        self.assertEqual(printers.pending_settings_counts(viewer)["total"], 0)

        # Queue approve command and dispatch on next heartbeat
        cmd = printers.queue_reader_approve(self.user, {
            "reader_id": "pi-lab-1", "pairing_code": "abc-def", "name": "Workshop Lab",
        })
        hb2 = printers.heartbeat(self.plugin, key, {"version": "1.1.0", "queue_depth": 0})
        self.assertEqual(len(hb2["commands"]), 1)
        self.assertEqual(hb2["commands"][0]["id"], cmd["id"])
        self.assertEqual(hb2["commands"][0]["kind"], "reader_approve")
        self.assertEqual(hb2["commands"][0]["payload"]["pairing_code"], "ABC-DEF")
        self.assertEqual(CollectorCommand.objects.get(pk=cmd["id"]).status, "dispatched")

        # Duplicate heartbeat right away does not re-dispatch recently dispatched command
        hb3 = printers.heartbeat(self.plugin, key, {"version": "1.1.0", "queue_depth": 0})
        self.assertEqual(hb3["commands"], [])

        # Stale dispatched command is re-dispatched after COMMAND_REDISPATCH
        CollectorCommand.objects.filter(pk=cmd["id"]).update(dispatched_at=timezone.now() - timedelta(seconds=90))
        hb4 = printers.heartbeat(self.plugin, key, {"version": "1.1.0", "queue_depth": 0})
        self.assertEqual(len(hb4["commands"]), 1)

        # Applying result marks done idempotently
        printers.heartbeat(self.plugin, key, {
            "version": "1.1.0",
            "queue_depth": 0,
            "readers": [{**stored[0], "status": "approved", "name": "Workshop Lab", "pairing_code": None, "token_claimed": True}],
            "command_results": [{"id": cmd["id"], "status": "done", "result": {"reader": {"reader_id": "pi-lab-1"}, "token": "drop-me"}}],
        })
        done_cmd = CollectorCommand.objects.get(pk=cmd["id"])
        self.assertEqual(done_cmd.status, "done")
        self.assertNotIn("token", done_cmd.result)
        # Re-reporting failure cannot overwrite a done command
        printers.heartbeat(self.plugin, key, {
            "version": "1.1.0",
            "queue_depth": 0,
            "command_results": [{"id": cmd["id"], "status": "failed", "error": "late"}],
        })
        done_cmd.refresh_from_db()
        self.assertEqual(done_cmd.status, "done")

        # Pre-issued reader create never stores plaintext token in DB
        c_cmd, token, issued = printers.queue_reader_create(self.user, {"name": "Bench Pi"})
        self.assertTrue(token.startswith("bcr_"))
        db_cmd = CollectorCommand.objects.get(pk=c_cmd["id"])
        self.assertNotIn(token, str(db_cmd.payload))
        self.assertEqual(db_cmd.payload["token_hash"], hashlib.sha256(token.encode()).hexdigest())
        self.assertEqual(db_cmd.payload["reader_id"], issued["reader_id"])

    def test_settings_views_permissions_and_config_command_header(self):
        from tile_view_plugin.api import (
            CollectorSettingsUpdateView, ReaderCreateView, SettingsView,
        )

        fp = printers.enroll({"public_key": public_pem(self.keys[0]), "version": "test"})["fingerprint"]
        key = CollectorKey.objects.get(fingerprint=fp)
        printers.approve_key(self.user, key.fingerprint)
        viewer = get_user_model().objects.create(username="settings-viewer", is_staff=False)

        # Non-staff cannot access settings view
        with mock.patch("tile_view_plugin.api.check_user_permission", return_value=True):
            denied = self.api(SettingsView, user=viewer)
        self.assertEqual(denied.status_code, 403)

        # Staff can read settings overview
        data = self.api(SettingsView, user=self.user).data
        self.assertIn("readers", data)
        self.assertIn("collector_settings", data)

        # Config view emits X-Collector-Commands header (0 then 1)
        req0 = APIRequestFactory().get("/config/", HTTP_X_COLLECTOR_KEY=key.fingerprint)
        force_authenticate(req0, user=self.collector)
        resp0 = CollectorConfigView.as_view(plugin=self.plugin)(req0)
        self.assertEqual(resp0["X-Collector-Commands"], "0")
        etag = resp0["ETag"]

        create_resp = self.api(ReaderCreateView, method="post", data={"name": "Rack Pi"}, user=self.user)
        self.assertEqual(create_resp.status_code, 202)
        self.assertTrue(create_resp.data["issued_token"].startswith("bcr_"))

        req304 = APIRequestFactory().get("/config/", HTTP_X_COLLECTOR_KEY=key.fingerprint, HTTP_IF_NONE_MATCH=etag)
        force_authenticate(req304, user=self.collector)
        resp304 = CollectorConfigView.as_view(plugin=self.plugin)(req304)
        self.assertEqual(resp304.status_code, 304)
        self.assertEqual(resp304["X-Collector-Commands"], "1")

        # Operational settings validation
        saved = {}
        with mock.patch.object(self.plugin, "set_setting", side_effect=lambda k, v: saved.__setitem__(k, v)):
            updated = self.api(
                CollectorSettingsUpdateView, method="post",
                data={
                    "auto_remaining": False,
                    "pushall_minutes": 20,
                    "reader_allow_factory_reset": True,
                    "reader_allow_deregister": True,
                },
                user=self.user,
            )
            bad = self.api(CollectorSettingsUpdateView, method="post", data={"unknown_key": 1}, user=self.user)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(saved["BAMBU_PUSHALL_MINUTES"], 20)
        self.assertTrue(saved["READER_ALLOW_FACTORY_RESET"])
        self.assertTrue(saved["READER_ALLOW_DEREGISTER"])
        self.assertEqual(bad.status_code, 400)

        cfg, _ = printers.collector_config(self.plugin, key)
        self.assertFalse(cfg["reader_allow_factory_reset"])
        self.assertFalse(cfg["reader_allow_deregister"])
        self.use_settings(READER_ALLOW_FACTORY_RESET=True, READER_ALLOW_DEREGISTER=True)
        cfg2, _ = printers.collector_config(self.plugin, key)
        self.assertTrue(cfg2["reader_allow_factory_reset"])
        self.assertTrue(cfg2["reader_allow_deregister"])

        cleaned = printers._clean_readers([
            {"reader_id": "pi-ok-1", "name": "Pi 1", "status": "approved", "device_id": "00000000a1b2c3d4"},
            {"reader_id": "pi-bad-1", "name": "Pi 2", "status": "approved", "device_id": "not-hex"},
            {"reader_id": "pi-zero-1", "name": "Pi 3", "status": "approved", "device_id": "0000000000000000"},
        ])
        by_id = {r["reader_id"]: r for r in cleaned}
        self.assertEqual(by_id["pi-ok-1"]["device_id"], "00000000A1B2C3D4")
        self.assertEqual(by_id["pi-bad-1"]["device_id"], "")
        self.assertEqual(by_id["pi-zero-1"]["device_id"], "")
