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


if __name__ == "__main__":
    unittest.main()
