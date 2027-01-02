"""HTTP/1.1 Keep-Alive Reader API hosted by bambu_collector (Proxy / BFF for Pi readers).

Pi readers never talk to InvenTree directly. This server handles reader registration, Bearer
token auth, compact payload compilation, short TTL scan caching, and thumbnail proxying.
"""

from collections import OrderedDict, defaultdict, deque
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
import threading
import time

from . import __version__
from .api import ApiError

log = logging.getLogger("bambu_collector.reader_api")

API_VERSION = 1
SCAN_CACHE_TTL_S = 5.0
SCAN_CACHE_MAX = 128
THUMB_CACHE_MAX_ITEMS = 64
THUMB_CACHE_MAX_BYTES = 8 * 1024 * 1024
MAX_AUTH_BODY = 8 * 1024
MAX_SCAN_BODY = 16 * 1024
REGISTER_RATE_LIMIT = 15
REGISTER_WINDOW_S = 60.0

THUMB_PATH_RE = re.compile(r"^/api/v1/thumbnails/(\d+)$")
LOCATION_PREVIEW_RE = re.compile(r"^/api/v1/inventory/location-layouts/(\d+)/preview\.png$")
RELAY_ACK_RE = re.compile(r"^/api/v1/labels/jobs/([a-zA-Z0-9_-]+)/relay-ack$")
REEL_PATH_RE = re.compile(r"^/api/v1/reels/([A-HJ-NP-Z2-9]{4})$", re.IGNORECASE)
REEL_ACTION_RE = re.compile(r"^/api/v1/reels/([A-HJ-NP-Z2-9]{4})/(remaining|retire|unretire|shelve|open-sealed|mark-sealed|dismiss-unknown|accept-quantity|no-rfid|rfid-deferred|supplier-barcode)$", re.IGNORECASE)
HEX_RE = re.compile(r"^[0-9A-F]{4,64}$")
CODE_RE = re.compile(r"^[A-HJ-NP-Z2-9]{4}$")


def _utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clean_hex(value, max_len=64):
    text = str(value or "").strip().upper()
    if not text or not HEX_RE.match(text) or set(text) == {"0"}:
        return ""
    return text[:max_len]


def _clean_color(value):
    text = str(value or "").strip().lstrip("#").upper()
    if len(text) in (6, 8) and re.match(r"^[0-9A-F]+$", text) and text != "00000000":
        return f"#{text}"
    return ""


def _clean_colors(raw_colors, primary=""):
    out = []
    for item in (raw_colors if isinstance(raw_colors, list) else []):
        cleaned = _clean_color(item)
        if cleaned and cleaned not in out:
            out.append(cleaned)
            if len(out) >= 8:
                break
    if not out and primary:
        cleaned = _clean_color(primary)
        if cleaned:
            out.append(cleaned)
    return out


class ScanCache:
    def __init__(self, ttl=SCAN_CACHE_TTL_S, max_items=SCAN_CACHE_MAX):
        self.ttl = ttl
        self.max_items = max_items
        self.lock = threading.Lock()
        self.entries = OrderedDict()

    def get(self, key):
        now = time.monotonic()
        with self.lock:
            item = self.entries.get(key)
            if item is None:
                return None
            expires_at, payload = item
            if now >= expires_at:
                del self.entries[key]
                return None
            self.entries.move_to_end(key)
            return payload

    def set(self, key, payload):
        expires_at = time.monotonic() + self.ttl
        with self.lock:
            self.entries[key] = (expires_at, payload)
            self.entries.move_to_end(key)
            while len(self.entries) > self.max_items:
                self.entries.popitem(last=False)

    def clear(self):
        with self.lock:
            self.entries.clear()


class ThumbnailCache:
    def __init__(self, max_items=THUMB_CACHE_MAX_ITEMS, max_bytes=THUMB_CACHE_MAX_BYTES):
        self.max_items = max_items
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.entries = OrderedDict()
        self.total_bytes = 0

    def get(self, part_pk):
        with self.lock:
            entry = self.entries.get(part_pk)
            if entry is not None:
                self.entries.move_to_end(part_pk)
            return entry

    def set(self, part_pk, content_type, data):
        size = len(data)
        if size > self.max_bytes:
            return
        etag = f'"{hashlib.sha256(data).hexdigest()[:24]}"'
        with self.lock:
            old = self.entries.pop(part_pk, None)
            if old is not None:
                self.total_bytes -= len(old[1])
            while self.entries and (len(self.entries) >= self.max_items or self.total_bytes + size > self.max_bytes):
                _, (_, old_data, _) = self.entries.popitem(last=False)
                self.total_bytes -= len(old_data)
            self.entries[part_pk] = (content_type, data, etag)
            self.total_bytes += size
        return etag


class RateLimiter:
    def __init__(self, limit=REGISTER_RATE_LIMIT, window=REGISTER_WINDOW_S):
        self.limit = limit
        self.window = window
        self.lock = threading.Lock()
        self.hits = defaultdict(deque)

    def allow(self, ip):
        now = time.monotonic()
        with self.lock:
            bucket = self.hits[ip]
            while bucket and now - bucket[0] > self.window:
                bucket.popleft()
            if len(bucket) >= self.limit:
                return False
            bucket.append(now)
            return True


