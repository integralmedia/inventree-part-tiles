"""Collector process: enrollment, config polling, printer links, delivery, heartbeat and health endpoint."""

import json
import logging
import os
import signal
import threading
import time
from collections import deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .api import ApiError, InvenTree
from .discovery import Discovery
from .keys import CollectorKey
from .outbox import Outbox
from .printer import PrinterLink
from .reader_api import EventHub, serve_reader_api
from .readers import ReaderRegistry

log = logging.getLogger("bambu_collector")

CONFIG_SECONDS = 15
HEARTBEAT_SECONDS = 30
FAST_HEARTBEAT_SECONDS = 3
DISCOVERY_SECONDS = 600
HEALTHY_SECONDS = 120


def read_token():
    token = os.environ.get("INVENTREE_TOKEN", "").strip()
    path = os.environ.get("INVENTREE_TOKEN_FILE", "/run/secrets/inventree_collector_token")
    if not token and os.path.exists(path):
        with open(path) as handle:
            token = handle.read().strip()
    if not token:
        raise SystemExit("Set INVENTREE_TOKEN_FILE (or INVENTREE_TOKEN) to the collector user's API token.")
    return token


class Collector:
    def __init__(self):
        url = os.environ.get("INVENTREE_URL", "").strip()
        if not url:
            raise SystemExit("Set INVENTREE_URL, for example http://inventree-server:8000")
        data = os.environ.get("COLLECTOR_DATA", "/data")
        self.key_dir = os.path.join(data, "keys")
        self.key = CollectorKey(self.key_dir)
        self.api = InvenTree(url, read_token(), self.key.fingerprint, __version__,
                             verify=os.environ.get("INVENTREE_VERIFY_TLS", "true").lower() != "false")
        self.outbox = Outbox(os.path.join(data, "outbox.sqlite"))
        self.readers = ReaderRegistry(os.path.join(data, "readers.sqlite"))
        self.event_hub = EventHub()
        self.links = {}
        self.etag = None
        self.key_status = "unknown"
        self.discovery_enabled = False
        self.discovery = None
        self.discovery_port = int(os.environ.get("DISCOVERY_PORT", "2021"))
        self.pushall_seconds = 900
        self.reader_allow_factory_reset = False
        self.reader_allow_deregister = False
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.last_config_ok = 0.0
        self.last_inventree_latency_ms = None
        self.stopping = threading.Event()
        self.wake_event = threading.Event()
        self.force_heartbeat = threading.Event()
        self.command_lock = threading.Lock()
        self._last_unlinked_ids = {}
        self.command_results = []
        self.executed_command_ids = deque(maxlen=200)
        self._last_tray_sigs = {}
        self._last_printer_push_at = {}

    def request_heartbeat(self):
        self.force_heartbeat.set()
        self.wake_event.set()

    def stop(self):
        self.stopping.set()
        self.wake_event.set()
        self.event_hub.close()

    # ── Enrollment and config ───────────────────────────────────────────

    def enroll(self):
        try:
            result = self.api.enroll(self.key.public_pem)
        except ApiError as error:
            if error.status == 403 and "revoked" in str(error).lower():
                log.warning("This collector key was revoked; generating a new key for approval.")
                os.replace(os.path.join(self.key_dir, "collector.pem"),
                           os.path.join(self.key_dir, f"revoked-{int(time.time())}.pem"))
                self.key = CollectorKey(self.key_dir)
                self.api.fingerprint = self.key.fingerprint
                return self.enroll()
            raise
        self.key_status = result.get("status", "unknown")
        log.info("Collector key %s is %s", self.key.fingerprint[:16], self.key_status)
        if self.key_status == "pending":
            log.info("Approve fingerprint %s in Part Tiles > Printers > Collector.", self.key.fingerprint)

    def refresh_config(self):
        started = time.monotonic()
        config, etag = self.api.config(self.etag)
        self.last_inventree_latency_ms = int((time.monotonic() - started) * 1000)
        self.last_config_ok = time.monotonic()
        if getattr(self.api, "last_pending_commands", 0) > 0:
            self.request_heartbeat()
        if config is None:
            return
        self.etag = etag
        status = config.get("key_status", "unknown")
        if status != self.key_status:
            log.info("Collector key status: %s", status)
        self.key_status = status
        if status == "unknown":
            self.enroll()
            self.etag = None
        self.pushall_seconds = max(5, int(config.get("pushall_minutes") or 15)) * 60
        self.reader_allow_factory_reset = bool(config.get("reader_allow_factory_reset", False))
        self.reader_allow_deregister = bool(config.get("reader_allow_deregister", False))
        self.set_discovery(bool(config.get("discovery")))
        wanted = {item["serial"]: item for item in config.get("printers", [])}
        if status != "approved":
            wanted = {}
        for serial in list(self.links):
            if serial not in wanted:
                self.links.pop(serial).stop()
        for serial, item in wanted.items():
            if serial in self.links:
                self.links[serial].update(item)
            else:
                link = PrinterLink(item, self)
                self.links[serial] = link
                link.start()

    def set_discovery(self, enabled):
        if enabled and self.discovery is None:
            self.discovery = Discovery(self.discovery_port)
            self.discovery.start()
        elif not enabled and self.discovery is not None:
            self.discovery.stop()
            self.discovery = None
        self.discovery_enabled = enabled

    # ── Delivery ────────────────────────────────────────────────────────

    def deliver(self):
        """Send queued snapshots oldest first. Stops at the first retryable failure."""
        for _ in range(20):
            item = self.outbox.peek()
            if item is None:
                return
            try:
                obs_resp = self.api.observation(item["payload"])
            except ApiError as error:
                if error.retryable:
                    self.outbox.failed(item["printer"], item["observed_at"])
                    log.warning("Delivery for %s failed, will retry: %s", item["printer"], error)
                    return
                log.error("InvenTree rejected a snapshot for %s, dropping it: %s", item["printer"], error)
                obs_resp = None
            self.outbox.done(item["printer"], item["observed_at"])
            self._maybe_publish_printer_update(item["printer"], item["payload"])
            self._maybe_publish_unlinked_tags(item["printer"], obs_resp)

    @staticmethod
    def _tray_signature(snapshot):
        """Compact fingerprint of filament/AMS slot state only (ignores temps/progress noise)."""
        if not isinstance(snapshot, dict):
            return ()
        units = snapshot.get("ams") or []
        sigs = []
        for unit in units:
            if not isinstance(unit, dict):
                continue
            uid = unit.get("id")
            for tray in (unit.get("trays") or []):
                if not isinstance(tray, dict):
                    continue
                sigs.append((
                    uid,
                    tray.get("id"),
                    tray.get("present"),
                    tray.get("tag_uid") or tray.get("tray_uuid") or "",
                    tray.get("remain"),
                    tray.get("color") or "",
                    tray.get("tray_type") or "",
                ))
        ext = snapshot.get("external") or snapshot.get("vt_tray")
        if isinstance(ext, dict):
            sigs.append(("ext", ext.get("present"), ext.get("tag_uid") or ext.get("tray_uuid") or "", ext.get("remain"), ext.get("color") or ""))
        return tuple(sigs)

    def _maybe_publish_printer_update(self, printer_serial, payload):
        sig = self._tray_signature(payload)
        prev = self._last_tray_sigs.get(printer_serial)
        now = time.monotonic()
        if prev == sig:
            return
        self._last_tray_sigs[printer_serial] = sig
        if prev is None:
            return
        # Throttle pushes per printer to at most once every 5s so bursts don't flood readers.
        if (now - self._last_printer_push_at.get(printer_serial, 0.0)) < 5.0:
            return
        self._last_printer_push_at[printer_serial] = now
        self.event_hub.publish("printer_updated", {"printer": printer_serial})

    def _maybe_publish_unlinked_tags(self, printer_serial, obs_resp):
        if not isinstance(obs_resp, dict):
            return
        live = obs_resp.get("unlinked_live") or []
        cur_ids = {f"{t.get('namespace')}:{t.get('identifier')}" for t in live if t.get("identifier")}
        prev_ids = self._last_unlinked_ids.get(printer_serial)
        self._last_unlinked_ids[printer_serial] = cur_ids
        if prev_ids is None:
            return
        new_ids = cur_ids - prev_ids
        if new_ids:
            self.event_hub.publish("unlinked_tag", {
                "printer": printer_serial,
                "count": len(live),
                "new_count": len(new_ids),
                "wake": True,
                "tags": [t for t in live if f"{t.get('namespace')}:{t.get('identifier')}" in new_ids][:8],
            })

    def execute_command(self, cmd):
        cmd_id = cmd.get("id")
        kind = str(cmd.get("kind") or "")
        payload = cmd.get("payload") if isinstance(cmd.get("payload"), dict) else {}
        try:
            if kind == "reader_approve":
                row = self.readers.approve(
                    payload.get("reader_id"),
                    expected_code=payload.get("pairing_code"),
                    name=payload.get("name"),
                )
                if row is None:
                    raise ValueError(f"No reader matching '{payload.get('reader_id')}'.")
                log.info("Approved reader %s (%s) via InvenTree", row["reader_id"], row["name"])
                return {"id": cmd_id, "status": "done", "result": {"reader": row}}
            if kind == "reader_revoke":
                row = self.readers.revoke(payload.get("reader_id"))
                if row is None:
                    raise ValueError(f"No reader matching '{payload.get('reader_id')}'.")
                log.info("Revoked reader %s (%s) via InvenTree", row["reader_id"], row["name"])
                return {"id": cmd_id, "status": "done", "result": {"reader": row}}
            if kind == "reader_delete":
                rid = payload.get("reader_id")
                if not self.readers.delete(rid):
                    raise ValueError(f"No reader matching '{rid}'.")
                log.info("Deleted reader %s via InvenTree", rid)
                return {"id": cmd_id, "status": "done", "result": {"reader_id": rid, "deleted": True}}
            if kind == "reader_rename":
                row = self.readers.rename(payload.get("reader_id"), payload.get("name"))
                if row is None:
                    raise ValueError(f"No reader matching '{payload.get('reader_id')}'.")
                log.info("Renamed reader %s to '%s' via InvenTree", row["reader_id"], row["name"])
                return {"id": cmd_id, "status": "done", "result": {"reader": row}}
            if kind == "reader_create":
                row = self.readers.create_preissued_with_hash(
                    payload.get("name"), payload.get("token_hash"), reader_id=payload.get("reader_id"),
                )
                log.info("Created pre-issued reader %s (%s) via InvenTree", row["reader_id"], row["name"])
                return {"id": cmd_id, "status": "done", "result": {"reader": row}}
            if kind == "readers_sync":
                return {"id": cmd_id, "status": "done", "result": {"synced": True}}
            if kind == "printers_reconnect":
                links = list(self.links.values())
                for link in links:
                    link.reconnect()
                log.info("Requested reconnect for %d printer link(s) via InvenTree", len(links))
                return {"id": cmd_id, "status": "done", "result": {"reconnected": len(links)}}
            raise ValueError(f"Unknown command '{kind}'.")
        except Exception as error:
            log.warning("Collector command %s (%s) failed: %s", cmd_id, kind, error)
            return {"id": cmd_id, "status": "failed", "error": str(error)[:250]}

    def heartbeat(self):
        with self.command_lock:
            results_batch = self.command_results[:50]
            del self.command_results[:len(results_batch)]
        payload = {
            "version": __version__,
            "started_at": self.started_at,
            "queue_depth": self.outbox.depth(),
            "discovery": None if self.discovery is None else (self.discovery.error or "listening"),
            "printers": {serial: link.heartbeat() for serial, link in self.links.items()},
            "readers": self.readers.list_readers(),
        }
        if results_batch:
            payload["command_results"] = results_batch
        try:
            response = self.api.heartbeat(payload)
        except ApiError:
            if results_batch:
                with self.command_lock:
                    self.command_results = results_batch + self.command_results
            raise
        commands = response.get("commands") if isinstance(response, dict) else None
        if not isinstance(commands, list) or not commands:
            return
        new_results = []
        for cmd in commands:
            if not isinstance(cmd, dict) or cmd.get("id") is None:
                continue
            cmd_id = cmd["id"]
            if cmd_id in self.executed_command_ids:
                continue
            self.executed_command_ids.append(cmd_id)
            new_results.append(self.execute_command(cmd))
        if new_results:
            with self.command_lock:
                self.command_results.extend(new_results)
            self.request_heartbeat()

    # ── Main loop ───────────────────────────────────────────────────────

    def run(self):
        while not self.stopping.is_set():
            try:
                self.enroll()
                break
            except ApiError as error:
                log.warning("Cannot reach InvenTree to enroll: %s", error)
                self.wake_event.wait(30)
                self.wake_event.clear()
        next_config = next_heartbeat = next_discovery = 0.0
        while not self.stopping.is_set():
            clock = time.monotonic()
            for link in list(self.links.values()):
                snapshot = link.take_snapshot()
                if snapshot is not None:
                    self.outbox.put(snapshot)
            try:
                if clock >= next_config:
                    next_config = clock + CONFIG_SECONDS
                    self.refresh_config()
                self.deliver()
                if self.force_heartbeat.is_set() or clock >= next_heartbeat:
                    self.force_heartbeat.clear()
                    self.heartbeat()
                    with self.command_lock:
                        has_results = bool(self.command_results)
                    interval = FAST_HEARTBEAT_SECONDS if (has_results or self.readers.has_pending()) else HEARTBEAT_SECONDS
                    next_heartbeat = time.monotonic() + interval
                if self.discovery is not None:
                    found = self.discovery.take(force=clock >= next_discovery)
                    if found:
                        next_discovery = clock + DISCOVERY_SECONDS
                        self.api.discovered(found)
            except ApiError as error:
                log.warning("InvenTree request failed: %s", error)
                next_heartbeat = time.monotonic() + FAST_HEARTBEAT_SECONDS
            except Exception:
                log.exception("Collector loop error")
            self.wake_event.wait(1)
            self.wake_event.clear()
        for link in self.links.values():
            link.stop()
        if self.discovery is not None:
            self.discovery.stop()
        self.outbox.close()
        self.readers.close()

    def reader_policy(self):
        return {
            "allow_factory_reset": bool(self.reader_allow_factory_reset),
            "allow_deregister": bool(self.reader_allow_deregister),
        }

    def healthy(self):
        return time.monotonic() - self.last_config_ok < HEALTHY_SECONDS


