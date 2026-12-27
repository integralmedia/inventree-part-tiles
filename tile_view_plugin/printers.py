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
    COLLECTOR_USER,
    DISCOVERY,
    FRESH_MINUTES,
    NOTIFY_GROUP,
    PUSHALL_MINUTES,
    REMINDER_HOURS,
    RETENTION_DAYS,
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
FUTURE_SKEW = timedelta(minutes=2)
MIN_KEY_BITS = 3072
HEX = re.compile(r"^[0-9A-F]{8,64}$")
COLOR_HEX = re.compile(r"^[0-9A-F]{6}([0-9A-F]{2})?$")
SERIAL = re.compile(r"^[0-9A-Z]{6,40}$")
HOST = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,255}$")
ACCESS_CODE = re.compile(r"^[A-Za-z0-9]{6,32}$")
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
    payload = {
        "schema": SCHEMA,
        "key_status": key.status if key else "unknown",
        "discovery": setting(plugin, DISCOVERY, True),
        "pushall_minutes": max(5, setting(plugin, PUSHALL_MINUTES, 15)),
        "printers": printers,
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


@transaction.atomic
def heartbeat(plugin, key, data):
    if key is None:
        raise PermissionDenied("Enroll the collector key first.")
    now = timezone.now()
    key = CollectorKey.objects.select_for_update().get(pk=key.pk)
    states = data.get("printers") if isinstance(data.get("printers"), dict) else {}
    key.last_seen_at = now
    key.collector_version = str(data.get("version") or key.collector_version)[:40]
    try:
        depth = max(0, int(data.get("queue_depth") or 0))
    except (TypeError, ValueError):
        raise ValidationError({"queue_depth": "Send a whole number."})
    key.heartbeat = {
        "queue_depth": depth,
        "started_at": data.get("started_at"),
        "discovery": data.get("discovery"),
    }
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
    if prune:
        prune_history(plugin, now)
    return {"status": key.status}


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
    return {"status": "stored", "fresh": fresh}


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
    link = ReelTag.objects.create(namespace=namespace, identifier=identifier, reel=reel, linked_by=user, linked_by_name=user_name(user))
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
            "slot": slot.pk, "label": slot_label(slot), "source": slot.reel_source, "since": stamp(slot.reel_since),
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


def _format_reader_reel(scope, reel, material="", sub_brand="", colors=None):
    from . import dashboard

    payload = dashboard.reel_payload(reel, scope, history=True)
    chain, category = dashboard.part_lineage(reel.part_pk)
    payload["thumbnail"] = dashboard.lineage_thumbnail(reel.part_pk, chain=chain)
    payload["filament"] = dashboard.reel_filament(chain, category)
    payload["hex"] = payload["filament"].get("hex")
    thumb_pk = _thumbnail_part_pk(chain)
    mismatch = None
    if reel.status == FilamentReel.Status.ACTIVE and (colors or material or sub_brand):
        matcher = Matcher(scope.plugin)
        mismatch = matcher.mismatch(reel.part_pk, material, sub_brand, colors or [])
    return payload, thumb_pk, mismatch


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
        return {"match_state": "code", "reel": payload, "suggestions": [], "thumbnail_part_pk": thumb_pk, "mismatch": mismatch}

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
