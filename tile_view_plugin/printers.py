"""Bambu printer integration services: collector enrollment, registry, observation ingest and tag links.

The external collector holds the printer MQTT connections and posts normalized snapshots here.
Part Tiles stays authoritative for which reel is where, which tag belongs to which reel, and
when a printer-reported remaining estimate may be stored. When slot locations are enabled, a
placement change also moves the reel's stock item (see locations.py); nothing else changes stock.
"""

import base64
import hashlib
import json
import logging
import re
import secrets
from datetime import timedelta, timezone as dt_timezone
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .models import (
    AmsAttachment,
    AmsUnit,
    AutoRemainingExclusion,
    CollectorCommand,
    CollectorKey,
    DiscoveredPrinter,
    FilamentReel,
    ObservedTag,
    Printer,
    PrinterEvent,
    ReelEvent,
    ReelTag,
    RemainingReading,
    Slot,
)
from .scope import (
    AUTO_REMAINING,
    AUTO_SLOT_LOCATIONS,
    COLLECTOR_USER,
    DISCOVERY,
    FRESH_MINUTES,
    NOTIFY_GROUP,
    PUSHALL_MINUTES,
    READER_ALLOW_DEREGISTER,
    READER_ALLOW_FACTORY_RESET,
    BLOCK_NATIVE_REEL_STOCK_EDITS,
    LABEL_SCAN_VERIFY_SINGLE,
    LABEL_SCAN_VERIFY_BATCH,
    REMINDER_HOURS,
    RETENTION_DAYS,
    RETIRE_PERCENT,
    UNLOADED_REMINDER_HOURS,
    remaining_thresholds,
)
from .reels import (
    FRACTION_PLACES, ReelConflict, location_name, lock_reel, normalize_code, num, record_event, require_text, user_name,
)
from .matching import Matcher
from . import locations

logger = logging.getLogger("inventree")

SCHEMA = 1

UUID_NS = "bambu-uuid"
TAG_NS = "bambu-tag"
NAMESPACES = (UUID_NS, TAG_NS)
COLLECTOR_OFFLINE = timedelta(minutes=3)
COMMAND_REDISPATCH = timedelta(seconds=60)
READER_ONLINE = timedelta(minutes=2)
FUTURE_SKEW = timedelta(minutes=2)
MIN_KEY_BITS = 3072
HEX = re.compile(r"^[0-9A-F]{8,64}$")
COLOR_HEX = re.compile(r"^[0-9A-F]{6}([0-9A-F]{2})?$")
SERIAL = re.compile(r"^[0-9A-Z]{6,40}$")
HOST = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,255}$")
ACCESS_CODE = re.compile(r"^[A-Za-z0-9]{6,32}$")
READER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,63}$")
DEVICE_ID_RE = re.compile(r"^[0-9A-F]{6,64}$")
PAIRING_CODE_RE = re.compile(r"^[A-HJ-NP-Z2-9]{3}-[A-HJ-NP-Z2-9]{3}$")
READER_STATUSES = ("pending", "approved", "revoked")
COLLECTOR_SETTING_DEFS = [
    ("auto_remaining", AUTO_REMAINING, bool, "Printer remaining estimates",
     "Save remaining estimates reported by Bambu printers for RFID-linked reels."),
    ("discovery", DISCOVERY, bool, "Printer discovery",
     "Let the collector report Bambu printers discovered on the local network."),
    ("reader_allow_factory_reset", READER_ALLOW_FACTORY_RESET, bool, "Allow Pi reader factory reset",
     "Show and permit the Factory Reset option on connected Pi RFID readers."),
    ("reader_allow_deregister", READER_ALLOW_DEREGISTER, bool, "Allow Pi reader self-deregister",
     "Allow approved Pi RFID readers to deregister themselves from the touchscreen UI."),
    ("block_native_reel_stock_edits", BLOCK_NATIVE_REEL_STOCK_EDITS, bool, "Block native stock edits on active reels",
     "Block stocktake, add, and remove edits on active-reel stock items outside Filament Dashboard or Pi Reader."),
    ("label_scan_verify_single", LABEL_SCAN_VERIFY_SINGLE, bool, "Require Scan-to-Verify (single labels)",
     "Require scanning the displayed single-reel barcode on Pi Reader before printing."),
    ("label_scan_verify_batch", LABEL_SCAN_VERIFY_BATCH, bool, "Require Scan-to-Verify (batch labels)",
     "Require scanning barcodes on Pi Reader before printing batch reel labels."),
    ("auto_slot_locations", AUTO_SLOT_LOCATIONS, bool, "Move reels with printer slots",
     "Keep stock locations for each printer, AMS and slot and move reels automatically."),
    ("fresh_minutes", FRESH_MINUTES, int, "Data freshness (minutes)",
     "Observations older than this are shown as stale and never saved as estimates."),
    ("pushall_minutes", PUSHALL_MINUTES, int, "Full refresh interval (minutes)",
     "How often the collector requests a full status report from each printer (min 5)."),
    ("retire_percent", RETIRE_PERCENT, int, "Suggest retiring at (%)",
     "Suggest retiring a reel when its printer estimate is at or below this percentage."),
    ("reminder_hours", REMINDER_HOURS, int, "Unlinked tag reminder (hours)",
     "Repeat unlinked-tag notifications after this many hours (0 = once per insertion)."),
    ("unloaded_reminder_hours", UNLOADED_REMINDER_HOURS, int, "Shelving reminder (hours)",
     "Notify when reels wait this long in Unloaded (0 = never)."),
    ("retention_days", RETENTION_DAYS, int, "Event retention (days)",
     "Delete routine non-audit printer events after this many days."),
]
ALLOWED_SERVICE_COMMANDS = ("readers_sync", "printers_reconnect")
PROBLEM_STATES = {
    "auth_failed": "rejected the access code",
    "unreachable": "is unreachable",
    "tls_untrusted": "needs its certificate approved",
    "tls_changed": "presented a different certificate",
    "limit": "refused the connection (too many local clients)",
    "no_access_code": "has no access code for the current collector key",
    "error": "reported an error",
}
MODELS = {
    "BL-P001": "X1 Carbon", "BL-P002": "X1", "C13": "X1E", "C11": "P1P", "C12": "P1S", "N7": "P2S",
    "N1": "A1 mini", "N2S": "A1", "N6": "X2D", "O1D": "H2D", "O1E": "H2D Pro", "O1C": "H2C", "O1C2": "H2C",
    "O1S": "H2S", "N9": "A2L", "N10": "H3C", "N11": "P3C",
}
AMS_KINDS = {"ams": "AMS", "ams_lite": "AMS Lite", "ams_2_pro": "AMS 2 Pro", "ams_ht": "AMS HT", "other": "Feeder"}


# ── Settings ────────────────────────────────────────────────────────────────

def setting(plugin, key, default):
    try:
        value = plugin.get_setting(key)
    except Exception:  # pragma: no cover - settings table unavailable
        return default
    if value in (None, ""):
        return default
    if isinstance(default, bool):
        return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def fresh_window(plugin):
    return timedelta(minutes=max(1, setting(plugin, FRESH_MINUTES, 15)))


def auto_enabled(plugin):
    return setting(plugin, AUTO_REMAINING, False)


def collector_user_id(plugin):
    value = setting(plugin, COLLECTOR_USER, 0)
    return value or None


def check_collector(plugin, user):
    expected = collector_user_id(plugin)
    if expected is None:
        raise PermissionDenied("No printer collector user is configured in the Part Tile View settings.")
    if not user or user.pk != expected:
        raise PermissionDenied("Only the configured printer collector user can use this endpoint.")


def stamp(value):
    return value.isoformat() if value else None


def event(kind, *, audit=False, user=None, printer=None, slot=None, reel=None, message="", **detail):
    return PrinterEvent.objects.create(
        kind=kind, audit=audit, user=user, user_name=user_name(user) if user else "",
        printer=printer, slot=slot, reel=reel, message=message[:250], detail=detail,
    )


# ── Collector keys ──────────────────────────────────────────────────────────

def load_public_key(pem):
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    try:
        key = serialization.load_pem_public_key(pem.encode() if isinstance(pem, str) else pem)
    except (ValueError, TypeError):
        raise ValidationError({"public_key": "Send a PEM-encoded RSA public key."})
    if not isinstance(key, rsa.RSAPublicKey) or key.key_size < MIN_KEY_BITS:
        raise ValidationError({"public_key": f"Use an RSA key of at least {MIN_KEY_BITS} bits."})
    return key


def key_fingerprint(key):
    from cryptography.hazmat.primitives import serialization

    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(der).hexdigest()


def encrypt_for(collector_key, secret):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding

    key = load_public_key(collector_key.public_key)
    ciphertext = key.encrypt(
        secret.encode(), padding.OAEP(mgf=padding.MGF1(algorithm=hashes.SHA256()), algorithm=hashes.SHA256(), label=None),
    )
    return base64.b64encode(ciphertext).decode()


def approved_key():
    return CollectorKey.objects.filter(status=CollectorKey.Status.APPROVED).first()


def key_from_request(request):
    fingerprint = (request.headers.get("X-Collector-Key") or "").strip().lower()
    if not fingerprint:
        return None
    return CollectorKey.objects.filter(fingerprint=fingerprint).exclude(status=CollectorKey.Status.REVOKED).first()


@transaction.atomic
def enroll(data):
    pem = data.get("public_key")
    if not isinstance(pem, str) or not pem.strip():
        raise ValidationError({"public_key": "This field is required."})
    key = load_public_key(pem)
    fingerprint = key_fingerprint(key)
    record = CollectorKey.objects.select_for_update().filter(fingerprint=fingerprint).first()
    if record is None:
        CollectorKey.objects.filter(status=CollectorKey.Status.PENDING).update(
            status=CollectorKey.Status.REVOKED, revoked_at=timezone.now(),
        )
        record = CollectorKey.objects.create(
            fingerprint=fingerprint, public_key=pem.strip(), collector_version=str(data.get("version") or "")[:40],
        )
        event("key_enrolled", audit=True, message=f"Collector key {fingerprint[:16]} is waiting for approval",
              fingerprint=fingerprint)
    elif record.status == CollectorKey.Status.REVOKED:
        raise PermissionDenied("This collector key was revoked. Generate a new key and enroll again.")
    return {"fingerprint": fingerprint, "status": record.status}


@transaction.atomic
def approve_key(user, fingerprint):
    fingerprint = (fingerprint or "").strip().lower()
    record = CollectorKey.objects.select_for_update().filter(fingerprint=fingerprint).first()
    if record is None or record.status != CollectorKey.Status.PENDING:
        raise NotFound("No pending collector key has that fingerprint.")
    now = timezone.now()
    previous = list(CollectorKey.objects.select_for_update().filter(status=CollectorKey.Status.APPROVED))
    for old in previous:
        old.status = CollectorKey.Status.REVOKED
        old.revoked_at = now
        old.save(update_fields=["status", "revoked_at"])
    invalidated = 0
    if previous:
        invalidated = Printer.objects.exclude(access_code_ciphertext="").update(
            access_code_ciphertext="", access_code_key=None, access_code_set_at=None,
        )
    record.status = CollectorKey.Status.APPROVED
    record.approved_at = now
    record.approved_by_name = user_name(user)
    record.save()
    event("key_approved", audit=True, user=user, fingerprint=fingerprint, invalidated_access_codes=invalidated,
          message=f"Collector key {fingerprint[:16]} approved" + (
              f"; {invalidated} access code(s) must be re-entered" if invalidated else ""))
    return record


@transaction.atomic
def revoke_key(user, fingerprint):
    record = CollectorKey.objects.select_for_update().filter(fingerprint=(fingerprint or "").strip().lower()).first()
    if record is None or record.status == CollectorKey.Status.REVOKED:
        raise NotFound("No active collector key has that fingerprint.")
    record.status = CollectorKey.Status.REVOKED
    record.revoked_at = timezone.now()
    record.save()
    cleared = Printer.objects.filter(access_code_key=record).update(
        access_code_ciphertext="", access_code_key=None, access_code_set_at=None,
    )
    event("key_revoked", audit=True, user=user, fingerprint=record.fingerprint, invalidated_access_codes=cleared,
          message=f"Collector key {record.fingerprint[:16]} revoked")
    return record


# ── Collector config, heartbeat, discovery and TLS ──────────────────────────

def access_code_ready(printer, key):
    return bool(key and printer.access_code_ciphertext and printer.access_code_key_id == key.pk)


def collector_config(plugin, key):
    """What the collector should connect to. Ciphertext is only released to the approved key."""
    approved = approved_key()
    usable = key if key is not None and approved is not None and key.pk == approved.pk else None
    printers = []
    for printer in Printer.objects.order_by("serial"):
        printers.append({
            "serial": printer.serial,
            "name": printer.name,
            "host": printer.host,
            "model": printer.model,
            "enabled": printer.enabled,
            "access_code": printer.access_code_ciphertext if access_code_ready(printer, usable) else None,
            "tls": {"sha256": printer.tls_pinned_sha256, "pem": printer.tls_pinned_pem} if printer.tls_pinned_sha256 else None,
            "test_requested_at": stamp(printer.test_requested_at),
        })
    from . import labels_config

    payload = {
        "schema": SCHEMA,
        "key_status": key.status if key else "unknown",
        "discovery": setting(plugin, DISCOVERY, True),
        "pushall_minutes": max(5, setting(plugin, PUSHALL_MINUTES, 15)),
        "reader_allow_factory_reset": setting(plugin, READER_ALLOW_FACTORY_RESET, False),
        "reader_allow_deregister": setting(plugin, READER_ALLOW_DEREGISTER, False),
        "printers": printers,
        "labels": labels_config.build_label_bundle(plugin),
    }
    etag = '"' + hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:32] + '"'
    return payload, etag


def parse_time(value, field):
    parsed = parse_datetime(value) if isinstance(value, str) else None
    if parsed is None:
        raise ValidationError({field: "Use an ISO 8601 timestamp."})
    if timezone.is_naive(parsed):
        parsed = parsed.replace(tzinfo=dt_timezone.utc)
    # InvenTree may run with USE_TZ off, storing naive local times.
    return parsed if settings.USE_TZ else timezone.make_naive(parsed)


def _clean_readers(raw):
    """Sanitize reader inventory reported by the collector. Never retains hashes or secrets."""
    if not isinstance(raw, list):
        return None
    cleaned = []
    seen = set()
    for item in raw[:200]:
        if not isinstance(item, dict):
            continue
        rid = str(item.get("reader_id") or "").strip()
        if not READER_ID_RE.match(rid) or rid in seen:
            continue
        seen.add(rid)
        status = str(item.get("status") or "").strip().lower()
        if status not in READER_STATUSES:
            continue
        raw_code = str(item.get("pairing_code") or "").strip().upper()
        pairing_code = raw_code if PAIRING_CODE_RE.match(raw_code) else None
        raw_device_id = re.sub(r"[^0-9A-Fa-f]", "", str(item.get("device_id") or "")).upper()
        device_id = raw_device_id if DEVICE_ID_RE.match(raw_device_id) and set(raw_device_id) != {"0"} else ""
        cleaned.append({
            "reader_id": rid,
            "name": re.sub(r"\s+", " ", str(item.get("name") or rid)).strip()[:80] or rid,
            "status": status,
            "pairing_code": pairing_code if status == "pending" else None,
            "token_claimed": bool(item.get("token_claimed")),
            "app_version": str(item.get("app_version") or "")[:40],
            "device_id": device_id,
            "created_at": str(item.get("created_at") or "")[:40] or None,
            "approved_at": str(item.get("approved_at") or "")[:40] or None,
            "revoked_at": str(item.get("revoked_at") or "")[:40] or None,
            "last_seen_at": str(item.get("last_seen_at") or "")[:40] or None,
            "last_ip": str(item.get("last_ip") or "")[:64],
        })
    return cleaned


