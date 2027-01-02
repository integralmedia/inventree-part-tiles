"""Deterministic 3D shelf packing engine, rainbow colour sorter, variable-row rack layout,
and cached Pillow isometric PNG renderer.

Pure Python module (no Django imports required) so it can be unit-tested standalone and
shared cleanly across InvenTree views, APIs, and preview renderers.

3D coordinate convention (inches):
  - Origin (0, 0, 0) is the Front-Left-Bottom corner of the shelf deck.
  - x: Left -> Right across shelf width (0 .. width_in)
  - y: Front -> Back along shelf depth (0 .. depth_in); y = 0 faces the viewer
  - z: Bottom -> Top along shelf usable height (0 .. usable_height_in)

Projection convention (shared with Pi Reader InventoryHelpers.js):
  - Front-facing axonometric 3D (cabinet isometric):
      sx = origin_x + (x + y * ISO_KX) * scale
      sy = origin_y - (z + y * ISO_KY) * scale
    with ISO_KX = 0.45, ISO_KY = 0.35 and painter's sort order (+z, -y, +x).
"""

from __future__ import annotations

from collections import OrderedDict, defaultdict
import colorsys
import hashlib
import io
import json
import math
from pathlib import Path
import re
from typing import Any

# Seeded default physical box dimensions (length, height, thickness) in inches.
DEFAULT_SPOOL_BOX_IN: tuple[float, float, float] = (8.5, 8.5, 2.75)
DEFAULT_REFILL_BOX_IN: tuple[float, float, float] = (7.25, 7.25, 2.5)

# Virtual fallback dimensions when a shelf has not been measured yet.
DEFAULT_VIRTUAL_DEPTH_IN: float = 24.0
DEFAULT_VIRTUAL_HEIGHT_IN: float = 12.0
DEFAULT_VIRTUAL_MIN_WIDTH_IN: float = 24.0

# Guardrail against runaway gram-unit typos expanding into thousands of boxes.
MAX_EXPANDED_BOXES_PER_ITEM: int = 60

# Axonometric projection coefficients shared with QML InventoryHelpers.js.
ISO_KX: float = 0.45
ISO_KY: float = 0.35

_EPS: float = 1e-4

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")

_LIGHT_NEUTRAL_RE = re.compile(
    r"\b(white|cream|ivory|clear|transparent|natural|bone|linen|pearl|snow|milk|alabaster)\b",
    re.IGNORECASE,
)
_DARK_NEUTRAL_RE = re.compile(
    r"\b(black|charcoal|gray|grey|silver|graphite|ash|slate|smoke|titanium|obsidian|onyx|gunmetal)\b",
    re.IGNORECASE,
)
_BROWN_METALLIC_RE = re.compile(
    r"\b(brown|walnut|oak|wood|mahogany|espresso|cocoa|chocolate|chestnut|bronze|copper|"
    r"tan|birch|bamboo|beige|khaki|sand|caramel|terracotta|cinnamon|taupe|teak|cedar|rust)\b",
    re.IGNORECASE,
)

# Built-in fallback hex palette when a part lacks an explicit hex parameter.
COLOUR_FALLBACK_HEX: dict[str, str] = {
    "white": "#FFFFFF",
    "cold white": "#F8F9FA",
    "warm white": "#F8F4EC",
    "matte white": "#F5F5F5",
    "ivory": "#FFFFF0",
    "cream": "#FFFDD0",
    "clear": "#E9ECEF",
    "transparent": "#E9ECEF",
    "natural": "#EDE6D6",
    "beige": "#D8C3A5",
    "tan birch": "#D2B48C",
    "bamboo": "#D6B588",
    "oak": "#C49A6C",
    "walnut": "#5C4033",
    "dark brown": "#5C4033",
    "brown": "#795548",
    "copper": "#B87333",
    "bronze": "#8C6239",
    "gold": "#D4AF37",
    "silver": "#C0C0C0",
    "light gray": "#CED4DA",
    "light grey": "#CED4DA",
    "gray": "#868E96",
    "grey": "#868E96",
    "dark gray": "#495057",
    "dark grey": "#495057",
    "space grey": "#495057",
    "charcoal": "#343A40",
    "matte black": "#1A1A1A",
    "black": "#111111",
    "red": "#E03131",
    "maroon": "#800000",
    "rosewood": "#65000B",
    "coral": "#FF6B6B",
    "orange": "#FD7E14",
    "yellow": "#FAB005",
    "lime green": "#82C91E",
    "olive green": "#6B8E23",
    "green": "#2F9E44",
    "forest green": "#2B8A3E",
    "dark green": "#2B8A3E",
    "light green": "#8CE99A",
    "mint": "#63E6BE",
    "mint green": "#63E6BE",
    "teal": "#0CA678",
    "turquoise": "#20C997",
    "cyan": "#15AABF",
    "light blue": "#74C0FC",
    "sky blue": "#4DABF7",
    "misty blue": "#7FA1B8",
    "blue": "#228BE6",
    "royal blue": "#3B5BDB",
    "dark blue": "#1864AB",
    "navy blue": "#1B365D",
    "indigo": "#4263EB",
    "purple": "#7950F2",
    "violet": "#7950F2",
    "magenta": "#BE4BDB",
    "pink": "#F06595",
    "hot pink": "#E64980",
    "rose gold": "#B76E79",
}

_PNG_CACHE: OrderedDict[tuple[str, int, int], bytes] = OrderedDict()
_PNG_CACHE_MAX = 64


# ── Helpers ──────────────────────────────────────────────────────────────────


def _r3(val: float) -> float:
    return round(float(val), 3)


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _to_pos_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) and num > 0 else None


