"""Label markup compiler: binds reel context and pre-computes integer barcode ops."""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from .encoders import code128_modules_to_bars, encode_code128, encode_qr_matrix
from .profiles import DEFAULT_BARCODE_FORMAT, build_reel_context, enrich_label_spec

_TOKEN_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.]+)\s*\}\}")


@dataclass
class DrawOp:
    op_type: str  # rect | circle | line | text | barcode | swatch
    params: dict = field(default_factory=dict)


@dataclass
class CompiledLabel:
    profile_id: str
    profile_name: str
    label_id: str
    label_name: str
    form_factor: str
    orientation: str
    width_px: int
    height_px: int
    dpi: int
    print_rotation: int
    color_mode: str
    background: str
    foreground: str
    barcode_data: str
    barcode_format: str
    scannability: str
    area_mm2: float
    size_text: str
    length_mm: float | None = None
    total_width_px: int = 0
    total_height_px: int = 0
    margin_left_px: int = 0
    margin_top_px: int = 0
    margin_right_px: int = 0
    margin_bottom_px: int = 0
    notes: str = ""
    warnings: list[str] = field(default_factory=list)
    ops: list[DrawOp] = field(default_factory=list)


def _substitute_tokens(template: str, ctx: dict[str, str]) -> str:
    return _TOKEN_RE.sub(lambda m: ctx.get(m.group(1), ""), str(template or ""))


def _scale_value(val: float, factor: float) -> float:
    return val * factor