def pending_command_count(key):
    if key is None or key.status != CollectorKey.Status.APPROVED:
        return 0
    return CollectorCommand.objects.filter(
        collector_key=key,
        status__in=(CollectorCommand.Status.PENDING, CollectorCommand.Status.DISPATCHED),
    ).count()


def _command_dict(cmd):
    payload = cmd.payload if isinstance(cmd.payload, dict) else {}
    safe_payload = {k: v for k, v in payload.items() if k != "token_hash"}
    return {
        "id": cmd.pk,
        "kind": cmd.kind,
        "payload": safe_payload,
        "status": cmd.status,
        "error": cmd.error,
        "created_at": stamp(cmd.created_at),
        "created_by": cmd.created_by_name,
        "dispatched_at": stamp(cmd.dispatched_at),
        "completed_at": stamp(cmd.completed_at),
    }


def _apply_command_results(key, results, now):
    if not isinstance(results, list):
        return
    ids = []
    for item in results[:50]:
        if isinstance(item, dict) and isinstance(item.get("id"), int):
            ids.append(item["id"])
    if not ids:
        return
    commands = {
        cmd.pk: cmd
        for cmd in CollectorCommand.objects.select_for_update().filter(collector_key=key, pk__in=ids)
    }
    for item in results[:50]:
        if not isinstance(item, dict) or item.get("id") not in commands:
            continue
        cmd = commands[item["id"]]
        if cmd.status in (CollectorCommand.Status.DONE, CollectorCommand.Status.FAILED):
            continue
        outcome = "done" if item.get("status") == "done" else "failed"
        cmd.status = outcome
        cmd.completed_at = now
        cmd.error = str(item.get("error") or "")[:250] if outcome == "failed" else ""
        if isinstance(item.get("result"), dict):
            cmd.result = {k: v for k, v in item["result"].items() if k != "token"}
        cmd.save(update_fields=["status", "completed_at", "error", "result"])
        rid = (cmd.payload or {}).get("reader_id") or ""
        if outcome == "done":
            label = {
                "reader_approve": f"Approved Pi scanner {rid}",
                "reader_revoke": f"Revoked Pi scanner {rid}",
                "reader_delete": f"Deleted Pi scanner {rid}",
                "reader_rename": f"Renamed Pi scanner {rid}",
                "reader_create": f"Created pre-issued Pi scanner {rid}",
                "readers_sync": "Synced Pi scanner inventory",
                "printers_reconnect": "Reconnected all printer links",
            }.get(cmd.kind, f"Completed collector command {cmd.kind}")
            event(cmd.kind, audit=cmd.kind != "readers_sync", message=label, command_id=cmd.pk, reader_id=rid)
        else:
            event(f"{cmd.kind}_failed", audit=True, message=f"Collector command {cmd.kind} failed: {cmd.error}",
                  command_id=cmd.pk, reader_id=rid, error=cmd.error)


@transaction.atomic
def heartbeat(plugin, key, data):
    if key is None:
        raise PermissionDenied("Enroll the collector key first.")
    now = timezone.now()
    key = CollectorKey.objects.select_for_update().get(pk=key.pk)
    previous_hb = key.heartbeat if isinstance(key.heartbeat, dict) else {}
    states = data.get("printers") if isinstance(data.get("printers"), dict) else {}
    key.last_seen_at = now
    key.collector_version = str(data.get("version") or key.collector_version)[:40]
    try:
        depth = max(0, int(data.get("queue_depth") or 0))
    except (TypeError, ValueError):
        raise ValidationError({"queue_depth": "Send a whole number."})
    hb = {
        "queue_depth": depth,
        "started_at": data.get("started_at"),
        "discovery": data.get("discovery"),
    }
    cleaned_readers = _clean_readers(data.get("readers")) if "readers" in data else None
    if cleaned_readers is not None:
        prev_pending = {
            (row.get("reader_id"), row.get("pairing_code"))
            for row in (previous_hb.get("readers") or [])
            if isinstance(row, dict) and row.get("status") == "pending"
        }
        for row in cleaned_readers:
            if row["status"] == "pending" and (row["reader_id"], row["pairing_code"]) not in prev_pending:
                event("reader_registered", audit=True, reader_id=row["reader_id"], pairing_code=row["pairing_code"],
                      message=f"Pi scanner {row['name']} waiting for approval (code {row['pairing_code']})")
        hb["readers"] = cleaned_readers
        hb["readers_updated_at"] = stamp(now)
    elif "readers" in previous_hb:
        hb["readers"] = previous_hb["readers"]
        hb["readers_updated_at"] = previous_hb.get("readers_updated_at")
    key.heartbeat = hb
    prune = key.last_pruned_at is None or now - key.last_pruned_at > timedelta(days=1)
    if prune:
        key.last_pruned_at = now
    key.save()
    for printer in Printer.objects.select_for_update().filter(serial__in=list(states)):
        state = states[printer.serial] if isinstance(states[printer.serial], dict) else {}
        status = str(state.get("state") or "unknown")[:20]
        detail = str(state.get("detail") or "")[:250]
        if status != printer.status:
            event("status", printer=printer, message=f"{printer.name}: {status}", previous=printer.status, state=status, detail=detail)
            printer.status_at = now
        printer.status = status
        printer.status_detail = detail
        if state.get("last_message_at"):
            try:
                printer.last_message_at = parse_time(state["last_message_at"], "last_message_at")
            except ValidationError:
                pass
        if state.get("firmware"):
            printer.firmware = str(state["firmware"])[:40]
        printer.save()
    commands_out = []
    if key.status == CollectorKey.Status.APPROVED:
        if "command_results" in data:
            _apply_command_results(key, data.get("command_results"), now)
        cutoff = now - COMMAND_REDISPATCH
        pending_cmds = list(
            CollectorCommand.objects.select_for_update()
            .filter(collector_key=key)
            .filter(Q(status=CollectorCommand.Status.PENDING) | Q(status=CollectorCommand.Status.DISPATCHED, dispatched_at__lt=cutoff))
            .order_by("created_at", "pk")[:20]
        )
        for cmd in pending_cmds:
            cmd.status = CollectorCommand.Status.DISPATCHED
            cmd.dispatched_at = now
            cmd.save(update_fields=["status", "dispatched_at"])
            commands_out.append({"id": cmd.pk, "kind": cmd.kind, "payload": cmd.payload})
    if prune:
        prune_history(plugin, now)
    return {"status": key.status, "commands": commands_out}


def prune_history(plugin, now=None):
    now = now or timezone.now()
    cutoff = now - timedelta(days=max(1, setting(plugin, RETENTION_DAYS, 90)))
    deleted, _ = PrinterEvent.objects.filter(audit=False, created_at__lt=cutoff).delete()
    DiscoveredPrinter.objects.filter(last_seen_at__lt=cutoff).delete()
    return deleted


@transaction.atomic
def report_discovered(data):
    entries = data.get("printers")
    if not isinstance(entries, list):
        raise ValidationError({"printers": "Send a list of discovered printers."})
    now = timezone.now()
    for entry in entries[:100]:
        if not isinstance(entry, dict):
            continue
        serial = str(entry.get("serial") or "").strip().upper()
        host = str(entry.get("host") or "").strip()
        if not SERIAL.match(serial) or not HOST.match(host):
            continue
        fields = {
            "host": host,
            "name": str(entry.get("name") or "")[:100],
            "model": str(entry.get("model") or "")[:20],
            "firmware": str(entry.get("firmware") or "")[:40],
            "connect_mode": str(entry.get("connect") or "")[:20],
            "last_seen_at": now,
        }
        DiscoveredPrinter.objects.update_or_create(serial=serial, defaults=fields)
        printer = Printer.objects.select_for_update().filter(serial=serial).first()
        if printer and printer.host != host:
            event("host_changed", audit=True, printer=printer, previous=printer.host, host=host,
                  message=f"{printer.name} moved from {printer.host} to {host} (same serial)")
            printer.host = host
            printer.save(update_fields=["host"])
    return {"received": len(entries)}


def describe_certificate(pem):
    import ssl

    from cryptography import x509
    from cryptography.x509.oid import NameOID

    try:
        der = ssl.PEM_cert_to_DER_cert(pem)
        cert = x509.load_der_x509_certificate(der)
    except (ValueError, TypeError):
        raise ValidationError({"pem": "Send a PEM-encoded certificate."})
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return {
        "sha256": hashlib.sha256(der).hexdigest(),
        "subject": (names[0].value if names else cert.subject.rfc4514_string())[:200],
        "issuer": cert.issuer.rfc4514_string()[:200],
        "pem": ssl.DER_cert_to_PEM_cert(der),
    }


@transaction.atomic
def offer_certificate(data):
    serial = str(data.get("serial") or "").upper()
    printer = Printer.objects.select_for_update().filter(serial=serial).first()
    if printer is None:
        raise NotFound("That printer is not registered.")
    cert = describe_certificate(data.get("pem"))
    if cert["sha256"] == printer.tls_pinned_sha256:
        return {"status": "pinned"}
    if cert["sha256"] != printer.tls_offered_sha256:
        changed = bool(printer.tls_pinned_sha256)
        printer.tls_offered_pem = cert["pem"]
        printer.tls_offered_sha256 = cert["sha256"]
        printer.tls_offered_subject = cert["subject"]
        printer.tls_offered_issuer = cert["issuer"]
        printer.tls_offered_at = timezone.now()
        printer.save()
        event("tls_changed" if changed else "tls_offered", audit=True, printer=printer, sha256=cert["sha256"],
              subject=cert["subject"], issuer=cert["issuer"],
              message=f"{printer.name} presented a {'different ' if changed else ''}certificate awaiting approval")
        if changed:
            notify(None, f"tls-{printer.serial}-{cert['sha256'][:16]}", "Printer certificate changed",
                   f"{printer.name} presented a different TLS certificate. Its connection is blocked until staff approve it.")
    return {"status": "offered"}


# ── Registry (staff) ────────────────────────────────────────────────────────

def clean_serial(value):
    serial = (value or "").strip().upper() if isinstance(value, str) else ""
    if not SERIAL.match(serial):
        raise ValidationError({"serial": "Enter the printer serial number (letters and digits)."})
    return serial


def clean_host(value):
    host = (value or "").strip() if isinstance(value, str) else ""
    if not HOST.match(host):
        raise ValidationError({"host": "Enter the printer's IP address or host name."})
    return host


def set_access_code(printer, value):
    if not isinstance(value, str) or not ACCESS_CODE.match(value.strip()):
        raise ValidationError({"access_code": "Enter the LAN access code shown on the printer."})
    key = approved_key()
    if key is None:
        raise ValidationError({"access_code": "Approve the collector key before entering access codes."})
    printer.access_code_ciphertext = encrypt_for(key, value.strip())
    printer.access_code_key = key
    printer.access_code_set_at = timezone.now()


@transaction.atomic
def create_printer(user, data):
    serial = clean_serial(data.get("serial"))
    if Printer.objects.filter(serial=serial).exists():
        raise ReelConflict("That printer is already registered.")
    discovered = DiscoveredPrinter.objects.filter(serial=serial).first()
    name = (data.get("name") or "").strip() or (discovered.name if discovered else "") or serial
    printer = Printer(
        serial=serial, name=name[:100], host=clean_host(data.get("host") or (discovered.host if discovered else "")),
        model=str(data.get("model") or (discovered.model if discovered else ""))[:20],
        enabled=data.get("enabled", True) is not False, created_by_name=user_name(user),
    )
    if data.get("access_code"):
        set_access_code(printer, data["access_code"])
    printer.save()
    event("printer_added", audit=True, user=user, printer=printer, message=f"Added printer {printer.name}")
    return printer


def lock_printer(serial):
    printer = Printer.objects.select_for_update().filter(serial=(serial or "").upper()).first()
    if printer is None:
        raise NotFound("That printer is not registered.")
    return printer


@transaction.atomic
def update_printer(plugin, user, serial, data):
    printer = lock_printer(serial)
    layout = locations.Layout(plugin, create=True)
    changes = []
    if "name" in data:
        name = (data.get("name") or "").strip()
        if not name:
            raise ValidationError({"name": "Enter a name."})
        printer.name = name[:100]
        changes.append("name")
    if "host" in data:
        printer.host = clean_host(data.get("host"))
        changes.append("host")
    if "enabled" in data:
        printer.enabled = bool(data.get("enabled"))
        changes.append("enabled")
    if data.get("access_code"):
        set_access_code(printer, data["access_code"])
        changes.append("access_code")
    printer.save()
    change = locations.override(layout, printer, data)
    if change:
        changes.append(change)
    if layout.enabled and ("name" in changes or change):
        locations.reconcile_printer(layout, printer)
    if changes:
        event("printer_updated", audit=True, user=user, printer=printer, changes=changes,
              message=f"Updated {printer.name}: {', '.join(changes).replace('_', ' ')}")
    return printer


@transaction.atomic
def delete_printer(plugin, user, serial):
    printer = lock_printer(serial)
    event("printer_removed", audit=True, user=user, serial=printer.serial, message=f"Removed printer {printer.name}")
    layout = locations.Layout(plugin, create=True)
    reels = list(Slot.objects.filter(printer=printer, reel__isnull=False).values_list("reel_id", flat=True))
    units = list(AmsUnit.objects.select_for_update().filter(printer=printer))
    for unit in units:
        detach_unit(unit, timezone.now())
    Slot.objects.filter(printer=printer, reel__isnull=False).update(reel=None, reel_source="", reel_since=None)
    locations.apply_moves(layout, {}, reels, user=user)
    if layout.enabled:
        for unit in units:
            locations.ams_location(layout, unit)
    printer.delete()


@transaction.atomic
def request_test(user, serial):
    printer = lock_printer(serial)
    printer.test_requested_at = timezone.now()
    printer.save(update_fields=["test_requested_at"])
    return printer


@transaction.atomic
def approve_certificate(user, serial, sha256):
    printer = lock_printer(serial)
    if not printer.tls_offered_sha256 or printer.tls_offered_sha256 != (sha256 or "").strip().lower():
        raise ReelConflict("The certificate changed since it was shown. Refresh and compare it again.")
    previous = printer.tls_pinned_sha256
    printer.tls_pinned_pem = printer.tls_offered_pem
    printer.tls_pinned_sha256 = printer.tls_offered_sha256
    printer.tls_pinned_subject = printer.tls_offered_subject
    printer.tls_pinned_at = timezone.now()
    printer.tls_pinned_by_name = user_name(user)
    printer.tls_offered_pem = printer.tls_offered_sha256 = printer.tls_offered_subject = printer.tls_offered_issuer = ""
    printer.tls_offered_at = None
    printer.save()
    event("tls_approved", audit=True, user=user, printer=printer, sha256=printer.tls_pinned_sha256, previous=previous,
          message=f"Approved the TLS certificate for {printer.name}")
    return printer


@transaction.atomic
def dismiss_discovered(user, serial):
    updated = DiscoveredPrinter.objects.filter(serial=(serial or "").upper()).update(dismissed=True)
    if not updated:
        raise NotFound("That discovered printer is no longer listed.")