def parse_box_dims(
    value: Any,
    default: tuple[float, float, float] = DEFAULT_SPOOL_BOX_IN,
) -> tuple[float, float, float]:
    """Parse box dimensions (length, height, thickness) from a CSV string or 3-sequence."""
    if value is None:
        return default
    if isinstance(value, str):
        parts = [p.strip() for p in value.replace("x", ",").replace("×", ",").split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        parts = list(value)
    else:
        return default
    if len(parts) != 3:
        return default
    parsed = [_to_pos_float(p) for p in parts]
    if any(p is None for p in parsed):
        return default
    return (float(parsed[0]), float(parsed[1]), float(parsed[2]))  # type: ignore[arg-type]


def normalize_rack_column_rows(value: Any, default: list[int] | None = None) -> list[int]:
    """Normalize a variable-row rack definition (e.g. [10, 8, 5] or '10, 8, 5')."""
    fallback = list(default) if default else [10]
    if value is None:
        return fallback
    if isinstance(value, str):
        raw_items: list[Any] = [p.strip() for p in value.split(",") if p.strip()]
    elif isinstance(value, (list, tuple)):
        raw_items = list(value)
    else:
        return fallback
    out: list[int] = []
    for entry in raw_items:
        try:
            n = int(entry)
        except (TypeError, ValueError):
            continue
        if n > 0:
            out.append(n)
    return out or fallback


def normalize_hex(hex_value: str | None, colour_name: str = "") -> str:
    """Return a canonical '#RRGGBB' uppercase hex string or '' if unparseable."""
    raw = str(hex_value or "").strip()
    m = _HEX_RE.match(raw)
    if m:
        digits = m.group(1)
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
        elif len(digits) == 8:
            digits = digits[:6]
        return f"#{digits.upper()}"
    name_key = str(colour_name or "").strip().casefold()
    if name_key:
        if name_key in COLOUR_FALLBACK_HEX:
            return COLOUR_FALLBACK_HEX[name_key]
        # Partial match longest key first so 'Dark Brown' beats 'Brown'
        for key in sorted(COLOUR_FALLBACK_HEX.keys(), key=len, reverse=True):
            if key in name_key:
                return COLOUR_FALLBACK_HEX[key]
    return ""


def hex_to_rgb(hex_str: str) -> tuple[int, int, int] | None:
    norm = normalize_hex(hex_str)
    if not norm:
        return None
    return (int(norm[1:3], 16), int(norm[3:5], 16), int(norm[5:7], 16))


# ── Colour & Material Sorting ────────────────────────────────────────────────


def color_sort_key(
    hex_value: str | None,
    colour_name: str = "",
) -> tuple[int, float, float, float, str]:
    """Deterministic rainbow sort key with split neutrals:
      - Group 0: White / Cream / Clear / Natural (brightest first)
      - Group 1: Chromatic Rainbow sweep (Red 0 deg -> Orange -> Yellow -> Green -> Cyan -> Blue -> Purple -> Pink)
      - Group 2: Grays / Silver / Charcoal / Black (lightest gray -> black)
      - Group 3: Browns / Wood / Bronze / Copper / Tan
      - Group 4: Unknown / unparseable colour
    """
    name = str(colour_name or "").strip()
    name_cf = name.casefold()
    norm = normalize_hex(hex_value, name)
    rgb = hex_to_rgb(norm) if norm else None

    if rgb is None:
        if name and _LIGHT_NEUTRAL_RE.search(name):
            return (0, 0.0, 0.0, 0.0, name_cf)
        if name and _BROWN_METALLIC_RE.search(name):
            return (3, 0.0, 0.0, 0.0, name_cf)
        if name and _DARK_NEUTRAL_RE.search(name):
            return (2, 0.0, 0.0, 0.0, name_cf)
        return (4, 0.0, 0.0, 0.0, name_cf)

    r, g, b = rgb[0] / 255.0, rgb[1] / 255.0, rgb[2] / 255.0
    h, s, v = colorsys.rgb_to_hsv(r, g, b)
    h_deg = h * 360.0

    # Light neutrals (White / Cream / Clear / Ivory / Natural) — check dark-neutral names first
    # so "Light Gray" (#CED4DA, v=0.855) or "Silver" stay in the Grays -> Black group.
    has_light_name = bool(_LIGHT_NEUTRAL_RE.search(name))
    has_dark_name = bool(_DARK_NEUTRAL_RE.search(name))
    has_brown_name = bool(_BROWN_METALLIC_RE.search(name))

    if (has_light_name and not has_dark_name and s <= 0.28 and v >= 0.72) or (
        not has_dark_name and not has_brown_name and s <= 0.16 and v >= 0.88
    ):
        return (0, round(-v, 4), round(s, 4), 0.0, name_cf)

    # Browns / Wood / Warm earth tones & Bronze/Copper
    if (has_brown_name and not has_light_name) or (
        12.0 <= h_deg <= 46.0 and v <= 0.58 and s >= 0.20
    ):
        return (3, round(-v, 4), round(h_deg, 2), round(-s, 4), name_cf)

    # Grays / Silver / Charcoal / Black
    if (has_dark_name and s <= 0.28) or (s <= 0.16 and v < 0.88):
        return (2, round(-v, 4), round(s, 4), 0.0, name_cf)

    # Chromatic rainbow: wrap deep crimson (352..360 deg) to (-8..0 deg) so Reds stay grouped together.
    adj_h = h_deg - 360.0 if h_deg >= 352.0 else h_deg
    return (1, round(adj_h, 2), round(-s, 4), round(-v, 4), name_cf)


def color_sort_tuple_json(hex_value: str | None, colour_name: str = "") -> list[Any]:
    """JSON-serializable list form of color_sort_key for API payloads."""
    return list(color_sort_key(hex_value, colour_name))


def extract_material_type(item: dict[str, Any]) -> str:
    """Return exact Filament Type label (e.g. 'PLA Basic', 'PLA Matte', 'PETG HF') or 'Other'."""
    for key in ("type", "material_type", "filament_type"):
        val = str(item.get(key) or "").strip()
        if val:
            return val
    return "Other"


def material_sort_key(material_type: str) -> tuple[int, str]:
    mat = str(material_type or "").strip() or "Other"
    return (1 if mat.casefold() == "other" else 0, mat.casefold())


# ── Item Normalization & Expansion ───────────────────────────────────────────


def _flatten_items(items_or_columns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    flat: list[dict[str, Any]] = []
    for entry in items_or_columns or []:
        if isinstance(entry, dict) and isinstance(entry.get("items"), list):
            flat.extend(entry["items"])
        elif isinstance(entry, dict):
            flat.append(entry)
    return flat


def expand_shelf_units(items_or_columns: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Expand inventory rows into individual physical box units.

    - Labelled reels (reel_code present) always represent 1 physical box.
    - Unlabelled stock items expand into ceil(quantity) physical boxes (min 1, capped at MAX_EXPANDED_BOXES_PER_ITEM).

    Returns (expanded_units, truncated_unit_count).
    """
    units: list[dict[str, Any]] = []
    truncated = 0
    for idx, raw in enumerate(_flatten_items(items_or_columns)):
        reel_code = raw.get("reel_code") or None
        stock_pk = raw.get("stock_pk")
        row_key = str(raw.get("row_key") or (f"reel:{reel_code}" if reel_code else f"stock:{stock_pk or idx}"))
        kind = str(raw.get("kind") or "spool").strip().lower()
        if kind not in ("spool", "refill"):
            kind = "spool"
        colour = str(raw.get("colour") or raw.get("color") or "").strip()
        hex_norm = normalize_hex(raw.get("hex"), colour)
        mat_type = extract_material_type(raw)
        brand = str(raw.get("brand") or "").strip()
        title = str(raw.get("title") or raw.get("part_name") or "").strip()

        if reel_code:
            count = 1
        else:
            qty_raw = raw.get("quantity", 1)
            try:
                qty_val = float(qty_raw)
            except (TypeError, ValueError):
                qty_val = 1.0
            if not math.isfinite(qty_val) or qty_val <= 0:
                count = 1
            else:
                raw_count = max(1, int(math.ceil(qty_val - _EPS)))
                if raw_count > MAX_EXPANDED_BOXES_PER_ITEM:
                    truncated += raw_count - MAX_EXPANDED_BOXES_PER_ITEM
                    count = MAX_EXPANDED_BOXES_PER_ITEM
                else:
                    count = raw_count

        rfid_state = str(raw.get("rfid_state") or "")
        if not rfid_state:
            if raw.get("has_rfid"):
                rfid_state = "linked"
            elif raw.get("no_rfid_tag_at"):
                rfid_state = "no_tag"
            elif raw.get("rfid_deferred_at"):
                rfid_state = "deferred"
            else:
                rfid_state = "missing"

        for u_idx in range(count):
            unit_id = row_key if count == 1 else f"{row_key}#{u_idx}"
            units.append({
                "id": unit_id,
                "row_key": row_key,
                "unit_index": u_idx,
                "unit_count": count,
                "reel_code": reel_code,
                "stock_pk": stock_pk,
                "part_pk": raw.get("part_pk"),
                "head": raw.get("head"),
                "kind": kind,
                "hex": hex_norm,
                "colour": colour,
                "type": mat_type,
                "brand": brand,
                "title": title,
                "sealed": bool(raw.get("sealed", True)),
                "rfid_state": rfid_state,
                "counted": bool(raw.get("counted", False)),
                "needs_review": bool(raw.get("needs_review", False)),
                "has_vendor_barcode": bool(raw.get("has_vendor_barcode", False)),
                "label_printed_at": raw.get("label_printed_at"),
            })
    return units, truncated


# ── 3D Packing Solver ────────────────────────────────────────────────────────


def _box_dims_for_kind(
    kind: str,
    spool_box_in: tuple[float, float, float],
    refill_box_in: tuple[float, float, float],
) -> tuple[float, float, float]:
    return refill_box_in if kind == "refill" else spool_box_in


def _overlap_area_2d(
    ax1: float, ay1: float, ax2: float, ay2: float,
    bx1: float, by1: float, bx2: float, by2: float,
) -> float:
    ox = min(ax2, bx2) - max(ax1, bx1)
    oy = min(ay2, by2) - max(ay1, by1)
    if ox <= _EPS or oy <= _EPS:
        return 0.0
    return ox * oy


def _boxes_intersect_3d(
    x: float, y: float, z: float, w: float, d: float, h: float,
    other: dict[str, Any],
) -> bool:
    if (x + w) <= other["x"] + _EPS or x >= (other["x"] + other["w"]) - _EPS:
        return False
    if (y + d) <= other["y"] + _EPS or y >= (other["y"] + other["d"]) - _EPS:
        return False
    if (z + h) <= other["z"] + _EPS or z >= (other["z"] + other["h"]) - _EPS:
        return False
    return True


def _make_placement(
    unit: dict[str, Any],
    *,
    x: float,
    y: float,
    z: float,
    w: float,
    d: float,
    h: float,
    orientation: str,
    placement_reason: str,
    col_index: int,
    is_overflow_col: bool,
    depth_slot: int,
) -> dict[str, Any]:
    return {
        "id": unit["id"],
        "row_key": unit["row_key"],
        "unit_index": unit["unit_index"],
        "unit_count": unit["unit_count"],
        "reel_code": unit["reel_code"],
        "stock_pk": unit["stock_pk"],
        "part_pk": unit["part_pk"],
        "head": unit["head"],
        "kind": unit["kind"],
        "hex": unit["hex"],
        "colour": unit["colour"],
        "type": unit["type"],
        "brand": unit["brand"],
        "title": unit["title"],
        "x": _r3(x),
        "y": _r3(y),
        "z": _r3(z),
        "w": _r3(w),
        "d": _r3(d),
        "h": _r3(h),
        "orientation": orientation,
        "placement_reason": placement_reason,
        "col_index": col_index,
        "is_overflow_col": is_overflow_col,
        "depth_slot": depth_slot,
        "sealed": unit["sealed"],
        "rfid_state": unit["rfid_state"],
        "counted": unit["counted"],
        "needs_review": unit["needs_review"],
        "has_vendor_barcode": unit["has_vendor_barcode"],
        "label_printed_at": unit["label_printed_at"],
    }


def _find_flat_top_slot(
    placed: list[dict[str, Any]],
    fw: float,
    fd: float,
    fh: float,
    max_x: float,
    max_y: float,
    max_z: float,
) -> tuple[float, float, float] | None:
    """Find the leftmost, frontmost, lowest supported slot on top of placed on-edge boxes."""
    if max_x + _EPS < fw or max_y + _EPS < fd:
        return None

    # Candidate x and y coordinates: 0.0 plus right/back edges of existing flat_top boxes
    # and clean multiples of fw/fd so stacked boxes stay neatly aligned.
    cand_xs: set[float] = {0.0}
    cand_ys: set[float] = {0.0}

    x_step = 0.0
    while x_step + fw <= max_x + _EPS:
        cand_xs.add(_r3(x_step))
        x_step += fw
    y_step = 0.0
    while y_step + fd <= max_y + _EPS:
        cand_ys.add(_r3(y_step))
        y_step += fd

    for p in placed:
        if p["orientation"] == "flat_top":
            rx = _r3(p["x"] + p["w"])
            if rx + fw <= max_x + _EPS:
                cand_xs.add(rx)
            ry = _r3(p["y"] + p["d"])
            if ry + fd <= max_y + _EPS:
                cand_ys.add(ry)

    footprint_area = fw * fd
    best: tuple[float, float, float] | None = None

    for tx in sorted(cand_xs):
        if tx + fw > max_x + _EPS:
            continue
        for ty in sorted(cand_ys):
            if ty + fd > max_y + _EPS:
                continue
            # Find highest top surface overlapping this footprint
            base_z = 0.0
            support_area = 0.0
            overlaps: list[tuple[float, float]] = []
            for p in placed:
                area = _overlap_area_2d(tx, ty, tx + fw, ty + fd, p["x"], p["y"], p["x"] + p["w"], p["y"] + p["d"])
                if area > 0.0:
                    top_z = p["z"] + p["h"]
                    if top_z > base_z:
                        base_z = top_z
                    overlaps.append((top_z, area))
            if base_z <= _EPS:
                continue
            if base_z + fh > max_z + _EPS:
                continue
            # Require at least 50% footprint support at or near base_z (within 1.5" tolerance for spool/refill height delta)
            for top_z, area in overlaps:
                if base_z - top_z <= 1.5 + _EPS:
                    support_area += area
            if support_area < footprint_area * 0.50 - _EPS:
                continue
            # Verify no 3D intersection with any existing box
            if any(_boxes_intersect_3d(tx, ty, base_z, fw, fd, fh, p) for p in placed):
                continue
            candidate = (tx, ty, base_z)
            # Prefer lowest z first (fill single layer across spines before doubling up), then left-to-right, then front-to-back
            if best is None or (candidate[2], candidate[0], candidate[1]) < (best[2], best[0], best[1]):
                best = candidate
    return best


def _pack_dedicated_flat_stacks(
    queue: list[tuple[dict[str, Any], str]],
    *,
    x_start: float,
    max_x: float | None,
    max_y: float,
    max_z: float,
    spool_box_in: tuple[float, float, float],
    refill_box_in: tuple[float, float, float],
    orientation_label: str,
    col_index_start: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float, int]:
    """Pack flat boxes into dedicated vertical stacks starting at x_start.

    Fills each vertical stack (z = 0 .. max_z) before advancing front-to-back (y) and left-to-right (x).
    Returns (placements, unplaced, final_x_cursor, next_col_index).
    """
    placements: list[dict[str, Any]] = []
    unplaced: list[dict[str, Any]] = []

    cur_x = x_start
    cur_y = 0.0
    cur_z = 0.0
    col_w = 0.0
    stack_d = 0.0
    col_idx = col_index_start
    depth_slot = 0

    for unit, reason in queue:
        b_len, b_h, b_thick = _box_dims_for_kind(unit["kind"], spool_box_in, refill_box_in)
        fw, fd, fh = b_len, b_h, b_thick

        # Quick check if a single flat box can ever fit in shelf depth/height
        if fd > max_y + _EPS or fh > max_z + _EPS or (max_x is not None and fw > max_x - x_start + _EPS):
            unplaced.append({**unit, "overflow_reason": "too_large_for_shelf"})
            continue

        # Try placing on top of current stack (cur_x, cur_y, cur_z)
        placed_ok = False
        if cur_z > 0.0 and cur_z + fh <= max_z + _EPS and fw <= col_w + _EPS and fd <= stack_d + _EPS:
            if max_x is None or cur_x + fw <= max_x + _EPS:
                placements.append(_make_placement(
                    unit,
                    x=cur_x, y=cur_y, z=cur_z,
                    w=fw, d=fd, h=fh,
                    orientation=orientation_label,
                    placement_reason=reason,
                    col_index=col_idx,
                    is_overflow_col=False,
                    depth_slot=depth_slot,
                ))
                cur_z += fh
                placed_ok = True

        if not placed_ok:
            # Advance to next depth slot in this flat column, or next x column
            if cur_z > 0.0:
                next_y = cur_y + stack_d
                if next_y + fd <= max_y + _EPS and (max_x is None or cur_x + max(col_w, fw) <= max_x + _EPS):
                    cur_y = next_y
                    cur_z = 0.0
                    stack_d = fd
                    col_w = max(col_w, fw)
                    depth_slot += 1
                else:
                    cur_x = cur_x + col_w
                    cur_y = 0.0
                    cur_z = 0.0
                    col_w = fw
                    stack_d = fd
                    col_idx += 1
                    depth_slot = 0
            else:
                col_w = fw
                stack_d = fd

            if max_x is not None and cur_x + fw > max_x + _EPS:
                unplaced.append({**unit, "overflow_reason": "no_space"})
                continue
            if cur_y + fd > max_y + _EPS or fh > max_z + _EPS:
                unplaced.append({**unit, "overflow_reason": "no_space"})
                continue

            placements.append(_make_placement(
                unit,
                x=cur_x, y=cur_y, z=cur_z,
                w=fw, d=fd, h=fh,
                orientation=orientation_label,
                placement_reason=reason,
                col_index=col_idx,
                is_overflow_col=False,
                depth_slot=depth_slot,
            ))
            cur_z = fh

    final_x = cur_x + col_w if placements else x_start
    return placements, unplaced, final_x, (col_idx + 1 if placements else col_index_start)


def compute_shelf_layout(
    layout: Any,
    items_or_columns: list[dict[str, Any]],
    spool_box_in: Any = DEFAULT_SPOOL_BOX_IN,
    refill_box_in: Any = DEFAULT_REFILL_BOX_IN,
) -> dict[str, Any]:
    """Compute deterministic 3D box placements, 2D front-spine sections, and capacity/fit metrics.

    Packing order:
      1. Group by exact Material Type (alphabetical) -> Rainbow Hue (split neutrals).
      2. Within each colour group: Spools front, Refills behind; labelled before unlabelled.
      3. Pack on-edge front-to-back; when depth fills, add adjacent overflow column(s).
      4. When width runs out (orientation_mode='auto'/'mixed'):
         a. Auto flat-stack on top of upright spines first (when headroom >= box thickness).
         b. Then dedicated flat-stack columns in any remaining shelf width.
         c. Anything still unplaced goes to 'unplaced_overflow'.
    """
    spool_dims = parse_box_dims(spool_box_in, DEFAULT_SPOOL_BOX_IN)
    refill_dims = parse_box_dims(refill_box_in, DEFAULT_REFILL_BOX_IN)

    layout_type = str(_get_field(layout, "layout_type", "shelf") or "shelf").strip().lower()
    orientation_mode = str(_get_field(layout, "orientation_mode", "auto") or "auto").strip().lower()
    if orientation_mode not in ("auto", "on_edge", "flat", "mixed"):
        orientation_mode = "auto"

    width_in = _to_pos_float(_get_field(layout, "width_in"))
    depth_in = _to_pos_float(_get_field(layout, "depth_in"))
    usable_height_in = _to_pos_float(_get_field(layout, "usable_height_in"))
    dimensions_configured = all(v is not None for v in (width_in, depth_in, usable_height_in))

    eff_width: float | None = width_in
    eff_depth: float = depth_in if depth_in is not None else DEFAULT_VIRTUAL_DEPTH_IN
    eff_height: float = usable_height_in if usable_height_in is not None else DEFAULT_VIRTUAL_HEIGHT_IN

    units, truncated_units = expand_shelf_units(items_or_columns)

    # Group units by (material_type, colour_identity)
    groups: dict[tuple[str, Any], list[dict[str, Any]]] = defaultdict(list)
    for u in units:
        if u["head"] is not None:
            col_id: Any = ("head", u["head"])
        else:
            col_id = ("colour", u["colour"].casefold(), u["hex"])
        groups[(u["type"], col_id)].append(u)

    # Build sorted colour groups
    sorted_groups: list[dict[str, Any]] = []
    for (mat_type, _col_id), members in groups.items():
        # Order within colour group: Spools front, Refills behind, labelled first, oldest/deterministic tie-break
        members.sort(key=lambda u: (
            0 if u["kind"] == "spool" else 1,
            0 if u["reel_code"] else 1,
            u["stock_pk"] if u["stock_pk"] is not None else 10**9,
            u["reel_code"] or "",
            u["unit_index"],
        ))
        lead = members[0]
        c_key = color_sort_key(lead["hex"], lead["colour"])
        m_key = material_sort_key(mat_type)
        sorted_groups.append({
            "type": mat_type,
            "brand": lead["brand"],
            "colour": lead["colour"],
            "hex": lead["hex"],
            "head": lead["head"],
            "m_key": m_key,
            "c_key": c_key,
            "units": members,
        })

    sorted_groups.sort(key=lambda g: (g["m_key"], g["c_key"], g["colour"].casefold(), str(g["head"] or "")))

    placements: list[dict[str, Any]] = []
    flat_queue: list[tuple[dict[str, Any], str]] = []
    unplaced_overflow: list[dict[str, Any]] = []
    sections_by_mat: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    cursor_x = 0.0
    col_index = 0
    width_exhausted = False
    overflow_col_count = 0

    if orientation_mode == "flat":
        # Everything goes straight to dedicated flat stacks, preserving Material -> Rainbow order
        for grp in sorted_groups:
            for u in grp["units"]:
                flat_queue.append((u, "flat_mode"))
            sections_by_mat.setdefault(grp["type"], []).append(_build_section_column(grp, col_index, False))
            col_index += 1
        flat_placed, flat_unplaced, final_x, col_index = _pack_dedicated_flat_stacks(
            flat_queue,
            x_start=0.0,
            max_x=eff_width,
            max_y=eff_depth,
            max_z=eff_height,
            spool_box_in=spool_dims,
            refill_box_in=refill_dims,
            orientation_label="flat",
            col_index_start=0,
        )
        placements.extend(flat_placed)
        unplaced_overflow.extend(flat_unplaced)
        cursor_x = final_x
    else:
        # Pass 1: On-edge packing (Spools front, Refills behind, adjacent overflow columns when depth runs out)
        for grp in sorted_groups:
            standing_candidates: list[dict[str, Any]] = []
            for u in grp["units"]:
                b_len, b_h, _b_thick = _box_dims_for_kind(u["kind"], spool_dims, refill_dims)
                if b_h <= eff_height + _EPS and b_len <= eff_depth + _EPS:
                    standing_candidates.append(u)
                else:
                    if orientation_mode in ("auto", "mixed"):
                        flat_queue.append((u, "flat_height"))
                    else:
                        unplaced_overflow.append({**u, "overflow_reason": "too_tall_or_deep_on_edge"})

            # Pack standing candidates into 1+ depth lanes
            lanes: list[list[tuple[dict[str, Any], float]]] = []
            if standing_candidates:
                cur_lane: list[tuple[dict[str, Any], float]] = []
                cur_y = 0.0
                for u in standing_candidates:
                    b_len, _b_h, _b_thick = _box_dims_for_kind(u["kind"], spool_dims, refill_dims)
                    if cur_lane and cur_y + b_len > eff_depth + _EPS:
                        lanes.append(cur_lane)
                        cur_lane = []
                        cur_y = 0.0
                    cur_lane.append((u, cur_y))
                    cur_y += b_len
                if cur_lane:
                    lanes.append(cur_lane)

            # Record section columns for 2D Front-Spine view (one per lane or one for the group if all flat)
            if not lanes:
                sections_by_mat.setdefault(grp["type"], []).append(_build_section_column(grp, col_index, False))
            else:
                for lane_i, lane in enumerate(lanes):
                    is_ovf = lane_i > 0
                    lane_w = max(
                        _box_dims_for_kind(u["kind"], spool_dims, refill_dims)[2]
                        for u, _y in lane
                    )
                    lane_units = [u for u, _y in lane]
                    lane_grp = {**grp, "units": lane_units}

                    if not width_exhausted and (eff_width is None or cursor_x + lane_w <= eff_width + _EPS):
                        for depth_slot, (u, y_pos) in enumerate(lane):
                            b_len, b_h, b_thick = _box_dims_for_kind(u["kind"], spool_dims, refill_dims)
                            placements.append(_make_placement(
                                u,
                                x=cursor_x,
                                y=y_pos,
                                z=0.0,
                                w=b_thick,
                                d=b_len,
                                h=b_h,
                                orientation="on_edge",
                                placement_reason="overflow_col" if is_ovf else "primary",
                                col_index=col_index,
                                is_overflow_col=is_ovf,
                                depth_slot=depth_slot,
                            ))
                        if is_ovf:
                            overflow_col_count += 1
                        sections_by_mat.setdefault(grp["type"], []).append(_build_section_column(lane_grp, col_index, is_ovf))
                        cursor_x += lane_w
                        col_index += 1
                    else:
                        width_exhausted = True
                        sections_by_mat.setdefault(grp["type"], []).append(_build_section_column(lane_grp, col_index, is_ovf))
                        col_index += 1
                        for u in lane_units:
                            if orientation_mode in ("auto", "mixed"):
                                flat_queue.append((u, "flat_overflow"))
                            else:
                                unplaced_overflow.append({**u, "overflow_reason": "width_exceeded"})

        # Pass 2 (auto / mixed): Top-of-spines first, then dedicated flat-stack columns in remaining width
        if flat_queue and orientation_mode in ("auto", "mixed"):
            on_edge_width = cursor_x
            remaining_after_top: list[tuple[dict[str, Any], str]] = []
            max_top_x = min(on_edge_width, eff_width) if eff_width is not None else on_edge_width

            for u, reason in flat_queue:
                b_len, b_h, b_thick = _box_dims_for_kind(u["kind"], spool_dims, refill_dims)
                fw, fd, fh = b_len, b_h, b_thick
                slot = _find_flat_top_slot(placements, fw, fd, fh, max_top_x, eff_depth, eff_height)
                if slot is not None:
                    tx, ty, tz = slot
                    placements.append(_make_placement(
                        u,
                        x=tx, y=ty, z=tz,
                        w=fw, d=fd, h=fh,
                        orientation="flat_top",
                        placement_reason=reason,
                        col_index=col_index,
                        is_overflow_col=False,
                        depth_slot=0,
                    ))
                else:
                    remaining_after_top.append((u, reason))

            if remaining_after_top:
                ded_placed, ded_unplaced, final_x, col_index = _pack_dedicated_flat_stacks(
                    remaining_after_top,
                    x_start=cursor_x,
                    max_x=eff_width,
                    max_y=eff_depth,
                    max_z=eff_height,
                    spool_box_in=spool_dims,
                    refill_box_in=refill_dims,
                    orientation_label="flat_stack",
                    col_index_start=col_index,
                )
                placements.extend(ded_placed)
                unplaced_overflow.extend(ded_unplaced)
                cursor_x = max(cursor_x, final_x)

    # Sort placements in deterministic painter's order (+z, -y, +x)
    placements.sort(key=lambda p: (p["z"], -p["y"], p["x"], p["id"]))

    # Compute shelf dimensions, volume & fit metrics
    width_used_in = max((p["x"] + p["w"] for p in placements), default=0.0)
    render_width_in = width_in if width_in is not None else max(width_used_in, DEFAULT_VIRTUAL_MIN_WIDTH_IN)
    render_depth_in = eff_depth
    render_height_in = eff_height

    volume_in3 = round(width_in * depth_in * usable_height_in, 2) if dimensions_configured else None
    total_box_vol = 0.0
    for u in units:
        bl, bh, bt = _box_dims_for_kind(u["kind"], spool_dims, refill_dims)
        total_box_vol += bl * bh * bt
    placed_box_vol = sum(p["w"] * p["d"] * p["h"] for p in placements)

    width_pct = round((width_used_in / width_in) * 100.0, 1) if width_in else None
    volume_pct = round((total_box_vol / volume_in3) * 100.0, 1) if volume_in3 else None

    flat_top_count = sum(1 for p in placements if p["orientation"] == "flat_top")
    flat_stack_count = sum(1 for p in placements if p["orientation"] == "flat_stack")
    flat_mode_count = sum(1 for p in placements if p["orientation"] == "flat")
    on_edge_count = sum(1 for p in placements if p["orientation"] == "on_edge")
    unplaced_count = len(unplaced_overflow)

    if not dimensions_configured:
        fit_status = "unconfigured"
        headline = "Unconfigured — set W×D×H"
    elif unplaced_count > 0:
        fit_status = "overflow"
        headline = f"Overflow · {unplaced_count} {'box' if unplaced_count == 1 else 'boxes'} won't fit"
    elif flat_top_count > 0 or flat_stack_count > 0 or (width_pct is not None and width_pct >= 90.0):
        fit_status = "tight"
        flat_n = flat_top_count + flat_stack_count
        if flat_n > 0:
            headline = f"Tight · {flat_n} flat-stacked · {width_pct:.0f}% width"
        else:
            headline = f"Tight · {width_pct:.0f}% width · {volume_pct:.0f}% vol"
    else:
        fit_status = "fits"
        headline = f"Fits · {width_pct:.0f}% width · {volume_pct:.0f}% vol"

    sections = [
        {"type": mat_type, "columns": cols}
        for mat_type, cols in sections_by_mat.items()
    ]

    result: dict[str, Any] = {
        "layout_type": layout_type,
        "orientation_mode": orientation_mode,
        "dimensions_configured": dimensions_configured,
        "dimensions": {
            "width_in": _r3(width_in) if width_in is not None else None,
            "depth_in": _r3(depth_in) if depth_in is not None else None,
            "usable_height_in": _r3(usable_height_in) if usable_height_in is not None else None,
            "volume_in3": volume_in3,
            "render_width_in": _r3(render_width_in),
            "render_depth_in": _r3(render_depth_in),
            "render_height_in": _r3(render_height_in),
        },
        "box_dimensions": {
            "spool_in": list(spool_dims),
            "refill_in": list(refill_dims),
        },
        "sections": sections,
        "placements": placements,
        "unplaced_overflow": unplaced_overflow,
        "truncated_units": truncated_units,
        "fit": {
            "status": fit_status,
            "headline": headline,
            "total_boxes": len(units),
            "placed_boxes": len(placements),
            "on_edge_count": on_edge_count,
            "flat_top_count": flat_top_count,
            "flat_stack_count": flat_stack_count,
            "flat_mode_count": flat_mode_count,
            "overflow_col_count": overflow_col_count,
            "overflow_count": unplaced_count,
            "width_used_in": _r3(width_used_in),
            "width_pct": width_pct,
            "volume_in3": volume_in3,
            "total_box_volume_in3": round(total_box_vol, 2),
            "placed_box_volume_in3": round(placed_box_vol, 2),
            "volume_pct": volume_pct,
        },
    }
    result["preview_hash"] = layout_payload_hash(result)
    return result


def _build_section_column(grp: dict[str, Any], col_index: int, is_overflow_col: bool) -> dict[str, Any]:
    units = grp["units"]
    spool_count = sum(1 for u in units if u["kind"] == "spool")
    refill_count = sum(1 for u in units if u["kind"] == "refill")
    reel_codes = [u["reel_code"] for u in units if u["reel_code"]]
    return {
        "col_index": col_index,
        "type": grp["type"],
        "brand": grp["brand"],
        "colour": grp["colour"],
        "hex": grp["hex"],
        "head": grp["head"],
        "is_overflow_col": is_overflow_col,
        "spool_count": spool_count,
        "refill_count": refill_count,
        "total_count": len(units),
        "labelled_count": len(reel_codes),
        "unlabelled_count": len(units) - len(reel_codes),
        "counted_count": sum(1 for u in units if u["counted"]),
        "needs_review_count": sum(1 for u in units if u["needs_review"]),
        "rfid_linked_count": sum(1 for u in units if u["rfid_state"] == "linked"),
        "rfid_deferred_count": sum(1 for u in units if u["rfid_state"] == "deferred"),
        "rfid_no_tag_count": sum(1 for u in units if u["rfid_state"] == "no_tag"),
        "rfid_missing_count": sum(1 for u in units if u["rfid_state"] == "missing"),
        "reel_codes": reel_codes,
        "row_keys": list(dict.fromkeys(u["row_key"] for u in units)),
    }


# ── Variable-Row Opened Rack Packer ──────────────────────────────────────────


def compute_rack_layout(
    layout: Any,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    """Pack opened spools across variable-row rack columns (e.g. [10, 8, 5]).

    Sorts by Material Type -> Rainbow Hue and fills column-by-column top-to-bottom.
    Items exceeding sum(column_rows) are returned in 'overflow_items'.
    """
    col_rows = normalize_rack_column_rows(_get_field(layout, "rack_column_rows"))
    total_capacity = sum(col_rows)

    normalized: list[dict[str, Any]] = []
    for idx, raw in enumerate(items or []):
        if not isinstance(raw, dict):
            continue
        colour = str(raw.get("colour") or raw.get("color") or "").strip()
        hex_norm = normalize_hex(raw.get("hex"), colour)
        mat_type = extract_material_type(raw)
        normalized.append({
            **raw,
            "type": mat_type,
            "colour": colour,
            "hex": hex_norm,
            "_sort_idx": idx,
        })

    normalized.sort(key=lambda it: (
        material_sort_key(it["type"]),
        color_sort_key(it["hex"], it["colour"]),
        0 if it.get("reel_code") else 1,
        str(it.get("reel_code") or ""),
        it.get("stock_pk") if it.get("stock_pk") is not None else 10**9,
        it["_sort_idx"],
    ))
    for it in normalized:
        it.pop("_sort_idx", None)

    columns: list[dict[str, Any]] = []
    cursor = 0
    for c_idx, row_count in enumerate(col_rows):
        slots: list[dict[str, Any]] = []
        for r_idx in range(row_count):
            item = normalized[cursor] if cursor < len(normalized) else None
            if item is not None:
                cursor += 1
            slots.append({
                "col_index": c_idx,
                "row_index": r_idx,
                "slot_number": r_idx + 1,
                "item": item,
            })
        columns.append({
            "col_index": c_idx,
            "row_count": row_count,
            "used_count": sum(1 for s in slots if s["item"] is not None),
            "slots": slots,
        })

    overflow_items = normalized[cursor:]
    used_total = len(normalized)
    overflow_count = len(overflow_items)
    util_pct = round((used_total / total_capacity) * 100.0, 1) if total_capacity else 0.0

    if overflow_count > 0:
        status = "overflow"
        headline = f"Overflow · {overflow_count} past {total_capacity} rack slots"
    elif util_pct >= 90.0:
        status = "tight"
        headline = f"Tight · {used_total}/{total_capacity} slots ({util_pct:.0f}%)"
    else:
        status = "fits"
        headline = f"{used_total}/{total_capacity} slots ({util_pct:.0f}%)"

    return {
        "layout_type": "rack",
        "column_rows": col_rows,
        "total_capacity": total_capacity,
        "used_slots": min(used_total, total_capacity),
        "total_items": used_total,
        "columns": columns,
        "overflow_items": overflow_items,
        "fit": {
            "status": status,
            "headline": headline,
            "capacity": total_capacity,
            "used": used_total,
            "overflow_count": overflow_count,
            "utilization_pct": util_pct,
        },
    }


# ── Deterministic Hash & Isometric PNG Renderer ──────────────────────────────


def layout_payload_hash(layout_result: dict[str, Any]) -> str:
    """Compute a stable SHA-256 hex digest representing a shelf layout's visual state."""
    dims = layout_result.get("dimensions") or {}
    fit = layout_result.get("fit") or {}
    canonical = {
        "dimensions": {
            "width_in": dims.get("width_in"),
            "depth_in": dims.get("depth_in"),
            "usable_height_in": dims.get("usable_height_in"),
            "render_width_in": dims.get("render_width_in"),
            "render_depth_in": dims.get("render_depth_in"),
            "render_height_in": dims.get("render_height_in"),
        },
        "fit_status": fit.get("status"),
        "fit_headline": fit.get("headline"),
        "overflow_count": fit.get("overflow_count", 0),
        "placements": [
            (
                p.get("x"), p.get("y"), p.get("z"),
                p.get("w"), p.get("d"), p.get("h"),
                p.get("hex"), p.get("reel_code"), p.get("orientation"),
                bool(p.get("is_overflow_col")), bool(p.get("needs_review")),
            )
            for p in (layout_result.get("placements") or [])
        ],
    }
    blob = json.dumps(canonical, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def project_iso(
    x: float,
    y: float,
    z: float,
    scale: float,
    origin_x: float,
    origin_y: float,
    *,
    kx: float = ISO_KX,
    ky: float = ISO_KY,
) -> tuple[float, float]:
    """Project 3D shelf inches (x, y, z) to 2D canvas pixels using front-facing axonometric 3D."""
    sx = origin_x + (x + y * kx) * scale
    sy = origin_y - (z + y * ky) * scale
    return (sx, sy)


def _shade_rgb(rgb: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    """Lighten (factor > 1) or darken (factor < 1) an RGB tuple cleanly."""
    if factor >= 1.0:
        t = min(1.0, factor - 1.0)
        return (
            int(round(rgb[0] + (255 - rgb[0]) * t)),
            int(round(rgb[1] + (255 - rgb[1]) * t)),
            int(round(rgb[2] + (255 - rgb[2]) * t)),
        )
    return (
        max(0, int(round(rgb[0] * factor))),
        max(0, int(round(rgb[1] * factor))),
        max(0, int(round(rgb[2] * factor))),
    )


def _contrast_ink(rgb: tuple[int, int, int]) -> tuple[int, int, int]:
    luminance = (0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]) / 255.0
    return (15, 23, 42) if luminance >= 0.58 else (248, 250, 252)


def _load_pil_font(size: int, bold: bool = True):
    from PIL import ImageFont  # type: ignore[import-not-found]

    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        try:
            return ImageFont.truetype(path, max(8, size))
        except OSError:
            continue
    return ImageFont.load_default()


def clear_preview_cache() -> None:
    """Clear the in-memory isometric PNG LRU cache."""
    _PNG_CACHE.clear()


def render_isometric_png(
    layout_result: dict[str, Any],
    width: int = 900,
    height: int = 480,
    *,
    cache_dir: str | Path | None = None,
    use_cache: bool = True,
) -> bytes:
    """Render a crisp 2x-supersampled isometric 3D PNG preview using Pillow.

    Cached in memory (LRU) and optionally on disk by the deterministic SHA-256 hash
    of the placement payload + requested dimensions.
    """
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    width = max(160, int(width))
    height = max(100, int(height))
    payload_hash = layout_result.get("preview_hash") or layout_payload_hash(layout_result)
    cache_key = (payload_hash, width, height)

    if use_cache and cache_key in _PNG_CACHE:
        _PNG_CACHE.move_to_end(cache_key)
        return _PNG_CACHE[cache_key]

    disk_path: Path | None = None
    if use_cache and cache_dir is not None:
        cdir = Path(cache_dir)
        disk_path = cdir / f"iso_{payload_hash[:24]}_{width}x{height}.png"
        if disk_path.is_file():
            raw = disk_path.read_bytes()
            _PNG_CACHE[cache_key] = raw
            if len(_PNG_CACHE) > _PNG_CACHE_MAX:
                _PNG_CACHE.popitem(last=False)
            return raw

    # Render at 2x supersampling for razor-sharp isometric lines & text
    ss = 2
    cw, ch = width * ss, height * ss
    bg_color = (15, 23, 42)        # Slate-900
    deck_color = (30, 41, 59)      # Slate-800
    wall_color = (22, 32, 50)
    wire_color = (71, 85, 105)     # Slate-600
    wire_front = (148, 163, 184)   # Slate-400

    img = Image.new("RGB", (cw, ch), bg_color)
    draw = ImageDraw.Draw(img)

    dims = layout_result.get("dimensions") or {}
    shelf_w = float(dims.get("render_width_in") or dims.get("width_in") or DEFAULT_VIRTUAL_MIN_WIDTH_IN)
    shelf_d = float(dims.get("render_depth_in") or dims.get("depth_in") or DEFAULT_VIRTUAL_DEPTH_IN)
    shelf_h = float(dims.get("render_height_in") or dims.get("usable_height_in") or DEFAULT_VIRTUAL_HEIGHT_IN)

    # Bounding extents in projected unit coordinates
    proj_w_units = shelf_w + shelf_d * ISO_KX
    proj_h_units = shelf_h + shelf_d * ISO_KY

    header_h = 42 * ss
    footer_h = 28 * ss
    pad_x = 30 * ss
    pad_y = 20 * ss
    avail_w = max(40, cw - pad_x * 2)
    avail_h = max(40, ch - header_h - footer_h - pad_y * 2)
    scale = min(avail_w / max(proj_w_units, 1.0), avail_h / max(proj_h_units, 1.0))

    draw_w = proj_w_units * scale
    draw_h = proj_h_units * scale
    origin_x = (cw - draw_w) / 2.0
    origin_y = header_h + pad_y + (avail_h - draw_h) / 2.0 + draw_h

    def pt(x: float, y: float, z: float) -> tuple[float, float]:
        return project_iso(x, y, z, scale, origin_x, origin_y)

    # Shelf floor deck & subtle back/left enclosure
    fl0 = pt(0, 0, 0)
    fr0 = pt(shelf_w, 0, 0)
    br0 = pt(shelf_w, shelf_d, 0)
    bl0 = pt(0, shelf_d, 0)
    fl1 = pt(0, 0, shelf_h)
    fr1 = pt(shelf_w, 0, shelf_h)
    br1 = pt(shelf_w, shelf_d, shelf_h)
    bl1 = pt(0, shelf_d, shelf_h)

    draw.polygon([bl0, br0, br1, bl1], fill=wall_color, outline=wire_color)
    draw.polygon([fl0, bl0, bl1, fl1], fill=(20, 29, 46), outline=wire_color)
    draw.polygon([fl0, fr0, br0, bl0], fill=deck_color, outline=wire_front)

    # Draw subtle depth gridlines on floor
    step_y = 8.5 if shelf_d >= 16 else max(4.0, shelf_d / 2.0)
    gy = step_y
    while gy < shelf_d - 0.5:
        draw.line([pt(0, gy, 0), pt(shelf_w, gy, 0)], fill=(45, 58, 78), width=ss)
        gy += step_y

    # Render boxes in painter's order (+z, -y, +x)
    placements = sorted(
        layout_result.get("placements") or [],
        key=lambda p: (float(p.get("z", 0)), -float(p.get("y", 0)), float(p.get("x", 0))),
    )

    for box in placements:
        bx = float(box["x"])
        by = float(box["y"])
        bz = float(box["z"])
        bw = float(box["w"])
        bd = float(box["d"])
        bh = float(box["h"])

        rgb = hex_to_rgb(box.get("hex") or "") or (100, 116, 139)
        front_col = rgb
        top_col = _shade_rgb(rgb, 1.24)
        side_col = _shade_rgb(rgb, 0.72)

        # Edge highlight styling by placement state
        is_flat = box.get("orientation") in ("flat_top", "flat_stack", "flat")
        if box.get("needs_review"):
            edge_col = (248, 113, 113)   # Red-400
            edge_w = max(2, ss + 1)
        elif is_flat:
            edge_col = (251, 191, 36)    # Amber-400
            edge_w = max(2, ss)
        elif box.get("is_overflow_col"):
            edge_col = (56, 189, 248)    # Sky-400
            edge_w = max(2, ss)
        else:
            edge_col = _shade_rgb(rgb, 0.45)
            edge_w = ss

        # 8 corners
        p000 = pt(bx, by, bz)
        p100 = pt(bx + bw, by, bz)
        p101 = pt(bx + bw, by, bz + bh)
        p001 = pt(bx, by, bz + bh)
        p110 = pt(bx + bw, by + bd, bz)
        p111 = pt(bx + bw, by + bd, bz + bh)
        p011 = pt(bx, by + bd, bz + bh)

        # Right side face (x + bw)
        draw.polygon([p100, p110, p111, p101], fill=side_col, outline=edge_col)
        # Top face (z + bh)
        draw.polygon([p001, p101, p111, p011], fill=top_col, outline=edge_col)
        # Front face (y = by)
        draw.polygon([p000, p100, p101, p001], fill=front_col, outline=edge_col)
        if edge_w > 1:
            draw.line([p000, p100, p101, p001, p000], fill=edge_col, width=edge_w)

        # Draw upright Reel ID (or kind dot) on the front face
        face_w = p100[0] - p000[0]
        face_h = p000[1] - p001[1]
        reel_code = str(box.get("reel_code") or "").strip()
        ink = _contrast_ink(front_col)
        if reel_code and face_w >= 14 * ss and face_h >= 12 * ss:
            # Fit 4-character Reel ID neatly inside front spine
            font_px = max(8 * ss, min(int(face_w * 0.42), int(face_h * 0.34), 16 * ss))
            font = _load_pil_font(font_px, bold=True)
            bb = draw.textbbox((0, 0), reel_code, font=font)
            tw, th = bb[2] - bb[0], bb[3] - bb[1]
            while tw > face_w - 4 * ss and font_px > 6 * ss:
                font_px -= ss
                font = _load_pil_font(font_px, bold=True)
                bb = draw.textbbox((0, 0), reel_code, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
            cx = (p000[0] + p100[0]) / 2.0 - tw / 2.0 - bb[0]
            cy = (p001[1] + p000[1]) / 2.0 - th / 2.0 - bb[1]
            draw.text((cx, cy), reel_code, fill=ink, font=font)
        elif not reel_code and face_w >= 10 * ss and face_h >= 10 * ss:
            # Subtle unlabelled marker dot
            cx = (p000[0] + p100[0]) / 2.0
            cy = (p001[1] + p000[1]) / 2.0
            rad = max(2 * ss, min(4 * ss, face_w * 0.14))
            draw.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], outline=ink, width=max(1, ss))

    # Front shelf ceiling wireframe lines (subtle overlay so usable_height ceiling is visible)
    draw.line([fl1, fr1], fill=wire_color, width=ss)
    draw.line([fr0, fr1], fill=wire_color, width=ss)
    draw.line([fl0, fl1], fill=wire_color, width=ss)
    draw.line([fr1, br1], fill=wire_color, width=ss)

    # Header bar: dimensions + fit status pill
    fit = layout_result.get("fit") or {}
    fit_status = str(fit.get("status") or "fits")
    headline = str(fit.get("headline") or "")
    badge_colors = {
        "fits": ((20, 83, 45), (134, 239, 172)),
        "tight": ((120, 53, 15), (253, 224, 71)),
        "overflow": ((127, 29, 29), (252, 165, 165)),
        "unconfigured": ((51, 65, 85), (203, 213, 225)),
    }
    pill_bg, pill_fg = badge_colors.get(fit_status, ((51, 65, 85), (226, 232, 240)))

    title_font = _load_pil_font(14 * ss, bold=True)
    sub_font = _load_pil_font(11 * ss, bold=False)
    if dims.get("width_in") and dims.get("depth_in") and dims.get("usable_height_in"):
        vol = dims.get("volume_in3")
        dim_text = f'{dims["width_in"]:g}" × {dims["depth_in"]:g}" × {dims["usable_height_in"]:g}"'
        if vol:
            dim_text += f"  ({vol:,.0f} in³)"
    else:
        dim_text = "Virtual Shelf Preview (set W × D × H)"
    draw.text((pad_x, 12 * ss), dim_text, fill=(226, 232, 240), font=title_font)

    if headline:
        bb = draw.textbbox((0, 0), headline, font=sub_font)
        pw = (bb[2] - bb[0]) + 18 * ss
        ph = (bb[3] - bb[1]) + 10 * ss
        px1 = cw - pad_x
        px0 = px1 - pw
        py0 = 10 * ss
        draw.rounded_rectangle([px0, py0, px1, py0 + ph], radius=6 * ss, fill=pill_bg)
        draw.text((px0 + 9 * ss - bb[0], py0 + 5 * ss - bb[1]), headline, fill=pill_fg, font=sub_font)

    # Footer legend
    unplaced_n = int(fit.get("overflow_count") or 0)
    footer_parts = [
        f"Boxes: {fit.get('placed_boxes', len(placements))}/{fit.get('total_boxes', len(placements))}",
        f"On-edge: {fit.get('on_edge_count', 0)}",
    ]
    flat_total = int(fit.get("flat_top_count", 0)) + int(fit.get("flat_stack_count", 0)) + int(fit.get("flat_mode_count", 0))
    if flat_total:
        footer_parts.append(f"Flat: {flat_total}")
    if unplaced_n:
        footer_parts.append(f"Overflow: +{unplaced_n}")
    draw.text((pad_x, ch - footer_h + 4 * ss), "   ·   ".join(footer_parts), fill=(148, 163, 184), font=sub_font)

    # Downsample 2x -> 1x with LANCZOS for crisp anti-aliasing
    resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
    final_img = img.resize((width, height), resample)
    buf = io.BytesIO()
    final_img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    if use_cache:
        _PNG_CACHE[cache_key] = png_bytes
        _PNG_CACHE.move_to_end(cache_key)
        while len(_PNG_CACHE) > _PNG_CACHE_MAX:
            _PNG_CACHE.popitem(last=False)
        if disk_path is not None:
            try:
                disk_path.parent.mkdir(parents=True, exist_ok=True)
                disk_path.write_bytes(png_bytes)
            except OSError:
                pass

    return png_bytes
