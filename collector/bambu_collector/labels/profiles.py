"""Printer profile JSON loader, validator, label ordering, and reel data context."""

from __future__ import annotations

from datetime import date
import hashlib
import json
import math
from pathlib import Path

BUILTIN_PROFILES_DIR = Path(__file__).resolve().parent / "profiles"

VALID_FORM_FACTORS = ("die_cut", "round_die_cut", "endless")
VALID_ELEMENT_TYPES = ("rect", "circle", "line", "text", "barcode", "swatch")
VALID_ROTATIONS = (0, 90, 180, 270)

DEFAULT_BARCODE_FORMAT = "reel_prefix"
BARCODE_FORMATS: list[dict] = [
    {"id": "reel_prefix", "label": "REEL:CODE", "example": "REEL:M2SX", "summary": "Recommended — unambiguous & resolves directly via collector"},
    {"id": "reel_code", "label": "CODE Only", "example": "M2SX", "summary": "Shortest 4-char payload for narrow labels"},
    {"id": "stock_id", "label": "Stock ID", "example": "SI1239", "summary": "Compact InvenTree stock item ID"},
    {"id": "inventree_json", "label": "InvenTree JSON", "example": "{\"stockitem\": 1239}", "summary": "Native InvenTree JSON barcode format"},
]
BARCODE_FORMAT_IDS = {item["id"] for item in BARCODE_FORMATS}


def compute_label_area_mm2(label: dict, *, length_mm: float | None = None) -> float:
    """Compute physical label area in square millimeters for consistent sorting."""
    ff = str(label.get("form_factor") or "die_cut")
    w = float(label.get("tape_width_mm") or 0.0)
    if ff == "round_die_cut":
        return math.pi * ((w / 2.0) ** 2)
    if ff == "endless":
        l_val = float(length_mm if length_mm is not None else (label.get("default_length_mm") or w))
        return w * l_val
    l_val = float(label.get("tape_length_mm") or w)
    return w * l_val


def compute_label_orientation(label: dict, *, canvas_px: tuple[int, int] | None = None) -> str:
    """Classify reading orientation as 'landscape', 'portrait', or 'square'."""
    explicit = str(label.get("orientation") or "").strip().lower()
    if explicit in ("landscape", "portrait", "square"):
        return explicit
    cw, ch = canvas_px if canvas_px is not None else tuple(label.get("canvas_px") or (1, 1))
    if cw > ch * 1.05:
        return "landscape"
    if ch > cw * 1.05:
        return "portrait"
    return "square"


def enrich_label_spec(label: dict) -> dict:
    """Return a copy of a label spec annotated with area_mm2, orientation, and summary fields."""
    out = dict(label)
    cw, ch = int(label["canvas_px"][0]), int(label["canvas_px"][1])
    area = compute_label_area_mm2(label)
    orient = compute_label_orientation(label, canvas_px=(cw, ch))
    out["area_mm2"] = round(area, 1)
    out["orientation"] = orient
    ff = str(label.get("form_factor") or "die_cut")
    w_mm = label.get("tape_width_mm")
    if ff == "round_die_cut":
        out["size_text"] = f"Ø {w_mm:g} mm"
    elif ff == "endless":
        dlen = label.get("default_length_mm") or 60
        out["size_text"] = f"{w_mm:g}×{dlen:g} mm (roll)"
    else:
        l_mm = label.get("tape_length_mm")
        out["size_text"] = f"{w_mm:g}×{l_mm:g} mm"
    return out