@transaction.atomic
def update_ams(plugin, user, pk, data):
    unit = AmsUnit.objects.select_for_update().filter(pk=pk).first()
    if unit is None:
        raise NotFound("That AMS unit does not exist.")
    layout = locations.Layout(plugin, create=True)
    changes = []
    reels = []
    if "name" in data:
        unit.name = (data.get("name") or "").strip()[:100]
        changes.append("name")
    if "retired" in data:
        retire = bool(data.get("retired"))
        if retire and not unit.retired:
            # A retired AMS is off the printer: its reels wait to be shelved and its location is parked.
            reels = list(Slot.objects.filter(ams=unit, reel__isnull=False).values_list("reel_id", flat=True))
            detach_unit(unit, timezone.now())
        unit.retired = retire
        changes.append("retired" if unit.retired else "restored")
    unit.save()
    change = locations.override(layout, unit, data)
    if change:
        changes.append(change)
    locations.apply_moves(layout, {}, reels, user=user)
    if layout.enabled and changes:
        locations.ams_location(layout, unit)
        for slot in Slot.objects.filter(ams=unit).select_related("printer", "ams__printer"):
            locations.slot_location(layout, slot)
    event("ams_updated", audit=True, user=user, printer=unit.printer, changes=changes, unit=unit.key,
          message=f"Updated {ams_label(unit)}: {', '.join(changes)}")
    return unit


@transaction.atomic
def update_slot(plugin, user, pk, data):
    slot = Slot.objects.select_for_update(of=("self",)).select_related("ams", "printer").filter(pk=pk).first()
    if slot is None:
        raise NotFound("That slot does not exist.")
    layout = locations.Layout(plugin, create=True)
    changes = []
    if "name" in data:
        slot.name = (data.get("name") or "").strip()[:100]
        changes.append("name")
    if "verified" in data:
        slot.verified = bool(data.get("verified"))
        changes.append("verified" if slot.verified else "unverified")
    if "excluded" in data:
        slot.excluded = bool(data.get("excluded"))
        changes.append("excluded" if slot.excluded else "included")
        if slot.excluded:
            clear_placement(slot)
            clear_identity(slot)
    slot.save()
    change = locations.override(layout, slot, data, slot=True)
    if change:
        changes.append(change)
    if layout.enabled and ("name" in changes or change):
        location = locations.slot_location(layout, slot)
        if change and slot.reel_id and location is not None:
            reel = FilamentReel.objects.select_for_update().get(pk=slot.reel_id)
            locations.move_reel(layout, reel, location, user=user, reason=f"Slot location changed for {slot_label(slot)}")
    event("slot_updated", audit=True, user=user, printer=slot.printer, slot=slot, changes=changes,
          message=f"Updated {slot_label(slot)}: {', '.join(changes)}")
    return slot


# ── Labels ──────────────────────────────────────────────────────────────────

def ams_label(unit):
    if unit.name:
        return unit.name
    kind = AMS_KINDS.get(unit.kind, "AMS")
    if unit.ams_index is None:
        return f"{kind} {unit.serial[-4:]}" if unit.serial else kind
    position = unit.ams_index - 127 if unit.ams_index >= 128 else unit.ams_index + 1
    return f"{kind} {position}"


def slot_label(slot):
    printer = slot.printer.name if slot.printer else "Unattached"
    if slot.kind == Slot.Kind.EXTERNAL:
        # Bambu numbers the main (right) external holder 255 and the deputy (left) holder 254.
        place = {255: "External", 254: "External left"}.get(slot.tray, f"External {slot.tray}")
    else:
        place = f"{ams_label(slot.ams) if slot.ams else 'AMS'} slot {slot.tray + 1}"
    base = f"{printer} \u203a {place}"
    return f"{slot.name} ({base})" if slot.name else base


# ── Observation ingest (collector) ──────────────────────────────────────────

def clean_identity(value, length):
    value = (value or "").strip().upper() if isinstance(value, str) else ""
    if not value or not HEX.match(value) or set(value) == {"0"}:
        return ""
    return value[:length]


def clean_colors(values, primary=""):
    out = []
    for item in (values if isinstance(values, list) else []):
        value = str(item or "").strip().lstrip("#").upper()[:8]
        if COLOR_HEX.match(value) and value != "00000000" and value not in out:
            out.append(value)
            if len(out) >= 8:
                break
    if not out:
        fallback = str(primary or "").strip().lstrip("#").upper()[:8]
        if COLOR_HEX.match(fallback) and fallback != "00000000":
            out.append(fallback)
    return out


def clean_snapshot(data):
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValidationError({"schema": f"Send schema {SCHEMA} observations."})
    serial = clean_serial(data.get("printer"))
    observed_at = parse_time(data.get("observed_at"), "observed_at")
    ams = []
    for entry in data.get("ams") or []:
        if not isinstance(entry, dict) or not isinstance(entry.get("index"), int):
            raise ValidationError({"ams": "Each AMS needs a numeric index."})
        ams.append({
            "index": entry["index"],
            "serial": str(entry.get("serial") or "").strip().upper()[:40],
            "kind": str(entry.get("kind") or "")[:20],
            "humidity": entry.get("humidity") if isinstance(entry.get("humidity"), int) else None,
            "temperature": entry.get("temperature") if isinstance(entry.get("temperature"), (int, float)) else None,
        })
    indexes = {entry["index"] for entry in ams}
    slots = []
    for entry in data.get("slots") or []:
        if not isinstance(entry, dict) or entry.get("kind") not in ("ams", "external") or not isinstance(entry.get("tray"), int):
            raise ValidationError({"slots": "Each slot needs a kind (ams or external) and a numeric tray."})
        if entry["kind"] == "ams" and entry.get("ams_index") not in indexes:
            raise ValidationError({"slots": "AMS slots must reference a reported AMS index."})
        remain = entry.get("remain")
        valid_remain = (
            isinstance(remain, int) and not isinstance(remain, bool) and 0 <= remain <= 100
            and entry.get("remain_status") in (None, "done")
        )
        uuid = clean_identity(entry.get("tray_uuid"), 64)
        tag = clean_identity(entry.get("tag_uid"), 64)
        raw_color = str(entry.get("color") or "")[:12]
        colors = clean_colors(entry.get("colors"), raw_color)
        if not raw_color and colors:
            raw_color = colors[0]
        metadata = {
            key: entry.get(key) for key in ("tray_info_idx", "weight", "diameter", "remain_g", "nozzle_temp_min", "nozzle_temp_max")
            if entry.get(key) not in (None, "")
        }
        if colors:
            metadata["colors"] = colors
        slots.append({
            "kind": entry["kind"],
            "ams_index": entry.get("ams_index"),
            "tray": entry["tray"],
            "present": entry.get("present") is True,
            "identity": (UUID_NS, uuid) if uuid else ((TAG_NS, tag) if tag else None),
            "tag_uid": tag,
            "material": str(entry.get("material") or "")[:40],
            "sub_brand": str(entry.get("sub_brand") or "")[:80],
            "color": raw_color,
            "remain": remain if valid_remain else None,
            "metadata": metadata,
        })
    return {"serial": serial, "observed_at": observed_at, "ams": ams, "slots": slots,
            "firmware": str(data.get("firmware") or "")[:40], "model": str(data.get("model") or "")[:20]}


def detach_unit(unit, now):
    AmsAttachment.objects.filter(unit=unit, detached_at__isnull=True).update(detached_at=now)
    Slot.objects.filter(ams=unit).update(
        printer=None, present=None, reel=None, reel_source=Slot.Source.NONE, reel_since=None,
        identity_ns="", identity="", session_remain=None,
    )
    unit.printer = None
    unit.ams_index = None
    unit.missing_since = None
    unit.save(update_fields=["printer", "ams_index", "missing_since"])


def sync_units(printer, entries, now):
    """Attach reported AMS units. Returns them by index, plus units that changed printer or position."""
    units = {}
    moved = []
    for entry in entries:
        serial = entry["serial"]
        key = f"sn:{serial}" if serial else f"pos:{printer.serial}:{entry['index']}"
        unit, created = AmsUnit.objects.select_for_update().get_or_create(
            key=key, defaults={"serial": serial, "position_identified": not serial, "kind": entry["kind"]},
        )
        if unit.printer_id != printer.pk or unit.ams_index != entry["index"]:
            previous = unit.printer
            AmsAttachment.objects.filter(unit=unit, detached_at__isnull=True).update(detached_at=now)
            AmsAttachment.objects.create(unit=unit, printer=printer, printer_serial=printer.serial, ams_index=entry["index"], attached_at=now)
            if previous is not None and previous.pk != printer.pk:
                event("ams_moved", audit=True, printer=printer, unit=unit.key, previous=previous.serial,
                      message=f"{ams_label(unit)} moved from {previous.name} to {printer.name}")
            else:
                event("ams_attached", audit=created or unit.printer_id is None, printer=printer, unit=unit.key,
                      message=f"{ams_label(unit)} attached to {printer.name}")
            unit.printer = printer
            unit.ams_index = entry["index"]
            moved.append(unit)
        if unit.missing_since is not None:
            unit.missing_since = None
            event("ams_returned", printer=printer, unit=unit.key, message=f"{ams_label(unit)} is reporting again on {printer.name}")
        if unit.retired:
            unit.retired = False
            event("ams_reappeared", audit=True, printer=printer, unit=unit.key,
                  message=f"Retired {ams_label(unit)} was seen again on {printer.name}")
        unit.kind = entry["kind"] or unit.kind
        unit.humidity = entry["humidity"]
        unit.temperature = Decimal(str(entry["temperature"])).quantize(Decimal("0.1")) if entry["temperature"] is not None else None
        unit.last_seen_at = now
        unit.save()
        units[entry["index"]] = unit
    current = {unit.pk for unit in units.values()}
    # An AMS missing from a snapshot may be unplugged or just not reporting: keep its slots and
    # placements as they were and show them as unknown until it reappears here or on another printer.
    for unit in AmsUnit.objects.select_for_update().filter(printer=printer, missing_since__isnull=True).exclude(pk__in=current):
        event("ams_missing", printer=printer, unit=unit.key, message=f"{ams_label(unit)} is not reporting on {printer.name}")
        unit.missing_since = now
        unit.save(update_fields=["missing_since"])
    return units, moved


def clear_placement(slot):
    slot.reel = None
    slot.reel_source = Slot.Source.NONE
    slot.reel_since = None


def clear_identity(slot):
    slot.identity_ns = ""
    slot.identity = ""
    slot.session_remain = None
    slot.notified_identity = ""
    slot.notified_at = None


def is_live(slot, now, window):
    """A slot is currently claiming its identity if its printer's latest snapshot included it and is fresh."""
    printer = slot.printer
    return (
        printer is not None and slot.observed_at is not None and printer.observed_at == slot.observed_at
        and now - slot.observed_at <= window and not slot.excluded
    )


def place(slot, reel, source, when):
    if slot.reel_id == reel.pk and slot.reel_source == source:
        return False
    for other in Slot.objects.select_for_update().filter(reel=reel).exclude(pk=slot.pk):
        event("reel_moved", slot=other, reel=reel, message=f"{reel.code} left {slot_label(other)}")
        clear_placement(other)
        other.save()
    slot.reel = reel
    slot.reel_source = source
    slot.reel_since = when
    slot.session_remain = None
    return True


def excluded_reel(reel):
    return AutoRemainingExclusion.objects.filter(Q(reel=reel) | Q(part_id=reel.part_id, part__isnull=False)).exists()


def write_printer_reading(plugin, slot, reel, remain, observed_at):
    fraction = (Decimal(remain) / 100).quantize(FRACTION_PLACES)
    label = slot_label(slot)
    reading = RemainingReading.objects.create(
        reel=reel, recorded_by=None, recorded_by_name=f"Printer {slot.printer.name}"[:150],
        mode=RemainingReading.Mode.PERCENT, entered_value=Decimal(remain), fraction=fraction,
        source="printer", observed_at=observed_at, slot_label=label[:200],
    )
    record_event(reel, ReelEvent.Action.REMAINING, None, source="printer",
                 after={"mode": "percent", "value": str(remain), "fraction": num(fraction), "slot": label})
    return reading


def maybe_write(plugin, slot, reel, obs, observed_at, fresh):
    """Store a printer estimate on a new insertion or when the value changes within one insertion."""
    remain = obs["remain"]
    if remain is None or not fresh or reel.status != FilamentReel.Status.ACTIVE:
        return None
    if slot.session_remain is not None and slot.session_remain == remain:
        return None
    # Only remember the value once stored, so enabling estimates later still records the current one.
    if not auto_enabled(plugin) or excluded_reel(reel):
        return None
    slot.session_remain = remain
    return write_printer_reading(plugin, slot, reel, remain, observed_at)


def notify_slot(plugin, slot, identity, now, title, message):
    reminder = setting(plugin, REMINDER_HOURS, 0)
    due = slot.notified_identity != identity or (
        reminder > 0 and slot.notified_at is not None and now - slot.notified_at >= timedelta(hours=reminder)
    )
    if not due:
        return
    slot.notified_identity = identity
    slot.notified_at = now
    notify(plugin, f"slot-{slot.pk}-{identity}-{int(now.timestamp())}", title, message)


def process_slot(plugin, printer, units, obs, observed_at, now, fresh, window):
    if obs["kind"] == "ams":
        unit = units[obs["ams_index"]]
        key = f"ams:{unit.key}:{obs['tray']}"
    else:
        unit = None
        key = f"ext:{printer.serial}:{obs['tray']}"
    slot, created = Slot.objects.select_for_update().get_or_create(
        key=key, defaults={"kind": obs["kind"], "tray": obs["tray"], "printer": printer, "ams": unit},
    )
    slot.printer = printer
    slot.ams = unit
    slot.observed_at = observed_at
    if slot.excluded:
        slot.present = None
        slot.save()
        return
    was_present = slot.present
    previous = (slot.identity_ns, slot.identity)
    if not obs["present"]:
        slot.identity_pending_since = None
        if was_present:
            event("removed", printer=printer, slot=slot, reel=slot.reel, message=f"{slot_label(slot)} is empty")
        clear_identity(slot)
        clear_placement(slot)
        slot.present = False
        slot.material = slot.sub_brand = slot.color = ""
        slot.remain = None
        slot.metadata = {}
        slot.save()
        return

    identity = obs["identity"] or ("", "")
    if not identity[1] and previous[1] and was_present is True:
        # A tagged spool that is suddenly read without its tag is usually a missed read: keep it
        # for one freshness window before treating it as a different spool.
        pending = slot.identity_pending_since or observed_at
        if observed_at - pending <= window:
            slot.identity_pending_since = pending
            slot.remain = obs["remain"] if obs["remain"] is not None else slot.remain
            slot.save()
            return
    slot.identity_pending_since = None
    new_insertion = was_present is not True or identity != previous
    slot.present = True
    slot.material, slot.sub_brand, slot.color = obs["material"], obs["sub_brand"], obs["color"]
    slot.remain = obs["remain"]
    slot.metadata = obs["metadata"]
    if new_insertion:
        slot.inserted_at = observed_at
        slot.session_remain = None
        if previous[1] or slot.reel_source == Slot.Source.RFID or identity[1]:
            clear_placement(slot)
        event("inserted", printer=printer, slot=slot, identity=identity[1][-8:],
              message=f"{obs['material'] or 'Filament'} loaded in {slot_label(slot)}")
    slot.identity_ns, slot.identity = identity
    if identity != previous:
        slot.notified_identity = ""
        slot.notified_at = None

    if not identity[1]:
        if slot.reel_source == Slot.Source.RFID:
            clear_placement(slot)
        slot.save()
        return

    tag, _ = ObservedTag.objects.select_for_update().get_or_create(namespace=identity[0], identifier=identity[1])
    tag.last_seen_at = observed_at
    tag.last_slot = slot
    tag.metadata = {"material": obs["material"], "sub_brand": obs["sub_brand"], "color": obs["color"],
                    "tag_uid": obs["tag_uid"], **obs["metadata"]}
    tag.save()

    conflict = False
    others = Slot.objects.select_for_update(of=("self",)).select_related("printer").filter(
        identity_ns=identity[0], identity=identity[1],
    ).exclude(pk=slot.pk)
    for other in others:
        if is_live(other, now, window):
            conflict = True
            continue
        event("tag_moved", slot=other, identity=identity[1][-8:], message=f"Tag left {slot_label(other)} for {slot_label(slot)}")
        clear_identity(other)
        clear_placement(other)
        other.present = None
        other.save()

    link = ReelTag.objects.select_related("reel").filter(namespace=identity[0], identifier=identity[1], active=True).first()
    label = slot_label(slot)
    if conflict:
        clear_placement(slot)
        slot.session_remain = None
        notify_slot(plugin, slot, identity[1], now, "Filament tag conflict",
                    f"The same filament tag is reported in {label} and another slot. No estimates are saved until it is resolved.")
        slot.save()
        return
    if link is None:
        clear_placement(slot)
        notify_slot(plugin, slot, identity[1], now, "Unlinked filament tag",
                    f"{obs['sub_brand'] or obs['material'] or 'A spool'} in {label} has a tag that is not linked to a Reel ID.")
        slot.save()
        return
    reel = link.reel
    if reel.status != FilamentReel.Status.ACTIVE:
        clear_placement(slot)
        notify_slot(plugin, slot, identity[1], now, "Retired reel loaded",
                    f"{label} holds the tag of {reel.get_status_display().lower()} reel {reel.code}. Reverse the retirement or relink the tag.")
        slot.save()
        return
    if place(slot, reel, Slot.Source.RFID, observed_at):
        event("placed", printer=printer, slot=slot, reel=reel, message=f"{reel.code} is in {label}")
    maybe_write(plugin, slot, reel, obs, observed_at, fresh)
    slot.save()


