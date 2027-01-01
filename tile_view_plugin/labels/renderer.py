"""Single-source-of-truth label renderer producing exact PNG bytes.

Uses PyQt6 QPainter on the Raspberry Pi (zero extra packages required) and
falls back to Pillow on headless test hosts without PyQt6. Both consume the
identical CompiledLabel draw list so on-screen validation and future 300 DPI
thermal printing share the exact same layout and integer-pixel barcodes.
"""

from __future__ import annotations

import base64
import io

from .markup import CompiledLabel

_MONOCHROME_THRESHOLD = 160
_MONO_LUT = bytes(0 if i < _MONOCHROME_THRESHOLD else 255 for i in range(256))


def _try_qt():
    try:
        from PyQt6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt  # type: ignore[import-not-found]
        from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QTransform  # type: ignore[import-not-found]
        return (QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt, QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QTransform)
    except ImportError:
        return None


def _render_qt(
    compiled: CompiledLabel,
    *,
    show_guides: bool,
    show_margins: bool,
    apply_print_rotation: bool,
    monochrome: bool,
    max_preview_dim: int,
) -> bytes:
    (QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt, QColor, QFont, QFontMetrics, QImage, QPainter, QPen, QTransform) = _try_qt()

    w, h = compiled.width_px, compiled.height_px
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(compiled.background))

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.TextAntialiasing, not monochrome)

    def draw_text_op(params: dict) -> None:
        rect = QRectF(params["x"], params["y"], params["w"], params["h"])
        text = params["text"]
        size = int(params["font_size"])
        min_size = int(params["min_font_size"])
        bold = bool(params["bold"])
        wrap = bool(params["wrap"])
        max_lines = max(1, int(params["max_lines"]))
        auto_fit = bool(params["auto_fit"])
        spacing = float(params.get("letter_spacing", 0))

        align_h = Qt.AlignmentFlag.AlignLeft
        if params["align"] == "center":
            align_h = Qt.AlignmentFlag.AlignHCenter
        elif params["align"] == "right":
            align_h = Qt.AlignmentFlag.AlignRight

        align_v = Qt.AlignmentFlag.AlignVCenter
        if params["valign"] == "top":
            align_v = Qt.AlignmentFlag.AlignTop
        elif params["valign"] == "bottom":
            align_v = Qt.AlignmentFlag.AlignBottom

        flags = int(align_h | align_v)
        if wrap or max_lines > 1:
            flags |= int(Qt.TextFlag.TextWordWrap)

        def make_font(px: int) -> object:
            f = QFont("DejaVu Sans")
            f.setPixelSize(max(6, px))
            f.setBold(bold)
            if spacing:
                f.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spacing)
            return f

        chosen = make_font(size)
        if auto_fit:
            cur = size
            while cur >= min_size:
                cand = make_font(cur)
                fm = QFontMetrics(cand)
                if wrap or max_lines > 1:
                    br = fm.boundingRect(rect.toRect(), flags, text)
                    if br.width() <= rect.width() + 2 and br.height() <= rect.height() + 2:
                        chosen = cand
                        break
                else:
                    tw = fm.horizontalAdvance(text)
                    th = fm.height()
                    if tw <= rect.width() + 1 and th <= rect.height() + 4:
                        chosen = cand
                        break
                cur -= 2 if cur > 24 else 1
            else:
                chosen = make_font(min_size)

        p.setFont(chosen)
        p.setPen(QColor(params["color"]))
        p.drawText(rect, flags, text)

    for op in compiled.ops:
        t = op.op_type
        pr = op.params
        if t == "rect":
            rect = QRectF(pr["x"], pr["y"], pr["w"], pr["h"])
            r = float(pr["radius"])
            fill = pr["fill"]
            stroke = pr["stroke"]
            sw = float(pr["stroke_width"])
            p.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
            if stroke and sw > 0:
                p.setPen(QPen(QColor(stroke), sw))
            else:
                p.setPen(Qt.PenStyle.NoPen)
            if r > 0:
                p.drawRoundedRect(rect, r, r)
            else:
                p.drawRect(rect)
        elif t == "circle":
            cx, cy, rad = pr["cx"], pr["cy"], pr["r"]
            fill, stroke, sw = pr["fill"], pr["stroke"], float(pr["stroke_width"])
            p.setBrush(QColor(fill) if fill else Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(stroke), sw) if (stroke and sw > 0) else Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(cx, cy), rad, rad)
        elif t == "line":
            p.setPen(QPen(QColor(pr["color"]), float(pr["thickness"])))
            p.drawLine(QPointF(pr["x1"], pr["y1"]), QPointF(pr["x2"], pr["y2"]))
        elif t == "swatch":
            rect = QRectF(pr["x"], pr["y"], pr["w"], pr["h"])
            rad = float(pr["radius"])
            if pr["color_mode"] == "color" and pr["hex"]:
                p.setBrush(QColor(pr["hex"]))
                p.setPen(QPen(QColor(pr["foreground"]), 2))
                p.drawRoundedRect(rect, rad, rad)
            else:
                # Thermal B&W: crisp bordered box with subtle diagonal corner marker
                p.setBrush(QColor(pr["background"]))
                p.setPen(QPen(QColor(pr["foreground"]), 3))
                p.drawRoundedRect(rect, rad, rad)
                lbl = (pr["label"] or pr["hex"] or "").strip()
                if lbl and rect.width() >= 36 and rect.height() >= 20:
                    f = QFont("DejaVu Sans")
                    f.setPixelSize(max(9, min(20, int(rect.height() * 0.42))))
                    f.setBold(True)
                    p.setFont(f)
                    p.setPen(QColor(pr["foreground"]))
                    p.drawText(rect.adjusted(4, 2, -4, -2), int(Qt.AlignmentFlag.AlignCenter), lbl[:10])
        elif t == "text":
            draw_text_op(pr)
        elif t == "barcode":
            # Disable antialiasing for razor-sharp integer-pixel bars/QR modules
            prev_aa = p.testRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
            qx, qy, qw, qh = pr["quiet_box"]
            p.fillRect(QRectF(qx, qy, qw, qh), QColor(pr["background"]))
            fg_col = QColor(pr["color"])
            for rx, ry, rw, rh in pr["rects"]:
                p.fillRect(int(rx), int(ry), int(rw), int(rh), fg_col)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, prev_aa)

    p.end()

    # Optional hard monochrome thresholding so preview matches thermal dots identically
    if monochrome and compiled.color_mode == "bw":
        gray = img.convertToFormat(QImage.Format.Format_Grayscale8)
        # C-speed byte lookup table (~50-100x faster than Python pixel loops on Pi 3B)
        ptr = gray.bits()
        ptr.setsize(gray.sizeInBytes())
        bpl = gray.bytesPerLine()
        raw_out = bytes(ptr).translate(_MONO_LUT)
        img = QImage(raw_out, w, h, bpl, QImage.Format.Format_Grayscale8).convertToFormat(QImage.Format.Format_ARGB32)

    # Optional non-printing die-cut preview guide (around printable area)
    if show_guides:
        pg = QPainter(img)
        pg.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor("#00AE42" if show_margins else "#9CA3AF"), max(1, int(min(w, h) * 0.008)))
        pen.setStyle(Qt.PenStyle.DashLine)
        pg.setPen(pen)
        pg.setBrush(Qt.BrushStyle.NoBrush)
        pad = max(1, int(pen.widthF()))
        if compiled.form_factor == "round_die_cut":
            pg.drawEllipse(QRectF(pad, pad, w - pad * 2, h - pad * 2))
        else:
            pg.drawRect(QRectF(pad, pad, w - pad * 2, h - pad * 2))
        pg.end()

    # Optional outer unprintable physical label margin visualization
    if show_margins and (compiled.total_width_px > w or compiled.total_height_px > h):
        tw, th = compiled.total_width_px, compiled.total_height_px
        outer = QImage(tw, th, QImage.Format.Format_ARGB32)
        outer.fill(QColor("#E2E8F0"))
        po = QPainter(outer)
        po.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # Subtle outer die-cut edge outline
        edge_pen = QPen(QColor("#64748B"), max(2, int(min(tw, th) * 0.008)))
        po.setPen(edge_pen)
        po.setBrush(QColor("#E2E8F0"))
        ep = max(1, int(edge_pen.widthF() / 2))
        if compiled.form_factor == "round_die_cut":
            from PyQt6.QtGui import QPainterPath  # type: ignore[import-not-found]
            po.drawEllipse(QRectF(ep, ep, tw - ep * 2, th - ep * 2))
            clip_path = QPainterPath()
            clip_path.addEllipse(QRectF(compiled.margin_left_px, compiled.margin_top_px, w, h))
            po.setClipPath(clip_path)
            po.drawImage(compiled.margin_left_px, compiled.margin_top_px, img)
        else:
            po.drawRect(QRectF(ep, ep, tw - ep * 2, th - ep * 2))
            po.drawImage(compiled.margin_left_px, compiled.margin_top_px, img)
        po.end()
        img = outer

    if apply_print_rotation and compiled.print_rotation:
        tr = QTransform()
        tr.rotate(compiled.print_rotation)
        img = img.transformed(tr, Qt.TransformationMode.FastTransformation)

    if max_preview_dim > 0 and max(img.width(), img.height()) > max_preview_dim:
        # Smooth downscale for UI list thumbnails; keep exact full-res for verify screen & print
        img = img.scaled(
            max_preview_dim,
            max_preview_dim,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.FastTransformation,
        )

    ba = QByteArray()
    qbuf = QBuffer(ba)
    qbuf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(qbuf, "PNG")
    qbuf.close()
    return bytes(ba.data())


