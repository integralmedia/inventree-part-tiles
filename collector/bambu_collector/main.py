"""Collector process: enrollment, config polling, printer links, delivery, heartbeat and health endpoint."""

import json
import logging
import os
import signal
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import __version__
from .api import ApiError, InvenTree
from .discovery import Discovery
from .keys import CollectorKey
from .outbox import Outbox
from .printer import PrinterLink
from .reader_api import serve_reader_api
from .readers import ReaderRegistry

log = logging.getLogger("bambu_collector")

CONFIG_SECONDS = 15
HEARTBEAT_SECONDS = 30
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
        self.links = {}
        self.etag = None
        self.key_status = "unknown"
        self.discovery_enabled = False
        self.discovery = None
        self.discovery_port = int(os.environ.get("DISCOVERY_PORT", "2021"))
        self.pushall_seconds = 900
        self.started_at = datetime.now(timezone.utc).isoformat()
        self.last_config_ok = 0.0
        self.last_inventree_latency_ms = None
        self.stopping = threading.Event()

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
                self.api.observation(item["payload"])
            except ApiError as error:
                if error.retryable:
                    self.outbox.failed(item["printer"], item["observed_at"])
                    log.warning("Delivery for %s failed, will retry: %s", item["printer"], error)
                    return
                log.error("InvenTree rejected a snapshot for %s, dropping it: %s", item["printer"], error)
            self.outbox.done(item["printer"], item["observed_at"])

    def heartbeat(self):
        self.api.heartbeat({
            "version": __version__,
            "started_at": self.started_at,
            "queue_depth": self.outbox.depth(),
            "discovery": None if self.discovery is None else (self.discovery.error or "listening"),
            "printers": {serial: link.heartbeat() for serial, link in self.links.items()},
        })

    # ── Main loop ───────────────────────────────────────────────────────

    def run(self):
        while not self.stopping.is_set():
            try:
                self.enroll()
                break
            except ApiError as error:
                log.warning("Cannot reach InvenTree to enroll: %s", error)
                self.stopping.wait(30)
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
                if clock >= next_heartbeat:
                    next_heartbeat = clock + HEARTBEAT_SECONDS
                    self.heartbeat()
                if self.discovery is not None:
                    found = self.discovery.take(force=clock >= next_discovery)
                    if found:
                        next_discovery = clock + DISCOVERY_SECONDS
                        self.api.discovered(found)
            except ApiError as error:
                log.warning("InvenTree request failed: %s", error)
            except Exception:
                log.exception("Collector loop error")
            self.stopping.wait(1)
        for link in self.links.values():
            link.stop()
        if self.discovery is not None:
            self.discovery.stop()
        self.outbox.close()
        self.readers.close()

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
                print(f"{row['reader_id']:24s}  {row['status']:9s}  code={code:7s}  last_seen={seen}  name={row['name']}")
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
        signal.signal(sig, lambda *_: collector.stopping.set())
    log.info("Part Tiles Bambu collector %s, key %s", __version__, collector.key.fingerprint[:16])
    try:
        collector.run()
    finally:
        if reader_server is not None:
            reader_server.shutdown()
            reader_server.server_close()


if __name__ == "__main__":
    main()
