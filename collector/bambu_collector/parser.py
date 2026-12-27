"""Turn Bambu printer MQTT reports into Part Tiles observation snapshots.

Payload semantics follow Bambu Studio (DevFilaSystem.cpp, json_diff.cpp):
- ``print.msg`` 0 is a full report and 1 a diff. Diffs merge recursively into objects and replace arrays.
  LAN reports without ``msg`` are merged as well, so partial reports from older firmware keep earlier fields.
- AMS ``info`` bits 0-3 give the unit type; tray ``state`` bits 5-7 give the remaining-estimate status.
- ``tray_exist_bits`` marks loaded slots: AMS/AMS Lite/AMS 2 Pro use id*4+slot, AMS HT 16+(id-128)+slot.
- External holders are ``vir_slot`` entries 255 (main/right) and 254 (deputy/left), or ``vt_tray`` (255) on older firmware.
"""

from datetime import datetime, timezone
import re

SCHEMA = 1
COLOR_HEX = re.compile(r"^[0-9A-F]{6}([0-9A-F]{2})?$")
AMS_TYPES = {1: "ams", 2: "ams_lite", 3: "ams_2_pro", 4: "ams_ht", 5: "ams_lite"}
MODULE_KINDS = {"ams": "ams", "ams_f1": "ams_lite", "n3f": "ams_2_pro", "n3s": "ams_ht"}
REMAIN_STATUS = {0: "done", 1: "refreshing", 2: "cloud_timeout", 3: "no_data", 4: "initializing"}
EXTERNAL_MAIN = 255


def merge(base, update):
    """Bambu diff restore: objects merge recursively, everything else (including arrays) is replaced."""
    for key, value in update.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            merge(base[key], value)
        else:
            base[key] = value
    return base


def as_int(value, base=10):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str) and value.strip():
        try:
            return int(value.strip(), base)
        except ValueError:
            try:
                return int(float(value))
            except ValueError:
                return None
    return None


def as_float(value):
    try:
        return float(value) if value not in (None, "") and not isinstance(value, bool) else None
    except (TypeError, ValueError):
        return None