def _load_pil_font(size: int, bold: bool):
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
            return ImageFont.truetype(path, max(6, size))
        except OSError:
            continue
    return ImageFont.load_default()


def _wrap_pil_lines(draw, text: str, font, max_width: float) -> list[str]:
    words = text.split()
    if not words:
        return []
    lines: list[str] = []
    cur = words[0]
    for word in words[1:]:
        cand = f"{cur} {word}"
        bbox = draw.textbbox((0, 0), cand, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = cand
        else:
            lines.append(cur)
            cur = word
    lines.append(cur)
    return lines


def _render_pil(
    compiled: CompiledLabel,
    *,
    show_guides: bool,
    show_margins: bool,
    apply_print_rotation: bool,
    monochrome: bool,
    max_preview_dim: int,
) -> bytes:
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    w, h = compiled.width_px, compiled.height_px
    img = Image.new("RGB", (w, h), compiled.background)
    draw = ImageDraw.Draw(img)

    for op in compiled.ops:
        t = op.op_type
        pr = op.params
        if t == "rect":
            box = [pr["x"], pr["y"], pr["x"] + pr["w"], pr["y"] + pr["h"]]
            fill = pr["fill"] or None
            outline = pr["stroke"] or None
            sw = int(round(pr["stroke_width"]))
            rad = int(round(pr["radius"]))
            if rad > 0:
                draw.rounded_rectangle(box, radius=rad, fill=fill, outline=outline, width=sw)
            else:
                draw.rectangle(box, fill=fill, outline=outline, width=sw)
        elif t == "circle":
            r = pr["r"]
            box = [pr["cx"] - r, pr["cy"] - r, pr["cx"] + r, pr["cy"] + r]
            draw.ellipse(box, fill=pr["fill"] or None, outline=pr["stroke"] or None, width=int(round(pr["stroke_width"])))
        elif t == "line":
            draw.line([pr["x1"], pr["y1"], pr["x2"], pr["y2"]], fill=pr["color"], width=max(1, int(round(pr["thickness"]))))
        elif t == "swatch":
            box = [pr["x"], pr["y"], pr["x"] + pr["w"], pr["y"] + pr["h"]]
            fill = pr["hex"] if (pr["color_mode"] == "color" and pr["hex"]) else pr["background"]
            draw.rounded_rectangle(box, radius=int(round(pr["radius"])), fill=fill, outline=pr["foreground"], width=3)
            if pr["color_mode"] != "color":
                lbl = (pr["label"] or pr["hex"] or "").strip()[:10]
                if lbl and pr["w"] >= 36 and pr["h"] >= 20:
                    font = _load_pil_font(max(9, min(20, int(pr["h"] * 0.42))), True)
                    bb = draw.textbbox((0, 0), lbl, font=font)
                    tx = pr["x"] + (pr["w"] - (bb[2] - bb[0])) / 2
                    ty = pr["y"] + (pr["h"] - (bb[3] - bb[1])) / 2 - bb[1]
                    draw.text((tx, ty), lbl, fill=pr["foreground"], font=font)
        elif t == "text":
            bx, by, bw, bh = pr["x"], pr["y"], pr["w"], pr["h"]
            size = int(pr["font_size"])
            min_size = int(pr["min_font_size"])
            bold = bool(pr["bold"])
            wrap = bool(pr["wrap"]) or int(pr["max_lines"]) > 1
            chosen = _load_pil_font(size, bold)
            lines = [pr["text"]]
            if pr["auto_fit"]:
                cur = size
                while cur >= min_size:
                    cand = _load_pil_font(cur, bold)
                    cand_lines = _wrap_pil_lines(draw, pr["text"], cand, bw) if wrap else [pr["text"]]
                    max_w = max((draw.textbbox((0, 0), ln, font=cand)[2] for ln in cand_lines), default=0)
                    lh = int(cur * 1.18)
                    total_h = lh * len(cand_lines)
                    if max_w <= bw + 2 and total_h <= bh + 4:
                        chosen = cand
                        lines = cand_lines
                        break
                    cur -= 2 if cur > 24 else 1
                else:
                    chosen = _load_pil_font(min_size, bold)
                    lines = _wrap_pil_lines(draw, pr["text"], chosen, bw) if wrap else [pr["text"]]
            elif wrap:
                lines = _wrap_pil_lines(draw, pr["text"], chosen, bw)
            line_h = max(8, int(getattr(chosen, "size", size) * 1.18))
            total_h = line_h * len(lines)
            if pr["valign"] == "top":
                y0 = by
            elif pr["valign"] == "bottom":
                y0 = by + bh - total_h
            else:
                y0 = by + (bh - total_h) / 2
            for idx, ln in enumerate(lines[: max(1, int(pr["max_lines"]))]):
                bb = draw.textbbox((0, 0), ln, font=chosen)
                lw = bb[2] - bb[0]
                if pr["align"] == "center":
                    tx = bx + (bw - lw) / 2
                elif pr["align"] == "right":
                    tx = bx + bw - lw
                else:
                    tx = bx
                draw.text((tx, y0 + idx * line_h), ln, fill=pr["color"], font=chosen)
        elif t == "barcode":
            qx, qy, qw, qh = pr["quiet_box"]
            draw.rectangle([qx, qy, qx + qw, qy + qh], fill=pr["background"])
            for rx, ry, rw, rh in pr["rects"]:
                draw.rectangle([rx, ry, rx + rw - 1, ry + rh - 1], fill=pr["color"])

    if monochrome and compiled.color_mode == "bw":
        gray = img.convert("L")
        img = gray.point(lambda px: 0 if px < _MONOCHROME_THRESHOLD else 255, mode="L").convert("RGB")

    if show_guides:
        gd = ImageDraw.Draw(img)
        col = "#00AE42" if show_margins else "#9CA3AF"
        gw = max(1, int(min(w, h) * 0.008))
        if compiled.form_factor == "round_die_cut":
            gd.ellipse([1, 1, w - 2, h - 2], outline=col, width=gw)
        else:
            gd.rectangle([1, 1, w - 2, h - 2], outline=col, width=gw)

    if show_margins and (compiled.total_width_px > w or compiled.total_height_px > h):
        tw, th = compiled.total_width_px, compiled.total_height_px
        outer = Image.new("RGB", (tw, th), "#E2E8F0")
        od = ImageDraw.Draw(outer)
        ow = max(2, int(min(tw, th) * 0.008))
        if compiled.form_factor == "round_die_cut":
            od.ellipse([1, 1, tw - 2, th - 2], fill="#E2E8F0", outline="#64748B", width=ow)
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, w - 1, h - 1], fill=255)
            outer.paste(img, (compiled.margin_left_px, compiled.margin_top_px), mask)
        else:
            od.rectangle([1, 1, tw - 2, th - 2], fill="#E2E8F0", outline="#64748B", width=ow)
            outer.paste(img, (compiled.margin_left_px, compiled.margin_top_px))
        img = outer

    if apply_print_rotation and compiled.print_rotation:
        img = img.rotate(-compiled.print_rotation, expand=True)

    if max_preview_dim > 0 and max(img.width, img.height) > max_preview_dim:
        img.thumbnail((max_preview_dim, max_preview_dim))

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def render_label_png(
    compiled: CompiledLabel,
    *,
    show_guides: bool = False,
    show_margins: bool = False,
    apply_print_rotation: bool = False,
    monochrome: bool = True,
    max_preview_dim: int = 0,
) -> bytes:
    """Render a CompiledLabel to exact PNG bytes (PyQt6 primary, Pillow fallback)."""
    if _try_qt() is not None:
        return _render_qt(
            compiled,
            show_guides=show_guides,
            show_margins=show_margins,
            apply_print_rotation=apply_print_rotation,
            monochrome=monochrome,
            max_preview_dim=max_preview_dim,
        )
    return _render_pil(
        compiled,
        show_guides=show_guides,
        show_margins=show_margins,
        apply_print_rotation=apply_print_rotation,
        monochrome=monochrome,
        max_preview_dim=max_preview_dim,
    )


