from http.server import ThreadingHTTPServer
import base64
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from bambu_collector.api import ApiError  # noqa: E402
from bambu_collector.label_store import LabelStore, execute_print_job, render_items  # noqa: E402
from bambu_collector.labels import (  # noqa: E402
    compile_label,
    load_printer_profiles,
    render_label_1bit,
    sample_reel_data,
)
from bambu_collector.labels.transports import (  # noqa: E402
    DymoUSBTransport,
    encode_brother_ql_raster,
    encode_dymo_450_raster,
)
from bambu_collector.reader_api import make_handler  # noqa: E402
from bambu_collector.readers import ReaderRegistry  # noqa: E402


class FakeApiWithBoundary:
    def reader_inventory_move(self, payload):
        raise ApiError(
            409,
            "boundary crossing",
            payload={"detail": "Reel M2SX is sealed.", "code": "boundary_crossing", "crossing": "seal_to_open"},
        )

    def reader_inventory_locations(self):
        return {"locations": [], "totals": {"total_items": 0}}


class FakeCollector:
    def __init__(self, tmpdir):
        self.key_status = "approved"
        self.links = {}
        self.api = FakeApiWithBoundary()
        self.label_store = LabelStore(os.path.join(tmpdir, "labels.sqlite"))


class LabelStoreAndTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LabelStore(os.path.join(self.tmp.name, "labels.sqlite"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_default_bundle_contains_brother_and_dymo(self):
        bundle = self.store.get_bundle()
        self.assertIn("brother_ql_1110nwbc", bundle["profiles"])
        self.assertIn("dymo_lw450_twin_turbo", bundle["profiles"])
        self.assertTrue(bundle["layout_version"])

    def test_update_bundle_version_diffing_and_job_pruning(self):
        bundle = self.store.get_bundle()
        changed, ver = self.store.update_bundle(bundle)
        self.assertFalse(changed)
        self.assertEqual(ver, bundle["layout_version"])

        updated = dict(bundle)
        updated["layout_version"] = "deadbeef12345678"
        changed2, ver2 = self.store.update_bundle(updated)
        self.assertTrue(changed2)
        self.assertEqual(ver2, "deadbeef12345678")

        for idx in range(210):
            self.store.record_job({
                "job_id": f"job-{idx}",
                "source": "test",
                "context": "sealed",
                "printer_slug": "default-dymo",
                "printer_name": "Dymo",
                "profile_id": "dymo_lw450_twin_turbo",
                "label_id": "30252",
                "copies": 1,
                "item_count": 1,
                "status": "queued_deferred",
                "detail": "ok",
                "created_at": f"2026-12-28T00:00:{idx % 60:02d}.{idx:03d}Z",
                "completed_at": f"2026-12-28T00:00:{idx % 60:02d}.{idx:03d}Z",
            })
        jobs = self.store.list_jobs(200)
        self.assertEqual(len(jobs), 200)

    def test_1bit_render_and_dymo_and_brother_raster_encoders(self):
        profiles, errs = load_printer_profiles()
        self.assertEqual(errs, [])
        reel, fil = sample_reel_data()

        dymo = profiles["dymo_lw450_twin_turbo"]
        spec_d = next(l for l in dymo["labels"] if l["id"] == "30252")
        comp_d = compile_label(dymo, spec_d, reel, fil)
        try:
            img_1bit = render_label_1bit(comp_d, apply_print_rotation=True)
        except ModuleNotFoundError:
            self.skipTest("Pillow not installed on host interpreter")
        self.assertEqual(img_1bit.mode, "1")
        self.assertEqual(img_1bit.size, (272, 996))

        left_bytes = encode_dymo_450_raster(img_1bit, roll="left", copies=2)
        right_bytes = encode_dymo_450_raster(img_1bit, roll="right", copies=1)
        self.assertIn(b"\x1bq\x31", left_bytes)
        self.assertIn(b"\x1bq\x32", right_bytes)
        self.assertEqual(left_bytes.count(b"\x1bG"), 1)
        self.assertEqual(left_bytes.count(b"\x1bE"), 1)
        self.assertEqual(right_bytes.count(b"\x1bE"), 1)
        self.assertIn(b"\x1bD", left_bytes)

        # Pi USB relay mode returns base64 raster payload
        relay = DymoUSBTransport().send(
            {"transport": "dymo_usb_pi", "roll": "right", "address": "/dev/usb/lp0"},
            dymo, spec_d, img_1bit, copies=1,
        )
        self.assertEqual(relay.status, "relay_pending")
        decoded = base64.b64decode(relay.relay_payload_b64)
        self.assertIn(b"\x1bq\x32", decoded)

        # Missing roll is rejected on dual-roll Dymo 450 Twin Turbo
        bad_roll = DymoUSBTransport().send(
            {"transport": "dymo_usb_pi", "roll": "", "address": "/dev/usb/lp0"},
            dymo, spec_d, img_1bit, copies=1,
        )
        self.assertEqual(bad_roll.status, "failed")
        with self.assertRaises(ValueError):
            encode_dymo_450_raster(img_1bit, roll="", copies=1)

        # Brother QL raster encoder
        bql = profiles["brother_ql_1110nwbc"]
        spec_b = next(l for l in bql["labels"] if l["id"] == "29x90")
        comp_b = compile_label(bql, spec_b, reel, fil)
        img_b = render_label_1bit(comp_b, apply_print_rotation=True)
        b_bytes = encode_brother_ql_raster(img_b, spec_b, copies=2)
        self.assertIn(b"\x1bia\x01", b_bytes)
        self.assertIn(b"\x0c", b_bytes)
        self.assertTrue(b_bytes.endswith(b"\x1a"))

    def test_reader_api_labels_and_boundary_passthrough(self):
        collector = FakeCollector(self.tmp.name)
        registry = ReaderRegistry(os.path.join(self.tmp.name, "readers.sqlite"))
        reg = registry.register("pi-test-lbl", name="Test")
        approved = registry.approve("pi-test-lbl", expected_code=reg["pairing_code"])
        claimed_status, claimed = registry.claim("pi-test-lbl", reg["claim_secret"])
        self.assertEqual(claimed_status, 200)
        token = claimed["token"]
        self.assertEqual(approved["status"], "approved")

        handler = make_handler(collector, registry)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def call(method, path, body=None, headers=None):
                data = json.dumps(body).encode() if body is not None else None
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
                req.add_header("Authorization", f"Bearer {token}")
                if body is not None:
                    req.add_header("Content-Type", "application/json")
                for k, v in (headers or {}).items():
                    req.add_header(k, v)
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        raw = r.read()
                        return r.status, dict(r.headers), json.loads(raw) if raw else None
                except urllib.error.HTTPError as e:
                    raw = e.read()
                    return e.code, dict(e.headers), json.loads(raw) if raw else None

            st, hdrs, bundle = call("GET", "/api/v1/labels/bundle")
            self.assertEqual(st, 200)
            etag = hdrs.get("ETag") or hdrs.get("etag")
            self.assertTrue(etag)
            self.assertIn("dymo_lw450_twin_turbo", bundle["profiles"])

            st304, _, _ = call("GET", "/api/v1/labels/bundle", headers={"If-None-Match": etag})
            self.assertEqual(st304, 304)

            st_mv, _, err_mv = call("POST", "/api/v1/inventory/move", {"reels": ["M2SX"], "location": 5})
            self.assertEqual(st_mv, 409)
            self.assertEqual(err_mv.get("code"), "boundary_crossing")
            self.assertEqual(err_mv.get("crossing"), "seal_to_open")

            try:
                import PIL  # noqa: F401
            except ModuleNotFoundError:
                return
            st_r, _, res_r = call("POST", "/api/v1/labels/render", {"profile_id": "dymo_lw450_twin_turbo", "label_id": "30252"})
            self.assertEqual(st_r, 200)
            self.assertTrue(res_r["previews"][0]["data_url"].startswith("data:image/png;base64,"))

            st_r33, _, res_r33 = call("POST", "/api/v1/labels/render", {"profile_id": "dymo_lw450_twin_turbo", "label_id": "30333", "roll": "left"})
            self.assertEqual(st_r33, 200)
            self.assertEqual(res_r33["up"], 2)
            self.assertEqual(res_r33["previews"][0]["width_px"], 564)
            self.assertEqual(res_r33["previews"][0]["height_px"], 126)

            st_p, _, res_p = call("POST", "/api/v1/labels/print", {"profile_id": "dymo_lw450_twin_turbo", "label_id": "30252", "roll": "left", "copies": 2})
            self.assertEqual(st_p, 200)
            self.assertEqual(res_p["status"], "relay_pending")
            self.assertEqual(res_p["copies"], 2)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
