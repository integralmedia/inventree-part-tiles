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


def parse_hex_list(value):
    """RGB tuples from a multi-HEX string or list of ``#RGB``, ``RRGGBB`` or ``RRGGBBAA`` stops."""
    tokens = value if isinstance(value, (list, tuple)) else re.split(r"[\s,;/+]+", str(value or ""))
    out = []
    for token in tokens:
        text = re.sub(r"[^0-9a-fA-F]", "", str(token or ""))
        if len(text) == 3:
            text = "".join(char * 2 for char in text)
        if len(text) == 8:
            if text == "00000000":
                continue
            text = text[:6]
        if len(text) != 6:
            continue
        rgb = tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))
        if rgb not in out:
            out.append(rgb)
    return out


def parse_hex(value):
    """Primary RGB tuple from ``#RGB``, ``RRGGBB`` or ``RRGGBBAA``; None when blank or ``00000000``."""
    rgbs = parse_hex_list(value)
    return rgbs[0] if rgbs else None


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


def labs_distance(labs_a, labs_b):
    """Symmetric mean best-match CIE76 distance across one or more colour stops."""
    d_ab = sum(min(delta_e(a, b) for b in labs_b) for a in labs_a) / len(labs_a)
    d_ba = sum(min(delta_e(b, a) for a in labs_a) for b in labs_b) / len(labs_b)
    penalty = 4.0 if (len(labs_a) > 1) != (len(labs_b) > 1) else 0.0
    return (d_ab + d_ba) / 2 + penalty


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
            rgbs = parse_hex_list(info.get("hex"))
            labs = [to_lab(rgb) for rgb in rgbs]
            filament = {
                "part": head, "name": rows[head]["name"], "code": info.get("code", ""), "colour": info.get("colour", ""),
                "brand": info.get("brand", ""), "hex": info.get("hex", ""), "type": rows[head]["category__name"] or "",
                "type_key": type_key(rows[head]["category__name"]), "lab": labs[0] if labs else None,
                "labs": labs, "members": members,
            }
            if labs:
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
        query_labs = [to_lab(rgb) for rgb in parse_hex_list(color)]
        if not query_labs or not self.filaments:
            return []
        scored = sorted(
            ((self.tier(filament, material, sub_brand), labs_distance(filament["labs"], query_labs), filament)
             for filament in self.filaments),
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
        query_labs = [to_lab(rgb) for rgb in parse_hex_list(color)]
        if filament is None or not filament["labs"] or not query_labs:
            return None
        distance = labs_distance(filament["labs"], query_labs)
        wrong_type = (material or sub_brand) and self.tier(filament, material, sub_brand) == 2
        if distance <= MISMATCH and not wrong_type:
            return None
        return {**self.details(filament), "distance": round(distance, 1), "close": distance <= CLOSE}