def normalize_scan_request(data):
    if not isinstance(data, dict):
        raise ValueError("Request body must be a JSON object.")
    tray_uuid = _clean_hex(data.get("tray_uuid"), 64)
    tag_uid = _clean_hex(data.get("tag_uid"), 32)
    raw_code = str(data.get("code") or data.get("barcode") or "").strip().upper()
    code = raw_code if CODE_RE.match(raw_code) else ""
    if raw_code and not code:
        raise ValueError("code must be a 4-character reel ID.")
    if not tray_uuid and not tag_uid and not code:
        raise ValueError("Provide at least one of tray_uuid, tag_uid, or code.")

    tag_in = data.get("tag") if isinstance(data.get("tag"), dict) else {}
    color_hex = _clean_color(tag_in.get("color_hex") or tag_in.get("color"))
    colors = _clean_colors(tag_in.get("colors"), color_hex)
    if not color_hex and colors:
        color_hex = colors[0]

    def _opt_num(key):
        val = tag_in.get(key)
        return val if isinstance(val, (int, float)) and not isinstance(val, bool) else None

    tag_out = {
        "namespace": "bambu-uuid" if tray_uuid else ("bambu-tag" if tag_uid else ""),
        "identifier": tray_uuid or tag_uid,
        "tag_uid": tag_uid,
        "tray_uuid": tray_uuid,
        "decode_mode": str(data.get("decode_mode") or ("full" if tray_uuid else "uid_only"))[:20],
        "material": str(tag_in.get("material") or "")[:40],
        "sub_brand": str(tag_in.get("sub_brand") or "")[:80],
        "color_hex": color_hex,
        "colors": colors,
        "weight_g": _opt_num("weight_g"),
        "diameter_mm": _opt_num("diameter_mm"),
        "nozzle_min_c": _opt_num("nozzle_min_c"),
        "nozzle_max_c": _opt_num("nozzle_max_c"),
        "bed_temp_c": _opt_num("bed_temp_c"),
        "tray_info_idx": str(tag_in.get("tray_info_idx") or "")[:32],
    }
    upstream = {
        "tray_uuid": tray_uuid,
        "tag_uid": tag_uid,
        "code": code,
        "material": tag_out["material"],
        "sub_brand": tag_out["sub_brand"],
        "colors": [c.lstrip("#") for c in colors],
    }
    cache_key = (tray_uuid, tag_uid, code, tag_out["material"], tag_out["sub_brand"], tuple(colors))
    return upstream, tag_out, cache_key