@transaction.atomic
def ingest(plugin, data):
    obs = clean_snapshot(data)
    printer = Printer.objects.select_for_update().filter(serial=obs["serial"]).first()
    if printer is None:
        raise NotFound("That printer is not registered.")
    now = timezone.now()
    if obs["observed_at"] > now + FUTURE_SKEW:
        raise ValidationError({"observed_at": "The observation time is in the future. Check the collector's clock."})
    if printer.observed_at is not None and obs["observed_at"] <= printer.observed_at:
        return {"status": "stale"}
    window = fresh_window(plugin)
    fresh = now - obs["observed_at"] <= window
    printer.observed_at = obs["observed_at"]
    if obs["firmware"]:
        printer.firmware = obs["firmware"]
    if obs["model"] and not printer.model:
        printer.model = obs["model"]
    printer.save()
    before = locations.placements()
    units, moved = sync_units(printer, obs["ams"], now)
    for slot in obs["slots"]:
        process_slot(plugin, printer, units, slot, obs["observed_at"], now, fresh, window)
    layout = locations.Layout(plugin, create=locations.auto_enabled(plugin))
    if layout.enabled:
        for unit in moved:
            locations.ams_location(layout, unit)
    placed, departed = locations.diff_placements(before)
    # Without slot locations this still opens sealed reels that were loaded.
    locations.apply_moves(layout, placed, departed, actor=f"Printer {printer.name}")
    if layout.enabled:
        locations.remind(plugin, layout)
    # Report live unlinked tags so bambu_collector can wake Pi readers immediately when spools load.
    linked_pairs = set(ReelTag.objects.filter(active=True).values_list("namespace", "identifier"))
    live_unlinked = []
    for slot in Slot.objects.filter(printer=printer, present=True).exclude(identity=""):
        if (slot.identity_ns, slot.identity) not in linked_pairs:
            live_unlinked.append({
                "namespace": slot.identity_ns,
                "identifier": slot.identity,
                "slot_label": slot_label(slot),
                "printer": printer.name,
                "material": slot.material or "",
                "sub_brand": slot.sub_brand or "",
                "color": slot.color or "",
            })
    return {"status": "stored", "fresh": fresh, "unlinked_live": live_unlinked}


# ── Notifications ───────────────────────────────────────────────────────────

def notify(plugin, uid, title, message):
    """Send an InvenTree notification after commit. Failures never block ingest."""
    from django.contrib.auth.models import Group

    targets = []
    group_id = setting(plugin, NOTIFY_GROUP, 0) if plugin else 0
    if group_id:
        group = Group.objects.filter(pk=group_id).first()
        targets = [group] if group else []
    if not targets:
        targets = list(get_user_model().objects.filter(is_active=True, is_staff=True))

    def send():
        try:
            from common.notifications import trigger_notification

            trigger_notification(
                None, "tileview.printers", notification_uid=f"tileview-{uid}", check_recent=False, targets=targets,
                context={"name": title, "message": message},
            )
        except Exception:  # pragma: no cover - notification plugins are best effort
            logger.exception("Part Tiles printer notification failed")

    transaction.on_commit(send)


# ── Tags, manual placement and exclusions (stock change permission) ─────────

def clean_tag(data):
    namespace = data.get("namespace")
    if namespace not in NAMESPACES:
        raise ValidationError({"namespace": "Unknown tag namespace."})
    identifier = clean_identity(data.get("identifier"), 64)
    if not identifier:
        raise ValidationError({"identifier": "Enter the tag identifier."})
    return namespace, identifier


@transaction.atomic
def link_tag(plugin, user, data):
    namespace, identifier = clean_tag(data)
    reel = lock_reel(data.get("code"))
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Tags can only be linked to active reels.")
    existing = ReelTag.objects.select_for_update().filter(namespace=namespace, identifier=identifier, active=True).first()
    if existing is not None:
        raise ReelConflict(f"This tag is already linked to {existing.reel.code}. Unlink it first.")
    reel_tag = ReelTag.objects.select_for_update().filter(reel=reel, active=True).first()
    if reel_tag is not None:
        raise ReelConflict(f"Reel {reel.code} already has RFID tag \u2026{reel_tag.identifier[-8:]} linked. Unlink it first.")
    link = ReelTag.objects.create(namespace=namespace, identifier=identifier, reel=reel, linked_by=user, linked_by_name=user_name(user))
    clear_fields = []
    if reel.no_rfid_tag_at is not None:
        reel.no_rfid_tag_at = None
        clear_fields.append("no_rfid_tag_at")
    if reel.rfid_deferred_at is not None:
        reel.rfid_deferred_at = None
        clear_fields.append("rfid_deferred_at")
    if clear_fields:
        reel.save(update_fields=clear_fields)
    event("tag_linked", audit=True, user=user, reel=reel, namespace=namespace, identifier=identifier,
          message=f"Linked tag \u2026{identifier[-8:]} to {reel.code}")
    record_event(reel, ReelEvent.Action.TAGGED, user, source="printers", after={"tag": f"{namespace}:{identifier}"})
    now = timezone.now()
    window = fresh_window(plugin)
    live = [slot for slot in Slot.objects.select_for_update(of=("self",)).select_related("printer").filter(namespace_filter(namespace, identifier))
            if is_live(slot, now, window)]
    if len(live) == 1:
        slot = live[0]
        place(slot, reel, Slot.Source.RFID, now)
        maybe_write(plugin, slot, reel, {"remain": slot.remain}, slot.observed_at, True)
        slot.save()
        locations.to_slot(locations.Layout(plugin, create=True), reel, slot, user=user)
    return link


def namespace_filter(namespace, identifier):
    return Q(identity_ns=namespace, identity=identifier, present=True)


@transaction.atomic
def unlink_tag(user, data):
    namespace, identifier = clean_tag(data)
    reason = require_text(data.get("reason"), "reason")
    link = ReelTag.objects.select_for_update(of=("self",)).select_related("reel").filter(
        namespace=namespace, identifier=identifier, active=True,
    ).first()
    if link is None:
        raise NotFound("That tag is not linked.")
    link.active = False
    link.unlinked_at = timezone.now()
    link.unlinked_by_name = user_name(user)
    link.unlink_reason = reason
    link.save()
    for slot in Slot.objects.select_for_update().filter(reel=link.reel, reel_source=Slot.Source.RFID):
        clear_placement(slot)
        slot.save()
    event("tag_unlinked", audit=True, user=user, reel=link.reel, namespace=namespace, identifier=identifier, reason=reason,
          message=f"Unlinked tag \u2026{identifier[-8:]} from {link.reel.code}")
    record_event(link.reel, ReelEvent.Action.UNTAGGED, user, source="printers", reason=reason,
                 before={"tag": f"{namespace}:{identifier}"})
    return link


@transaction.atomic
def assign_slot(plugin, user, pk, code):
    slot = Slot.objects.select_for_update(of=("self",)).select_related("printer", "ams").filter(pk=pk).first()
    if slot is None:
        raise NotFound("That slot does not exist.")
    if slot.excluded:
        raise ReelConflict("This slot is excluded from tracking.")
    if slot.present is not True or slot.identity:
        raise ReelConflict("Manual assignment is only for occupied slots without a readable tag.")
    reel = lock_reel(code)
    if reel.status != FilamentReel.Status.ACTIVE:
        raise ReelConflict("Only active reels can be assigned to a slot.")
    elsewhere = Slot.objects.filter(reel=reel, reel_source=Slot.Source.RFID).exclude(pk=slot.pk).first()
    if elsewhere is not None:
        raise ReelConflict(f"{reel.code} is reported by its tag in {slot_label(elsewhere)}.")
    place(slot, reel, Slot.Source.MANUAL, timezone.now())
    slot.save()
    locations.to_slot(locations.Layout(plugin, create=True), reel, slot, user=user)
    event("slot_assigned", audit=True, user=user, printer=slot.printer, slot=slot, reel=reel,
          message=f"Assigned {reel.code} to {slot_label(slot)}")
    return slot


@transaction.atomic
def clear_slot(plugin, user, pk):
    slot = Slot.objects.select_for_update(of=("self",)).select_related("printer", "ams").filter(pk=pk).first()
    if slot is None or slot.reel_id is None:
        raise NotFound("That slot has no assigned reel.")
    if slot.reel_source != Slot.Source.MANUAL:
        raise ReelConflict("Only manual assignments can be cleared. Unlink the tag instead.")
    reel = slot.reel
    clear_placement(slot)
    slot.save()
    locations.apply_moves(locations.Layout(plugin, create=True), {}, [reel.pk], user=user)
    event("slot_cleared", audit=True, user=user, printer=slot.printer, slot=slot, reel=reel,
          message=f"Cleared {reel.code} from {slot_label(slot)}")
    return slot


def parse_enabled(data):
    value = data.get("enabled")
    if not isinstance(value, bool):
        raise ValidationError({"enabled": "Send true or false."})
    return value


@transaction.atomic
def set_reel_auto(user, code, data):
    enabled = parse_enabled(data)
    reel = lock_reel(code)
    current = AutoRemainingExclusion.objects.filter(reel=reel).first()
    if enabled and current:
        current.delete()
    elif not enabled and current is None:
        AutoRemainingExclusion.objects.create(reel=reel, created_by_name=user_name(user), reason=(data.get("reason") or "")[:500])
    else:
        return reel
    event("auto_remaining", audit=True, user=user, reel=reel, enabled=enabled,
          message=f"Printer estimates {'re-enabled' if enabled else 'disabled'} for {reel.code}")
    return reel


@transaction.atomic
def set_part_auto(user, scope, part_pk, data):
    from part.models import Part

    enabled = parse_enabled(data)
    part = Part.objects.filter(pk=part_pk).first()
    if part is None or not scope.part_in_scope(part):
        raise NotFound("That part is not in the filament category.")
    current = AutoRemainingExclusion.objects.select_for_update().filter(part=part).first()
    if enabled and current:
        current.delete()
    elif not enabled and current is None:
        AutoRemainingExclusion.objects.create(part=part, created_by_name=user_name(user), reason=(data.get("reason") or "")[:500])
    else:
        return part
    event("auto_remaining", audit=True, user=user, enabled=enabled, part=part.pk,
          message=f"Printer estimates {'re-enabled' if enabled else 'disabled'} for {part.full_name}")
    return part


# ── Read payloads ───────────────────────────────────────────────────────────

def excluded_part_ids(part_ids):
    return set(AutoRemainingExclusion.objects.filter(part_id__in=list(part_ids)).values_list("part_id", flat=True))


def reel_placements(reel_ids, plugin):
    now, window = timezone.now(), fresh_window(plugin)
    return {
        slot.reel_id: {
            "slot": slot.pk, "kind": slot.kind, "label": slot_label(slot), "source": slot.reel_source, "since": stamp(slot.reel_since),
            "observed_at": stamp(slot.observed_at), "printer": slot.printer.name if slot.printer else None,
            "seen": slot.present is True and is_live(slot, now, window) and slot.printer.enabled,
            "location": slot.location_id,
        }
        for slot in Slot.objects.filter(reel_id__in=reel_ids).select_related("printer", "ams")
    }


def reel_info(reels, plugin):
    """Batch printer facts for reel payloads: tags, current slot and estimate exclusions."""
    reel_ids = [reel.pk for reel in reels]
    info = {pk: {"tags": [], "placement": None, "auto_remaining": {"reel_excluded": False, "part_excluded": False}}
            for pk in reel_ids}
    if not reel_ids:
        return info
    for tag in ReelTag.objects.filter(reel_id__in=reel_ids, active=True).order_by("pk"):
        info[tag.reel_id]["tags"].append({"namespace": tag.namespace, "identifier": tag.identifier,
                                          "linked_at": stamp(tag.linked_at), "linked_by": tag.linked_by_name})
    for pk, placement in reel_placements(reel_ids, plugin).items():
        info[pk]["placement"] = placement
    for pk in AutoRemainingExclusion.objects.filter(reel_id__in=reel_ids).values_list("reel_id", flat=True):
        info[pk]["auto_remaining"]["reel_excluded"] = True
    parts = excluded_part_ids({reel.part_id for reel in reels if reel.part_id})
    for reel in reels:
        if reel.part_id in parts:
            info[reel.pk]["auto_remaining"]["part_excluded"] = True
    return info


def slot_state(slot, reel_by_identity, live_counts, now, window):
    if slot.excluded:
        return "excluded"
    if slot.present is None or slot.observed_at is None or (slot.ams_id and slot.ams.missing_since):
        return "unknown"
    if slot.printer is None or slot.printer.observed_at != slot.observed_at or now - slot.observed_at > window:
        return "stale"
    if not slot.present:
        return "empty"
    if not slot.identity:
        return "manual" if slot.reel_source == Slot.Source.MANUAL else "no_identity"
    if live_counts.get((slot.identity_ns, slot.identity), 0) > 1:
        return "conflict"
    link = reel_by_identity.get((slot.identity_ns, slot.identity))
    if link is None:
        return "unlinked"
    if link.status != FilamentReel.Status.ACTIVE:
        return "retired_conflict"
    return "linked"


def reel_brief(reel):
    if reel is None:
        return None
    return {"code": reel.code, "part": reel.part_pk, "part_name": reel.part_name, "status": reel.status}


def location_brief(owner):
    if not owner.location_id:
        return None
    return {"pk": owner.location_id, "name": owner.location.name, "path": location_name(owner.location),
            "managed": owner.location_managed}


