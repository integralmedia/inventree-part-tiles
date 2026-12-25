"""Passive Bambu SSDP discovery. Printers broadcast NOTIFY messages on UDP 2021 with their serial and IP."""

import logging
import socket
import threading
import time

log = logging.getLogger("bambu_collector.discovery")


def parse_notify(data, sender):
    try:
        text = data.decode("utf-8", errors="replace")
    except AttributeError:
        return None
    lines = text.splitlines()
    if not lines or not lines[0].upper().startswith(("NOTIFY", "HTTP/1.1 200")):
        return None
    headers = {}
    for line in lines[1:]:
        key, sep, value = line.partition(":")
        if sep:
            headers[key.strip().lower()] = value.strip()
    serial = headers.get("usn", "").strip().upper()
    model = headers.get("devmodel.bambu.com", "")
    if not serial or not model:
        return None
    return {
        "serial": serial,
        "host": headers.get("location") or sender,
        "name": headers.get("devname.bambu.com", ""),
        "model": model,
        "firmware": headers.get("devversion.bambu.com", ""),
        "connect": headers.get("devconnect.bambu.com", ""),
    }


class Discovery(threading.Thread):
    def __init__(self, port=2021):
        super().__init__(name="discovery", daemon=True)
        self.port = port
        self.lock = threading.Lock()
        self.seen = {}
        self.changed = False
        self.stopping = False
        self.error = None

    def run(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("", self.port))
            sock.settimeout(1)
        except OSError as error:
            self.error = str(error)
            log.warning("Discovery is off: cannot listen on UDP %s (%s)", self.port, error)
            return
        while not self.stopping:
            try:
                data, (sender, _) = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                break
            entry = parse_notify(data, sender)
            if entry is None:
                continue
            with self.lock:
                if self.seen.get(entry["serial"], {}).get("entry") != entry:
                    self.changed = True
                self.seen[entry["serial"]] = {"entry": entry, "at": time.monotonic()}
        sock.close()

    def take(self, force=False, max_age=3600):
        """Return printers seen recently if anything changed (or when forced)."""
        with self.lock:
            if not (self.changed or force):
                return None
            self.changed = False
            limit = time.monotonic() - max_age
            return [item["entry"] for item in self.seen.values() if item["at"] >= limit]

    def stop(self):
        self.stopping = True