def _compile_scan_response(upstream_data, tag_out, *, cached=False):
    match_state = upstream_data.get("match_state") or "unlinked"
    state_map = {
        "linked": "linked",
        "code": "linked",
        "retired": "retired",
        "voided": "retired",
        "retired_tag": "retired",
        "voided_tag": "retired",
        "unlinked": "unlinked",
        "not_found": "not_found",
    }
    state = state_map.get(match_state, match_state)
    reel_raw = upstream_data.get("reel")
    if isinstance(reel_raw, dict) and str(reel_raw.get("status") or "").lower() in ("retired", "voided"):
        state = "retired"
    reel_out = None
    filament_out = None
    events_out = []
    retirements_out = []
    group_out = None

    if isinstance(reel_raw, dict):
        reading = reel_raw.get("latest_reading") or {}
        printer_info = reel_raw.get("printer") or {}
        placement = printer_info.get("placement")
        auto_rem = printer_info.get("auto_remaining") or {}
        shelving = reel_raw.get("shelving") or {}
        thresholds = reel_raw.get("remaining_thresholds") or {}
        stock = reel_raw.get("stock")
        sealed_from = reel_raw.get("sealed_from")
        raw_percent = reading.get("percent")
        try:
            remaining_pct = float(raw_percent) if raw_percent is not None else None
        except (TypeError, ValueError):
            remaining_pct = None
        mark_sealed_warn = reel_raw.get("mark_sealed_warning") if isinstance(reel_raw.get("mark_sealed_warning"), dict) else None
        reel_out = {
            "code": reel_raw.get("code"),
            "status": reel_raw.get("status"),
            "status_label": reel_raw.get("status_label"),
            "kind": reel_raw.get("kind"),
            "origin": reel_raw.get("origin") or "",
            "sealed": bool(reel_raw.get("sealed")),
            "opened_at": reel_raw.get("opened_at"),
            "registered_at": reel_raw.get("registered_at"),
            "registered_by": reel_raw.get("registered_by") or "",
            "registered_quantity": reel_raw.get("registered_quantity"),
            "unit": reel_raw.get("unit") or "",
            "location": reel_raw.get("location") or "",
            "sealed_from": {
                "pk": sealed_from.get("pk"),
                "name": sealed_from.get("name") or "",
            } if isinstance(sealed_from, dict) else None,
            "mark_sealed_warning": {
                "warn": bool(mark_sealed_warn.get("warn")),
                "reasons": [str(r) for r in (mark_sealed_warn.get("reasons") or [])],
            } if mark_sealed_warn is not None else {"warn": False, "reasons": []},
            "has_telemetry": bool(reel_raw.get("has_telemetry")),
            "unknown_remaining_alert": reel_raw.get("unknown_remaining_alert") or "none",
            "rfid_uuid": reel_raw.get("rfid_uuid"),
            "no_rfid_tag": bool(reel_raw.get("no_rfid_tag")),
            "no_rfid_tag_at": reel_raw.get("no_rfid_tag_at"),
            "rfid_deferred": bool(reel_raw.get("rfid_deferred")),
            "rfid_deferred_at": reel_raw.get("rfid_deferred_at"),
            "rfid_state": reel_raw.get("rfid_state") or (
                "linked" if reel_raw.get("rfid_uuid") else (
                    "no_tag" if reel_raw.get("no_rfid_tag") else (
                        "deferred" if reel_raw.get("rfid_deferred") else "missing"
                    )
                )
            ),
            "label_printed": bool(reel_raw.get("label_printed")),
            "label_printed_at": reel_raw.get("label_printed_at"),
            "supplier_part": {
                "pk": reel_raw["supplier_part"].get("pk"),
                "sku": reel_raw["supplier_part"].get("sku") or "",
                "barcode_data": reel_raw["supplier_part"].get("barcode_data") or "",
                "has_barcode": bool(reel_raw["supplier_part"].get("has_barcode")),
            } if isinstance(reel_raw.get("supplier_part"), dict) else None,
            "stock": {
                "pk": stock.get("pk"),
                "part": stock.get("part"),
                "quantity": stock.get("quantity"),
                "location": stock.get("location") or "",
                "location_pk": stock.get("location_pk"),
                "in_stock": bool(stock.get("in_stock")),
                "allocated": bool(stock.get("allocated")),
            } if isinstance(stock, dict) else None,
            "reading_mode": reel_raw.get("reading_mode") or "",
            "remaining_percent": remaining_pct,
            "remaining_source": reading.get("source") or "",
            "remaining_mode": reading.get("mode") or "",
            "remaining_value": reading.get("value"),
            "remaining_at": reading.get("observed_at") or reading.get("recorded_at"),
            "remaining_recorded_at": reading.get("recorded_at"),
            "remaining_recorded_by": reading.get("recorded_by") or "",
            "remaining_slot": reading.get("slot") or "",
            "low_percent": thresholds.get("low_percent", 20),
            "retire_percent": thresholds.get("retire_percent", 0),
            "alert": reel_raw.get("alert") or "none",
            "auto_remaining": {
                "reel_excluded": bool(auto_rem.get("reel_excluded")),
                "part_excluded": bool(auto_rem.get("part_excluded")),
            },
            "shelving_needed": bool(shelving.get("needed")),
            "shelving_role": shelving.get("role") or "",
            "unloaded_since": shelving.get("unloaded_since"),
            "slot_mismatch": bool(shelving.get("slot_mismatch")),
            "home_shelf": (shelving.get("home") or {}).get("name") if shelving.get("home") else None,
            "placement": {
                "slot": placement.get("slot"),
                "slot_label": placement.get("label"),
                "seen": bool(placement.get("seen")),
                "source": placement.get("source"),
                "printer": placement.get("printer"),
                "since": placement.get("since"),
                "observed_at": placement.get("observed_at"),
            } if isinstance(placement, dict) else None,
            "tags": [
                {
                    "namespace": t.get("namespace") or "",
                    "identifier": t.get("identifier") or "",
                    "linked_at": t.get("linked_at"),
                    "linked_by": t.get("linked_by") or "",
                }
                for t in (printer_info.get("tags") or [])
                if isinstance(t, dict)
            ],
            "exceptions": [
                {
                    "code": exc.get("code"),
                    "label": exc.get("label"),
                    "recorded": exc.get("recorded"),
                    "live": exc.get("live"),
                }
                for exc in (reel_raw.get("exceptions") or [])
            ],
            "mismatch": upstream_data.get("mismatch"),
        }

        fil = reel_raw.get("filament") or {}
        part = reel_raw.get("part") or {}
        thumb_pk = upstream_data.get("thumbnail_part_pk") or (part.get("pk") if reel_raw.get("thumbnail") else None)
        brand = fil.get("brand") or ""
        ftype = fil.get("type") or ""
        colour = fil.get("colour") or ""
        title_parts = [p for p in (brand, ftype, colour) if p]
        filament_out = {
            "part_pk": part.get("pk"),
            "part_name": part.get("name") or "",
            "title": " - ".join(title_parts) if title_parts else (part.get("name") or ""),
            "brand": brand,
            "type": ftype,
            "colour": colour,
            "code": fil.get("code") or "",
            "hex": fil.get("hex") or reel_raw.get("hex") or "",
            "thumbnail_url": f"/api/v1/thumbnails/{int(thumb_pk)}" if thumb_pk else None,
        }
        retirements_out = [
            {
                "id": rec.get("id"),
                "reason": rec.get("reason") or "",
                "reason_label": rec.get("reason_label") or "",
                "note": rec.get("note") or "",
                "quantity": rec.get("quantity"),
                "unit": rec.get("unit") or "",
                "kind": rec.get("kind") or "",
                "location": rec.get("location") or "",
                "retired_at": rec.get("retired_at"),
                "retired_by": rec.get("retired_by") or "",
                "source": rec.get("source") or "",
                "counts_as_usage": bool(rec.get("counts_as_usage")),
                "stock_exists": bool(rec.get("stock_exists", True)),
                "reversal": rec.get("reversal"),
            }
            for rec in (reel_raw.get("retirements") or [])[:20]
            if isinstance(rec, dict)
        ]
        events_out = [
            {
                "action": ev.get("action"),
                "label": ev.get("label"),
                "at": ev.get("at"),
                "by": ev.get("by") or "",
                "source": ev.get("source") or "",
                "reason": ev.get("reason") or "",
            }
            for ev in (reel_raw.get("events") or [])[:50]
        ]
        if isinstance(reel_raw.get("group"), dict):
            group_out = reel_raw["group"]

    suggestions_out = []
    for item in (upstream_data.get("suggestions") or [])[:3]:
        if not isinstance(item, dict):
            continue
        thumb_pk = item.get("thumbnail_part_pk") or (item.get("part") if item.get("thumbnail") else None)
        suggestions_out.append({
            "part_pk": item.get("part"),
            "name": item.get("name") or "",
            "code": item.get("code") or "",
            "brand": item.get("brand") or "",
            "type": item.get("type") or "",
            "colour": item.get("colour") or "",
            "hex": item.get("hex") or "",
            "distance": item.get("distance"),
            "close": bool(item.get("close")),
            "thumbnail_url": f"/api/v1/thumbnails/{int(thumb_pk)}" if thumb_pk else None,
            "reels": [
                {"code": r.get("code"), "location": r.get("location") or "", "kind": r.get("kind") or ""}
                for r in (item.get("reels") or [])[:4]
            ],
        })

    return {
        "api_version": API_VERSION,
        "state": state,
        "fetched_at": _utc_now(),
        "cached": cached,
        "reel": reel_out,
        "filament": filament_out,
        "tag": tag_out,
        "suggestions": suggestions_out,
        "retirements": retirements_out,
        "events": events_out,
        "group": group_out,
    }