def slot_payload(slot, reel_by_identity, live_counts, now, window, stock=None):
    """``stock`` holds {"items": {item pk: location pk}, "at": {location pk: [stock rows]}} for location facts."""
    link = reel_by_identity.get((slot.identity_ns, slot.identity)) if slot.identity else None
    stock = stock or {"items": {}, "at": {}}
    reel_item = slot.reel.stock_item_id if slot.reel_id else None
    reel_location = stock["items"].get(reel_item)
    return {
        "pk": slot.pk,
        "key": slot.key,
        "kind": slot.kind,
        "tray": slot.tray,
        "label": slot_label(slot),
        "name": slot.name,
        "verified": slot.verified,
        "excluded": slot.excluded,
        "state": slot_state(slot, reel_by_identity, live_counts, now, window),
        "present": slot.present,
        "material": slot.material,
        "sub_brand": slot.sub_brand,
        "color": slot.color,
        "colors": (slot.metadata or {}).get("colors") or ([slot.color] if slot.color else []),
        "remain": slot.remain,
        "observed_at": stamp(slot.observed_at),
        "inserted_at": stamp(slot.inserted_at),
        "identity": {"namespace": slot.identity_ns, "identifier": slot.identity} if slot.identity else None,
        "reel": reel_brief(slot.reel) if slot.reel_id else None,
        "reel_source": slot.reel_source,
        "tag_reel": reel_brief(link),
        "identity_pending": bool(slot.identity_pending_since),
        "location": location_brief(slot),
        "location_mismatch": bool(slot.location_id and reel_item and reel_location is not None
                                  and reel_location != slot.location_id),
        "foreign_stock": [row for row in stock["at"].get(slot.location_id, []) if row["pk"] != reel_item],
    }


def printer_payload(printer, key, staff):
    payload = {
        "serial": printer.serial,
        "name": printer.name,
        "model": printer.model,
        "model_label": MODELS.get(printer.model, printer.model),
        "enabled": printer.enabled,
        "status": printer.status,
        "status_detail": printer.status_detail,
        "status_at": stamp(printer.status_at),
        "last_message_at": stamp(printer.last_message_at),
        "observed_at": stamp(printer.observed_at),
        "firmware": printer.firmware,
        "location": location_brief(printer),
    }
    if staff:
        payload.update({
            "host": printer.host,
            "access_code": "set" if access_code_ready(printer, key) else ("stale" if printer.access_code_ciphertext else "missing"),
            "access_code_set_at": stamp(printer.access_code_set_at),
            "tls": {
                "pinned": {"sha256": printer.tls_pinned_sha256, "subject": printer.tls_pinned_subject,
                           "at": stamp(printer.tls_pinned_at), "by": printer.tls_pinned_by_name} if printer.tls_pinned_sha256 else None,
                "offered": {"sha256": printer.tls_offered_sha256, "subject": printer.tls_offered_subject,
                            "issuer": printer.tls_offered_issuer, "at": stamp(printer.tls_offered_at),
                            "subject_matches": printer.tls_offered_subject.upper() == printer.serial} if printer.tls_offered_sha256 else None,
            },
            "test_requested_at": stamp(printer.test_requested_at),
        })
    return payload


def slot_stock(slots):
    """Where placed reels' stock is, and what in-stock items sit in each slot location."""
    from stock.models import StockItem

    item_pks = [slot.reel.stock_item_id for slot in slots if slot.reel_id and slot.reel.stock_item_id]
    location_pks = [slot.location_id for slot in slots if slot.location_id]
    items = dict(StockItem.objects.filter(pk__in=item_pks).values_list("pk", "location_id"))
    at = {}
    rows = StockItem.objects.filter(StockItem.IN_STOCK_FILTER, location_id__in=location_pks).select_related("part")
    reels = dict(FilamentReel.objects.filter(stock_item__location_id__in=location_pks, status=FilamentReel.Status.ACTIVE)
                 .values_list("stock_item_id", "code"))
    for item in rows:
        at.setdefault(item.location_id, []).append({
            "pk": item.pk, "part": item.part_id, "part_name": item.part.full_name, "quantity": num(item.quantity),
            "reel": reels.get(item.pk),
        })
    return {"items": items, "at": at}


def health(plugin, now=None):
    """Collector and printer problems for the dashboard banner. Empty when nothing is configured."""
    now = now or timezone.now()
    window = fresh_window(plugin)
    printers = list(Printer.objects.filter(enabled=True))
    if not printers:
        return {"configured": False, "problems": []}
    key = approved_key()
    problems = []
    if key is None:
        problems.append("The printer collector is not approved yet.")
    elif key.last_seen_at is None or now - key.last_seen_at > COLLECTOR_OFFLINE:
        problems.append("The printer collector is offline.")
    else:
        depth = int((key.heartbeat or {}).get("queue_depth") or 0)
        if depth > 20:
            problems.append(f"The printer collector has {depth} undelivered updates.")
        for printer in printers:
            if printer.status in PROBLEM_STATES:
                problems.append(f"{printer.name} {PROBLEM_STATES[printer.status]}.")
            elif printer.status == "connected" and (printer.observed_at is None or now - printer.observed_at > window):
                problems.append(f"{printer.name} has not reported filament data recently.")
    return {"configured": True, "problems": problems, "collector_seen_at": stamp(key.last_seen_at) if key else None}


def annotate_matches(plugin, printer_rows, unlinked):
    """Suggest filament parts for unidentified spools and flag linked reels whose colour or type disagrees."""
    slots = [slot for row in printer_rows for unit in row["ams"] for slot in unit["slots"]]
    slots += [slot for row in printer_rows for slot in row["external"]]
    if not unlinked and not any(slot["reel"] or slot["state"] in ("unlinked", "no_identity", "retired_conflict") for slot in slots):
        return
    matcher = Matcher(plugin)
    for slot in slots:
        reel = slot["reel"] or (slot["tag_reel"] if slot["state"] == "retired_conflict" else None)
        if reel:
            slot["filament"] = matcher.presentation(reel["part"])
        if slot["state"] in ("unlinked", "no_identity"):
            slot["suggestions"] = matcher.suggest(slot["material"], slot["sub_brand"], slot.get("colors") or slot["color"])
        elif slot["state"] in ("linked", "manual") and slot["reel"]:
            slot["mismatch"] = matcher.mismatch(slot["reel"]["part"], slot["material"], slot["sub_brand"], slot.get("colors") or slot["color"])
    for tag in unlinked:
        meta = tag["metadata"] or {}
        tag["suggestions"] = matcher.suggest(meta.get("material"), meta.get("sub_brand"), meta.get("colors") or meta.get("color"))


