"""One local MQTT/TLS connection per printer, with leaf-certificate pinning and read-only requests."""

import hashlib
import json
import logging
import socket
import ssl
import threading
import time
from datetime import datetime, timezone

from . import parser

log = logging.getLogger("bambu_collector.printer")

PORT = 8883
USERNAME = "bblp"
VERSIONS_TIMEOUT = 20
DEBOUNCE = 2
KEEPALIVE = 300
MAX_BACKOFF = 300
AUTH_CODES = {134, 135}
LIMIT_CODES = {136, 137, 151, 159}


def now_utc():
    return datetime.now(timezone.utc)


def fetch_certificate(host, timeout=10):
    """Read the printer's leaf certificate without sending credentials."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    with socket.create_connection((host, PORT), timeout=timeout) as raw:
        with context.wrap_socket(raw) as tls:
            der = tls.getpeercert(binary_form=True)
    return ssl.DER_cert_to_PEM_cert(der), hashlib.sha256(der).hexdigest()


def pinned_context(pem):
    """Trust exactly the approved leaf certificate. Printers present their serial as CN, not their IP."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.check_hostname = False
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cadata=pem)
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    return context


class PrinterLink(threading.Thread):
    def __init__(self, config, collector):
        super().__init__(name=f"printer-{config['serial']}", daemon=True)
        self.serial = config["serial"]
        self.config = config
        self.collector = collector
        self.state = parser.PrinterState()
        self.lock = threading.Lock()
        self.changed = threading.Event()
        self.disconnected = threading.Event()
        self.stopping = False
        self.status = "starting"
        self.detail = ""
        self.last_message_at = None
        self.connected_at = None
        self.dirty = False
        self.last_emit = 0.0
        self.last_print = None
        self.last_pushall = 0.0
        self.offered = None
        self.client = None

    # ── Control ─────────────────────────────────────────────────────────

    def update(self, config):
        relevant = ("host", "enabled", "access_code", "tls", "test_requested_at")
        if any(config.get(key) != self.config.get(key) for key in relevant):
            self.config = config
            self.changed.set()
        else:
            self.config = config

    def reconnect(self):
        self.changed.set()

    def stop(self):
        self.stopping = True
        self.changed.set()

    def set_status(self, status, detail=""):
        if (status, detail) != (self.status, self.detail):
            log.info("%s: %s %s", self.serial, status, detail)
        self.status, self.detail = status, detail[:250]

    def heartbeat(self):
        return {
            "state": self.status,
            "detail": self.detail,
            "last_message_at": self.last_message_at.isoformat() if self.last_message_at else None,
            "firmware": self.state.firmware(),
        }

    def wait(self, seconds):
        self.changed.wait(seconds)
        self.changed.clear()

    # ── Connection loop ─────────────────────────────────────────────────

    def run(self):
        backoff = 5
        while not self.stopping:
            config = self.config
            if not config.get("enabled", True):
                self.set_status("disabled")
                self.wait(3600)
                continue
            if not config.get("access_code"):
                self.set_status("no_access_code", "Enter the access code in the Part Tiles printer settings.")
                self.wait(3600)
                continue
            if not self.check_certificate(config):
                self.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
                continue
            try:
                code = self.collector.key.decrypt(config["access_code"])
            except Exception:
                self.set_status("no_access_code", "The access code was encrypted for a different collector key.")
                self.wait(3600)
                continue
            if self.session(config, code):
                backoff = 5
            else:
                self.wait(backoff)
                backoff = min(backoff * 2, MAX_BACKOFF)
        self.set_status("stopped")

    def check_certificate(self, config):
        try:
            pem, sha256 = fetch_certificate(config["host"])
        except (OSError, ssl.SSLError) as error:
            self.set_status("unreachable", f"{config['host']}:{PORT} {error}")
            return False
        pinned = (config.get("tls") or {}).get("sha256")
        if pinned == sha256:
            return True
        self.set_status("tls_changed" if pinned else "tls_untrusted",
                        "Approve the printer certificate in the Part Tiles printer settings.")
        if self.offered != sha256:
            try:
                self.collector.api.certificate(self.serial, pem)
                self.offered = sha256
            except Exception as error:  # retried on the next attempt
                log.warning("%s: could not offer certificate: %s", self.serial, error)
        return False

    def session(self, config, code):
        """Run one MQTT session. Returns True if it connected and later ended normally."""
        import paho.mqtt.client as mqtt

        self.disconnected.clear()
        self.state = parser.PrinterState()
        self.dirty = False
        self.connected_at = None
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"part-tiles-{self.collector.key.fingerprint[:8]}-{self.serial[-6:]}",
            protocol=mqtt.MQTTv311,
        )
        client.username_pw_set(USERNAME, code)
        client.tls_set_context(pinned_context(config["tls"]["pem"]))
        client.on_connect = self.on_connect
        client.on_disconnect = self.on_disconnect
        client.on_message = self.on_message
        self.client = client
        self.set_status("connecting")
        try:
            client.connect(config["host"], PORT, keepalive=60)
        except ssl.SSLCertVerificationError as error:
            self.set_status("tls_changed", str(error))
            return False
        except (OSError, ssl.SSLError) as error:
            self.set_status("unreachable", str(error))
            return False
        client.loop_start()
        ok = False
        try:
            while not self.stopping:
                if self.disconnected.wait(1):
                    break
                if self.changed.is_set():
                    self.changed.clear()
                    break
                ok = ok or self.connected_at is not None
                if self.connected_at and time.monotonic() - self.last_pushall >= self.collector.pushall_seconds:
                    self.request_all()
        finally:
            client.disconnect()
            client.loop_stop()
            self.client = None
            self.connected_at = None
        return ok

    def publish(self, payload):
        if self.client is not None:
            self.client.publish(f"device/{self.serial}/request", json.dumps(payload), qos=0)

    def request_all(self):
        self.last_pushall = time.monotonic()
        self.publish({"pushing": {"sequence_id": "0", "command": "pushall", "version": 1, "push_target": 1}})
        self.publish({"info": {"sequence_id": "0", "command": "get_version"}})

    # ── MQTT callbacks ──────────────────────────────────────────────────

    def on_connect(self, client, userdata, flags, reason_code, properties=None):
        if reason_code.is_failure:
            value = getattr(reason_code, "value", 0)
            if value in AUTH_CODES:
                self.set_status("auth_failed", "The printer rejected the access code.")
            elif value in LIMIT_CODES:
                self.set_status("limit", str(reason_code))
            else:
                self.set_status("error", str(reason_code))
            self.disconnected.set()
            return
        self.connected_at = time.monotonic()
        self.set_status("connected")
        client.subscribe(f"device/{self.serial}/report", qos=0)
        self.request_all()

    def on_disconnect(self, client, userdata, flags, reason_code, properties=None):
        if self.status == "connected":
            self.set_status("unreachable", f"Disconnected: {reason_code}")
        self.disconnected.set()

    def on_message(self, client, userdata, message):
        try:
            payload = json.loads(message.payload)
        except (ValueError, UnicodeDecodeError):
            return
        self.last_message_at = now_utc()
        with self.lock:
            if self.state.apply(payload):
                self.dirty = True

    # ── Snapshots ───────────────────────────────────────────────────────

    def take_snapshot(self):
        """Return a snapshot when filament state changed (debounced) or as a periodic keepalive."""
        if self.connected_at is None:
            return None
        clock = time.monotonic()
        with self.lock:
            if not self.state.full:
                return None
            if not self.state.versions and clock - self.connected_at < VERSIONS_TIMEOUT:
                return None
            keepalive = clock - self.last_emit >= KEEPALIVE
            if not keepalive and (not self.dirty or clock - self.last_emit < DEBOUNCE):
                return None
            snap = parser.snapshot(self.serial, self.state, now_utc(), self.config.get("model") or "")
            self.dirty = False
        print_key = parser.fingerprint(snap)
        if not keepalive and print_key == self.last_print:
            return None
        self.last_print = print_key
        self.last_emit = clock
        return snap