def validate_printer_profile(data: object) -> tuple[bool, list[str]]:
    """Validate a printer profile JSON dictionary and return (is_valid, errors)."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return False, ["Profile root must be a JSON object."]

    for key in ("id", "name", "vendor", "model"):
        if not str(data.get(key) or "").strip():
            errors.append(f"Missing required field '{key}'.")

    dpi = data.get("dpi")
    if not isinstance(dpi, (int, float)) or dpi <= 0:
        errors.append("Field 'dpi' must be a positive number.")

    labels = data.get("labels")
    if not isinstance(labels, list) or not labels:
        errors.append("Field 'labels' must be a non-empty list.")
        return False, errors

    seen_ids: set[str] = set()
    for idx, lbl in enumerate(labels):
        prefix = f"labels[{idx}]"
        if not isinstance(lbl, dict):
            errors.append(f"{prefix} must be an object.")
            continue
        lid = str(lbl.get("id") or "").strip()
        if not lid:
            errors.append(f"{prefix} missing 'id'.")
        elif lid in seen_ids:
            errors.append(f"Duplicate label id '{lid}'.")
        else:
            seen_ids.add(lid)

        ff = str(lbl.get("form_factor") or "")
        if ff not in VALID_FORM_FACTORS:
            errors.append(f"{prefix} ({lid}) invalid form_factor '{ff}'.")

        rot = lbl.get("print_rotation", 0)
        if rot not in VALID_ROTATIONS:
            errors.append(f"{prefix} ({lid}) invalid print_rotation '{rot}'.")

        for dim_key in ("dots_printable", "canvas_px"):
            pair = lbl.get(dim_key)
            allow_zero_h = (dim_key == "dots_printable" and ff == "endless")
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not isinstance(pair[0], (int, float))
                or pair[0] <= 0
                or not isinstance(pair[1], (int, float))
                or (pair[1] < 0 if allow_zero_h else pair[1] <= 0)
            ):
                errors.append(f"{prefix} ({lid}) '{dim_key}' must be valid [w, h].")

        w_mm = lbl.get("tape_width_mm")
        if not isinstance(w_mm, (int, float)) or w_mm <= 0:
            errors.append(f"{prefix} ({lid}) 'tape_width_mm' must be > 0.")

        layouts = lbl.get("layouts")
        if not isinstance(layouts, dict) or "reel" not in layouts:
            errors.append(f"{prefix} ({lid}) must define layouts.reel.")
            continue
        reel_layout = layouts["reel"]
        if not isinstance(reel_layout, dict) or not isinstance(reel_layout.get("elements"), list):
            errors.append(f"{prefix} ({lid}) layouts.reel.elements must be a list.")
            continue
        for e_idx, el in enumerate(reel_layout["elements"]):
            if not isinstance(el, dict):
                errors.append(f"{prefix} ({lid}) element[{e_idx}] must be an object.")
                continue
            etype = el.get("type")
            if etype not in VALID_ELEMENT_TYPES:
                errors.append(f"{prefix} ({lid}) element[{e_idx}] unknown type '{etype}'.")

    default_id = str(data.get("default_label_id") or "").strip()
    if default_id and default_id not in seen_ids:
        errors.append(f"default_label_id '{default_id}' not found in labels[].")

    return len(errors) == 0, errors


def load_printer_profiles(extra_dirs: list[Path] | None = None) -> tuple[dict[str, dict], list[str]]:
    """Load and validate bundled printer profiles (plus optional extra dirs)."""
    profiles: dict[str, dict] = {}
    errors: list[str] = []
    search_dirs: list[Path] = [BUILTIN_PROFILES_DIR]
    if extra_dirs:
        for d in extra_dirs:
            if d and d not in search_dirs:
                search_dirs.append(Path(d))

    for folder in search_dirs:
        if not folder.exists() or not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                errors.append(f"{path.name}: {exc}")
                continue
            ok, errs = validate_printer_profile(raw)
            if not ok:
                errors.append(f"{path.name}: {'; '.join(errs)}")
                continue
            enriched_labels = [enrich_label_spec(lbl) for lbl in raw["labels"]]
            enriched_labels.sort(key=lambda item: (item["area_mm2"], float(item.get("tape_width_mm") or 0), item["id"]))
            profile = dict(raw)
            profile["labels"] = enriched_labels
            profile["source_path"] = str(path)
            profile["is_builtin"] = folder == BUILTIN_PROFILES_DIR
            profiles[profile["id"]] = profile

    return profiles, errors


def get_printer_profile(profile_id: str, extra_dirs: list[Path] | None = None) -> dict | None:
    profiles, _ = load_printer_profiles(extra_dirs=extra_dirs)
    return profiles.get(str(profile_id or "").strip())


def list_profile_labels(profile: dict) -> list[dict]:
    """Return profile labels sorted smallest-to-largest by area (mm^2)."""
    labels = [enrich_label_spec(lbl) if "area_mm2" not in lbl else lbl for lbl in profile.get("labels", [])]
    labels.sort(key=lambda item: (float(item.get("area_mm2") or 0), float(item.get("tape_width_mm") or 0), str(item.get("id") or "")))
    return labels


def get_label_spec(profile: dict, label_id: str) -> dict | None:
    target = str(label_id or "").strip()
    labels = list_profile_labels(profile)
    for lbl in labels:
        if lbl.get("id") == target:
            return lbl
    default_id = str(profile.get("default_label_id") or "").strip()
    if default_id:
        for lbl in labels:
            if lbl.get("id") == default_id:
                return lbl
    return labels[0] if labels else None


def format_barcode_payload(reel: dict | None, fil: dict | None = None, barcode_format: str = DEFAULT_BARCODE_FORMAT) -> tuple[str, str]:
    """Return (encoded_payload, human_caption) for a reel using the selected format."""
    reel = reel if isinstance(reel, dict) else {}
    code = str(reel.get("code") or "TEST").strip().upper()
    stock = reel.get("stock") if isinstance(reel.get("stock"), dict) else {}
    stock_pk = stock.get("pk")
    fmt = str(barcode_format or DEFAULT_BARCODE_FORMAT).strip().lower()
    if fmt not in BARCODE_FORMAT_IDS:
        fmt = DEFAULT_BARCODE_FORMAT

    if fmt == "reel_code":
        return code, code
    if fmt == "stock_id" and stock_pk not in (None, "", 0, "0"):
        payload = f"SI{int(stock_pk)}"
        return payload, f"{payload}  ({code})"
    if fmt == "inventree_json" and stock_pk not in (None, "", 0, "0"):
        payload = json.dumps({"stockitem": int(stock_pk)})
        return payload, f"Stock #{int(stock_pk)}  ({code})"
    # Default: REEL:<CODE>
    payload = f"REEL:{code}"
    return payload, payload


def build_reel_context(
    reel: dict | None,
    fil: dict | None = None,
    *,
    barcode_format: str = DEFAULT_BARCODE_FORMAT,
) -> dict[str, str]:
    """Build flat string template context for {{token}} substitution in label layouts."""
    reel = reel if isinstance(reel, dict) else {}
    fil = fil if isinstance(fil, dict) else {}
    stock = reel.get("stock") if isinstance(reel.get("stock"), dict) else {}

    code = str(reel.get("code") or "—").strip().upper()
    kind = str(reel.get("kind") or "").strip()
    kind_upper = kind.upper()
    status = str(reel.get("status") or "").strip()
    sealed = bool(reel.get("sealed"))
    if status.lower() in ("retired", "voided"):
        state_badge = "RETIRED"
    elif sealed:
        state_badge = "SEALED"
    else:
        state_badge = "OPENED"

    qty = reel.get("registered_quantity")
    unit = str(reel.get("unit") or "").strip()
    qty_label = ""
    if qty not in (None, ""):
        try:
            q_num = float(qty)
            q_str = f"{q_num:g}"
        except (TypeError, ValueError):
            q_str = str(qty)
        qty_label = f"{q_str} {unit}".strip()

    meta_parts = [p for p in (kind_upper, qty_label, state_badge) if p]
    meta_line = "  ·  ".join(meta_parts)

    brand = str(fil.get("brand") or "").strip()
    ftype = str(fil.get("type") or "").strip()
    colour = str(fil.get("colour") or "").strip()
    fil_code = str(fil.get("code") or "").strip()
    fil_hex = str(fil.get("hex") or "").strip()
    title = str(fil.get("title") or "").strip()
    if not title:
        parts = [p for p in (brand, ftype, colour) if p]
        title = " - ".join(parts) if parts else str(fil.get("part_name") or f"Reel {code}")

    subtitle = " · ".join(p for p in (brand, ftype) if p) or title
    stock_pk_raw = stock.get("pk")
    stock_pk = str(int(stock_pk_raw)) if stock_pk_raw not in (None, "", 0, "0") else ""
    stock_loc = str(stock.get("location") or reel.get("location") or "").strip()
    home_shelf = str(reel.get("home_shelf") or stock_loc or "").strip()

    barcode_data, barcode_caption = format_barcode_payload(reel, fil, barcode_format=barcode_format)
    stock_line = f"Stock #{stock_pk}" if stock_pk else ""
    if stock_line and fil_code:
        stock_code_line = f"{stock_line}  ·  {fil_code}"
    else:
        stock_code_line = stock_line or fil_code

    return {
        "reel.code": code,
        "reel.kind": kind,
        "reel.kind_upper": kind_upper,
        "reel.status": status.upper() if status else state_badge,
        "reel.state_badge": state_badge,
        "reel.qty_label": qty_label,
        "reel.meta_line": meta_line,
        "reel.meta_short": " · ".join(p for p in (qty_label, state_badge) if p) or state_badge,
        "reel.home_shelf": home_shelf,
        "reel.location": stock_loc,
        "filament.title": title,
        "filament.subtitle": subtitle,
        "filament.brand": brand,
        "filament.type": ftype,
        "filament.colour": colour,
        "filament.code": fil_code,
        "filament.hex": fil_hex,
        "stock.pk": stock_pk,
        "stock.label": stock_line,
        "stock.location": stock_loc,
        "stock.code_line": stock_code_line,
        "barcode.data": barcode_data,
        "barcode.caption": barcode_caption,
        "meta.date": date.today().isoformat(),
    }


def compute_bundle_version(profiles: dict, printers: list, policy: dict | None = None) -> str:
    """Deterministic 16-char SHA-256 hash over the canonical label bundle."""
    payload = {
        "profiles": profiles or {},
        "printers": printers or [],
        "policy": policy or {},
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def sample_reel_data() -> tuple[dict, dict]:
    """Return realistic sample (reel, fil) dicts for Printer Label Setup previews."""
    reel = {
        "code": "M2SX",
        "kind": "spool",
        "status": "active",
        "sealed": False,
        "registered_quantity": 1000,
        "unit": "g",
        "location": "Rack A · Shelf 2",
        "home_shelf": "Shelf A2",
        "stock": {"pk": 1239, "location": "Rack A · Shelf 2"},
    }
    fil = {
        "brand": "Bambu Lab",
        "type": "PLA Basic",
        "colour": "Jade White",
        "title": "Bambu Lab - PLA Basic - Jade White",
        "code": "10100",
        "hex": "#FFFFFF",
    }
    return reel, fil
