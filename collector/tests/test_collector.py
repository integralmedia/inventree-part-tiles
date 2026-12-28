import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bambu_collector import parser  # noqa: E402
from bambu_collector.discovery import parse_notify  # noqa: E402
from bambu_collector.outbox import Outbox  # noqa: E402

UUID = "A1B2C3D4E5F60718293A4B5C6D7E8F90"


def tray(slot, **fields):
    return {"id": str(slot), **fields}


def full_report(**extra):
    return {"print": {
        "command": "push_status", "msg": 0,
        "ams": {
            "ams_exist_bits": "1", "tray_exist_bits": "5",
            "ams": [{"id": "0", "info": "1003", "humidity_raw": "23", "temp": "24.5", "tray": [
                tray(0, tray_uuid=UUID, tag_uid="0102030405060708", tray_type="PLA", tray_sub_brands="PLA Basic",
                     tray_color="000000FF", remain=80, state=0, tray_weight="1000", remain_g="800"),
                tray(1),
                tray(2, tray_uuid="00000000000000000000000000000000", tag_uid="0000000000000000", tray_type="PETG",
                     remain=-1, state=3 << 5),
                tray(3),
            ]}],
        },
        "vir_slot": [tray(255, tray_type=""), tray(254, tray_type="TPU", remain=-1)],
        **extra,
    }}


VERSIONS = {"info": {"command": "get_version", "module": [
    {"name": "ota", "sw_ver": "01.09.00.00"},
    {"name": "n3f/0", "sn": "19C06A123456789"},
]}}


class ParserTests(unittest.TestCase):
    def state(self, *messages):
        state = parser.PrinterState()
        for message in messages:
            state.apply(message)
        return state

    def test_full_report_becomes_snapshot(self):
        snap = parser.snapshot("PRINTER1", self.state(full_report(), VERSIONS))
        self.assertEqual(snap["schema"], 1)
        self.assertEqual(snap["firmware"], "01.09.00.00")
        self.assertEqual(snap["ams"], [{"index": 0, "serial": "19C06A123456789", "kind": "ams_2_pro",
                                        "humidity": 23, "temperature": 24.5}])
        slots = {(slot["kind"], slot["tray"]): slot for slot in snap["slots"]}
        first = slots[("ams", 0)]
        self.assertEqual((first["present"], first["tray_uuid"], first["remain"], first["remain_status"], first["color"]),
                         (True, UUID, 80, "done", "000000FF"))
        self.assertEqual((first["weight"], first["remain_g"]), (1000, 800))
        self.assertFalse(slots[("ams", 1)]["present"])
        self.assertEqual((slots[("ams", 2)]["remain"], slots[("ams", 2)]["remain_status"]), (None, "no_data"))
        self.assertFalse(slots[("external", 255)]["present"])
        self.assertTrue(slots[("external", 254)]["present"])

    def test_snapshot_waits_for_a_full_report(self):
        self.assertIsNone(parser.snapshot("P", self.state({"print": {"command": "push_status", "msg": 1, "nozzle_temper": 20}})))

    def test_diffs_merge_objects_and_replace_arrays(self):
        diff = {"print": {"command": "push_status", "msg": 1, "ams": {"tray_exist_bits": "1"}}}
        snap = parser.snapshot("P", self.state(full_report(), diff))
        presence = {slot["tray"]: slot["present"] for slot in snap["slots"] if slot["kind"] == "ams"}
        self.assertEqual(presence, {0: True, 1: False, 2: False, 3: False})
        self.assertEqual(len(snap["ams"]), 1)
        reset = self.state(full_report(), {"print": {"command": "push_status", "msg": 0, "ams": {"ams": []}}})
        self.assertEqual(parser.snapshot("P", reset)["slots"], [])

    def test_ams_ht_presence_and_legacy_external_spool(self):
        report = {"print": {"command": "push_status", "ams": {
            "ams_exist_bits": "1", "tray_exist_bits": hex(1 << 17)[2:],
            "ams": [{"id": "129", "info": "2004", "tray": [tray(0, tray_type="PA-CF", tray_uuid=UUID, remain=55)]}],
        }, "vt_tray": {"id": "254", "tray_type": "PLA", "remain": 10}}}
        snap = parser.snapshot("P", self.state(report))
        self.assertEqual(snap["ams"][0]["kind"], "ams_ht")
        ams_slot, external = snap["slots"]
        self.assertTrue(ams_slot["present"])
        self.assertEqual((external["tray"], external["remain"]), (255, 10))

    def test_fingerprint_ignores_time(self):
        state = self.state(full_report())
        first, second = parser.snapshot("P", state), parser.snapshot("P", state)
        self.assertEqual(parser.fingerprint(first), parser.fingerprint(second))

    def test_tray_fields_extracts_multicolor_cols_and_keeps_black(self):
        dual = parser.tray_fields(tray(
            0, tray_type="PLA", tray_color="7F3696FF",
            cols=["7F3696FF", "006EC9FF", "7F3696FF", "00000000"],
        ))
        self.assertEqual(dual["color"], "7F3696FF")
        self.assertEqual(dual["colors"], ["7F3696FF", "006EC9FF"])

        black = parser.tray_fields(tray(1, tray_type="PLA", tray_color="000000FF"))
        self.assertEqual(black["colors"], ["000000FF"])

        unset = parser.tray_fields(tray(2, tray_type="PLA", tray_color="00000000", cols=["00000000"]))
        self.assertEqual(unset["colors"], [])