def _reader_policy(collector):
    getter = getattr(collector, "reader_policy", None)
    if callable(getter):
        raw = getter()
        if isinstance(raw, dict):
            return {
                "allow_factory_reset": bool(raw.get("allow_factory_reset", False)),
                "allow_deregister": bool(raw.get("allow_deregister", False)),
            }
    return {
        "allow_factory_reset": bool(getattr(collector, "reader_allow_factory_reset", False)),
        "allow_deregister": bool(getattr(collector, "reader_allow_deregister", False)),
    }


class EventHub:
    """Thread-safe SSE broadcast hub using a monotonic ring buffer (no leaked per-client queues)."""

    def __init__(self, max_events=64):
        self._cond = threading.Condition()
        self._events = deque(maxlen=max_events)
        self._seq = 0
        self._closed = False

    def current_seq(self):
        with self._cond:
            return self._seq

    def publish(self, event_type, data=None):
        with self._cond:
            if self._closed:
                return 0
            self._seq += 1
            entry = (self._seq, str(event_type), dict(data or {}), _utc_now())
            self._events.append(entry)
            self._cond.notify_all()
            return self._seq

    def wait_since(self, last_seq, timeout=15.0):
        deadline = time.monotonic() + max(0.1, float(timeout))
        with self._cond:
            while not self._closed and self._seq <= last_seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return [], self._seq, self._closed
                self._cond.wait(timeout=remaining)
            items = [e for e in self._events if e[0] > last_seq]
            return items, self._seq, self._closed

    def close(self):
        with self._cond:
            self._closed = True
            self._cond.notify_all()