def render_label_1bit(
    compiled: CompiledLabel,
    *,
    apply_print_rotation: bool = True,
):
    """Render a CompiledLabel to a strict 1-bit Pillow Image (mode='1', zero dithering).

    Produces exact 1:1 native-DPI monochrome dots for thermal raster printers (Dymo 450,
    Brother QL) with zero scaling and zero anti-aliased gray edges.
    """
    from PIL import Image  # type: ignore[import-not-found]

    png_bytes = render_label_png(
        compiled,
        show_guides=False,
        show_margins=False,
        apply_print_rotation=apply_print_rotation,
        monochrome=True,
        max_preview_dim=0,
    )
    img = Image.open(io.BytesIO(png_bytes)).convert("L")
    return img.point(_MONO_LUT, mode="L").convert("1", dither=Image.Dither.NONE)


def render_label_data_url(
    compiled: CompiledLabel,
    *,
    show_guides: bool = False,
    show_margins: bool = False,
    apply_print_rotation: bool = False,
    monochrome: bool = True,
    max_preview_dim: int = 0,
) -> str:
    """Render a CompiledLabel as a base64 PNG data URL for direct QML Image display."""
    raw = render_label_png(
        compiled,
        show_guides=show_guides,
        show_margins=show_margins,
        apply_print_rotation=apply_print_rotation,
        monochrome=monochrome,
        max_preview_dim=max_preview_dim,
    )
    b64 = base64.b64encode(raw).decode("ascii")
    return f"data:image/png;base64,{b64}"
