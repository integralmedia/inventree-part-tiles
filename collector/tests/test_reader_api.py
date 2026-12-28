from http.server import ThreadingHTTPServer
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
from bambu_collector.reader_api import make_handler  # noqa: E402
from bambu_collector.readers import ReaderRegistry  # noqa: E402


class FakeLink:
    def __init__(self, status="connected"):
        self.status = status


class FakeApi:
    def __init__(self):
        self.calls = 0
        self.thumb_calls = 0

    def reader_lookup(self, payload):
        self.calls += 1
        if payload.get("tray_uuid") == "AABBCCDD":
            return {
                "match_state": "linked",
                "thumbnail_part_pk": 142,
                "mismatch": None,
                "reel": {
                    "code": "M2SX",
                    "status": "active",
                    "status_label": "Active",
                    "kind": "spool",
                    "sealed": False,
                    "opened_at": "2026-11-01T10:00:00Z",
                    "registered_quantity": "1",
                    "unit": "kg",
                    "location": "Opened / Rack A",
                    "part": {"pk": 142, "name": "Bambu Lab PLA Basic Green"},
                    "filament": {"brand": "Bambu Lab", "type": "PLA Basic", "colour": "Green", "code": "10501", "hex": "#00AE42"},
                    "latest_reading": {"percent": "68.0", "source": "printer", "observed_at": "2026-12-27T12:00:00Z"},
                    "remaining_thresholds": {"low_percent": 20, "retire_percent": 0},
                    "alert": "none",
                    "shelving": {"needed": False, "home": {"name": "Rack A"}},
                    "printer": {"placement": {"label": "X1C › AMS 1 slot 2", "seen": True, "source": "rfid", "printer": "X1C"}},
                    "exceptions": [],
                    "events": [{"action": "opened", "label": "Opened", "at": "2026-11-01T10:00:00Z", "by": "grant", "reason": ""}],
                },
                "suggestions": [],
            }
        if payload.get("tag_uid") == "11223344":
            return {
                "match_state": "unlinked",
                "suggestions": [{
                    "part": 150,
                    "name": "PLA Matte Charcoal",
                    "code": "11101",
                    "brand": "Bambu Lab",
                    "type": "PLA Matte",
                    "colour": "Charcoal",
                    "hex": "#1A1A1A",
                    "distance": 2.4,
                    "close": True,
                    "thumbnail": "/media/thumb.png",
                    "thumbnail_part_pk": 150,
                    "reels": [{"code": "8AG3", "location": "Shelf 1", "kind": "spool"}],
                }],
            }
        raise ApiError(503, "upstream down")

    def reader_thumbnail(self, part_pk):
        self.thumb_calls += 1
        if part_pk == 142:
            return "image/png", b"\x89PNGfake"
        raise ApiError(404, "missing")


class FakeCollector:
    def __init__(self):
        self.api = FakeApi()
        self.key_status = "approved"
        self.links = {"P1": FakeLink("connected"), "P2": FakeLink("offline")}
        self.last_inventree_latency_ms = 11
        self._healthy = True
        self.reader_allow_factory_reset = False
        self.reader_allow_deregister = False

    def reader_policy(self):
        return {
            "allow_factory_reset": self.reader_allow_factory_reset,
            "allow_deregister": self.reader_allow_deregister,
        }

    def healthy(self):
        return self._healthy


class ReaderAPITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.registry = ReaderRegistry(os.path.join(self.tmp.name, "readers.sqlite"))
        self.collector = FakeCollector()
        handler = make_handler(self.collector, self.registry)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.registry.close()
        self.tmp.cleanup()

    def _req(self, method, path, data=None, token=None, reader_id=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=body, method=method)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("Authorization", f"Bearer {token}")
        if reader_id:
            req.add_header("X-Reader-Id", reader_id)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                parsed = json.loads(raw) if "application/json" in ctype else raw
                return resp.status, parsed, resp.headers
        except urllib.error.HTTPError as err:
            raw = err.read()
            return err.code, (json.loads(raw) if raw else None), err.headers

    def test_registration_approval_claim_and_revoke(self):
        status, ping, _ = self._req("GET", "/api/v1/ping")
        self.assertEqual(status, 200)
        self.assertTrue(ping["auth_required"])

        # Protected endpoint rejects anonymous call
        status, _, _ = self._req("GET", "/api/v1/health")
        self.assertEqual(status, 401)

        # Register as pending
        status, reg, _ = self._req("POST", "/api/v1/readers/register", {
            "reader_id": "pi-bench-1", "name": "Bench Pi", "app_version": "0.1.0",
        })
        self.assertEqual(status, 201)
        self.assertEqual(reg["status"], "pending")
        code = reg["pairing_code"]
        secret = reg["claim_secret"]

        # Claim while pending
        status, claim_pending, _ = self._req("POST", "/api/v1/readers/claim", {
            "reader_id": "pi-bench-1", "claim_secret": secret,
        })
        self.assertEqual((status, claim_pending["status"]), (200, "pending"))

        # Approve via registry (matches formatted pairing code)
        approved = self.registry.approve(code)
        self.assertEqual(approved["status"], "approved")

        # Claim receives one-time token
        status, claimed, _ = self._req("POST", "/api/v1/readers/claim", {
            "reader_id": "pi-bench-1", "claim_secret": secret,
        })
        self.assertEqual(status, 200)
        token = claimed["token"]
        self.assertTrue(token.startswith("bcr_"))

        # Re-claiming fails
        status, _, _ = self._req("POST", "/api/v1/readers/claim", {
            "reader_id": "pi-bench-1", "claim_secret": secret,
        })
        self.assertEqual(status, 409)

        # Authenticated health works
        status, health, _ = self._req("GET", "/api/v1/health", token=token, reader_id="pi-bench-1")
        self.assertEqual(status, 200)
        self.assertEqual(health["printers_connected"], 1)
        self.assertTrue(health["inventree_reachable"])

        # Revoke immediately blocks token
        self.registry.revoke("pi-bench-1")
        status, _, _ = self._req("GET", "/api/v1/health", token=token, reader_id="pi-bench-1")
        self.assertEqual(status, 401)

    def test_scan_linked_cached_unlinked_and_thumbnails(self):
        row, token = self.registry.create_preissued("Workshop Pi", "pi-workshop")
        rid = row["reader_id"]

        # Linked scan
        status, res, _ = self._req("POST", "/api/v1/scan", {
            "tray_uuid": "aabbccdd",
            "tag_uid": "deadbeef",
            "tag": {"material": "PLA", "sub_brand": "PLA Basic", "color_hex": "#00AE42", "weight_g": 1000},
        }, token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(res["state"], "linked")
        self.assertFalse(res["cached"])
        self.assertEqual(res["reel"]["code"], "M2SX")
        self.assertEqual(res["reel"]["remaining_percent"], 68.0)
        self.assertEqual(res["filament"]["thumbnail_url"], "/api/v1/thumbnails/142")
        self.assertEqual(self.collector.api.calls, 1)

        # Repeated scan hits TTL cache
        status, res2, _ = self._req("POST", "/api/v1/scan", {
            "tray_uuid": "AABBCCDD",
            "tag_uid": "DEADBEEF",
            "tag": {"material": "PLA", "sub_brand": "PLA Basic", "color_hex": "#00AE42", "weight_g": 1000},
        }, token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertTrue(res2["cached"])
        self.assertEqual(self.collector.api.calls, 1)

        # Unlinked UID-only fallback returns suggestions
        status, unlinked, _ = self._req("POST", "/api/v1/scan", {
            "tag_uid": "11223344", "decode_mode": "uid_only",
        }, token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(unlinked["state"], "unlinked")
        self.assertEqual(len(unlinked["suggestions"]), 1)
        self.assertEqual(unlinked["suggestions"][0]["code"], "11101")

        # Thumbnail proxy & ETag cache
        status, img, headers = self._req("GET", "/api/v1/thumbnails/142", token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(img, b"\x89PNGfake")
        self.assertEqual(self.collector.api.thumb_calls, 1)
        etag = headers.get("ETag")
        status, _, _ = self._req("GET", "/api/v1/thumbnails/142", token=token, reader_id=rid,
                                 headers={"If-None-Match": etag})
        self.assertEqual(status, 304)
        self.assertEqual(self.collector.api.thumb_calls, 1)

        # Missing thumbnail -> 404
        status, _, _ = self._req("GET", "/api/v1/thumbnails/999", token=token, reader_id=rid)
        self.assertEqual(status, 404)

    def test_registry_approve_code_guard_rename_and_preissued_hash(self):
        import hashlib

        self.assertFalse(self.registry.has_pending())
        reg = self.registry.register("pi-bench-1", name="Bench Pi", app_version="0.2.0", ip="10.0.0.20")
        self.assertTrue(self.registry.has_pending())
        code = reg["pairing_code"]

        with self.assertRaises(ValueError):
            self.registry.approve("pi-bench-1", expected_code="ZZZ-999")

        approved = self.registry.approve("pi-bench-1", expected_code=code, name="Bench Scanner")
        self.assertEqual(approved["status"], "approved")
        self.assertEqual(approved["name"], "Bench Scanner")
        self.assertFalse(self.registry.has_pending())

        renamed = self.registry.rename("pi-bench-1", "Workshop Bench")
        self.assertEqual(renamed["name"], "Workshop Bench")

        token = "bcr_test_hashed_token_value_123456"
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        with self.assertRaises(ValueError):
            self.registry.create_preissued_with_hash("Bad", "not-a-hash")

        created = self.registry.create_preissued_with_hash("Manual Pi", digest, reader_id="pi-manual-1")
        self.assertEqual(created["status"], "approved")
        self.assertTrue(created["token_claimed"])
        verified = self.registry.verify(token, reader_id="pi-manual-1", ip="10.0.0.21")
        self.assertIsNotNone(verified)
        self.assertEqual(verified["reader_id"], "pi-manual-1")
        self.assertEqual(verified["last_ip"], "10.0.0.21")

        with self.assertRaises(ValueError):
            self.registry.create_preissued_with_hash("Dup", digest, reader_id="pi-manual-1")

    def test_reader_api_notifies_collector_on_register_and_claim(self):
        events = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.collector, self.registry, on_reader_change=lambda: events.append("changed")),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def call(path, data):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(data).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())

            st, reg = call("/api/v1/readers/register", {"reader_id": "pi-notify-1", "name": "Notify"})
            self.assertEqual(st, 201)
            self.assertEqual(len(events), 1)

            # Still pending claim should not wake collector repeatedly
            st, _ = call("/api/v1/readers/claim", {"reader_id": "pi-notify-1", "claim_secret": reg["claim_secret"]})
            self.assertEqual(st, 200)
            self.assertEqual(len(events), 1)

            self.registry.approve("pi-notify-1", expected_code=reg["pairing_code"])
            st, claimed = call("/api/v1/readers/claim", {"reader_id": "pi-notify-1", "claim_secret": reg["claim_secret"]})
            self.assertEqual(st, 200)
            self.assertIn("token", claimed)
            self.assertEqual(len(events), 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_reader_policy_and_self_deregister_gate(self):
        events = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.collector, self.registry, on_reader_change=lambda: events.append("changed")),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def req(method, path, data=None, token=None, reader_id=None):
                body = json.dumps(data).encode() if data is not None else None
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method)
                if body is not None:
                    r.add_header("Content-Type", "application/json")
                if token:
                    r.add_header("Authorization", f"Bearer {token}")
                if reader_id:
                    r.add_header("X-Reader-Id", reader_id)
                try:
                    with urllib.request.urlopen(r, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode())
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode())

            row, token = self.registry.create_preissued("Self-Service Pi", "pi-self-1")
            rid = row["reader_id"]

            # Default policy prohibits both factory reset and deregister
            st, ping = req("GET", "/api/v1/ping")
            self.assertEqual(st, 200)
            self.assertEqual(ping["reader_policy"], {"allow_factory_reset": False, "allow_deregister": False})

            st, health = req("GET", "/api/v1/health", token=token, reader_id=rid)
            self.assertEqual(st, 200)
            self.assertEqual(health["reader_policy"], {"allow_factory_reset": False, "allow_deregister": False})

            # Deregister rejected when gate is closed
            st, err = req("POST", "/api/v1/readers/deregister", {}, token=token, reader_id=rid)
            self.assertEqual((st, err["code"]), (403, "deregister_disabled"))
            self.assertIsNotNone(self.registry.verify(token, reader_id=rid))

            # Unauthenticated deregister rejected even when enabled
            self.collector.reader_allow_factory_reset = True
            self.collector.reader_allow_deregister = True
            st, _ = req("POST", "/api/v1/readers/deregister", {})
            self.assertEqual(st, 401)

            st, health = req("GET", "/api/v1/health", token=token, reader_id=rid)
            self.assertEqual(health["reader_policy"], {"allow_factory_reset": True, "allow_deregister": True})

            # Deregister succeeds when permitted: deletes reader, notifies collector, invalidates token
            st, res = req("POST", "/api/v1/readers/deregister", {}, token=token, reader_id=rid)
            self.assertEqual(st, 200)
            self.assertEqual(res, {"reader_id": rid, "status": "deregistered"})
            self.assertEqual(len(events), 1)
            self.assertIsNone(self.registry.verify(token, reader_id=rid))

            # Same reader_id can cleanly re-register afterwards
            st, reg = req("POST", "/api/v1/readers/register", {"reader_id": rid, "name": "Re-paired"})
            self.assertEqual((st, reg["status"]), (201, "pending"))
        finally:
            server.shutdown()
            server.server_close()

    def test_device_id_captured_on_register_and_header_update(self):
        events = []
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.collector, self.registry, on_reader_change=lambda: events.append("changed")),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def req(method, path, data=None, token=None, reader_id=None, device_id=None):
                body = json.dumps(data).encode() if data is not None else None
                r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=body, method=method)
                if body is not None:
                    r.add_header("Content-Type", "application/json")
                if token:
                    r.add_header("Authorization", f"Bearer {token}")
                if reader_id:
                    r.add_header("X-Reader-Id", reader_id)
                if device_id:
                    r.add_header("X-Device-Id", device_id)
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())

            # Captured on register
            st, reg = req("POST", "/api/v1/readers/register", {
                "reader_id": "pi-dev-1", "name": "Dev Pi", "device_id": "00000000a1b2c3d4",
            })
            self.assertEqual(st, 201)
            by_id = {r["reader_id"]: r for r in self.registry.list_readers()}
            self.assertEqual(by_id["pi-dev-1"]["device_id"], "00000000A1B2C3D4")
            self.assertEqual(len(events), 1)

            # Updated via X-Device-Id header on authenticated health for pre-issued reader
            row, token = self.registry.create_preissued("Old Pi", "pi-old-1")
            st, health = req("GET", "/api/v1/health", token=token, reader_id=row["reader_id"], device_id="00000000feedbeef")
            self.assertEqual(st, 200)
            by_id = {r["reader_id"]: r for r in self.registry.list_readers()}
            self.assertEqual(by_id["pi-old-1"]["device_id"], "00000000FEEDBEEF")
            self.assertEqual(len(events), 2)

            # Repeating the same X-Device-Id does not fire extra heartbeats
            st, _ = req("GET", "/api/v1/health", token=token, reader_id=row["reader_id"], device_id="00000000FEEDBEEF")
            self.assertEqual(st, 200)
            self.assertEqual(len(events), 2)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
