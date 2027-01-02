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
        if payload.get("tray_uuid") == "AABBCCDD" or payload.get("code") == "M2SX":
            return {
                "match_state": "code" if payload.get("code") else "linked",
                "thumbnail_part_pk": 142,
                "mismatch": None,
                "reel": {
                    "code": "M2SX",
                    "status": "active",
                    "status_label": "Active",
                    "kind": "spool",
                    "origin": "Opened",
                    "sealed": False,
                    "opened_at": "2026-11-01T10:00:00Z",
                    "registered_at": "2026-11-01T09:55:00Z",
                    "registered_by": "grant",
                    "registered_quantity": "1",
                    "unit": "kg",
                    "location": "Opened / Rack A",
                    "sealed_from": {"pk": 10, "name": "Storage / Sealed"},
                    "stock": {"pk": 55, "part": 142, "quantity": "1", "location": "Opened / Rack A", "location_pk": 12, "in_stock": True, "allocated": False},
                    "reading_mode": "percent",
                    "part": {"pk": 142, "name": "Bambu Lab PLA Basic Green"},
                    "filament": {"brand": "Bambu Lab", "type": "PLA Basic", "colour": "Green", "code": "10501", "hex": "#00AE42"},
                    "latest_reading": {"percent": "68.0", "mode": "percent", "value": "68", "source": "printer", "observed_at": "2026-12-27T12:00:00Z", "recorded_by": "printer", "slot": "X1C › AMS 1 slot 2"},
                    "remaining_thresholds": {"low_percent": 20, "retire_percent": 0},
                    "alert": "none",
                    "shelving": {"needed": False, "role": "slot", "slot_mismatch": False, "home": {"name": "Rack A"}},
                    "printer": {
                        "placement": {"slot": 4, "label": "X1C › AMS 1 slot 2", "seen": True, "source": "rfid", "printer": "X1C"},
                        "tags": [{"namespace": "bambu-uuid", "identifier": "AABBCCDD", "linked_at": "2026-11-01T10:05:00Z", "linked_by": "grant"}],
                        "auto_remaining": {"reel_excluded": False, "part_excluded": False},
                    },
                    "exceptions": [],
                    "retirements": [],
                    "events": [{"action": "opened", "label": "Opened", "at": "2026-11-01T10:00:00Z", "by": "grant", "source": "ui", "reason": ""}],
                    "group": {
                        "head": {"pk": 140, "name": "PLA Basic Green", "IPN": "BBL-PLA-10501", "variants": 2},
                        "open_reels": [{"code": "M2SX", "remaining_percent": 68.0}],
                        "sealed_reels": [{"code": "K7P2", "location": "Storage / Sealed"}],
                        "buckets": [],
                        "variants": [],
                    },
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

    def reader_alerts(self):
        return {
            "needs_shelving": [{"code": "8AG3", "part_name": "PETG HF Orange", "hex": "#FD7E14", "location": "Unloaded", "home_shelf": "Drybox B"}],
            "loaded_low": [{"code": "M2SX", "part_name": "PLA Basic Green", "hex": "#00AE42", "remaining_percent": 14.0, "slot_label": "X1C › AMS 1 slot 2", "seen": True}],
            "unknown_remaining": [{"code": "KT3P", "part_name": "PLA Basic Black", "hex": "#000000", "location": "Opened", "has_telemetry": False}],
            "low_percent": 20,
            "counts": {"needs_shelving": 1, "loaded_low": 1, "unknown_remaining": 1, "total": 3},
            "fetched_at": "2026-12-28T00:30:00Z",
        }

    def reader_locations(self):
        return {
            "opened": [{"pk": 20, "name": "Opened / Workshop"}],
            "sealed": [{"pk": 10, "name": "Storage / Sealed"}],
            "shelves": [{"pk": 12, "name": "Rack A / Shelf 2"}],
        }

    def reader_action(self, subpath, payload):
        self.last_action = (subpath, payload)
        if subpath == "reels/M2SX/retire/" and payload.get("reason") == "bad":
            raise ApiError(409, "conflict")
        return {
            "match_state": "code",
            "created_new": subpath in ("reels/open/", "reels/register/"),
            "reel": {
                "code": "K7P2" if subpath in ("reels/open/", "reels/register/") else "M2SX",
                "status": "retired" if subpath.endswith("/retire/") else "active",
                "kind": "spool",
                "sealed": subpath == "reels/register/",
                "registered_quantity": "1",
                "unit": "kg",
                "location": "Opened / Workshop",
                "part": {"pk": 142, "name": "Bambu Lab PLA Basic Green"},
                "filament": {"brand": "Bambu Lab", "type": "PLA Basic", "colour": "Green", "code": "10501", "hex": "#00AE42"},
                "latest_reading": {"percent": str(payload.get("percent", "50.0")), "source": "dashboard"},
                "stock": {"pk": 555, "part": 142, "quantity": "1", "location": "Opened / Workshop", "location_pk": 20, "in_stock": True, "allocated": False},
                "shelving": {"needed": False},
                "printer": {"tags": [], "placement": None},
                "exceptions": [],
                "events": [],
            },
        }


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

    def test_reel_lookup_by_get_endpoint_and_enriched_fields(self):
        row, token = self.registry.create_preissued("Workshop Pi", "pi-workshop-2")
        rid = row["reader_id"]

        status, res, _ = self._req("GET", "/api/v1/reels/m2sx", token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(res["state"], "linked")
        self.assertEqual(res["reel"]["code"], "M2SX")
        self.assertEqual(res["reel"]["origin"], "Opened")
        self.assertEqual(res["reel"]["sealed_from"]["name"], "Storage / Sealed")
        self.assertEqual(res["reel"]["stock"]["pk"], 55)
        self.assertEqual(len(res["reel"]["tags"]), 1)
        self.assertEqual(res["events"][0]["source"], "ui")
        self.assertEqual(len(res["group"]["open_reels"]), 1)
        self.assertEqual(res["group"]["sealed_reels"][0]["code"], "K7P2")

        # Invalid reel ID fails cleanly
        status, _, _ = self._req("GET", "/api/v1/reels/INVALID", token=token, reader_id=rid)
        self.assertEqual(status, 404)

        # Barcode field alias works via POST /api/v1/scan
        status, res_bc, _ = self._req("POST", "/api/v1/scan", {"barcode": "M2SX", "force_refresh": True}, token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(res_bc["reel"]["code"], "M2SX")
        self.assertFalse(res_bc["cached"])

        # Reel alerts proxy endpoint + caching
        status, alerts, _ = self._req("GET", "/api/v1/alerts", token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertEqual(alerts["counts"]["total"], 3)
        self.assertEqual(alerts["needs_shelving"][0]["code"], "8AG3")
        self.assertEqual(alerts["loaded_low"][0]["code"], "M2SX")
        self.assertEqual(alerts["unknown_remaining"][0]["code"], "KT3P")
        self.assertFalse(alerts["cached"])
        status, alerts2, _ = self._req("GET", "/api/v1/alerts", token=token, reader_id=rid)
        self.assertEqual(status, 200)
        self.assertTrue(alerts2["cached"])

    def test_locations_and_reel_write_actions_evict_cache(self):
        row, token = self.registry.create_preissued("Workshop Pi", "pi-workshop-3")
        rid = row["reader_id"]

        st, locs, _ = self._req("GET", "/api/v1/meta/locations", token=token, reader_id=rid)
        self.assertEqual(st, 200)
        self.assertEqual(locs["opened"][0]["pk"], 20)
        self.assertEqual(locs["shelves"][0]["pk"], 12)

        # Warm alerts cache
        st, alerts_a, _ = self._req("GET", "/api/v1/alerts", token=token, reader_id=rid)
        self.assertFalse(alerts_a["cached"])
        st, alerts_b, _ = self._req("GET", "/api/v1/alerts", token=token, reader_id=rid)
        self.assertTrue(alerts_b["cached"])

        # Remaining update evicts cache
        st, rem, _ = self._req("POST", "/api/v1/reels/M2SX/remaining", {"percent": 42}, token=token, reader_id=rid)
        self.assertEqual(st, 200)
        self.assertEqual(rem["reel"]["remaining_percent"], 42.0)
        st, alerts_c, _ = self._req("GET", "/api/v1/alerts", token=token, reader_id=rid)
        self.assertFalse(alerts_c["cached"])

        # Conflict passes through as 409
        st, _, _ = self._req("POST", "/api/v1/reels/M2SX/retire", {"reason": "bad"}, token=token, reader_id=rid)
        self.assertEqual(st, 409)

        # Mark sealed forwards to reels/<CODE>/mark-sealed/
        st, _, _ = self._req("POST", "/api/v1/reels/M2SX/mark-sealed", {"location": 10, "reason": "Still sealed"}, token=token, reader_id=rid)
        self.assertEqual(st, 200)
        self.assertEqual(self.collector.api.last_action, ("reels/M2SX/mark-sealed/", {"location": 10, "reason": "Still sealed"}))

        # Dismiss unknown remaining forwards to reels/<CODE>/dismiss-unknown/
        st, _, _ = self._req("POST", "/api/v1/reels/M2SX/dismiss-unknown", {}, token=token, reader_id=rid)
        self.assertEqual(st, 200)
        self.assertEqual(self.collector.api.last_action, ("reels/M2SX/dismiss-unknown/", {}))

        # Unretire forwards to reels/<CODE>/unretire/ and restores active status
        st, unret, _ = self._req(
            "POST", "/api/v1/reels/M2SX/unretire",
            {"retirement_id": 7, "reason": "Retired by mistake"},
            token=token, reader_id=rid,
        )
        self.assertEqual(st, 200)
        self.assertEqual(self.collector.api.last_action, ("reels/M2SX/unretire/", {"retirement_id": 7, "reason": "Retired by mistake"}))
        self.assertEqual(unret["reel"]["status"], "active")

        # Retired reel status always compiles to state="retired" even if match_state="code"
        st, ret_ok, _ = self._req("POST", "/api/v1/reels/M2SX/retire", {"reason": "consumed"}, token=token, reader_id=rid)
        self.assertEqual(st, 200)
        self.assertEqual(ret_ok["state"], "retired")
        self.assertEqual(ret_ok["reel"]["status"], "retired")

        # Open & register return 201 + created_new flag
        st, opened, _ = self._req("POST", "/api/v1/reels/open", {"stock_item": 100, "location": 20, "quantity": "1", "expected_quantity": "3"}, token=token, reader_id=rid)
        self.assertEqual(st, 201)
        self.assertTrue(opened["created_new"])
        self.assertEqual(opened["reel"]["code"], "K7P2")
        self.assertEqual(opened["reel"]["stock"]["pk"], 555)

        st, reg, _ = self._req("POST", "/api/v1/reels/register", {"stock_item": 100, "quantity": "1", "expected_quantity": "2"}, token=token, reader_id=rid)
        self.assertEqual(st, 201)
        self.assertTrue(reg["created_new"])
        self.assertTrue(reg["reel"]["sealed"])

    def test_sse_events_push_reel_updates(self):
        from bambu_collector.reader_api import EventHub

        hub = EventHub()
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.collector, self.registry, event_hub=hub),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            row, token = self.registry.create_preissued("SSE Pi", "pi-sse-1")
            rid = row["reader_id"]
            received = []

            def listener():
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/v1/events",
                    headers={"Authorization": f"Bearer {token}", "X-Reader-Id": rid},
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    while True:
                        line = resp.readline().decode("utf-8")
                        if not line:
                            break
                        received.append(line.strip())
                        if line.startswith("data: "):
                            break

            t = threading.Thread(target=listener, daemon=True)
            t.start()
            threading.Event().wait(0.15)
            hub.publish("printer_updated", {"printer": "X1C"})
            t.join(timeout=3.0)
            self.assertTrue(any(line == "event: printer_updated" for line in received), received)
            self.assertTrue(any('"printer": "X1C"' in line for line in received), received)
        finally:
            hub.close()
            server.shutdown()
            server.server_close()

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

    def test_register_and_open_and_link_tag_endpoints(self):
        from bambu_collector.reader_api import EventHub

        recorded = []

        def fake_register_and_link(payload):
            recorded.append(("register", payload))
            return {"created_new": True, "match_state": "code", "reel": {"code": "R1AB", "sealed": False, "stock": {"pk": 90}}}

        def fake_open_and_link(payload):
            recorded.append(("open", payload))
            return {"created_new": True, "match_state": "code", "reel": {"code": "R2CD", "sealed": False, "stock": {"pk": 91}}}

        self.collector.api.reader_register_and_link_tag = fake_register_and_link
        self.collector.api.reader_open_and_link_tag = fake_open_and_link
        hub = EventHub()
        published = []
        orig_pub = hub.publish
        hub.publish = lambda ev, data=None: (published.append((ev, data)), orig_pub(ev, data))

        row, token = self.registry.create_preissued("Tag Pi", "pi-tag-1")
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            make_handler(self.collector, self.registry, event_hub=hub),
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            def post(path, data):
                r = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(data).encode(),
                    method="POST",
                )
                r.add_header("Content-Type", "application/json")
                r.add_header("Authorization", f"Bearer {token}")
                r.add_header("X-Reader-Id", row["reader_id"])
                with urllib.request.urlopen(r, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())

            st, body = post("/api/v1/tags/register-and-link", {
                "stock_item": 90, "expected_quantity": "1", "namespace": "bambu-uuid", "identifier": "AABB",
            })
            self.assertEqual(st, 201)
            self.assertTrue(body["created_new"])
            self.assertEqual(body["reel"]["code"], "R1AB")

            st, body = post("/api/v1/tags/open-and-link", {
                "stock_item": 91, "location": 20, "quantity": "1", "expected_quantity": "2",
                "namespace": "bambu-uuid", "identifier": "CCDD",
            })
            self.assertEqual(st, 201)
            self.assertTrue(body["created_new"])
            self.assertEqual(body["reel"]["code"], "R2CD")

            ev_names = [ev for ev, _ in published]
            self.assertEqual(ev_names, ["reel_updated", "unlinked_tag", "reel_updated", "unlinked_tag"])
            self.assertEqual(recorded[0][0], "register")
            self.assertEqual(recorded[1][0], "open")
        finally:
            server.shutdown()
            server.server_close()

    def test_reel_no_rfid_endpoint_routes_cleanly(self):
        from bambu_collector.reader_api import REEL_ACTION_RE

        m = REEL_ACTION_RE.match("/api/v1/reels/M2SX/no-rfid")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(1), "M2SX")
        self.assertEqual(m.group(2), "no-rfid")

        seen = []
        self.collector.api.reader_action = lambda subpath, payload: (
            seen.append((subpath, payload)) or {"match_state": "code", "reel": {"code": "M2SX", "no_rfid_tag": True}}
        )
        row, token = self.registry.create_preissued("NoRFID Pi", "pi-norfid-1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.collector, self.registry))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/reels/m2sx/no-rfid",
                data=json.dumps({"no_rfid": True, "reason": "skipped_no_rfid_on_print"}).encode(),
                method="POST",
            )
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", f"Bearer {token}")
            req.add_header("X-Reader-Id", row["reader_id"])
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode())
                self.assertTrue(body["reel"]["no_rfid_tag"])
            self.assertEqual(seen, [("reels/M2SX/no-rfid/", {"no_rfid": True, "reason": "skipped_no_rfid_on_print"})])
        finally:
            server.shutdown()
            server.server_close()

    def test_reel_supplier_barcode_endpoint_routes_and_preserves_payload(self):
        from bambu_collector.reader_api import REEL_ACTION_RE

        m = REEL_ACTION_RE.match("/api/v1/reels/M2SX/supplier-barcode")
        self.assertIsNotNone(m)
        self.assertEqual(m.group(2), "supplier-barcode")

        seen = []
        self.collector.api.reader_action = lambda subpath, payload: (
            seen.append((subpath, payload)) or {
                "match_state": "code",
                "reel": {
                    "code": "M2SX",
                    "supplier_part": {"pk": 904, "sku": "10402-REFILL", "barcode_data": "6975337035817", "has_barcode": True},
                },
            }
        )
        row, token = self.registry.create_preissued("UPC Pi", "pi-upc-1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.collector, self.registry))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/reels/m2sx/supplier-barcode",
                data=json.dumps({"barcode": "6975337035817"}).encode(),
                method="POST",
            )
            req.add_header("Content-Type", "application/json")
            req.add_header("Authorization", f"Bearer {token}")
            req.add_header("X-Reader-Id", row["reader_id"])
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.read().decode())
                self.assertTrue(body["reel"]["supplier_part"]["has_barcode"])
                self.assertEqual(body["reel"]["supplier_part"]["barcode_data"], "6975337035817")
            self.assertEqual(seen, [("reels/M2SX/supplier-barcode/", {"barcode": "6975337035817"})])
        finally:
            server.shutdown()
            server.server_close()

    def test_phase2_rfid_deferred_and_mark_label_printed_and_sse(self):
        from bambu_collector.reader_api import EventHub, REEL_ACTION_RE

        self.assertIsNotNone(REEL_ACTION_RE.match("/api/v1/reels/M2SX/rfid-deferred"))

        published = []
        hub = EventHub()
        orig_pub = hub.publish

        def spy_pub(ev_type, data=None):
            published.append((ev_type, dict(data or {})))
            return orig_pub(ev_type, data)

        hub.publish = spy_pub

        seen_actions = []
        self.collector.api.reader_action = lambda subpath, payload: (
            seen_actions.append((subpath, payload)) or {
                "match_state": "code",
                "reel": {
                    "code": "M2SX",
                    "sealed": True,
                    "rfid_deferred": True,
                    "rfid_deferred_at": "2027-01-01T12:00:00Z",
                    "rfid_state": "deferred",
                    "label_printed": True,
                    "label_printed_at": "2027-01-01T11:55:00Z",
                },
            }
        )
        marked_payloads = []
        self.collector.api.reader_mark_label_printed = lambda payload: (
            marked_payloads.append(payload) or {
                "marked": ["M2SX", "K7P2"],
                "not_found": [],
                "label_printed_at": "2027-01-01T12:05:00Z",
            }
        )

        row, token = self.registry.create_preissued("Phase2 Pi", "pi-p2-1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.collector, self.registry, event_hub=hub))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(path, payload):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}{path}",
                    data=json.dumps(payload).encode(),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                req.add_header("Authorization", f"Bearer {token}")
                req.add_header("X-Reader-Id", row["reader_id"])
                with urllib.request.urlopen(req, timeout=5) as resp:
                    return resp.status, json.loads(resp.read().decode())

            st, body = post("/api/v1/reels/m2sx/rfid-deferred", {"deferred": True, "reason": "sealed_box"})
            self.assertEqual(st, 200)
            self.assertTrue(body["reel"]["rfid_deferred"])
            self.assertEqual(body["reel"]["rfid_state"], "deferred")
            self.assertTrue(body["reel"]["label_printed"])
            self.assertEqual(seen_actions, [("reels/M2SX/rfid-deferred/", {"deferred": True, "reason": "sealed_box"})])

            st, body = post("/api/v1/reels/mark-label-printed", {"codes": ["M2SX", "K7P2"]})
            self.assertEqual(st, 200)
            self.assertEqual(body["marked"], ["M2SX", "K7P2"])
            self.assertEqual(marked_payloads, [{"codes": ["M2SX", "K7P2"]}])

            self.assertEqual([ev for ev, _ in published], ["reel_updated", "reel_updated"])
            self.assertEqual(published[1][1]["action"], "mark-label-printed")
        finally:
            server.shutdown()
            server.server_close()

    def test_phase2_supplier_barcode_direct_link_choice_and_409(self):
        from bambu_collector.reader_api import EventHub

        published = []
        hub = EventHub()
        orig_pub = hub.publish

        def spy_pub(ev_type, data=None):
            published.append((ev_type, dict(data or {})))
            return orig_pub(ev_type, data)

        hub.publish = spy_pub

        def fake_link(payload):
            if payload.get("barcode") == "MULTI123":
                return {
                    "ok": False,
                    "needs_supplier_part_choice": True,
                    "part_pk": 142,
                    "supplier_parts": [{"pk": 1, "sku": "S1"}, {"pk": 2, "sku": "S2"}],
                }
            if payload.get("barcode") == "COLLIDE99" and not payload.get("force_reassign"):
                raise ApiError(409, "collision", payload={
                    "detail": "Barcode already assigned",
                    "code": "barcode_collision",
                    "existing_supplier_part": {"pk": 77, "sku": "OLD-SKU"},
                })
            return {"ok": True, "needs_supplier_part_choice": False, "part_pk": 142, "supplier_part": {"pk": 1, "barcode_data": payload["barcode"]}}

        self.collector.api.reader_link_supplier_barcode_direct = fake_link
        row, token = self.registry.create_preissued("SP Pi", "pi-sp-1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.collector, self.registry, event_hub=hub))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def post(payload):
                req = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/v1/supplier-barcodes/link",
                    data=json.dumps(payload).encode(),
                    method="POST",
                )
                req.add_header("Content-Type", "application/json")
                req.add_header("Authorization", f"Bearer {token}")
                req.add_header("X-Reader-Id", row["reader_id"])
                try:
                    with urllib.request.urlopen(req, timeout=5) as resp:
                        return resp.status, json.loads(resp.read().decode())
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode())

            st, body = post({"barcode": "MULTI123", "part_pk": 142})
            self.assertEqual(st, 200)
            self.assertTrue(body["needs_supplier_part_choice"])
            self.assertEqual(len(published), 0)

            st, body = post({"barcode": "COLLIDE99", "part_pk": 142})
            self.assertEqual(st, 409)
            self.assertEqual(body["code"], "barcode_collision")
            self.assertEqual(body["existing_supplier_part"]["pk"], 77)
            self.assertEqual(len(published), 0)

            st, body = post({"barcode": "COLLIDE99", "part_pk": 142, "force_reassign": True})
            self.assertEqual(st, 200)
            self.assertTrue(body["ok"])
            self.assertEqual(len(published), 1)
            self.assertEqual(published[0][1]["action"], "supplier-barcode-link")
        finally:
            server.shutdown()
            server.server_close()

    def test_phase2_location_preview_png_and_etag_304(self):
        calls = []

        def fake_preview(loc_pk, params=None):
            calls.append((loc_pk, dict(params or {})))
            return "image/png", b"\x89PNG\r\n\x1a\nfakeiso", '"hash123456-900x480"'

        self.collector.api.reader_location_preview = fake_preview
        row, token = self.registry.create_preissued("Prev Pi", "pi-prev-1")
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.collector, self.registry))
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/inventory/location-layouts/10/preview.png?width=640&height=320",
                method="GET",
            )
            req.add_header("Authorization", f"Bearer {token}")
            req.add_header("X-Reader-Id", row["reader_id"])
            with urllib.request.urlopen(req, timeout=5) as resp:
                self.assertEqual(resp.status, 200)
                self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                etag = resp.headers.get("ETag")
                self.assertEqual(etag, '"hash123456-900x480"')
                self.assertTrue(resp.read().startswith(b"\x89PNG"))

            req2 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/v1/inventory/location-layouts/10/preview.png?width=640&height=320",
                method="GET",
            )
            req2.add_header("Authorization", f"Bearer {token}")
            req2.add_header("X-Reader-Id", row["reader_id"])
            req2.add_header("If-None-Match", etag)
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req2, timeout=5)
            self.assertEqual(ctx.exception.code, 304)
            self.assertEqual(calls[0], (10, {"width": "640", "height": "320"}))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