class OutboxTests(unittest.TestCase):
    def test_keeps_only_the_latest_snapshot_per_printer(self):
        with tempfile.TemporaryDirectory() as folder:
            box = Outbox(os.path.join(folder, "outbox.sqlite"))
            box.put({"printer": "A", "observed_at": "2026-01-01T00:00:01.000000+00:00", "n": 1})
            box.put({"printer": "A", "observed_at": "2026-01-01T00:00:03.000000+00:00", "n": 3})
            box.put({"printer": "A", "observed_at": "2026-01-01T00:00:02.000000+00:00", "n": 2})
            box.put({"printer": "B", "observed_at": "2026-01-01T00:00:00.000000+00:00", "n": 9})
            self.assertEqual(box.depth(), 2)
            item = box.peek()
            self.assertEqual(item["printer"], "B")
            box.done("B", item["observed_at"])
            item = box.peek()
            self.assertEqual(item["payload"]["n"], 3)
            box.done("A", "2026-01-01T00:00:01.000000+00:00")
            self.assertEqual(box.depth(), 1)
            box.close()


class DiscoveryTests(unittest.TestCase):
    def test_parses_bambu_notify(self):
        message = (
            "NOTIFY * HTTP/1.1\r\nHOST: 239.255.255.250:1990\r\nServer: UPnP/1.0\r\nLocation: 10.11.13.176\r\n"
            "NT: urn:bambulab-com:device:3dprinter:1\r\nUSN: 0948ad5c0400885\r\nDevModel.bambu.com: N6\r\n"
            "DevName.bambu.com: Billy\u2019s Smarter Brother\r\nDevConnect.bambu.com: cloud\r\n"
            "DevVersion.bambu.com: 01.03.00.00\r\n\r\n"
        ).encode()
        entry = parse_notify(message, "10.11.13.176")
        self.assertEqual(entry, {"serial": "0948AD5C0400885", "host": "10.11.13.176", "name": "Billy\u2019s Smarter Brother",
                                 "model": "N6", "firmware": "01.03.00.00", "connect": "cloud"})
        self.assertIsNone(parse_notify(b"M-SEARCH * HTTP/1.1\r\n\r\n", "x"))


