"""2-up label pairing and side-by-side composition helpers (e.g., DYMO 30333).

For 2-up rolls (two labels wide across the thermal printhead), both halves print
in a single feed cycle:
- ``mode="duplicate"`` (default): each label fills both slots ``[A, A]`` (counts as qty 2 per row).
- ``mode="sequential"``: different labels in the same batch pair side-by-side ``[A, B]``, ``[C, D]``.
  If the expanded stream has an odd count, the final label is duplicated onto the right slot.
"""

from __future__ import annotations

import math

DEFAULT_2UP_GAP_PX = 36


def pair_2up_items(items: list, *, copies: int = 1, mode: str = "duplicate") -> list[tuple]:
    """Group items into ``(left, right)`` 2-up row pairs."""
    if not items:
        return []
    clean_copies = max(1, min(99, int(copies or 1)))
    clean_mode = str(mode or "duplicate").strip().lower()
    if clean_mode == "sequential" and len(items) * clean_copies > 1:
        stream: list = []
        for item in items:
            stream.extend([item] * clean_copies)
        if len(stream) % 2 == 1:
            stream.append(stream[-1])
        return [(stream[i], stream[i + 1]) for i in range(0, len(stream), 2)]

    # Default: duplicate same label on both halves (counts as qty 2 per row)
    rows_per_item = max(1, math.ceil(clean_copies / 2.0))
    pairs: list[tuple] = []
    for item in items:
        for _ in range(rows_per_item):
            pairs.append((item, item))
    return pairs


def compose_2up_image(left_img, right_img, *, gap_px: int = DEFAULT_2UP_GAP_PX, draw_guides: bool = False):
    """Combine two same-size PIL Images side-by-side into one 2-up printhead row."""
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]

    gap = max(0, int(gap_px))
    lw, lh = left_img.size
    rw, rh = right_img.size
    h = max(lh, rh)
    total_w = lw + gap + rw

    if left_img.mode == "1" and not draw_guides:
        canvas = Image.new("1", (total_w, h), 1)  # 1 = white
        canvas.paste(left_img.convert("1"), (0, 0))
        canvas.paste(right_img.convert("1"), (lw + gap, 0))
        return canvas

    canvas = Image.new("RGB", (total_w, h), "#FFFFFF")
    canvas.paste(left_img.convert("RGB"), (0, 0))
    canvas.paste(right_img.convert("RGB"), (lw + gap, 0))
    if draw_guides and gap >= 8:
        draw = ImageDraw.Draw(canvas)
        mid = lw + (gap // 2)
        for y in range(4, h - 4, 10):
            draw.line([mid, y, mid, min(y + 5, h - 4)], fill="#94A3B8", width=2)
    return canvas