def compile_label(
    profile: dict,
    label_spec: dict,
    reel: dict | None,
    fil: dict | None = None,
    *,
    purpose: str = "reel",
    barcode_format: str = DEFAULT_BARCODE_FORMAT,
    length_mm: float | None = None,
) -> CompiledLabel:
    """Compile a declarative JSON label layout into a normalized, renderer-agnostic draw list."""
    spec = enrich_label_spec(label_spec)
    dpi = int(profile.get("dpi") or 300)
    color_mode = str(profile.get("color_mode") or "bw").lower()
    ff = str(spec.get("form_factor") or "die_cut")
    rot = int(spec.get("print_rotation") or 0)
    base_w, base_h = int(spec["canvas_px"][0]), int(spec["canvas_px"][1])
    canvas_w, canvas_h = base_w, base_h
    scale_x = 1.0
    scale_y = 1.0
    eff_length_mm: float | None = None

    if ff == "endless":
        min_l = float(spec.get("min_length_mm") or 20)
        max_l = float(spec.get("max_length_mm") or 300)
        def_l = float(spec.get("default_length_mm") or 60)
        target_l = float(length_mm if length_mm is not None else def_l)
        eff_length_mm = max(min_l, min(max_l, target_l))
        ratio = eff_length_mm / def_l if def_l > 0 else 1.0
        if rot in (90, 270):
            canvas_w = max(60, int(round(base_w * ratio)))
            scale_x = canvas_w / float(base_w)
        else:
            canvas_h = max(60, int(round(base_h * ratio)))
            scale_y = canvas_h / float(base_h)

    layouts = spec.get("layouts") or {}
    layout = layouts.get(purpose) or layouts.get("reel") or {}
    bg = str(layout.get("background") or "#FFFFFF")
    fg = str(layout.get("foreground") or "#000000")
    ctx = build_reel_context(reel, fil, barcode_format=barcode_format)
    barcode_data = ctx["barcode.data"]
    scannability = str(spec.get("scannability") or "standard")
    warnings: list[str] = []

    if scannability == "qr_only":
        warnings.append("Micro label: QR code only — verify readability with your scanner.")
    elif scannability == "qr_recommended":
        warnings.append("Compact label: QR code recommended over 1D barcode.")
    if spec.get("notes"):
        note = str(spec["notes"]).strip()
        if note and note not in warnings:
            warnings.append(note)

    ops: list[DrawOp] = []
    for raw_el in layout.get("elements") or []:
        if not isinstance(raw_el, dict):
            continue
        vis_key = str(raw_el.get("visible_if") or "").strip()
        if vis_key and not ctx.get(vis_key, "").strip():
            continue

        etype = str(raw_el.get("type") or "")
        if etype == "rect":
            ops.append(DrawOp("rect", {
                "x": _scale_value(float(raw_el.get("x", 0)), scale_x),
                "y": _scale_value(float(raw_el.get("y", 0)), scale_y),
                "w": _scale_value(float(raw_el.get("w", 0)), scale_x),
                "h": _scale_value(float(raw_el.get("h", 0)), scale_y),
                "fill": str(raw_el.get("fill") or ""),
                "stroke": str(raw_el.get("stroke") or ""),
                "stroke_width": float(raw_el.get("stroke_width", 0)),
                "radius": float(raw_el.get("radius", 0)),
            }))
        elif etype == "circle":
            ops.append(DrawOp("circle", {
                "cx": _scale_value(float(raw_el.get("cx", 0)), scale_x),
                "cy": _scale_value(float(raw_el.get("cy", 0)), scale_y),
                "r": float(raw_el.get("r", 0)),
                "fill": str(raw_el.get("fill") or ""),
                "stroke": str(raw_el.get("stroke") or ""),
                "stroke_width": float(raw_el.get("stroke_width", 2)),
            }))
        elif etype == "line":
            ops.append(DrawOp("line", {
                "x1": _scale_value(float(raw_el.get("x1", 0)), scale_x),
                "y1": _scale_value(float(raw_el.get("y1", 0)), scale_y),
                "x2": _scale_value(float(raw_el.get("x2", 0)), scale_x),
                "y2": _scale_value(float(raw_el.get("y2", 0)), scale_y),
                "thickness": float(raw_el.get("thickness", 2)),
                "color": str(raw_el.get("color") or fg),
            }))
        elif etype == "text":
            text = _substitute_tokens(str(raw_el.get("text") or ""), ctx).strip()
            if not text:
                continue
            ops.append(DrawOp("text", {
                "x": _scale_value(float(raw_el.get("x", 0)), scale_x),
                "y": _scale_value(float(raw_el.get("y", 0)), scale_y),
                "w": _scale_value(float(raw_el.get("w", 0)), scale_x),
                "h": _scale_value(float(raw_el.get("h", 0)), scale_y),
                "text": text,
                "font_size": int(raw_el.get("font_size", 20)),
                "min_font_size": int(raw_el.get("min_font_size", max(8, int(raw_el.get("font_size", 20) * 0.45)))),
                "bold": bool(raw_el.get("bold", False)),
                "color": str(raw_el.get("color") or fg),
                "align": str(raw_el.get("align") or "left"),
                "valign": str(raw_el.get("valign") or "middle"),
                "wrap": bool(raw_el.get("wrap", False)),
                "max_lines": int(raw_el.get("max_lines", 1)),
                "auto_fit": bool(raw_el.get("auto_fit", True)),
                "letter_spacing": float(raw_el.get("letter_spacing", 0)),
            }))
        elif etype == "swatch":
            hex_val = ctx.get(str(raw_el.get("hex_field") or "filament.hex"), "")
            label_val = ctx.get(str(raw_el.get("label_field") or "filament.colour"), "")
            ops.append(DrawOp("swatch", {
                "x": _scale_value(float(raw_el.get("x", 0)), scale_x),
                "y": _scale_value(float(raw_el.get("y", 0)), scale_y),
                "w": _scale_value(float(raw_el.get("w", 0)), scale_x),
                "h": _scale_value(float(raw_el.get("h", 0)), scale_y),
                "radius": float(raw_el.get("radius", 6)),
                "hex": hex_val,
                "label": label_val,
                "color_mode": color_mode,
                "foreground": fg,
                "background": bg,
            }))
        elif etype == "barcode":
            sym = str(raw_el.get("symbology") or "code128").lower()
            val = _substitute_tokens(str(raw_el.get("value") or "{{barcode.data}}"), ctx).strip()
            if not val:
                continue
            bx = int(round(_scale_value(float(raw_el.get("x", 0)), scale_x)))
            by = int(round(_scale_value(float(raw_el.get("y", 0)), scale_y)))
            bw = max(1, int(round(_scale_value(float(raw_el.get("w", 0)), scale_x))))
            bh = max(1, int(round(_scale_value(float(raw_el.get("h", 0)), scale_y))))
            min_mod = max(1, int(raw_el.get("min_module_px", 2)))
            fg_col = str(raw_el.get("color") or fg)
            bg_col = str(raw_el.get("background") or bg)

            if sym == "qr":
                ecc = str(raw_el.get("ecc") or "M").upper()
                quiet = int(raw_el.get("quiet_modules", 2))
                try:
                    matrix = encode_qr_matrix(val, ecc=ecc)
                except ValueError as exc:
                    warnings.append(str(exc))
                    continue
                dim = len(matrix)
                total_mod = dim + quiet * 2
                mod_px = max(1, min(bw, bh) // total_mod)
                if mod_px < min_mod:
                    warnings.append(f"QR modules small ({mod_px} px @ {dpi} DPI) — test scan carefully.")
                draw_size = dim * mod_px
                ox = bx + (bw - draw_size) // 2
                oy = by + (bh - draw_size) // 2
                # Compute dark runs per row for fast rendering
                rects: list[tuple[int, int, int, int]] = []
                for r_idx, row in enumerate(matrix):
                    c = 0
                    while c < dim:
                        if row[c]:
                            start = c
                            while c < dim and row[c]:
                                c += 1
                            rects.append((ox + start * mod_px, oy + r_idx * mod_px, (c - start) * mod_px, mod_px))
                        else:
                            c += 1
                ops.append(DrawOp("barcode", {
                    "symbology": "qr",
                    "value": val,
                    "box": (bx, by, bw, bh),
                    "quiet_box": (ox - quiet * mod_px, oy - quiet * mod_px, (dim + quiet * 2) * mod_px, (dim + quiet * 2) * mod_px),
                    "module_px": mod_px,
                    "rects": rects,
                    "color": fg_col,
                    "background": bg_col,
                }))
            else:
                quiet = int(raw_el.get("quiet_modules", 10))
                try:
                    widths = encode_code128(val)
                except ValueError as exc:
                    warnings.append(str(exc))
                    continue
                bars, content_mod = code128_modules_to_bars(widths)
                total_mod = content_mod + quiet * 2
                raw_mod_px = bw // total_mod
                if raw_mod_px < 1:
                    # Fallback to minimal 2-module quiet zone so bars still render cleanly
                    quiet = 2
                    total_mod = content_mod + quiet * 2
                    raw_mod_px = bw // total_mod
                mod_px = max(1, raw_mod_px)
                if mod_px < min_mod:
                    warnings.append(f"Barcode bars narrow ({mod_px} px @ {dpi} DPI) — consider shorter payload or wider label.")
                draw_w = content_mod * mod_px
                ox = bx + (bw - draw_w) // 2
                rects = [(ox + x_m * mod_px, by, w_m * mod_px, bh) for x_m, w_m in bars]
                ops.append(DrawOp("barcode", {
                    "symbology": "code128",
                    "value": val,
                    "box": (bx, by, bw, bh),
                    "quiet_box": (ox - quiet * mod_px, by, (content_mod + quiet * 2) * mod_px, bh),
                    "module_px": mod_px,
                    "rects": rects,
                    "color": fg_col,
                    "background": bg_col,
                }))

    if ff == "endless" and eff_length_mm is not None:
        size_text = f"{spec.get('tape_width_mm'):g}×{eff_length_mm:g} mm (roll)"
        area_mm2 = round(float(spec.get("tape_width_mm") or 0) * eff_length_mm, 1)
    else:
        size_text = str(spec.get("size_text") or "")
        area_mm2 = float(spec.get("area_mm2") or 0)

    orient = "landscape" if canvas_w > canvas_h * 1.05 else ("portrait" if canvas_h > canvas_w * 1.05 else "square")

    # Compute exact unprintable margins in reading canvas coordinates from dots_total vs dots_printable
    dt = spec.get("dots_total") or [0, 0]
    dp = spec.get("dots_printable") or [canvas_w, canvas_h]
    feed_margin = int(spec.get("feed_margin_dots") or 0)
    raw_tw, raw_th = int(dt[0] or 0), int(dt[1] or 0)
    raw_pw, raw_ph = int(dp[0] or 0), int(dp[1] or 0)
    if ff == "endless":
        if rot in (90, 270):
            m_feed_x = max(0, raw_tw - raw_pw) if raw_tw > 0 else 0
            m_top = m_feed_x // 2
            m_bot = m_feed_x - m_top
            m_left = feed_margin
            m_right = feed_margin
        else:
            m_feed_x = max(0, raw_tw - raw_pw) if raw_tw > 0 else 0
            m_left = m_feed_x // 2
            m_right = m_feed_x - m_left
            m_top = feed_margin
            m_bot = feed_margin
    else:
        m_feed_x = max(0, raw_tw - raw_pw) if raw_tw > 0 else 0
        m_feed_y = max(0, raw_th - raw_ph) if raw_th > 0 else 0
        fx_a, fx_b = m_feed_x // 2, m_feed_x - (m_feed_x // 2)
        fy_a, fy_b = m_feed_y // 2, m_feed_y - (m_feed_y // 2)
        if rot in (90, 270):
            m_left, m_right = fy_a, fy_b
            m_top, m_bot = fx_a, fx_b
        else:
            m_left, m_right = fx_a, fx_b
            m_top, m_bot = fy_a, fy_b

    total_w = canvas_w + m_left + m_right
    total_h = canvas_h + m_top + m_bot

    return CompiledLabel(
        profile_id=str(profile.get("id") or ""),
        profile_name=str(profile.get("name") or ""),
        label_id=str(spec.get("id") or ""),
        label_name=str(spec.get("name") or ""),
        form_factor=ff,
        orientation=orient,
        width_px=canvas_w,
        height_px=canvas_h,
        dpi=dpi,
        print_rotation=rot,
        color_mode=color_mode,
        background=bg,
        foreground=fg,
        barcode_data=barcode_data,
        barcode_format=barcode_format,
        scannability=scannability,
        area_mm2=area_mm2,
        size_text=size_text,
        length_mm=eff_length_mm,
        total_width_px=total_w,
        total_height_px=total_h,
        margin_left_px=m_left,
        margin_top_px=m_top,
        margin_right_px=m_right,
        margin_bottom_px=m_bot,
        notes=str(spec.get("notes") or ""),
        warnings=warnings,
        ops=ops,
    )