def overview(plugin, user):
    """Live printers, slots and unlinked tags; registry settings are included for staff."""
    staff = bool(user and user.is_staff)
    now = timezone.now()
    window = fresh_window(plugin)
    key = approved_key()
    units = list(AmsUnit.objects.select_related("printer", "location").order_by("printer__name", "ams_index", "pk"))
    printers = list(Printer.objects.select_related("location"))
    slots = list(Slot.objects.select_related("printer", "ams", "reel", "location", "printer__location", "ams__location")
                 .order_by("printer__name", "ams__ams_index", "kind", "tray"))
    stock = slot_stock(slots)
    identities = {(slot.identity_ns, slot.identity) for slot in slots if slot.identity}
    links = ReelTag.objects.filter(active=True).select_related("reel")
    reel_by_identity = {(link.namespace, link.identifier): link.reel for link in links if (link.namespace, link.identifier) in identities}
    live_counts = {}
    for slot in slots:
        if slot.identity and slot.present and is_live(slot, now, window):
            pair = (slot.identity_ns, slot.identity)
            live_counts[pair] = live_counts.get(pair, 0) + 1
    by_unit = {}
    external = {}
    for slot in slots:
        if slot.ams_id:
            by_unit.setdefault(slot.ams_id, []).append(slot)
        elif slot.printer_id:
            external.setdefault(slot.printer_id, []).append(slot)

    def unit_payload(unit):
        return {
            "pk": unit.pk, "key": unit.key, "serial": unit.serial, "kind": unit.kind,
            "kind_label": AMS_KINDS.get(unit.kind, unit.kind or "AMS"), "label": ams_label(unit), "name": unit.name,
            "ams_index": unit.ams_index, "printer": unit.printer.serial if unit.printer else None,
            "printer_name": unit.printer.name if unit.printer else None,
            "position_identified": unit.position_identified, "retired": unit.retired,
            "humidity": unit.humidity, "temperature": num(unit.temperature) if unit.temperature is not None else None,
            "last_seen_at": stamp(unit.last_seen_at), "missing_since": stamp(unit.missing_since),
            "location": location_brief(unit),
            "slots": [slot_payload(slot, reel_by_identity, live_counts, now, window, stock) for slot in by_unit.get(unit.pk, [])],
        }

    printer_rows = []
    for printer in printers:
        row = printer_payload(printer, key, staff)
        row["ams"] = [unit_payload(unit) for unit in units if unit.printer_id == printer.pk and not unit.retired]
        row["external"] = [slot_payload(slot, reel_by_identity, live_counts, now, window, stock) for slot in external.get(printer.pk, [])]
        printer_rows.append(row)
    unlinked = []
    linked_pairs = set(ReelTag.objects.filter(active=True).values_list("namespace", "identifier"))
    for tag in ObservedTag.objects.select_related("last_slot__printer", "last_slot__ams").order_by("-last_seen_at")[:200]:
        if (tag.namespace, tag.identifier) in linked_pairs:
            continue
        slot = tag.last_slot
        here = slot is not None and slot.identity_ns == tag.namespace and slot.identity == tag.identifier
        unlinked.append({
            "namespace": tag.namespace, "identifier": tag.identifier, "first_seen_at": stamp(tag.first_seen_at),
            "last_seen_at": stamp(tag.last_seen_at), "metadata": tag.metadata,
            "slot": slot_label(slot) if slot else None, "in_slot": here,
        })
    annotate_matches(plugin, printer_rows, unlinked)
    payload = {
        "printers": printer_rows,
        "unlinked": unlinked,
        "health": health(plugin, now),
        "auto_remaining": auto_enabled(plugin),
        "remaining_thresholds": remaining_thresholds(plugin),
        "fresh_minutes": int(window.total_seconds() // 60),
        "is_staff": staff,
        "slot_locations": locations.auto_enabled(plugin),
    }
    if staff:
        pending = CollectorKey.objects.filter(status=CollectorKey.Status.PENDING).first()
        payload["collector"] = {
            "user_configured": collector_user_id(plugin) is not None,
            "approved": {"fingerprint": key.fingerprint, "approved_at": stamp(key.approved_at), "by": key.approved_by_name,
                         "last_seen_at": stamp(key.last_seen_at), "version": key.collector_version,
                         "heartbeat": key.heartbeat} if key else None,
            "pending": {"fingerprint": pending.fingerprint, "created_at": stamp(pending.created_at),
                        "version": pending.collector_version} if pending else None,
        }
        registered = {printer.serial for printer in printers}
        payload["discovered"] = [
            {"serial": item.serial, "name": item.name, "model": item.model, "model_label": MODELS.get(item.model, item.model),
             "host": item.host, "firmware": item.firmware, "connect_mode": item.connect_mode, "last_seen_at": stamp(item.last_seen_at)}
            for item in DiscoveredPrinter.objects.filter(dismissed=False).exclude(serial__in=registered)
        ]
        payload["detached_ams"] = [unit_payload(unit) for unit in units if unit.printer_id is None or unit.retired]
        payload["events"] = [
            {"kind": item.kind, "at": stamp(item.created_at), "by": item.user_name, "message": item.message, "audit": item.audit}
            for item in PrinterEvent.objects.order_by("-created_at", "-pk")[:50]
        ]
    return payload


def retire_suggestions(plugin, reels, readings):
    """Active reels whose latest printer reading is at or below the retire-suggestion threshold."""
    threshold = Decimal(remaining_thresholds(plugin)["retire_percent"]) / 100
    result = []
    for reel in reels:
        latest = readings[reel.pk][-1] if readings[reel.pk] else None
        if latest is not None and latest.source == "printer" and latest.fraction <= threshold:
            result.append(reel)
    return result


# ── Reader API (read-only lookup via approved collector) ───────────────────

def _thumbnail_part_pk(chain):
    """First part pk in lineage chain that actually has an image stored."""
    from part.models import Part

    if not chain:
        return None
    has_img = set(
        Part.objects.filter(pk__in=chain).exclude(image="").exclude(image__isnull=True).values_list("pk", flat=True)
    )
    return next((pk for pk in chain if pk in has_img), None)


def _compact_reader_reel_row(r):
    reading = r.get("latest_reading") or {}
    printer_info = r.get("printer") or {}
    placement = printer_info.get("placement")
    shelving = r.get("shelving") or {}
    raw_pct = reading.get("percent")
    try:
        rem_pct = float(raw_pct) if raw_pct is not None else None
    except (TypeError, ValueError):
        rem_pct = None
    return {
        "code": r.get("code"),
        "status": r.get("status") or "active",
        "kind": r.get("kind") or "",
        "sealed": bool(r.get("sealed")),
        "location": r.get("location") or "",
        "registered_quantity": r.get("registered_quantity"),
        "unit": r.get("unit") or "",
        "remaining_percent": rem_pct,
        "remaining_source": reading.get("source") or "",
        "remaining_at": reading.get("observed_at") or reading.get("recorded_at"),
        "alert": r.get("alert") or "none",
        "shelving_needed": bool(shelving.get("needed")),
        "hex": r.get("hex") or "",
        "placement": {
            "slot_label": placement.get("label"),
            "seen": bool(placement.get("seen")),
            "source": placement.get("source"),
            "printer": placement.get("printer"),
        } if isinstance(placement, dict) else None,
    }


def _build_reader_group(scope, reel):
    """Build compact Filament Dashboard group summary (stock, forecast, all opened & sealed reels)."""
    from . import dashboard

    if not reel.part_pk:
        return None
    try:
        index = dashboard.PartIndex(scope)
        if reel.part_pk not in index.parts:
            return None
        head = index.head(reel.part_pk)
        members = index.members(head)
        start, end = dashboard.date_range({})
        tracked, covered_days = dashboard.coverage(start, end)
        snapshot = dashboard.Snapshot(scope, members, start, end)
        built = dashboard.build_group(head, members, index, snapshot, covered_days, scope, False)
        built.pop("_sort", None)
        orders = dashboard.last_orders(members)
        for row in built["parts"]:
            row["last_order"] = orders.get(row["pk"])
        dated = [(orders[pk]["date"] or "", orders[pk]["order"], pk) for pk in members if pk in orders]
        if dated:
            pk = max(dated)[2]
            last_order = {**orders[pk], "part": pk, "part_name": index.parts[pk]["name"]}
        else:
            last_order = None

        open_reels = [_compact_reader_reel_row(r) for r in built.get("open_reels", [])]
        open_codes = {r["code"] for r in open_reels}
        sealed_reels = []
        for candidate in sorted(snapshot.reels, key=lambda r: r.code):
            if candidate.sealed and candidate.stock_item_id in snapshot.in_stock_ids and candidate.code not in open_codes:
                raw_sealed = dashboard.reel_payload(
                    candidate, scope, available=True,
                    readings=snapshot.readings[candidate.pk],
                    dismissals=snapshot.dismissals[candidate.pk],
                    printer=snapshot.printer[candidate.pk],
                    hex_colour=snapshot.reel_colours.get(candidate.part_pk),
                )
                sealed_reels.append(_compact_reader_reel_row(raw_sealed))

        sealed_stock = []
        for item in snapshot.items:
            if item.part_id not in set(members):
                continue
            if item.pk in snapshot.reel_by_item or item.location_id is None or scope.is_opened(item.location_id):
                continue
            if item.serialized:
                continue
            unalloc = item.unallocated_quantity()
            sealed_stock.append({
                "pk": item.pk,
                "part": item.part_id,
                "part_name": item.part.full_name,
                "kind": snapshot.kind(item.part_id),
                "quantity": dashboard.num(item.quantity),
                "unallocated": dashboard.num(unalloc),
                "unit": item.part.units or "",
                "location": item.location.pathstring or item.location.name,
                "location_pk": item.location_id,
            })

        return {
            "head": {
                "pk": built["head"]["pk"],
                "name": built["head"]["name"],
                "IPN": built["head"]["IPN"],
                "variants": built["variants"],
            },
            "range": {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "days": (end - start).days + 1,
                "covered_days": covered_days,
                "tracking_start": tracked.isoformat() if tracked else None,
                "preliminary": covered_days < dashboard.PRELIMINARY_DAYS,
            },
            "cover_threshold": scope.cover_days,
            "low_percent": scope.low_percent,
            "reorder": bool(built.get("reorder")),
            "reorder_cover": bool(built.get("reorder_cover")),
            "reorder_minimum": bool(built.get("reorder_minimum")),
            "needs_review": bool(built.get("needs_review")),
            "unidentified_entries": int(built.get("unidentified_entries") or 0),
            "unsplit_entries": int(built.get("unsplit_entries") or 0),
            "exception_reels": int(built.get("exception_reels") or 0),
            "low_alerts": int(built.get("low_alerts") or 0),
            "below_minimum": built.get("below_minimum") or [],
            "buckets": built.get("buckets") or [],
            "open_reels": open_reels,
            "sealed_reels": sealed_reels,
            "sealed_stock": sealed_stock,
            "variants": built.get("parts") or [],
            "last_order": last_order,
        }
    except Exception:
        logger.exception("Failed to build reader group summary for reel %s", reel.code)
        return None


def _format_reader_reel(scope, reel, material="", sub_brand="", colors=None):
    from . import dashboard

    payload = dashboard.reel_payload(reel, scope, history=True)
    chain, category = dashboard.part_lineage(reel.part_pk)
    payload["thumbnail"] = dashboard.lineage_thumbnail(reel.part_pk, chain=chain)
    payload["filament"] = dashboard.reel_filament(chain, category)
    payload["hex"] = payload["filament"].get("hex")
    payload["group"] = _build_reader_group(scope, reel)
    thumb_pk = _thumbnail_part_pk(chain)
    mismatch = None
    if reel.status == FilamentReel.Status.ACTIVE and (colors or material or sub_brand):
        matcher = Matcher(scope.plugin)
        mismatch = matcher.mismatch(reel.part_pk, material, sub_brand, colors or [])
    return payload, thumb_pk, mismatch


def reader_locations(plugin):
    """Opened, sealed, and shelf locations for Pi reader action pickers (printer slots excluded)."""
    from . import dashboard
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    printer_ids = scope.layout.printer_ids
    return {
        "opened": [loc for loc in dashboard.opened_locations(scope) if loc["pk"] not in printer_ids],
        "sealed": [loc for loc in dashboard.sealed_locations(scope) if loc["pk"] not in printer_ids],
        "shelves": locations.shelves(scope.layout),
    }


def _reader_reel_response(scope, reel, *, created_new=False):
    payload, thumb_pk, mismatch = _format_reader_reel(scope, reel)
    return {
        "match_state": "code",
        "reel": payload,
        "suggestions": [],
        "thumbnail_part_pk": thumb_pk,
        "mismatch": mismatch,
        "created_new": created_new,
    }


def reader_remaining(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    canonical = normalize_code(code)
    reel = FilamentReel.objects.filter(code=canonical).first() if canonical else None
    if reel is None:
        raise NotFound("No filament reel has that ID.")
    mode = reels.reading_mode(reel)
    if "percent" in data and data["percent"] not in (None, ""):
        pct = reels.parse_decimal(data["percent"], "percent")
        if not 0 <= pct <= 100:
            raise ValidationError({"percent": "Enter a percentage between 0 and 100."})
        if mode == RemainingReading.Mode.KG:
            value = (reel.registered_quantity * pct / Decimal(100)).quantize(Decimal("0.001"))
        else:
            value = pct
    else:
        value = data.get("value")
    reading = reels.record_remaining(scope, user, code=canonical, value=value, source="pi_reader")
    reading.reel.refresh_from_db()
    return _reader_reel_response(scope, reading.reel)


def reader_retire(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    retirement = reels.retire_reel(
        scope, user, code=code,
        reason=data.get("reason"),
        note=data.get("note", ""),
        expected_quantity=data.get("expected_quantity"),
        expected_location=data.get("expected_location"),
        source="pi_reader",
    )
    retirement.reel.refresh_from_db()
    return _reader_reel_response(scope, retirement.reel)


def reader_unretire(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    canonical = normalize_code(code)
    reel = FilamentReel.objects.filter(code=canonical).first() if canonical else None
    if reel is None:
        raise NotFound("No filament reel has that ID.")
    retirement_id = data.get("retirement_id")
    if retirement_id not in (None, ""):
        try:
            retirement_pk = int(retirement_id)
        except (TypeError, ValueError):
            raise ValidationError({"retirement_id": "Use a numeric retirement ID."})
        if not reel.retirements.filter(pk=retirement_pk).exists():
            raise NotFound("That retirement record does not belong to this reel.")
    else:
        latest = reel.retirements.order_by("-retired_at", "-pk").first()
        if latest is None:
            raise NotFound("No retirement record exists for this reel.")
        retirement_pk = latest.pk
    loc_pk = data.get("location")
    if loc_pk not in (None, ""):
        try:
            loc_pk = int(loc_pk)
        except (TypeError, ValueError):
            raise ValidationError({"location": "Use a numeric location ID."})
    else:
        loc_pk = None
    restored = reels.reverse_retirement(
        scope, user,
        retirement=retirement_pk,
        reason=data.get("reason"),
        location=loc_pk,
        source="pi_reader",
    )
    restored.refresh_from_db()
    return _reader_reel_response(scope, restored)


def reader_shelve(plugin, user, code, data):
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    canonical = normalize_code(code)
    loc_pk = data.get("location")
    if loc_pk in (None, ""):
        raise ValidationError({"location": "Choose a shelf location."})
    locations.shelve(plugin, scope, user, reels=[canonical], stock_items=[], location=int(loc_pk), source="pi_reader")
    reel = FilamentReel.objects.filter(code=canonical).first()
    if reel is None:
        raise NotFound("No filament reel has that ID.")
    return _reader_reel_response(scope, reel)


def reader_open_sealed(plugin, user, code, data):
    from stock.models import StockLocation
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    loc_pk = data.get("location")
    if loc_pk in (None, ""):
        opened = StockLocation.objects.filter(pk__in=scope.opened_ids, structural=False).order_by("pathstring").first()
        loc_pk = opened.pk if opened else None
    if loc_pk is None:
        raise ValidationError({"location": "Choose an opened location."})
    rem = data.get("remaining")
    reel = reels.open_sealed_reel(
        scope, user, code=code, location=int(loc_pk),
        remaining=rem if rem not in (None, "") else None,
        source="pi_reader",
    )
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


def reader_mark_sealed(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    loc_pk = data.get("location")
    reel = reels.mark_sealed(
        scope, user, code=code,
        location=int(loc_pk) if loc_pk not in (None, "") else None,
        reason=data.get("reason", ""),
        source="pi_reader",
    )
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


def reader_dismiss_unknown(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    reel = reels.dismiss_unknown_alert(scope, user, code=code, source="pi_reader")
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


@transaction.atomic
def set_no_rfid(user, code, *, no_rfid=True, reason="", source="dashboard"):
    reel = lock_reel(code)
    flag = bool(no_rfid)
    if flag and ReelTag.objects.filter(reel=reel, active=True).exists():
        raise ReelConflict(f"Reel {reel.code} already has an RFID tag linked.")
    before = {"no_rfid_tag": bool(reel.no_rfid_tag_at), "rfid_deferred": bool(reel.rfid_deferred_at)}
    new_val = timezone.now() if flag else None
    update_fields = []
    if (reel.no_rfid_tag_at is not None) != flag:
        reel.no_rfid_tag_at = new_val
        update_fields.append("no_rfid_tag_at")
    if flag and reel.rfid_deferred_at is not None:
        reel.rfid_deferred_at = None
        update_fields.append("rfid_deferred_at")
    if update_fields:
        reel.save(update_fields=update_fields)
        record_event(
            reel,
            ReelEvent.Action.NO_RFID,
            user,
            source=str(source or "dashboard")[:30],
            reason=str(reason or "")[:250],
            before=before,
            after={"no_rfid_tag": flag, "rfid_deferred": bool(reel.rfid_deferred_at)},
        )
    return reel


def reader_set_no_rfid(plugin, user, code, data):
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    raw_flag = data.get("no_rfid", True)
    flag = raw_flag if isinstance(raw_flag, bool) else str(raw_flag).strip().lower() not in ("0", "false", "no", "off")
    reason = str(data.get("reason") or "")[:250]
    reel = set_no_rfid(user, code, no_rfid=flag, reason=reason, source="pi_reader")
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


@transaction.atomic
def link_supplier_barcode(user, code, barcode_data, *, supplier_part_pk=None):
    from company.models import SupplierPart
    from InvenTree.helpers import hash_barcode

    raw_bc = str(barcode_data or "").strip()
    if len(raw_bc) < 4 or len(raw_bc) > 128:
        raise ValidationError({"barcode": "Scan a valid supplier barcode (4–128 characters)."})
    if raw_bc.startswith("{") or raw_bc.upper().startswith(("REEL:", "LOC:", "SI:", "STK:")):
        raise ValidationError({"barcode": "Scan the supplier UPC/EAN barcode on the box, not an internal reel or location label."})

    reel = lock_reel(code)
    sp = None
    if supplier_part_pk not in (None, "", 0, "0"):
        try:
            sp = SupplierPart.objects.select_for_update().filter(pk=int(supplier_part_pk), part_id=reel.part_pk).first()
        except (TypeError, ValueError):
            sp = None
        if sp is None:
            raise ValidationError({"supplier_part": "Supplier part does not match this reel's filament part."})
    if sp is None and reel.stock_item is not None and getattr(reel.stock_item, "supplier_part_id", None):
        sp = SupplierPart.objects.select_for_update().filter(pk=reel.stock_item.supplier_part_id).first()
    if sp is None and reel.part_pk:
        sp = SupplierPart.objects.select_for_update().filter(part_id=reel.part_pk, active=True).order_by("-primary", "pk").first()
    if sp is None:
        raise NotFound(f"No supplier part is configured for reel {reel.code}.")

    bc_hash = hash_barcode(raw_bc)
    existing = SupplierPart.lookup_barcode(bc_hash)
    if existing is not None and existing.pk != sp.pk:
        raise ReelConflict(f"Barcode '{raw_bc}' is already assigned to supplier part {existing.SKU or existing.pk}.")

    if sp.barcode_hash != bc_hash or sp.barcode_data != raw_bc:
        sp.barcode_data = raw_bc
        sp.barcode_hash = bc_hash
        sp.save(update_fields=["barcode_data", "barcode_hash"])
    return reel, sp


def reader_link_supplier_barcode(plugin, user, code, data):
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    reel, _sp = link_supplier_barcode(
        user,
        code,
        data.get("barcode"),
        supplier_part_pk=data.get("supplier_part_pk"),
    )
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


def reader_accept_quantity(plugin, user, code, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    reel = reels.accept_quantity(
        scope, user, code=code,
        expected_quantity=data.get("expected_quantity"),
        reason=data.get("reason", ""),
        source="pi_reader",
    )
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


def reader_open_stock(plugin, user, data):
    from stock.models import StockLocation
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    stock_item_pk = data.get("stock_item")
    if stock_item_pk in (None, ""):
        raise ValidationError({"stock_item": "Choose a sealed stock item."})
    loc_pk = data.get("location")
    if loc_pk in (None, ""):
        opened = StockLocation.objects.filter(pk__in=scope.opened_ids, structural=False).order_by("pathstring").first()
        loc_pk = opened.pk if opened else None
    if loc_pk is None:
        raise ValidationError({"location": "Choose an opened location."})
    rem = data.get("remaining")
    reel = reels.open_reel(
        scope, user,
        stock_item=int(stock_item_pk),
        location=int(loc_pk),
        quantity=data.get("quantity"),
        expected_quantity=data.get("expected_quantity"),
        confirm_single=True,
        code=data.get("code"),
        remaining=rem if rem not in (None, "") else None,
        source="pi_reader",
    )
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel, created_new=True)


def reader_register_sealed(plugin, user, data):
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    stock_item_pk = data.get("stock_item")
    if stock_item_pk in (None, ""):
        raise ValidationError({"stock_item": "Choose a sealed stock item."})
    loc_pk = data.get("location")
    tag = data.get("tag")
    if tag is not None and not isinstance(tag, dict):
        raise ValidationError({"tag": "Send tag as an object with namespace and identifier."})
    with transaction.atomic():
        created = reels.register_reels(
            scope, user,
            stock_item=int(stock_item_pk),
            expected_quantity=data.get("expected_quantity"),
            confirm_single=True,
            packages=[{"code": data.get("code"), "remaining": None}],
            quantity=data.get("quantity"),
            location=int(loc_pk) if loc_pk not in (None, "") else None,
            source="pi_reader",
            sealed=True,
        )
        reel = created[0]
        if tag is not None:
            namespace, identifier = _clean_tag_and_check_unlinked(tag)
            link_tag(plugin, user, {"namespace": namespace, "identifier": identifier, "code": reel.code})
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel, created_new=True)


def reader_batch_register_sealed(plugin, user, data):
    from . import dashboard, reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    created = reels.batch_register_sealed(scope, user, batches=data.get("batches"), source="pi_reader")
    out = []
    for reel in created:
        reel.refresh_from_db()
        chain = dashboard.part_lineage(reel.part_pk)
        fil_info = dashboard.reel_filament(chain, scope.category)
        p = dashboard.reel_payload(reel, scope)
        out.append({
            "reel": p,
            "filament": {
                "brand": fil_info.get("brand") or "",
                "type": fil_info.get("type") or "",
                "colour": fil_info.get("colour") or "",
                "code": fil_info.get("code") or "",
                "hex": fil_info.get("hex") or p.get("hex") or "",
                "title": fil_info.get("title") or reel.part_name,
                "part_name": reel.part_name,
            },
        })
    return {"reels": out, "count": len(out)}


def reader_unlinked_rfid_reels(plugin, params):
    from . import inventory
    from .scope import FilamentScope

    return inventory.unlinked_rfid_reels(FilamentScope(plugin), params)


def reader_inventory_locations(plugin, params=None):
    from . import inventory
    from .scope import FilamentScope

    raw = (params or {}).get("include_printers", "")
    include_printers = str(raw).strip().lower() in ("1", "true", "yes")
    return inventory.inventory_locations(FilamentScope(plugin), include_printers=include_printers)


def reader_inventory_items(plugin, params):
    from . import inventory
    from .scope import FilamentScope

    return inventory.inventory_items(FilamentScope(plugin), params)


def reader_set_rfid_deferred(plugin, user, code, data):
    from . import inventory
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    raw_flag = data.get("deferred", True)
    flag = raw_flag if isinstance(raw_flag, bool) else str(raw_flag).strip().lower() not in ("0", "false", "no", "off")
    reason = str(data.get("reason") or "")[:250]
    reel = inventory.set_rfid_deferred(user, code, deferred=flag, reason=reason, source="pi_reader")
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel)


def reader_mark_label_printed(plugin, user, data):
    from . import inventory

    del plugin
    codes = data.get("codes") if "codes" in data else data.get("code")
    reason = str(data.get("reason") or "")[:250]
    return inventory.mark_label_printed(user, codes, source="pi_reader", reason=reason)


def reader_link_supplier_barcode_direct(plugin, user, data):
    from . import inventory
    from .scope import FilamentScope

    raw_force = data.get("force_reassign", False)
    force = raw_force if isinstance(raw_force, bool) else str(raw_force).strip().lower() in ("1", "true", "yes")
    return inventory.link_supplier_barcode_direct(
        FilamentScope(plugin),
        user,
        barcode=data.get("barcode") or "",
        supplier_part_pk=data.get("supplier_part_pk"),
        part_pk=data.get("part_pk"),
        stock_item=data.get("stock_item"),
        reel_code=data.get("reel_code"),
        force_reassign=force,
    )


def reader_inventory_count(plugin, user, data):
    from . import inventory
    from .scope import FilamentScope

    return inventory.count_stock(
        FilamentScope(plugin), user,
        stock_item=data.get("stock_item"),
        reel_code=data.get("reel_code"),
        counted_quantity=data.get("counted_quantity"),
        expected_quantity=data.get("expected_quantity"),
        resolution=data.get("resolution"),
        split_keep=data.get("split_keep"),
        remaining=data.get("remaining"),
        retire_reason=data.get("retire_reason") or "consumed",
        note=data.get("note") or "",
        source="pi_reader",
    )


def reader_inventory_move(plugin, user, data):
    from . import inventory
    from .scope import FilamentScope

    loc_pk = data.get("location")
    if loc_pk in (None, ""):
        raise ValidationError({"location": "Choose a destination location."})
    return inventory.move_inventory(
        FilamentScope(plugin), user,
        reel_codes=data.get("reels") or (),
        stock_items=data.get("stock_items") or (),
        location=int(loc_pk),
        transition=data.get("transition"),
        reason=data.get("reason") or "",
        source="pi_reader",
    )


def reader_inventory_resolve_barcode(plugin, data):
    from . import inventory
    from .scope import FilamentScope

    return inventory.resolve_barcode(FilamentScope(plugin), data.get("barcode") or "")


def _clean_tag_and_check_unlinked(data):
    namespace, identifier = clean_tag(data)
    existing = ReelTag.objects.select_for_update().select_related("reel").filter(
        namespace=namespace, identifier=identifier, active=True,
    ).first()
    if existing is not None:
        raise ReelConflict(f"This tag is already linked to {existing.reel.code}. Unlink it first.")
    return namespace, identifier


def reader_unlinked_tags(plugin):
    """Queue of printer-observed RFID tags not yet linked to any active/closed ReelTag.

    Ordered stably by (first_seen_at, pk) so background slot updates never shuffle
    existing queue items and newly observed tags join at the end.
    """
    from stock.models import StockItem
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    linked_pairs = set(ReelTag.objects.filter(active=True).values_list("namespace", "identifier"))
    matcher = Matcher(plugin)
    tagged_reel_ids = set(ReelTag.objects.filter(active=True).values_list("reel_id", flat=True))
    out = []
    tags = list(
        ObservedTag.objects.select_related("last_slot__printer", "last_slot__ams")
        .order_by("first_seen_at", "pk")[:100]
    )
    for tag in tags:
        if (tag.namespace, tag.identifier) in linked_pairs:
            continue
        meta = tag.metadata or {}
        slot = tag.last_slot
        in_slot = bool(slot is not None and slot.present and slot.identity_ns == tag.namespace and slot.identity == tag.identifier)
        colors = clean_colors(meta.get("colors") or ([meta["color"]] if meta.get("color") else []))
        hex_colors = [f"#{c[:6]}" for c in colors if c]
        suggestions = matcher.suggest(meta.get("material") or "", meta.get("sub_brand") or "", colors)
        # Expand each suggested filament template to all variant members (head + spool + refill).
        member_pks = []
        seen_pks = set()
        part_to_head = {}
        suggestions_out = []
        for s in suggestions[:5]:
            fil = matcher.by_part.get(s["part"])
            pks = fil["members"] if fil else [s["part"]]
            for pk in pks:
                part_to_head.setdefault(pk, s["part"])
                if pk not in seen_pks:
                    seen_pks.add(pk)
                    member_pks.append(pk)
            suggestions_out.append({
                "part": s.get("part"),
                "name": s.get("name") or "",
                "title": _filament_display_title(s.get("brand"), s.get("type"), s.get("colour"), s.get("name")),
                "code": s.get("code") or "",
                "colour": s.get("colour") or "",
                "brand": s.get("brand") or "",
                "hex": s.get("hex") or "",
                "type": s.get("type") or "",
                "distance": s.get("distance"),
                "close": bool(s.get("close")),
            })

        candidates = []
        opened_stock = []
        sealed_stock = []
        tagged_count_by_head = {}
        if member_pks:
            active_reels = list(
                FilamentReel.objects.filter(status=FilamentReel.Status.ACTIVE, part_pk__in=member_pks)
                .select_related("stock_item__location", "stock_item__part")
                .prefetch_related("readings")
                .order_by("code")
            )
            active_item_ids = {r.stock_item_id for r in active_reels if r.stock_item_id}
            for r in active_reels:
                if r.pk in tagged_reel_ids:
                    h = part_to_head.get(r.part_pk)
                    if h is not None:
                        tagged_count_by_head[h] = tagged_count_by_head.get(h, 0) + 1
            # Opened active untagged reels first, then sealed active untagged reels.
            untagged_reels = [r for r in active_reels if r.pk not in tagged_reel_ids]
            untagged_reels.sort(key=lambda r: (1 if r.sealed else 0, r.code))
            for reel in untagged_reels[:20]:
                latest = None
                for reading in reel.readings.all():
                    latest = reading
                rem_pct = round(float(latest.fraction) * 100, 1) if latest is not None else None
                item = reel.stock_item
                qty = reels.num(item.quantity) if item is not None else reels.num(reel.registered_quantity)
                loc_name = item.location.name if (item and item.location) else reel.location_name
                loc_pk = item.location_id if item else reel.location_pk
                candidates.append({
                    "entry_type": "reel",
                    "match_part": part_to_head.get(reel.part_pk),
                    "code": reel.code,
                    "kind": reel.kind,
                    "part_pk": reel.part_pk,
                    "part_name": reel.part_name,
                    "sealed": reel.sealed,
                    "location": loc_name,
                    "location_pk": loc_pk,
                    "remaining_percent": rem_pct,
                    "quantity": qty,
                    "unit": reel.unit,
                })

            # Unlabelled stock items matching the suggested filaments (opened vs sealed).
            # Note: StockItem.serialized is a Python property (not a DB field), so filter in Python.
            stock_qs = (
                StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=member_pks)
                .exclude(pk__in=active_item_ids)
                .select_related("part", "location")
                .order_by("pk")
            )
            for item in stock_qs:
                if item.serialized or item.location_id is None:
                    continue
                if len(opened_stock) >= 20 and len(sealed_stock) >= 20:
                    break
                unalloc = reels.num(item.unallocated_quantity())
                qty = reels.num(item.quantity)
                entry = {
                    "pk": item.pk,
                    "stock_item_pk": item.pk,
                    "match_part": part_to_head.get(item.part_id),
                    "part": item.part_id,
                    "part_pk": item.part_id,
                    "part_name": item.part.full_name,
                    "kind": reels.kind_of(item.part_id),
                    "quantity": qty,
                    "expected_quantity": qty,
                    "unallocated": unalloc,
                    "unit": item.part.units or "",
                    "location": item.location.name,
                    "location_path": item.location.pathstring or item.location.name,
                    "location_pk": item.location_id,
                    "counted": reels.counted(item.part.units),
                }
                if scope.is_opened(item.location_id):
                    opened_stock.append({**entry, "entry_type": "opened_stock", "sealed": False})
                else:
                    sealed_stock.append({**entry, "entry_type": "sealed_stock", "sealed": True, "location": entry["location_path"]})

        for s_item in suggestions_out:
            s_item["tagged_count"] = tagged_count_by_head.get(s_item["part"], 0)
        best_match = suggestions_out[0] if suggestions_out else None
        raw_sub = str(meta.get("sub_brand") or "").strip()
        raw_mat = str(meta.get("material") or "").strip()
        if best_match and (best_match.get("brand") or best_match.get("colour")):
            tag_title = _filament_display_title(best_match.get("brand"), best_match.get("type") or raw_sub, best_match.get("colour"))
        elif tag.namespace == "bambu-uuid" and (raw_sub or raw_mat):
            tag_title = f"Bambu Lab - {raw_sub or raw_mat}"
        else:
            tag_title = raw_sub or raw_mat or "Unknown Filament Tag"

        out.append({
            "namespace": tag.namespace,
            "identifier": tag.identifier,
            "tag_uid": str(meta.get("tag_uid") or ""),
            "title": tag_title,
            "material": raw_mat,
            "sub_brand": raw_sub,
            "color": colors[0] if colors else "",
            "hex": hex_colors[0] if hex_colors else "",
            "colors": hex_colors,
            "tray_info_idx": str(meta.get("tray_info_idx") or ""),
            "weight": meta.get("weight"),
            "diameter": meta.get("diameter"),
            "remain_g": meta.get("remain_g"),
            "remain": slot.remain if (in_slot and slot and slot.remain is not None) else None,
            "nozzle_temp_min": meta.get("nozzle_temp_min"),
            "nozzle_temp_max": meta.get("nozzle_temp_max"),
            "slot_label": slot_label(slot) if slot else "",
            "printer": slot.printer.name if (slot and slot.printer) else "",
            "in_slot": in_slot,
            "first_seen_at": stamp(tag.first_seen_at),
            "last_seen_at": stamp(tag.last_seen_at),
            "best_match": best_match,
            "suggestions": suggestions_out,
            "candidates": candidates,
            "opened_stock": opened_stock[:20],
            "sealed_stock": sealed_stock[:20],
        })
    return {"tags": out, "count": len(out), "fetched_at": stamp(timezone.now())}


def reader_link_tag(plugin, user, data):
    """Link a physical RFID tag to an active Reel ID from the Pi reader (audited via ReelTag + PrinterEvent)."""
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    link = link_tag(plugin, user, {
        "namespace": data.get("namespace"),
        "identifier": data.get("identifier"),
        "code": data.get("code"),
    })
    link.reel.refresh_from_db()
    return _reader_reel_response(scope, link.reel)


@transaction.atomic
def reader_register_and_link_tag(plugin, user, data):
    """Assign a new Reel ID to an already-opened unlabelled stock item and link the RFID tag atomically."""
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    namespace, identifier = _clean_tag_and_check_unlinked(data)
    stock_item_pk = data.get("stock_item")
    if stock_item_pk in (None, ""):
        raise ValidationError({"stock_item": "Choose an opened stock item."})
    loc_pk = data.get("location")
    created = reels.register_reels(
        scope, user,
        stock_item=int(stock_item_pk),
        expected_quantity=data.get("expected_quantity"),
        confirm_single=True,
        packages=[{"code": data.get("code"), "remaining": None}],
        quantity=data.get("quantity") if data.get("quantity") not in (None, "") else None,
        location=int(loc_pk) if loc_pk not in (None, "") else None,
        source="pi_reader",
        sealed=False,
    )
    reel = created[0]
    link_tag(plugin, user, {"namespace": namespace, "identifier": identifier, "code": reel.code})
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel, created_new=True)


@transaction.atomic
def reader_open_and_link_tag(plugin, user, data):
    """Open a new reel from sealed stock, assign a Reel ID, and link the RFID tag atomically."""
    from stock.models import StockLocation
    from . import reels
    from .scope import FilamentScope

    scope = FilamentScope(plugin)
    namespace, identifier = _clean_tag_and_check_unlinked(data)
    stock_item_pk = data.get("stock_item")
    if stock_item_pk in (None, ""):
        raise ValidationError({"stock_item": "Choose a sealed stock item."})
    loc_pk = data.get("location")
    if loc_pk in (None, ""):
        opened = StockLocation.objects.filter(pk__in=scope.opened_ids, structural=False).order_by("pathstring").first()
        loc_pk = opened.pk if opened else None
    if loc_pk is None:
        raise ValidationError({"location": "Choose an opened location."})
    rem = data.get("remaining")
    reel = reels.open_reel(
        scope, user,
        stock_item=int(stock_item_pk),
        location=int(loc_pk),
        quantity=data.get("quantity"),
        expected_quantity=data.get("expected_quantity"),
        confirm_single=True,
        code=data.get("code"),
        remaining=rem if rem not in (None, "") else None,
        source="pi_reader",
    )
    link_tag(plugin, user, {"namespace": namespace, "identifier": identifier, "code": reel.code})
    reel.refresh_from_db()
    return _reader_reel_response(scope, reel, created_new=True)


def _filament_display_title(brand="", ftype="", colour="", fallback=""):
    """Canonical filament heading: 'Brand - Type - Colour' when parameters are set."""
    brand = str(brand or "").strip()
    ftype = str(ftype or "").strip()
    colour = str(colour or "").strip()
    if brand or colour:
        return " - ".join(part for part in (brand, ftype, colour) if part)
    return str(fallback or "").strip() or ftype


def _can_accept_quantity(reel, item, exceptions):
    if reel.status != FilamentReel.Status.ACTIVE or item is None or item.quantity <= 0:
        return False
    codes = {p["code"] for p in exceptions}
    blocked = {"multiple", "part_changed", "unit_changed", "unavailable", "depleted", "missing"}
    return "quantity_changed" in codes and not (codes & blocked)


def reader_alerts(plugin):
    """Compact read-only Reel Alerts for portable readers, synced with dashboard.attention()."""
    from part.models import PartCategory
    from . import dashboard, reels
    from .scope import FilamentScope, info_parameters

    scope = FilamentScope(plugin)
    index = dashboard.PartIndex(scope)
    snapshot = dashboard.Snapshot(scope, index.parts.keys())
    head_members = {}
    for reel in snapshot.reels:
        if reel.part_pk and reel.part_pk in index.parts:
            h = index.head(reel.part_pk)
            if h not in head_members:
                head_members[h] = index.members(h)
    all_member_pks = {pk for pks in head_members.values() for pk in pks}
    parameters = info_parameters(all_member_pks) if all_member_pks else {}
    cat_ids = {index.parts[h]["category_id"] for h in head_members if index.parts[h].get("category_id")}
    categories = dict(PartCategory.objects.filter(pk__in=cat_ids).values_list("pk", "name")) if cat_ids else {}
    head_titles = {
        h: dashboard.filament_info(h, members, index, parameters, categories).get("title") or ""
        for h, members in head_members.items()
    }
    needs_review = []
    needs_shelving = []
    loaded_low = []
    unknown_remaining = []
    auto_on = auto_enabled(plugin)

    for reel in snapshot.reels:
        available = reel.stock_item_id in snapshot.in_stock_ids
        pinfo = snapshot.printer[reel.pk]
        placement = pinfo["placement"]
        auto_rem = pinfo["auto_remaining"]
        has_telemetry = bool(
            auto_on
            and not auto_rem["reel_excluded"]
            and not auto_rem["part_excluded"]
            and pinfo["tags"]
            and (placement is None or placement.get("kind") != "external")
        )
        loc_status = dashboard.shelving(scope.layout, reel, reel.stock_item, placement, available)
        readings = snapshot.readings[reel.pk]
        latest = readings[-1] if readings else None
        rem_pct = round(float(latest.fraction) * 100, 1) if latest is not None else None
        # Match dashboard.attention() exactly: same LOW_REMAINING_PERCENT Decimal check & dismissals.
        is_low = snapshot.alert(reel) == "open"
        hex_colour = snapshot.reel_colours.get(reel.part_pk) or ""
        part_name = reel.stock_item.part.name if reel.stock_item else reel.part_name
        display_title = (head_titles.get(index.head(reel.part_pk)) if reel.part_pk in index.parts else "") or part_name
        loc_name = reel.stock_item.location.name if (reel.stock_item and reel.stock_item.location) else reel.location_name
        excs = snapshot.exceptions[reel.pk]

        if excs:
            needs_review.append({
                "code": reel.code,
                "kind": reel.kind,
                "title": display_title,
                "part_name": part_name,
                "hex": hex_colour,
                "location": loc_name,
                "unit": (reel.stock_item.part.units or "") if reel.stock_item else reel.unit,
                "registered_quantity": reels.num(reel.registered_quantity),
                "live_quantity": reels.num(reel.stock_item.quantity) if reel.stock_item else None,
                "exceptions": excs,
                "can_accept_quantity": _can_accept_quantity(reel, reel.stock_item, excs),
            })

        if loc_status["needed"]:
            needs_shelving.append({
                "code": reel.code,
                "kind": reel.kind,
                "title": display_title,
                "part_name": part_name,
                "hex": hex_colour,
                "location": loc_name,
                "home_shelf": (loc_status.get("home") or {}).get("name") or "",
                "unloaded_since": loc_status.get("unloaded_since"),
                "remaining_percent": rem_pct,
                "remaining_source": latest.source if latest is not None else "",
                "has_telemetry": has_telemetry,
                "low": bool(is_low),
            })

        if is_low:
            loaded_low.append({
                "code": reel.code,
                "kind": reel.kind,
                "title": display_title,
                "part_name": part_name,
                "hex": hex_colour,
                "remaining_percent": rem_pct,
                "remaining_source": latest.source if latest is not None else "",
                "low_percent": scope.low_percent,
                "retire_percent": scope.remaining_thresholds.get("retire_percent", 0),
                "loaded": placement is not None,
                "location": loc_name,
                "slot_label": placement.get("label") if placement is not None else "",
                "seen": bool(placement.get("seen")) if placement is not None else False,
                "printer": (placement.get("printer") or "") if placement is not None else "",
            })

        if snapshot.unknown_alert(reel) == "open":
            unknown_remaining.append({
                "code": reel.code,
                "kind": reel.kind,
                "title": display_title,
                "part_name": part_name,
                "hex": hex_colour,
                "location": reel.stock_item.location.name if (reel.stock_item and reel.stock_item.location) else reel.location_name,
                "opened_at": stamp(reel.opened_at) if reel.opened_at else None,
                "has_telemetry": has_telemetry,
            })

    needs_review.sort(key=lambda r: (0 if r["can_accept_quantity"] else 1, r["code"]))
    needs_shelving.sort(key=lambda r: (r["unloaded_since"] or "", r["code"]))
    loaded_low.sort(key=lambda r: (r["remaining_percent"] if r["remaining_percent"] is not None else 101.0, r["code"]))
    unknown_remaining.sort(key=lambda r: (r["opened_at"] or "", r["code"]))
    unlinked_tags = reader_unlinked_tags(plugin)["tags"]
    unique_codes = (
        {r["code"] for r in needs_review}
        | {r["code"] for r in needs_shelving}
        | {r["code"] for r in loaded_low}
        | {r["code"] for r in unknown_remaining}
    )
    return {
        "needs_review": needs_review,
        "needs_shelving": needs_shelving,
        "loaded_low": loaded_low,
        "unknown_remaining": unknown_remaining,
        "unlinked_tags": unlinked_tags,
        "low_percent": scope.low_percent,
        "counts": {
            "needs_review": len(needs_review),
            "needs_shelving": len(needs_shelving),
            "loaded_low": len(loaded_low),
            "unknown_remaining": len(unknown_remaining),
            "unlinked_tags": len(unlinked_tags),
            "total": len(unique_codes) + len(unlinked_tags),
        },
        "fetched_at": stamp(timezone.now()),
    }


def reader_lookup(plugin, data):
    """Read-only lookup for portable RFID readers, proxied exclusively through bambu_collector."""
    from .scope import FilamentScope

    if not isinstance(data, dict):
        raise ValidationError({"detail": "Send a JSON object."})
    scope = FilamentScope(plugin)
    code = normalize_code(data.get("code")) if data.get("code") else None
    tray_uuid = clean_identity(data.get("tray_uuid"), 64)
    tag_uid = clean_identity(data.get("tag_uid"), 32)
    material = str(data.get("material") or "")[:40]
    sub_brand = str(data.get("sub_brand") or "")[:80]
    colors = clean_colors(data.get("colors"))

    if not code and not tray_uuid and not tag_uid:
        raise ValidationError({"detail": "Provide at least one of tray_uuid, tag_uid, or code."})

    # 1. Direct reel code lookup
    if code:
        reel = FilamentReel.objects.select_related("stock_item__part", "stock_item__location").filter(code=code).first()
        if reel is None:
            return {"match_state": "not_found", "reel": None, "suggestions": [], "thumbnail_part_pk": None, "mismatch": None}
        payload, thumb_pk, mismatch = _format_reader_reel(scope, reel, material, sub_brand, colors)
        if reel.status == FilamentReel.Status.RETIRED:
            state = "retired_tag"
        elif reel.status == FilamentReel.Status.VOIDED:
            state = "voided_tag"
        else:
            state = "code"
        return {"match_state": state, "reel": payload, "suggestions": [], "thumbnail_part_pk": thumb_pk, "mismatch": mismatch}

    # 2. Active tag link: prefer bambu-uuid over bambu-tag
    identities = []
    if tray_uuid:
        identities.append((UUID_NS, tray_uuid))
    if tag_uid:
        identities.append((TAG_NS, tag_uid))

    for ns, ident in identities:
        link = ReelTag.objects.select_related("reel__stock_item__part", "reel__stock_item__location").filter(
            namespace=ns, identifier=ident, active=True,
        ).first()
        if link is None:
            continue
        reel = link.reel
        payload, thumb_pk, mismatch = _format_reader_reel(scope, reel, material, sub_brand, colors)
        if reel.status == FilamentReel.Status.ACTIVE:
            state = "linked"
        elif reel.status == FilamentReel.Status.RETIRED:
            state = "retired_tag"
        else:
            state = "voided_tag"
        return {"match_state": state, "reel": payload, "suggestions": [], "thumbnail_part_pk": thumb_pk, "mismatch": mismatch}

    # 3. Unlinked tag: return closest filament suggestions without writing ObservedTag
    suggestions = []
    if colors:
        matcher = Matcher(plugin)
        raw_suggestions = matcher.suggest(material, sub_brand, colors)
        for item in raw_suggestions:
            fil = matcher.by_part.get(item["part"])
            chain = [item["part"]] + [pk for pk in (fil["members"] if fil else []) if pk != item["part"]]
            suggestions.append({**item, "thumbnail_part_pk": _thumbnail_part_pk(chain)})
    return {"match_state": "unlinked", "reel": None, "suggestions": suggestions, "thumbnail_part_pk": None, "mismatch": None}


# ── Settings view, Pi scanners & collector commands (staff) ─────────────────

def _clean_reader_id(value):
    rid = str(value or "").strip()
    if not READER_ID_RE.match(rid):
        raise ValidationError({"reader_id": "Enter a valid reader ID (3-64 letters, digits, '.', '_' or '-')."})
    return rid


def _clean_reader_name(value, required=True):
    text = re.sub(r"\s+", " ", str(value or "")).strip()[:80]
    if required and not text:
        raise ValidationError({"name": "Enter a scanner name."})
    return text


def _clean_pairing_code(value):
    if value in (None, ""):
        return None
    cleaned = re.sub(r"[^A-Za-z0-9]", "", str(value)).upper()
    if len(cleaned) != 6:
        raise ValidationError({"pairing_code": "Pairing code must be 6 characters (e.g. ABC-DEF)."})
    return f"{cleaned[:3]}-{cleaned[3:]}"


def _require_approved_key():
    key = approved_key()
    if key is None:
        raise ValidationError({"detail": "Approve the Bambu collector key before sending commands."})
    return key


@transaction.atomic
def queue_command(user, kind, payload, *, message=""):
    key = _require_approved_key()
    cmd = CollectorCommand.objects.create(
        collector_key=key,
        kind=kind,
        payload=payload,
        created_by=user,
        created_by_name=user_name(user),
    )
    if message:
        event(f"{kind}_queued", audit=kind != "readers_sync", user=user, command_id=cmd.pk, message=message)
    return _command_dict(cmd)


def queue_reader_approve(user, data):
    rid = _clean_reader_id(data.get("reader_id"))
    pairing_code = _clean_pairing_code(data.get("pairing_code"))
    name = _clean_reader_name(data.get("name"), required=False) if "name" in data and data.get("name") not in (None, "") else None
    payload = {"reader_id": rid}
    if pairing_code:
        payload["pairing_code"] = pairing_code
    if name:
        payload["name"] = name
    return queue_command(user, "reader_approve", payload, message=f"Queued approval for Pi scanner {rid}")


def queue_reader_revoke(user, data):
    rid = _clean_reader_id(data.get("reader_id"))
    return queue_command(user, "reader_revoke", {"reader_id": rid}, message=f"Queued revoke for Pi scanner {rid}")


def queue_reader_delete(user, data):
    rid = _clean_reader_id(data.get("reader_id"))
    return queue_command(user, "reader_delete", {"reader_id": rid}, message=f"Queued delete for Pi scanner {rid}")


def queue_reader_rename(user, data):
    rid = _clean_reader_id(data.get("reader_id"))
    name = _clean_reader_name(data.get("name"), required=True)
    return queue_command(user, "reader_rename", {"reader_id": rid, "name": name}, message=f"Queued rename for Pi scanner {rid} to '{name}'")


def queue_reader_create(user, data):
    name = _clean_reader_name(data.get("name"), required=True)
    raw_rid = str(data.get("reader_id") or "").strip()
    rid = _clean_reader_id(raw_rid) if raw_rid else f"reader-{secrets.token_hex(4)}"
    token = f"bcr_{secrets.token_urlsafe(32)}"
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cmd = queue_command(
        user,
        "reader_create",
        {"reader_id": rid, "name": name, "token_hash": token_hash},
        message=f"Queued pre-issued Pi scanner {rid} ({name})",
    )
    return cmd, token, {"reader_id": rid, "name": name}


def queue_service_command(user, data):
    kind = str(data.get("kind") or "").strip()
    if kind not in ALLOWED_SERVICE_COMMANDS:
        raise ValidationError({"kind": f"Unknown collector command '{kind}'."})
    label = {
        "readers_sync": "Requested scanner inventory sync",
        "printers_reconnect": "Queued reconnect for all printers",
    }[kind]
    return queue_command(user, kind, {}, message=label)


def pending_settings_counts(user):
    if not (user and user.is_staff):
        return {"pending_readers": 0, "pending_collector_key": False, "pending_tls": 0, "total": 0}
    key = approved_key()
    hb = key.heartbeat if key and isinstance(key.heartbeat, dict) else {}
    readers = hb.get("readers") if isinstance(hb.get("readers"), list) else []
    pending_readers = sum(1 for row in readers if isinstance(row, dict) and row.get("status") == "pending")
    pending_key = CollectorKey.objects.filter(status=CollectorKey.Status.PENDING).exists()
    pending_tls = Printer.objects.exclude(tls_offered_sha256="").count()
    return {
        "pending_readers": pending_readers,
        "pending_collector_key": pending_key,
        "pending_tls": pending_tls,
        "total": pending_readers + (1 if pending_key else 0) + pending_tls,
    }


def _reader_online(last_seen_at, now):
    if not last_seen_at:
        return False
    try:
        parsed = parse_time(last_seen_at, "last_seen_at")
    except ValidationError:
        return False
    return now - parsed <= READER_ONLINE


def collector_settings_payload(plugin):
    items = []
    for field, key, typ, label, help_text in COLLECTOR_SETTING_DEFS:
        default = plugin.SETTINGS.get(key, {}).get("default")
        value = setting(plugin, key, default if default is not None else (False if typ is bool else 0))
        items.append({
            "key": field,
            "type": "bool" if typ is bool else "int",
            "label": label,
            "help": help_text,
            "value": value,
        })
    return items


def update_collector_settings(plugin, user, data):
    from django.core.exceptions import ValidationError as DjangoValidationError

    if not isinstance(data, dict):
        raise ValidationError({"detail": "Send a JSON object of settings."})
    def_map = {field: (key, typ, label) for field, key, typ, label, _ in COLLECTOR_SETTING_DEFS}
    changed = []
    errors = {}
    validated = []
    for field, raw_value in data.items():
        if field not in def_map:
            errors[field] = "Unknown or non-editable setting."
            continue
        setting_key, typ, label = def_map[field]
        if typ is bool:
            if not isinstance(raw_value, bool):
                errors[field] = "Send true or false."
                continue
            value = raw_value
        else:
            if isinstance(raw_value, bool):
                errors[field] = "Enter a whole number."
                continue
            try:
                value = int(raw_value)
            except (TypeError, ValueError):
                errors[field] = "Enter a whole number."
                continue
        validators = plugin.SETTINGS.get(setting_key, {}).get("validator") or []
        if not isinstance(validators, list):
            validators = [validators]
        try:
            for validator in validators:
                validator(value)
        except (DjangoValidationError, ValueError) as exc:
            errors[field] = str(exc)
            continue
        validated.append((field, setting_key, label, value))
    if errors:
        raise ValidationError(errors)
    for field, setting_key, label, value in validated:
        current = setting(plugin, setting_key, plugin.SETTINGS.get(setting_key, {}).get("default"))
        if current != value:
            plugin.set_setting(setting_key, value)
            changed.append(f"{label}={value}")
    if changed:
        event("collector_settings", audit=True, user=user, changes=changed,
              message=f"Updated collector settings: {', '.join(changed)}")
    return changed


def settings_overview(plugin, user):
    """Unified payload for the Filament Dashboard Settings tab (staff only)."""
    now = timezone.now()
    data = overview(plugin, user)
    key = approved_key()
    hb = key.heartbeat if key and isinstance(key.heartbeat, dict) else {}
    raw_readers = hb.get("readers") if isinstance(hb.get("readers"), list) else []
    recent_cmds = list(CollectorCommand.objects.filter(collector_key=key).order_by("-created_at", "-pk")[:25]) if key else []
    active_by_reader = {}
    for cmd in recent_cmds:
        if cmd.status in (CollectorCommand.Status.PENDING, CollectorCommand.Status.DISPATCHED):
            rid = (cmd.payload or {}).get("reader_id")
            if rid and rid not in active_by_reader:
                active_by_reader[rid] = _command_dict(cmd)
    readers = []
    for row in raw_readers:
        if not isinstance(row, dict) or not row.get("reader_id"):
            continue
        rid = row["reader_id"]
        readers.append({
            **row,
            "online": _reader_online(row.get("last_seen_at"), now),
            "pending_command": active_by_reader.get(rid),
        })
    status_rank = {"pending": 0, "approved": 1, "revoked": 2}
    readers.sort(key=lambda r: (status_rank.get(r.get("status"), 9), r.get("name", "").lower(), r.get("reader_id", "")))
    if data.get("collector"):
        data["collector"]["online"] = bool(
            key and key.last_seen_at is not None and now - key.last_seen_at <= COLLECTOR_OFFLINE
        )
    data["readers"] = readers
    data["readers_updated_at"] = hb.get("readers_updated_at")
    data["commands"] = [_command_dict(cmd) for cmd in recent_cmds]
    data["has_active_commands"] = any(
        cmd.status in (CollectorCommand.Status.PENDING, CollectorCommand.Status.DISPATCHED) for cmd in recent_cmds
    )
    from . import labels_config

    data["collector_settings"] = collector_settings_payload(plugin)
    data["settings_attention"] = pending_settings_counts(user)
    data["labels"] = labels_config.build_label_bundle(plugin)
    return data