class CollectorCommandTests(unittest.TestCase):
    def test_heartbeat_sends_readers_executes_commands_and_retries_results(self):
        import hashlib
        import threading
        from collections import deque

        from bambu_collector.api import ApiError
        from bambu_collector.main import Collector
        from bambu_collector.readers import ReaderRegistry

        class FakeLink:
            def __init__(self):
                self.reconnected = 0

            def heartbeat(self):
                return {"state": "connected", "detail": "", "last_message_at": None, "firmware": "01.00"}

            def reconnect(self):
                self.reconnected += 1

        class FakeOutbox:
            def depth(self):
                return 0

        class FakeApi:
            def __init__(self):
                self.payloads = []
                self.responses = []

            def heartbeat(self, data):
                self.payloads.append(data)
                outcome = self.responses.pop(0)
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome

        with tempfile.TemporaryDirectory() as folder:
            col = Collector.__new__(Collector)
            col.started_at = "2026-12-27T00:00:00+00:00"
            col.outbox = FakeOutbox()
            col.discovery = None
            col.readers = ReaderRegistry(os.path.join(folder, "readers.sqlite"))
            col.links = {"SER1": FakeLink()}
            col.api = FakeApi()
            col.command_lock = threading.Lock()
            col.command_results = []
            col.executed_command_ids = deque(maxlen=200)
            col.force_heartbeat = threading.Event()
            col.wake_event = threading.Event()

            try:
                reg = col.readers.register("pi-cmd-1", name="Cmd Pi", app_version="0.1.0", ip="10.0.0.10")
                tok_hash = hashlib.sha256(b"bcr_secret_token_987").hexdigest()
                col.api.responses = [
                    {"status": "approved", "commands": [
                        {"id": 1, "kind": "reader_approve", "payload": {"reader_id": "pi-cmd-1", "pairing_code": reg["pairing_code"], "name": "Renamed"}},
                        {"id": 2, "kind": "reader_create", "payload": {"reader_id": "pi-pre-1", "name": "Pre", "token_hash": tok_hash}},
                        {"id": 3, "kind": "printers_reconnect", "payload": {}},
                        {"id": 1, "kind": "reader_approve", "payload": {"reader_id": "pi-cmd-1"}},  # duplicate ID ignored
                    ]},
                    ApiError(502, "temporary"),
                    {"status": "approved", "commands": []},
                ]

                col.heartbeat()
                self.assertEqual(len(col.api.payloads[0]["readers"]), 1)
                self.assertTrue(col.force_heartbeat.is_set())
                self.assertEqual(col.links["SER1"].reconnected, 1)
                self.assertEqual(len(col.command_results), 3)

                # Failed follow-up heartbeat restores results
                with self.assertRaises(ApiError):
                    col.heartbeat()
                self.assertEqual(len(col.command_results), 3)

                # Next heartbeat delivers restored results and updated readers
                col.heartbeat()
                self.assertEqual(len(col.command_results), 0)
                sent = col.api.payloads[2]
                self.assertEqual([r["id"] for r in sent["command_results"]], [1, 2, 3])
                self.assertTrue(all(r["status"] == "done" for r in sent["command_results"]))
                by_id = {r["reader_id"]: r for r in sent["readers"]}
                self.assertEqual(by_id["pi-cmd-1"]["status"], "approved")
                self.assertEqual(by_id["pi-cmd-1"]["name"], "Renamed")
                self.assertEqual(by_id["pi-pre-1"]["status"], "approved")
            finally:
                col.readers.close()


class PrinterPushSignatureTests(unittest.TestCase):
    def test_schema1_tray_signature_detects_remaining_change_and_trailing_push(self):
        from unittest.mock import patch
        from bambu_collector import main as main_mod

        class _Hub:
            def __init__(self):
                self.events = []

            def publish(self, event_type, data=None):
                self.events.append((event_type, data))

        col = main_mod.Collector.__new__(main_mod.Collector)
        col.event_hub = _Hub()
        col._last_tray_sigs = {}
        col._last_printer_push_at = {}
        col._pending_printer_push = set()

        def snap(remain, remain_status="done", temp=24.5):
            return {
                "schema": 1,
                "printer": "P1",
                "ams": [{"index": 0, "serial": "AMS0", "kind": "ams", "humidity": 20, "temperature": temp}],
                "slots": [
                    {
                        "kind": "ams",
                        "ams_index": 0,
                        "tray": 0,
                        "present": True,
                        "tag_uid": "AA",
                        "tray_uuid": "BB",
                        "remain": remain,
                        "remain_g": None,
                        "remain_status": remain_status,
                        "color": "00AE42FF",
                        "colors": ["00AE42FF"],
                        "material": "PLA",
                        "sub_brand": "PLA Basic",
                    }
                ],
            }

        # Initial baseline does not push
        col._maybe_publish_printer_update("P1", snap(None, "no_data"))
        self.assertEqual(col.event_hub.events, [])

        # Temperature-only noise does not push
        col._maybe_publish_printer_update("P1", snap(None, "no_data", temp=30.0))
        self.assertEqual(col.event_hub.events, [])

        with patch.object(main_mod.time, "monotonic") as mock_now:
            # Start of re-read: publishes immediately
            mock_now.return_value = 100.0
            col._maybe_publish_printer_update("P1", snap(None, "refreshing"))
            self.assertEqual(col.event_hub.events, [("printer_updated", {"printer": "P1"})])

            # Final 1% arrives 2s later (inside 5s throttle): queued, NOT dropped
            mock_now.return_value = 102.0
            col._maybe_publish_printer_update("P1", snap(1, "done"))
            self.assertEqual(len(col.event_hub.events), 1)
            self.assertIn("P1", col._pending_printer_push)

            # Once throttle elapses, trailing flush emits the 1% update
            mock_now.return_value = 105.1
            col._flush_pending_printer_pushes()
            self.assertEqual(len(col.event_hub.events), 2)
            self.assertNotIn("P1", col._pending_printer_push)


if __name__ == "__main__":
    unittest.main()