def serve_health(collector, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            ok = collector.healthy()
            body = json.dumps({
                "ok": ok,
                "key": collector.key.fingerprint,
                "key_status": collector.key_status,
                "queue_depth": collector.outbox.depth(),
                "printers": {serial: link.status for serial, link in collector.links.items()},
            }).encode()
            self.send_response(200 if ok else 503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((os.environ.get("HEALTH_HOST", "127.0.0.1"), port), Handler)
    threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
    return server


def run_readers_cli(argv):
    """CLI to manage registered Pi readers inside the collector container."""
    data = os.environ.get("COLLECTOR_DATA", "/data")
    os.makedirs(data, exist_ok=True)
    registry = ReaderRegistry(os.path.join(data, "readers.sqlite"))
    try:
        action = argv[0] if argv else "list"
        if action == "list":
            rows = registry.list_readers()
            if not rows:
                print("No readers registered.")
                return
            for row in rows:
                code = row["pairing_code"] or "-"
                seen = row["last_seen_at"] or "never"
                dev = row.get("device_id") or "-"
                print(f"{row['reader_id']:24s}  {row['status']:9s}  code={code:7s}  dev={dev:16s}  last_seen={seen}  name={row['name']}")
        elif action == "approve" and len(argv) >= 2:
            result = registry.approve(argv[1])
            if result is None:
                raise SystemExit(f"No reader or pairing code matching '{argv[1]}'.")
            print(f"Approved reader {result['reader_id']} ({result['name']}).")
        elif action == "revoke" and len(argv) >= 2:
            result = registry.revoke(argv[1])
            if result is None:
                raise SystemExit(f"No reader matching '{argv[1]}'.")
            print(f"Revoked reader {result['reader_id']} ({result['name']}).")
        elif action == "delete" and len(argv) >= 2:
            if not registry.delete(argv[1]):
                raise SystemExit(f"No reader matching '{argv[1]}'.")
            print(f"Deleted reader {argv[1]}.")
        elif action == "create" and len(argv) >= 2:
            rid = argv[2] if len(argv) >= 3 else None
            row, token = registry.create_preissued(argv[1], reader_id=rid)
            print(f"Created reader {row['reader_id']} ({row['name']})")
            print(f"Token (shown once): {token}")
        else:
            raise SystemExit(
                "Usage: python -m bambu_collector readers [list | approve <id|code> | revoke <id> | "
                "delete <id> | create <name> [reader_id]]"
            )
    finally:
        registry.close()


def main(argv=None):
    import sys

    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] == "readers":
        run_readers_cli(args[1:])
        return
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    logging.getLogger("paho").setLevel(logging.WARNING)
    collector = Collector()
    serve_health(collector, int(os.environ.get("HEALTH_PORT", "8765")))
    reader_port = os.environ.get("READER_API_PORT", "").strip()
    reader_server = None
    if reader_port and reader_port != "0":
        reader_host = os.environ.get("READER_API_HOST", "127.0.0.1").strip() or "127.0.0.1"
        reader_server = serve_reader_api(collector, collector.readers, reader_host, int(reader_port))
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: collector.stop())
    log.info("Part Tiles Bambu collector %s, key %s", __version__, collector.key.fingerprint[:16])
    try:
        collector.run()
    finally:
        if reader_server is not None:
            reader_server.shutdown()
            reader_server.server_close()


if __name__ == "__main__":
    main()