def make_handler(collector, registry, *, scan_cache=None, thumb_cache=None, rate_limiter=None, on_reader_change=None, event_hub=None):
    scan_cache = scan_cache or ScanCache()
    alerts_cache = ScanCache(ttl=10.0, max_items=4)
    thumb_cache = thumb_cache or ThumbnailCache()
    rate_limiter = rate_limiter or RateLimiter()
    event_hub = event_hub or getattr(collector, "event_hub", None) or EventHub()
    if on_reader_change is None:
        on_reader_change = getattr(collector, "request_heartbeat", None)

    def _notify_reader_change():
        if on_reader_change is not None:
            try:
                on_reader_change()
            except Exception:
                log.exception("Failed to trigger collector heartbeat after reader update")

    class ReaderAPIHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _client_ip(self):
            forwarded = self.headers.get("X-Forwarded-For", "").split(",")[0].strip()
            return forwarded or (self.client_address[0] if self.client_address else "")

        def _send_json(self, status, payload, extra_headers=None):
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self, max_bytes):
            raw_len = self.headers.get("Content-Length")
            try:
                length = int(raw_len) if raw_len is not None else 0
            except ValueError:
                return None, (400, {"error": "Invalid Content-Length.", "code": "bad_request"})
            if length < 0 or length > max_bytes:
                return None, (413, {"error": "Request body too large.", "code": "payload_too_large"})
            raw = self.rfile.read(length) if length else b"{}"
            try:
                return json.loads(raw.decode("utf-8")), None
            except (UnicodeDecodeError, json.JSONDecodeError):
                return None, (400, {"error": "Body must be valid JSON.", "code": "invalid_json"})

        def _require_auth(self):
            header = self.headers.get("Authorization", "")
            scheme, _, token = header.partition(" ")
            if scheme.lower() != "bearer" or not token.strip():
                self._send_json(401, {"error": "Bearer API token required.", "code": "auth_required"})
                return None
            reader_id = self.headers.get("X-Reader-Id")
            reader = registry.verify(token.strip(), reader_id=reader_id, ip=self._client_ip())
            if reader is None:
                self._send_json(401, {"error": "Invalid or revoked API token.", "code": "unauthorized"})
                return None
            header_dev_id = self.headers.get("X-Device-Id", "")
            if header_dev_id and registry.update_device_id(reader["reader_id"], header_dev_id):
                reader["device_id"] = header_dev_id.strip().upper()
                _notify_reader_change()
            return reader

        def _path(self):
            return self.path.split("?", 1)[0].rstrip("/") or "/"

        def _query(self):
            from urllib.parse import parse_qs

            if "?" not in self.path:
                return {}
            return parse_qs(self.path.split("?", 1)[1])

        def _handle_lookup(self, upstream_req, tag_out, cache_key, *, skip_cache=False):
            if collector.key_status != "approved":
                self._send_json(503, {
                    "error": "Collector key is not approved in InvenTree yet.",
                    "code": "collector_not_approved",
                })
                return
            if not skip_cache:
                hit = scan_cache.get(cache_key)
                if hit is not None:
                    self._send_json(200, {**hit, "cached": True})
                    return
            started = time.monotonic()
            try:
                upstream_data = collector.api.reader_lookup(upstream_req)
            except ApiError as error:
                status = 503 if error.status in (0, 502, 503, 504) else 502
                self._send_json(status, {"error": str(error), "code": "upstream_error"})
                return
            collector.last_inventree_latency_ms = int((time.monotonic() - started) * 1000)
            compiled = _compile_scan_response(upstream_data or {}, tag_out, cached=False)
            scan_cache.set(cache_key, compiled)
            self._send_json(200, compiled)

        def do_GET(self):
            path = self._path()
            if path == "/api/v1/ping":
                self._send_json(200, {
                    "api_version": API_VERSION,
                    "service": "bambu-collector-reader-api",
                    "collector_version": __version__,
                    "auth_required": True,
                    "reader_policy": _reader_policy(collector),
                    "timestamp": _utc_now(),
                })
                return

            if path == "/api/v1/health":
                reader = self._require_auth()
                if reader is None:
                    return
                printers_connected = sum(
                    1 for link in list(collector.links.values()) if getattr(link, "status", "") == "connected"
                )
                self._send_json(200, {
                    "api_version": API_VERSION,
                    "collector_version": __version__,
                    "key_status": collector.key_status,
                    "inventree_reachable": bool(collector.healthy()),
                    "inventree_latency_ms": getattr(collector, "last_inventree_latency_ms", None),
                    "auth_required": True,
                    "reader": {"reader_id": reader["reader_id"], "name": reader["name"]},
                    "reader_policy": _reader_policy(collector),
                    "printers_connected": printers_connected,
                    "timestamp": _utc_now(),
                })
                return

            if path == "/api/v1/events":
                reader = self._require_auth()
                if reader is None:
                    return
                try:
                    last_seq = int(self.headers.get("Last-Event-ID") or 0)
                except ValueError:
                    last_seq = 0
                if last_seq <= 0:
                    last_seq = event_hub.current_seq()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "keep-alive")
                self.send_header("X-Accel-Buffering", "no")
                self.end_headers()
                try:
                    self.wfile.write(f": connected seq={last_seq}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    while True:
                        items, seq, closed = event_hub.wait_since(last_seq, timeout=15.0)
                        if closed:
                            break
                        if not items:
                            self.wfile.write(b": keepalive\n\n")
                            self.wfile.flush()
                            last_seq = max(last_seq, seq)
                            continue
                        for ev_seq, ev_type, ev_data, ev_at in items:
                            payload = json.dumps({**ev_data, "type": ev_type, "changed_at": ev_at})
                            chunk = f"id: {ev_seq}\nevent: {ev_type}\ndata: {payload}\n\n"
                            self.wfile.write(chunk.encode("utf-8"))
                            last_seq = ev_seq
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, OSError):
                    return
                return

            if path == "/api/v1/meta/locations":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_locations() or {}
                except ApiError as error:
                    status = 503 if error.status in (0, 502, 503, 504) else 502
                    self._send_json(status, {"error": str(error), "code": "upstream_error"})
                    return
                self._send_json(200, {
                    "opened": list(data.get("opened") or []),
                    "sealed": list(data.get("sealed") or []),
                    "shelves": list(data.get("shelves") or []),
                })
                return

            if path == "/api/v1/tags/unlinked":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_unlinked_tags() or {}
                except ApiError as error:
                    status = 503 if error.status in (0, 502, 503, 504) else 502
                    self._send_json(status, {"error": str(error), "code": "upstream_error"})
                    return
                tags = list(data.get("tags") or [])
                self._send_json(200, {"tags": tags, "count": len(tags), "fetched_at": data.get("fetched_at") or _utc_now()})
                return

            if path == "/api/v1/labels/bundle":
                reader = self._require_auth()
                if reader is None:
                    return
                label_store = getattr(collector, "label_store", None)
                if label_store is None:
                    self._send_json(503, {"error": "Label store unavailable.", "code": "labels_unavailable"})
                    return
                bundle = label_store.get_bundle()
                ver = str(bundle.get("layout_version") or "")
                etag = f'"{ver}"'
                if ver and self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                body = json.dumps(bundle).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            if path == "/api/v1/labels/jobs":
                reader = self._require_auth()
                if reader is None:
                    return
                label_store = getattr(collector, "label_store", None)
                jobs = label_store.list_jobs() if label_store else []
                self._send_json(200, {"jobs": jobs, "count": len(jobs)})
                return

            if path == "/api/v1/reels/unlinked-rfid":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                qs = self._query()
                params = {k: v[0] for k, v in qs.items() if v and v[0]}
                try:
                    data = collector.api.reader_unlinked_rfid_reels(params) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "upstream_error"})
                    return
                self._send_json(200, data)
                return

            if path == "/api/v1/inventory/locations":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                qs = self._query()
                params = {k: v[0] for k, v in qs.items() if v and v[0]}
                try:
                    data = (
                        collector.api.reader_inventory_locations(params)
                        if params
                        else collector.api.reader_inventory_locations()
                    ) or {}
                except ApiError as error:
                    status = 503 if error.status in (0, 502, 503, 504) else 502
                    self._send_json(status, error.payload or {"error": str(error), "code": "upstream_error"})
                    return
                self._send_json(200, data)
                return

            preview_match = LOCATION_PREVIEW_RE.match(path)
            if preview_match:
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                loc_pk = int(preview_match.group(1))
                qs = self._query()
                params = {k: v[0] for k, v in qs.items() if v and v[0]}
                try:
                    ctype, data, etag = collector.api.reader_location_preview(loc_pk, params)
                except ApiError as error:
                    status = 404 if error.status == 404 else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, {"error": str(error), "code": "preview_unavailable"})
                    return
                etag = etag or f'"{hashlib.sha256(data).hexdigest()[:24]}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "private, max-age=60")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, max-age=60")
                self.end_headers()
                self.wfile.write(data)
                return

            if path == "/api/v1/inventory/items":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                qs = self._query()
                params = {k: v[0] for k, v in qs.items() if v and v[0]}
                try:
                    data = collector.api.reader_inventory_items(params) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "upstream_error"})
                    return
                self._send_json(200, data)
                return

            if path == "/api/v1/alerts":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {
                        "error": "Collector key is not approved in InvenTree yet.",
                        "code": "collector_not_approved",
                    })
                    return
                qs = self._query()
                skip_cache = qs.get("force_refresh", [""])[0].lower() in ("1", "true", "yes")
                if not skip_cache:
                    hit = alerts_cache.get("alerts")
                    if hit is not None:
                        self._send_json(200, {**hit, "cached": True})
                        return
                try:
                    data = collector.api.reader_alerts() or {}
                except ApiError as error:
                    status = 503 if error.status in (0, 502, 503, 504) else 502
                    self._send_json(status, {"error": str(error), "code": "upstream_error"})
                    return
                compiled = {
                    "api_version": API_VERSION,
                    "needs_review": list(data.get("needs_review") or []),
                    "needs_shelving": list(data.get("needs_shelving") or []),
                    "loaded_low": list(data.get("loaded_low") or []),
                    "unknown_remaining": list(data.get("unknown_remaining") or []),
                    "unlinked_tags": list(data.get("unlinked_tags") or []),
                    "low_percent": data.get("low_percent", 20),
                    "counts": data.get("counts") or {
                        "needs_review": len(data.get("needs_review") or []),
                        "needs_shelving": len(data.get("needs_shelving") or []),
                        "loaded_low": len(data.get("loaded_low") or []),
                        "unknown_remaining": len(data.get("unknown_remaining") or []),
                        "unlinked_tags": len(data.get("unlinked_tags") or []),
                        "total": (
                            len(data.get("needs_review") or [])
                            + len(data.get("needs_shelving") or [])
                            + len(data.get("loaded_low") or [])
                            + len(data.get("unknown_remaining") or [])
                            + len(data.get("unlinked_tags") or [])
                        ),
                    },
                    "fetched_at": data.get("fetched_at") or _utc_now(),
                    "cached": False,
                }
                alerts_cache.set("alerts", compiled)
                self._send_json(200, compiled)
                return

            reel_match = REEL_PATH_RE.match(path)
            if reel_match:
                reader = self._require_auth()
                if reader is None:
                    return
                code = reel_match.group(1).upper()
                try:
                    upstream_req, tag_out, cache_key = normalize_scan_request({"code": code})
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "invalid_code"})
                    return
                qs = self._query()
                skip_cache = qs.get("force_refresh", [""])[0].lower() in ("1", "true", "yes")
                self._handle_lookup(upstream_req, tag_out, cache_key, skip_cache=skip_cache)
                return

            thumb_match = THUMB_PATH_RE.match(path)
            if thumb_match:
                reader = self._require_auth()
                if reader is None:
                    return
                part_pk = int(thumb_match.group(1))
                cached = thumb_cache.get(part_pk)
                if cached is not None:
                    ctype, data, etag = cached
                else:
                    try:
                        ctype, data = collector.api.reader_thumbnail(part_pk)
                    except ApiError as error:
                        status = 404 if error.status == 404 else 502
                        self._send_json(status, {"error": str(error), "code": "thumbnail_unavailable"})
                        return
                    etag = thumb_cache.set(part_pk, ctype, data) or f'"{hashlib.sha256(data).hexdigest()[:24]}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "private, max-age=3600")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, max-age=3600")
                self.end_headers()
                self.wfile.write(data)
                return

            self._send_json(404, {"error": "Endpoint not found.", "code": "not_found"})

        def _handle_reel_write(self, subpath, payload, *, default_status=200, origin_reader_id=""):
            if collector.key_status != "approved":
                self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                return
            try:
                upstream_data = collector.api.reader_action(subpath, payload) or {}
            except ApiError as error:
                if error.status in (400, 404, 409):
                    self._send_json(error.status, {"error": str(error), "code": "action_error"})
                else:
                    status = 503 if error.status in (0, 502, 503, 504) else 502
                    self._send_json(status, {"error": str(error), "code": "upstream_error"})
                return
            # Evict stale read caches immediately after any reel mutation.
            scan_cache.clear()
            alerts_cache.clear()
            compiled = _compile_scan_response(upstream_data, {"decode_mode": "code"}, cached=False)
            if upstream_data.get("created_new"):
                compiled["created_new"] = True
            reel_code = (compiled.get("reel") or {}).get("code") or ""
            event_hub.publish("reel_updated", {
                "code": reel_code,
                "action": subpath.strip("/"),
                "origin_reader_id": origin_reader_id,
            })
            self._send_json(default_status, compiled)

        def do_POST(self):
            path = self._path()
            if path == "/api/v1/readers/register":
                ip = self._client_ip()
                if not rate_limiter.allow(ip):
                    self._send_json(429, {"error": "Too many registration requests.", "code": "rate_limited"})
                    return
                body, err = self._read_json(MAX_AUTH_BODY)
                if err:
                    self._send_json(*err)
                    return
                try:
                    result = registry.register(
                        body.get("reader_id"),
                        name=body.get("name", ""),
                        app_version=body.get("app_version", ""),
                        ip=ip,
                        device_id=body.get("device_id") or self.headers.get("X-Device-Id", ""),
                    )
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "invalid_request"})
                    return
                if result["status"] == "revoked":
                    self._send_json(403, {"error": "Reader has been revoked.", "code": "revoked"})
                    return
                if result["status"] == "pending":
                    _notify_reader_change()
                status = 200 if result["status"] == "approved" else 201
                self._send_json(status, result)
                return

            if path == "/api/v1/readers/claim":
                body, err = self._read_json(MAX_AUTH_BODY)
                if err:
                    self._send_json(*err)
                    return
                try:
                    status, result = registry.claim(
                        body.get("reader_id"), body.get("claim_secret"), ip=self._client_ip(),
                    )
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "invalid_request"})
                    return
                if status == 200 and result.get("token"):
                    _notify_reader_change()
                self._send_json(status, result)
                return

            if path == "/api/v1/readers/deregister":
                reader = self._require_auth()
                if reader is None:
                    return
                policy = _reader_policy(collector)
                if not policy["allow_deregister"]:
                    self._send_json(403, {
                        "error": "Reader deregistration is disabled by collector policy.",
                        "code": "deregister_disabled",
                    })
                    return
                rid = reader["reader_id"]
                registry.delete(rid)
                log.info("Reader %s (%s) deregistered itself from %s", rid, reader["name"], self._client_ip())
                _notify_reader_change()
                self._send_json(200, {"reader_id": rid, "status": "deregistered"})
                return

            if path in ("/api/v1/tags/link", "/api/v1/tags/register-and-link", "/api/v1/tags/open-and-link"):
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    if path == "/api/v1/tags/register-and-link":
                        upstream_data = collector.api.reader_register_and_link_tag(body) or {}
                        action_label = "tags/register-and-link"
                        status_code = 201
                    elif path == "/api/v1/tags/open-and-link":
                        upstream_data = collector.api.reader_open_and_link_tag(body) or {}
                        action_label = "tags/open-and-link"
                        status_code = 201
                    else:
                        upstream_data = collector.api.reader_link_tag(body) or {}
                        action_label = "tags/link"
                        status_code = 200
                except ApiError as error:
                    if error.status in (400, 404, 409):
                        self._send_json(error.status, {"error": str(error), "code": "action_error"})
                    else:
                        status = 503 if error.status in (0, 502, 503, 504) else 502
                        self._send_json(status, {"error": str(error), "code": "upstream_error"})
                    return
                scan_cache.clear()
                alerts_cache.clear()
                compiled = _compile_scan_response(upstream_data, {"decode_mode": "code"}, cached=False)
                if upstream_data.get("created_new"):
                    compiled["created_new"] = True
                reel_code = (compiled.get("reel") or {}).get("code") or ""
                event_hub.publish("reel_updated", {"code": reel_code, "action": action_label, "origin_reader_id": reader["reader_id"]})
                event_hub.publish("unlinked_tag", {"origin_reader_id": reader["reader_id"], "refresh_only": True})
                self._send_json(status_code, compiled)
                return

            if path == "/api/v1/reels/open":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                self._handle_reel_write("reels/open/", body, default_status=201, origin_reader_id=reader["reader_id"])
                return

            if path == "/api/v1/reels/register":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                self._handle_reel_write("reels/register/", body, default_status=201, origin_reader_id=reader["reader_id"])
                return

            if path == "/api/v1/labels/render":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                label_store = getattr(collector, "label_store", None)
                if label_store is None:
                    self._send_json(503, {"error": "Label store unavailable.", "code": "labels_unavailable"})
                    return
                try:
                    from .label_store import render_items

                    result = render_items(label_store, body)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "render_error"})
                    return
                except Exception as exc:
                    self._send_json(500, {"error": str(exc), "code": "render_failed"})
                    return
                self._send_json(200, result)
                return

            if path == "/api/v1/labels/print":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                label_store = getattr(collector, "label_store", None)
                if label_store is None:
                    self._send_json(503, {"error": "Label store unavailable.", "code": "labels_unavailable"})
                    return
                try:
                    from .label_store import execute_print_job

                    result = execute_print_job(label_store, body, source=f"pi_reader:{reader['reader_id']}")
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "print_error"})
                    return
                except Exception as exc:
                    self._send_json(500, {"error": str(exc), "code": "print_failed"})
                    return
                status_code = 502 if result.get("status") == "failed" else 200
                self._send_json(status_code, result)
                return

            relay_match = RELAY_ACK_RE.match(path)
            if relay_match:
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_AUTH_BODY)
                if err:
                    self._send_json(*err)
                    return
                label_store = getattr(collector, "label_store", None)
                if label_store is None:
                    self._send_json(503, {"error": "Label store unavailable.", "code": "labels_unavailable"})
                    return
                st = "printed" if body.get("status") == "printed" else "failed"
                updated = label_store.update_job_status(relay_match.group(1), st, body.get("detail") or "")
                if updated is None:
                    self._send_json(404, {"error": "Print job not found.", "code": "not_found"})
                    return
                self._send_json(200, updated)
                return

            if path == "/api/v1/reels/batch-register-sealed":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_batch_register_sealed(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "action_error"})
                    return
                scan_cache.clear()
                alerts_cache.clear()
                event_hub.publish("reel_updated", {"action": "batch-register-sealed", "origin_reader_id": reader["reader_id"]})
                self._send_json(201, data)
                return

            if path == "/api/v1/inventory/count":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_inventory_count(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "action_error"})
                    return
                scan_cache.clear()
                alerts_cache.clear()
                event_hub.publish("reel_updated", {"code": data.get("reel_code") or "", "action": "inventory-count", "origin_reader_id": reader["reader_id"]})
                self._send_json(200, data)
                return

            if path == "/api/v1/inventory/move":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_inventory_move(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    payload_out = dict(error.payload) if error.payload else {"error": str(error), "code": "action_error"}
                    if "error" not in payload_out and "detail" in payload_out:
                        payload_out["error"] = str(payload_out["detail"])
                    self._send_json(status, payload_out)
                    return
                scan_cache.clear()
                alerts_cache.clear()
                event_hub.publish("reel_updated", {"action": "inventory-move", "origin_reader_id": reader["reader_id"]})
                self._send_json(200, data)
                return

            if path == "/api/v1/inventory/resolve-barcode":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_inventory_resolve_barcode(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "action_error"})
                    return
                self._send_json(200, data)
                return

            if path == "/api/v1/reels/mark-label-printed":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_mark_label_printed(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    self._send_json(status, error.payload or {"error": str(error), "code": "action_error"})
                    return
                scan_cache.clear()
                alerts_cache.clear()
                event_hub.publish("reel_updated", {
                    "action": "mark-label-printed",
                    "codes": list(data.get("marked") or []),
                    "origin_reader_id": reader["reader_id"],
                })
                self._send_json(200, data)
                return

            if path == "/api/v1/supplier-barcodes/link":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {"error": "Collector key is not approved in InvenTree yet.", "code": "collector_not_approved"})
                    return
                try:
                    data = collector.api.reader_link_supplier_barcode_direct(body) or {}
                except ApiError as error:
                    status = error.status if error.status in (400, 404, 409) else (503 if error.status in (0, 502, 503, 504) else 502)
                    payload_out = dict(error.payload) if error.payload else {"error": str(error), "code": "action_error"}
                    if "error" not in payload_out and "detail" in payload_out:
                        payload_out["error"] = str(payload_out["detail"])
                    self._send_json(status, payload_out)
                    return
                if data.get("ok"):
                    scan_cache.clear()
                    alerts_cache.clear()
                    event_hub.publish("reel_updated", {
                        "action": "supplier-barcode-link",
                        "part_pk": data.get("part_pk"),
                        "origin_reader_id": reader["reader_id"],
                    })
                self._send_json(200, data)
                return

            action_match = REEL_ACTION_RE.match(path)
            if action_match:
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                code = action_match.group(1).upper()
                action = action_match.group(2).lower()
                self._handle_reel_write(f"reels/{code}/{action}/", body, default_status=200, origin_reader_id=reader["reader_id"])
                return

            if path == "/api/v1/scan":
                reader = self._require_auth()
                if reader is None:
                    return
                body, err = self._read_json(MAX_SCAN_BODY)
                if err:
                    self._send_json(*err)
                    return
                try:
                    upstream_req, tag_out, cache_key = normalize_scan_request(body)
                except ValueError as exc:
                    self._send_json(400, {"error": str(exc), "code": "invalid_scan"})
                    return
                self._handle_lookup(upstream_req, tag_out, cache_key, skip_cache=bool(body.get("force_refresh")))
                return

            self._send_json(404, {"error": "Endpoint not found.", "code": "not_found"})

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self._client_ip(), fmt % args)

    return ReaderAPIHandler


def serve_reader_api(collector, registry, host, port, *, on_reader_change=None, event_hub=None):
    handler = make_handler(collector, registry, on_reader_change=on_reader_change, event_hub=event_hub)
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, name="reader-api", daemon=True).start()
    log.info("Reader API listening on http://%s:%d/api/v1/", host, port)
    return server
