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
    raw_code = str(data.get("code") or "").strip().upper()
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
        "retired_tag": "retired",
        "voided_tag": "retired",
        "unlinked": "unlinked",
        "not_found": "not_found",
    }
    state = state_map.get(match_state, match_state)
    reel_raw = upstream_data.get("reel")
    reel_out = None
    filament_out = None
    events_out = []

    if isinstance(reel_raw, dict):
        reading = reel_raw.get("latest_reading") or {}
        printer_info = reel_raw.get("printer") or {}
        placement = printer_info.get("placement")
        shelving = reel_raw.get("shelving") or {}
        thresholds = reel_raw.get("remaining_thresholds") or {}
        raw_percent = reading.get("percent")
        try:
            remaining_pct = float(raw_percent) if raw_percent is not None else None
        except (TypeError, ValueError):
            remaining_pct = None
        reel_out = {
            "code": reel_raw.get("code"),
            "status": reel_raw.get("status"),
            "status_label": reel_raw.get("status_label"),
            "kind": reel_raw.get("kind"),
            "sealed": bool(reel_raw.get("sealed")),
            "opened_at": reel_raw.get("opened_at"),
            "registered_quantity": reel_raw.get("registered_quantity"),
            "unit": reel_raw.get("unit") or "",
            "location": reel_raw.get("location") or "",
            "remaining_percent": remaining_pct,
            "remaining_source": reading.get("source") or "",
            "remaining_at": reading.get("observed_at") or reading.get("recorded_at"),
            "low_percent": thresholds.get("low_percent", 20),
            "retire_percent": thresholds.get("retire_percent", 0),
            "alert": reel_raw.get("alert") or "none",
            "shelving_needed": bool(shelving.get("needed")),
            "home_shelf": (shelving.get("home") or {}).get("name") if shelving.get("home") else None,
            "placement": {
                "slot_label": placement.get("label"),
                "seen": bool(placement.get("seen")),
                "source": placement.get("source"),
                "printer": placement.get("printer"),
            } if isinstance(placement, dict) else None,
            "exceptions": [
                {"code": exc.get("code"), "label": exc.get("label")}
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
        events_out = [
            {
                "action": ev.get("action"),
                "label": ev.get("label"),
                "at": ev.get("at"),
                "by": ev.get("by") or "",
                "reason": ev.get("reason") or "",
            }
            for ev in (reel_raw.get("events") or [])[:10]
        ]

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
        "events": events_out,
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


def make_handler(collector, registry, *, scan_cache=None, thumb_cache=None, rate_limiter=None, on_reader_change=None):
    scan_cache = scan_cache or ScanCache()
    thumb_cache = thumb_cache or ThumbnailCache()
    rate_limiter = rate_limiter or RateLimiter()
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

            if path == "/api/v1/scan":
                reader = self._require_auth()
                if reader is None:
                    return
                if collector.key_status != "approved":
                    self._send_json(503, {
                        "error": "Collector key is not approved in InvenTree yet.",
                        "code": "collector_not_approved",
                    })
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
                skip_cache = bool(body.get("force_refresh"))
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
                return

            self._send_json(404, {"error": "Endpoint not found.", "code": "not_found"})

        def log_message(self, fmt, *args):
            log.debug("%s - %s", self._client_ip(), fmt % args)

    return ReaderAPIHandler


def serve_reader_api(collector, registry, host, port, *, on_reader_change=None):
    handler = make_handler(collector, registry, on_reader_change=on_reader_change)
    server = ThreadingHTTPServer((host, port), handler)
    threading.Thread(target=server.serve_forever, name="reader-api", daemon=True).start()
    log.info("Reader API listening on http://%s:%d/api/v1/", host, port)
    return server