def bits(value):
    """Bambu sends bit sets as hex strings (sometimes as ints)."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return as_int(value, 16) if isinstance(value, str) else None


def has_bit(value, index):
    return value is not None and index >= 0 and bool(value >> index & 1)


class PrinterState:
    """Merged report state for one printer plus the firmware module list."""

    def __init__(self):
        self.print = {}
        self.modules = []
        self.full = False
        self.versions = False

    def apply(self, message):
        """Apply one decoded MQTT message. Returns True when filament-relevant state may have changed."""
        changed = False
        report = message.get("print") if isinstance(message, dict) else None
        if isinstance(report, dict) and report.get("command") in (None, "push_status"):
            if report.get("msg") == 0 or not self.print:
                self.print = {}
            merge(self.print, report)
            if report.get("msg") == 0 or "ams" in report:
                self.full = True
            changed = any(key in report for key in ("ams", "vir_slot", "vt_tray"))
        info = message.get("info") if isinstance(message, dict) else None
        if isinstance(info, dict) and info.get("command") == "get_version" and isinstance(info.get("module"), list):
            self.modules = [module for module in info["module"] if isinstance(module, dict)]
            self.versions = True
            changed = True
        return changed

    def firmware(self):
        for module in self.modules:
            if module.get("name") == "ota":
                return str(module.get("sw_ver") or "")
        return ""

    def ams_serials(self):
        """AMS serial numbers by AMS id, from module names like ``ams/0``, ``n3f/1`` or ``n3s/128``."""
        serials = {}
        for module in self.modules:
            name = str(module.get("name") or "")
            prefix, _, suffix = name.partition("/")
            if prefix not in MODULE_KINDS:
                continue
            index = as_int(suffix) if suffix else 0
            serial = str(module.get("sn") or "").strip().upper()
            if index is not None and serial and set(serial) != {"0"}:
                serials[index] = (serial, MODULE_KINDS[prefix])
        return serials


def ams_kind(entry, module_kind):
    info = bits(entry.get("info"))
    if info is not None and info & 0xF in AMS_TYPES:
        return AMS_TYPES[info & 0xF]
    return module_kind or "other"


def exist_index(kind, ams_id, slot):
    if kind == "ams_ht" or ams_id >= 128:
        return 16 + (ams_id - 128) + slot
    return ams_id * 4 + slot


def remain_fields(tray):
    remain = as_int(tray.get("remain"))
    status = None
    state = as_int(tray.get("state"))
    if state is not None:
        status = REMAIN_STATUS.get(state >> 5 & 0x7, "unknown")
    return {
        "remain": remain if remain is not None and 0 <= remain <= 100 else None,
        "remain_status": status,
    }


def clean_colors(raw_cols, primary):
    out = []
    for item in (raw_cols if isinstance(raw_cols, list) else []):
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


def tray_fields(tray):
    color = str(tray.get("tray_color") or "")
    colors = clean_colors(tray.get("cols"), color[:8])
    return {
        "tray_uuid": str(tray.get("tray_uuid") or ""),
        "tag_uid": str(tray.get("tag_uid") or ""),
        "material": str(tray.get("tray_type") or ""),
        "sub_brand": str(tray.get("tray_sub_brands") or ""),
        "color": color[:8],
        "colors": colors,
        "tray_info_idx": str(tray.get("tray_info_idx") or ""),
        "weight": as_int(tray.get("tray_weight")),
        "diameter": as_float(tray.get("tray_diameter")),
        "remain_g": (lambda grams: grams if grams is not None and grams >= 0 else None)(as_int(tray.get("remain_g"))),
        "nozzle_temp_min": as_int(tray.get("nozzle_temp_min")),
        "nozzle_temp_max": as_int(tray.get("nozzle_temp_max")),
        **remain_fields(tray),
    }


def has_filament(tray):
    return bool(str(tray.get("tray_type") or "").strip())


def snapshot(serial, state, observed_at=None, model=""):
    """Build a schema-1 snapshot, or None until the printer has sent a full report."""
    if not state.full:
        return None
    report = state.print
    ams_root = report.get("ams") if isinstance(report.get("ams"), dict) else {}
    units = ams_root.get("ams") if isinstance(ams_root.get("ams"), list) else []
    exist_ams = bits(ams_root.get("ams_exist_bits"))
    exist_tray = bits(ams_root.get("tray_exist_bits"))
    serials = state.ams_serials()
    ams = []
    slots = []
    for entry in units:
        if not isinstance(entry, dict):
            continue
        ams_id = as_int(entry.get("id"))
        if ams_id is None:
            continue
        module_serial, module_kind = serials.get(ams_id, ("", ""))
        kind = ams_kind(entry, module_kind)
        if exist_ams is not None and ams_id < 128 and not has_bit(exist_ams, ams_id):
            continue
        humidity = as_int(entry.get("humidity_raw"))
        ams.append({
            "index": ams_id,
            "serial": module_serial or str(entry.get("sn") or "").strip().upper(),
            "kind": kind,
            "humidity": humidity if humidity is not None and 0 <= humidity <= 100 else None,
            "temperature": as_float(entry.get("temp")),
        })
        for tray in entry.get("tray") or []:
            if not isinstance(tray, dict):
                continue
            slot = as_int(tray.get("id"))
            if slot is None:
                continue
            present = has_bit(exist_tray, exist_index(kind, ams_id, slot)) if exist_tray is not None else has_filament(tray)
            slots.append({"kind": "ams", "ams_index": ams_id, "tray": slot, "present": present,
                          **(tray_fields(tray) if present else {})})
    external = report.get("vir_slot")
    if isinstance(external, list):
        trays = [tray for tray in external if isinstance(tray, dict)]
    elif isinstance(report.get("vt_tray"), dict):
        trays = [{**report["vt_tray"], "id": str(EXTERNAL_MAIN)}]
    else:
        trays = []
    for tray in trays:
        slot = as_int(tray.get("id"))
        if slot is None:
            continue
        present = has_filament(tray)
        slots.append({"kind": "external", "ams_index": None, "tray": slot, "present": present,
                      **(tray_fields(tray) if present else {})})
    return {
        "schema": SCHEMA,
        "printer": serial,
        "observed_at": (observed_at or datetime.now(timezone.utc)).isoformat(timespec="microseconds"),
        "firmware": state.firmware(),
        "model": model,
        "ams": ams,
        "slots": slots,
    }


def fingerprint(snap):
    """Content of a snapshot without its timestamp, to detect real changes."""
    if snap is None:
        return None
    return repr({key: value for key, value in snap.items() if key != "observed_at"})
