"""Minimal InvenTree client for the Part Tiles collector endpoints."""

import json
import ssl
import urllib.error
import urllib.request

BASE = "/plugin/tileview/filament/collector/"


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status

    @property
    def retryable(self):
        """Network problems, server errors and auth/config problems are retried; bad payloads are dropped."""
        return self.status in (0, 401, 403, 408, 425, 429) or self.status >= 500


class InvenTree:
    def __init__(self, url, token, fingerprint, version, verify=True, timeout=20):
        self.url = url.rstrip("/")
        self.token = token
        self.fingerprint = fingerprint
        self.version = version
        self.timeout = timeout
        self.context = None if verify else ssl._create_unverified_context()
        self.last_pending_commands = 0

    def request(self, method, path, data=None, headers=None):
        body = json.dumps(data).encode() if data is not None else None
        request = urllib.request.Request(self.url + BASE + path, data=body, method=method)
        request.add_header("Authorization", f"Token {self.token}")
        request.add_header("X-Collector-Key", self.fingerprint)
        request.add_header("Accept", "application/json")
        request.add_header("User-Agent", f"part-tiles-bambu-collector/{self.version}")
        if body is not None:
            request.add_header("Content-Type", "application/json")
        for key, value in (headers or {}).items():
            request.add_header(key, value)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.context) as response:
                raw = response.read()
                return response.status, json.loads(raw) if raw else None, response.headers
        except urllib.error.HTTPError as error:
            if error.code == 304:
                return 304, None, error.headers
            detail = error.read()[:300].decode(errors="replace")
            raise ApiError(error.code, detail) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            raise ApiError(0, str(getattr(error, "reason", error))) from None

    def enroll(self, public_pem):
        return self.request("POST", "enroll/", {"public_key": public_pem, "version": self.version})[1]

    def config(self, etag=None):
        status, data, headers = self.request("GET", "config/", headers={"If-None-Match": etag} if etag else None)
        try:
            self.last_pending_commands = max(0, int(headers.get("X-Collector-Commands") or 0))
        except (TypeError, ValueError):
            self.last_pending_commands = 0
        return (None if status == 304 else data), headers.get("ETag")

    def heartbeat(self, data):
        return self.request("POST", "heartbeat/", data)[1]

    def discovered(self, printers):
        return self.request("POST", "discovered/", {"printers": printers})[1]

    def certificate(self, serial, pem):
        return self.request("POST", "certificate/", {"serial": serial, "pem": pem})[1]

    def observation(self, snapshot):
        return self.request("POST", "observations/", snapshot)[1]

    def reader_lookup(self, payload):
        return self.request("POST", "reader/lookup/", payload)[1]

    def reader_alerts(self):
        return self.request("GET", "reader/alerts/")[1]

    def reader_locations(self):
        return self.request("GET", "reader/locations/")[1]

    def reader_action(self, subpath, payload):
        return self.request("POST", f"reader/{subpath.lstrip('/')}", payload)[1]

    def reader_unlinked_tags(self):
        return self.request("GET", "reader/tags/unlinked/")[1]

    def reader_link_tag(self, payload):
        return self.request("POST", "reader/tags/link/", payload)[1]

    def reader_register_and_link_tag(self, payload):
        return self.request("POST", "reader/tags/register-and-link/", payload)[1]

    def reader_open_and_link_tag(self, payload):
        return self.request("POST", "reader/tags/open-and-link/", payload)[1]

    def reader_thumbnail(self, part_pk):
        request = urllib.request.Request(f"{self.url}{BASE}reader/thumbnail/{int(part_pk)}/", method="GET")
        request.add_header("Authorization", f"Token {self.token}")
        request.add_header("X-Collector-Key", self.fingerprint)
        request.add_header("User-Agent", f"part-tiles-bambu-collector/{self.version}")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout, context=self.context) as response:
                ctype = response.headers.get("Content-Type", "application/octet-stream").split(";", 1)[0].strip()
                return ctype, response.read()
        except urllib.error.HTTPError as error:
            detail = error.read()[:300].decode(errors="replace")
            raise ApiError(error.code, detail) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
            raise ApiError(0, str(getattr(error, "reason", error))) from None
