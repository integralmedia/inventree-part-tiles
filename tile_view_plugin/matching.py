"""Suggest the filament part (and its open reels) for a printer slot from the reported material and colour.

Bambu printers report the tray's material (``PLA``), sub-brand (``PLA Basic``) and colour (``RRGGBBAA``) but not
the product code such as ``10100``. Filament parts carry that code with a ``Filament HEX Code`` parameter, and their
category is the product line, so the closest colour within the matching line is the likely part.
"""

import re

from .scope import filament_category, group_thumbnail, info_parameters, thumbnails

CLOSE = 6.0
MAX_DISTANCE = 25.0
MISMATCH = 30.0
REELS_PER_SUGGESTION = 6


def parse_hex(value):
    """RGB tuple from ``#RGB``, ``RRGGBB`` or ``RRGGBBAA``; None when blank or the printer's unset ``00000000``."""
    text = re.sub(r"[^0-9a-fA-F]", "", str(value or "").split(",")[0].split(";")[0])
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    if len(text) == 8:
        if text == "00000000":
            return None
        text = text[:6]
    if len(text) != 6:
        return None
    return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))


def to_lab(rgb):
    def linear(channel):
        channel /= 255
        return channel / 12.92 if channel <= 0.04045 else ((channel + 0.055) / 1.055) ** 2.4

    r, g, b = (linear(channel) for channel in rgb)
    x = (r * 0.4124 + g * 0.3576 + b * 0.1805) / 0.95047
    y = r * 0.2126 + g * 0.7152 + b * 0.0722
    z = (r * 0.0193 + g * 0.1192 + b * 0.9505) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def delta_e(lab1, lab2):
    """CIE76 colour difference; about 2 is barely visible, over 25 is a different colour."""
    return sum((a - b) ** 2 for a, b in zip(lab1, lab2)) ** 0.5


def type_key(value):
    return re.sub(r"[^a-z0-9+]", "", str(value or "").lower())


class Matcher:
    """Filament templates in scope with their colour, loaded once per request."""

    def __init__(self, plugin):
        from part.models import Part

        self.filaments = []
        self.by_part = {}
        self._reels = None
        self._thumbnails = None
        category = filament_category(plugin, required=False)
        if category is None:
            return
        rows = {row["pk"]: row for row in Part.objects.filter(
            category__in=category.getUniqueChildren(), active=True,
        ).values("pk", "name", "variant_of_id", "category__name")}
        params = info_parameters(rows.keys())
        groups = {}
        for pk in rows:
            head, seen = pk, set()
            while rows[head]["variant_of_id"] in rows and head not in seen:
                seen.add(head)
                head = rows[head]["variant_of_id"]
            groups.setdefault(head, []).append(pk)
        for head, members in groups.items():
            info = {}
            for pk in [head] + [pk for pk in members if pk != head]:
                for key, value in params.get(pk, {}).items():
                    info.setdefault(key, value)
            rgb = parse_hex(info.get("hex"))
            filament = {
                "part": head, "name": rows[head]["name"], "code": info.get("code", ""), "colour": info.get("colour", ""),
                "brand": info.get("brand", ""), "hex": info.get("hex", ""), "type": rows[head]["category__name"] or "",
                "type_key": type_key(rows[head]["category__name"]), "lab": to_lab(rgb) if rgb is not None else None,
                "members": members,
            }
            if rgb is not None:
                self.filaments.append(filament)
            for pk in members:
                self.by_part[pk] = filament

    def tier(self, filament, material, sub_brand):
        sub, mat = type_key(sub_brand), type_key(material)
        if sub and filament["type_key"] == sub:
            return 0
        if mat and filament["type_key"].startswith(mat):
            return 1
        return 2

    def reels(self):
        """Active reels without a tag link that are not already in a slot, by part."""
        if self._reels is None:
            from .models import FilamentReel, ReelTag, Slot

            tagged = ReelTag.objects.filter(active=True).values_list("reel_id", flat=True)
            placed = Slot.objects.filter(reel__isnull=False).values_list("reel_id", flat=True)
            self._reels = {}
            for reel in FilamentReel.objects.filter(
                status=FilamentReel.Status.ACTIVE, part_pk__in=list(self.by_part),
            ).exclude(pk__in=tagged).exclude(pk__in=placed).order_by("registered_at", "pk"):
                self._reels.setdefault(reel.part_pk, []).append(
                    {"code": reel.code, "part_name": reel.part_name, "kind": reel.kind, "location": reel.location_name})
        return self._reels

    def details(self, filament):
        return {
            "part": filament["part"], "name": filament["name"], "code": filament["code"], "colour": filament["colour"],
            "brand": filament["brand"], "hex": filament["hex"], "type": filament["type"],
        }

    def presentation(self, part_pk):
        filament = self.by_part.get(part_pk)
        if filament is None:
            return None
        if self._thumbnails is None:
            self._thumbnails = thumbnails(self.by_part.keys())
        image = self._thumbnails.get(filament["part"]) or group_thumbnail(filament["members"], self._thumbnails)
        return {**self.details(filament), "thumbnail": image}

    def suggest(self, material, sub_brand, color, limit=3):
        """Closest filaments in the best matching product line, each with its open untagged reels."""
        rgb = parse_hex(color)
        if rgb is None or not self.filaments:
            return []
        lab = to_lab(rgb)
        scored = sorted(
            ((self.tier(filament, material, sub_brand), delta_e(lab, filament["lab"]), filament) for filament in self.filaments),
            key=lambda row: (row[0], row[1]),
        )
        best = scored[0][0]
        limit_distance = CLOSE if best == 2 else MAX_DISTANCE
        reels = self.reels()
        results = []
        for tier, distance, filament in scored:
            if tier != best or distance > limit_distance or len(results) >= limit:
                break
            item = self.presentation(filament["part"])
            item.update(distance=round(distance, 1), close=distance <= CLOSE)
            item["reels"] = [reel for pk in filament["members"] for reel in reels.get(pk, [])][:REELS_PER_SUGGESTION]
            results.append(item)
        return results

    def mismatch(self, part_pk, material, sub_brand, color):
        """The reel's filament when the printer reports a clearly different colour or product line, else None."""
        filament = self.by_part.get(part_pk)
        rgb = parse_hex(color)
        if filament is None or filament["lab"] is None or rgb is None:
            return None
        distance = delta_e(to_lab(rgb), filament["lab"])
        wrong_type = (material or sub_brand) and self.tier(filament, material, sub_brand) == 2
        if distance <= MISMATCH and not wrong_type:
            return None
        return {**self.details(filament), "distance": round(distance, 1), "close": distance <= CLOSE}
