"""Filament dashboard reporting: grouped stock states, on-order totals, usage and forecasts."""

from collections import Counter, defaultdict
from copy import copy
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from functools import cached_property
import re

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db.models import Exists, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.http import QueryDict
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request

from common.models import Parameter, ParameterTemplate
from part.api import PartList
from part.filters import annotate_on_order_quantity
from order.models import PurchaseOrderLineItem
from order.status_codes import PurchaseOrderStatus
from part.models import Part, PartCategory
from stock.models import StockItem, StockLocation

from .models import FilamentReel, LowAlertDismissal, ReelEvent, ReelRetirement, RemainingReading
from . import printers
from .locations import loose_stock_needs_shelving, shelf_parents, shelves, shelving
from .opened_filament import with_opened_stock
from .preferences import DASHBOARD_FILTERS, FILTER_KEYS, NEEDS_REVIEW_FILTER, OPENED_FILAMENT_FILTER
from .reels import (
    alert_state, holds_several, location_name, mark_sealed_warning, normalize_code, num, opened_from,
    reading_mode, reel_exceptions, split_origin_info, unknown_remaining_alert_state,
)
from .scope import INFO_PARAMETERS, comparable, group_thumbnail, info_parameters, spool_part_ids, thumbnails, unit_key

REQUIRED_INFO_FIELDS = ("brand", "colour", "hex")
KNOWN_BRANDS = (
    "Bambu Lab", "Sunlu", "Elegoo", "Overture", "Likesilk", "eSUN", "Polymaker",
    "Prusament", "Hatchbox", "Creality", "Eryone", "Inland", "Anycubic",
    "Flashforge", "Geeetech", "Amolen", "MatterHackers", "Fillamentum",
    "Proto-pasta", "ColorFabb", "FormFutura", "3DJake", "Fiberlogy", "Raise3D",
)
BRAND_ALIASES = {
    "bbl": "Bambu Lab", "bambu": "Bambu Lab", "slu": "Sunlu", "sunlu": "Sunlu",
    "ele": "Elegoo", "ovt": "Overture", "ovature": "Overture", "lsk": "Likesilk",
    "esn": "eSUN", "ply": "Polymaker", "pru": "Prusament",
}
COLOUR_HEX_MAP = {
    "Mint Green": "#63E6BE", "Dark Brown": "#5C4033", "Tan Birch": "#D2B48C",
    "Light Blue": "#74C0FC", "Sky Blue": "#4DABF7", "Navy Blue": "#1B365D",
    "Forest Green": "#2B8A3E", "Olive Green": "#6B8E23", "Lime Green": "#82C91E",
    "Hot Pink": "#E64980", "Rose Gold": "#B76E79", "Space Grey": "#495057",
    "Warm White": "#F8F4EC", "Cold White": "#F8F9FA", "Misty Blue": "#7FA1B8",
    "Dark Gray": "#495057", "Dark Grey": "#495057", "Light Gray": "#CED4DA",
    "Light Grey": "#CED4DA", "Dark Blue": "#1864AB", "Dark Green": "#2B8A3E",
    "Light Green": "#8CE99A", "Royal Blue": "#3B5BDB", "Matte Black": "#1A1A1A",
    "Matte White": "#F5F5F5", "Oak": "#C49A6C", "Walnut": "#5C4033",
    "Rosewood": "#65000B", "Bamboo": "#D6B588", "Clear": "#E9ECEF",
    "Transparent": "#E9ECEF", "Natural": "#EDE6D6", "Black": "#000000",
    "White": "#FFFFFF", "Gray": "#868E96", "Grey": "#868E96",
    "Silver": "#C0C0C0", "Gold": "#D4AF37", "Copper": "#B87333",
    "Bronze": "#8C6239", "Red": "#E03131", "Orange": "#FD7E14",
    "Yellow": "#FAB005", "Green": "#2F9E44", "Teal": "#0CA678",
    "Cyan": "#15AABF", "Blue": "#228BE6", "Indigo": "#4263EB",
    "Purple": "#7950F2", "Violet": "#7950F2", "Magenta": "#BE4BDB",
    "Pink": "#F06595", "Brown": "#795548", "Beige": "#D8C3A5",
    "Ivory": "#FFFFF0", "Charcoal": "#343A40", "Mint": "#63E6BE",
    "Turquoise": "#20C997", "Maroon": "#800000", "Coral": "#FF6B6B",
}
HEX_RE = re.compile(r"^#?([0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
NOISE_WORDS = {"generic", "filament", "spool", "refill", "with", "1.75mm", "1.75", "1kg", "kg", "3df", "fil"}

DEFAULT_DAYS = 90
PRELIMINARY_DAYS = 30
DAYS_PER_MONTH = Decimal("30.4375")
MAX_PAGE = 100
HISTORY_LIMIT = 50
RETIRED_PAGE_SIZE = 25
ORDERINGS = {
    "urgency": "Reorder urgency",
    "-usage": "Most used",
    "-burn": "Highest burn rate",
    "name": "Name A\u2192Z",
    "-name": "Name Z\u2192A",
    "IPN": "IPN A\u2192Z",
    "-IPN": "IPN Z\u2192A",
    "-in_stock": "Stock \u2193",
    "in_stock": "Stock \u2191",
    "-creation_date": "Newest",
    "creation_date": "Oldest",
}
UNIT_LABELS = {"kg": "kg", "count": "each", "unspecified": "No unit"}
ORDERED_STATUSES = (PurchaseOrderStatus.PLACED.value, PurchaseOrderStatus.ON_HOLD.value, PurchaseOrderStatus.COMPLETE.value)


# ── Dates ────────────────────────────────────────────────────────────────────

def parse_date(value, field):
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValidationError({field: "Use a YYYY-MM-DD date."})


def local_date(value=None):
    value = value or timezone.now()
    return timezone.localdate(value) if timezone.is_aware(value) else value.date()


def date_range(params):
    """Inclusive local calendar dates in the InvenTree time zone, defaulting to the last 90 days."""
    today = local_date()
    end = parse_date(params["end"], "end") if params.get("end") else today
    start = parse_date(params["start"], "start") if params.get("start") else end - timedelta(days=DEFAULT_DAYS - 1)
    if end > today:
        raise ValidationError({"end": "The end date cannot be in the future."})
    if start > end:
        raise ValidationError({"start": "The start date must be on or before the end date."})
    return start, end


def local_bounds(start, end):
    bounds = (datetime.combine(start, time.min), datetime.combine(end + timedelta(days=1), time.min))
    if not settings.USE_TZ:
        return bounds
    zone = timezone.get_current_timezone()
    return tuple(timezone.make_aware(value, zone) for value in bounds)


def tracking_start():
    from .models import ReelEvent

    first = ReelEvent.objects.order_by("created_at").values_list("created_at", flat=True).first()
    return local_date(first) if first else None


def coverage(start, end):
    tracked = tracking_start()
    if tracked is None or tracked > end:
        return tracked, 0
    return tracked, (end - max(start, tracked)).days + 1


# ── Part selection ───────────────────────────────────────────────────────────

def int_list(values, field):
    try:
        return [int(value) for value in values if str(value).strip()]
    except ValueError:
        raise ValidationError({field: "Use numeric IDs."})


def selected_categories(scope, params, panel_category):
    chosen = int_list(params.getlist("categories"), "categories") or [panel_category]
    ids = set()
    for category in PartCategory.objects.filter(pk__in=chosen):
        if category.pk not in scope.category_ids:
            raise ValidationError({"categories": "Choose categories inside the filament category."})
        ids.update(category.getUniqueChildren().values_list("pk", flat=True))
    if not ids:
        raise ValidationError({"categories": "Choose an existing filament category."})
    return ids & scope.category_ids


def candidate_part_ids(request, scope, params, panel_category):
    """Apply the gallery's native part search and filters, restricted to the filament scope."""
    query = QueryDict(mutable=True)
    if params.get("search"):
        query["search"] = params["search"]
    for key in FILTER_KEYS - DASHBOARD_FILTERS:
        if params.get(key) in ("true", "false"):
            query[key] = params[key]

    raw = copy(request._request)
    raw.GET = query
    native = Request(raw, authenticators=[], parsers=request.parsers)
    native.user = request.user
    view = PartList(request=native, format_kwarg=None, args=(), kwargs={})
    parts = view.filter_queryset(view.get_queryset())
    parts = parts.filter(category__in=selected_categories(scope, params, panel_category))
    if params.get(OPENED_FILAMENT_FILTER) == "true":
        parts = with_opened_stock(parts, scope.location, scope.category)
    return set(parts.values_list("pk", flat=True))


class PartIndex:
    """In-scope parts with variant-tree positions, used to form deterministic groups."""

    FIELDS = ("pk", "name", "IPN", "is_template", "tree_id", "lft", "rght", "level", "units",
              "minimum_stock", "creation_date", "category_id", "active")

    def __init__(self, scope):
        self.parts = {row["pk"]: row for row in Part.objects.filter(category__in=scope.category_ids).values(*self.FIELDS)}
        self.trees = defaultdict(list)
        for row in self.parts.values():
            self.trees[row["tree_id"]].append(row)

    def head(self, pk):
        """The highest in-scope ancestor (or the part itself). Heads are never nested."""
        part = self.parts[pk]
        ancestors = [row for row in self.trees[part["tree_id"]] if row["lft"] <= part["lft"] and row["rght"] >= part["rght"]]
        return min(ancestors, key=lambda row: (row["level"], row["pk"]))["pk"]

    def members(self, head):
        part = self.parts[head]
        return sorted(
            (row["pk"] for row in self.trees[part["tree_id"]] if part["lft"] <= row["lft"] and row["rght"] <= part["rght"]),
            key=lambda pk: (self.parts[pk]["lft"], pk),
        )


# ── Aggregation ──────────────────────────────────────────────────────────────

def zero():
    return Decimal(0)


def new_bucket(key):
    return {
        "unit": key,
        "label": UNIT_LABELS.get(key, key),
        "comparable": comparable(key),
        "sealed": {"quantity": zero(), "spool": zero(), "refill": zero(), "entries": 0},
        "opened": {
            "quantity": zero(), "spool": zero(), "refill": zero(),
            "remaining": zero(), "remaining_spool": zero(), "remaining_refill": zero(),
            "entries": 0, "identified": 0, "unidentified": 0, "unsplit": 0,
        },
        "unlocated": {"quantity": zero(), "entries": 0},
        "exceptions": {"quantity": zero(), "reels": 0},
        "on_order": zero(),
        "consumed": {"quantity": zero(), "reels": 0, "spool": 0, "refill": 0},
        "retired_other": {"damaged": 0, "other": 0},
        "_available": zero(),
        "_nominal": 0,
        "_estimated": 0,
    }


class Snapshot:
    """Batch-loaded live state for a set of parts."""

    def __init__(self, scope, part_ids, start=None, end=None):
        self.scope = scope
        self.part_ids = set(part_ids)
        self.spools = spool_part_ids(self.part_ids)
        self.items = list(
            StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=self.part_ids)
            .select_related("part", "location").order_by("part_id", "pk")
        )
        self.in_stock_ids = {item.pk for item in self.items}
        reels = FilamentReel.objects.filter(status=FilamentReel.Status.ACTIVE).select_related(
            "stock_item__part", "stock_item__location",
        )
        self.reels = [
            reel for reel in reels
            if (reel.stock_item.part_id if reel.stock_item else reel.part_pk) in self.part_ids
        ]
        self.reel_by_item = {reel.stock_item_id: reel for reel in self.reels if reel.stock_item_id}
        reel_ids = [reel.pk for reel in self.reels]
        self.readings = defaultdict(list)
        for reading in RemainingReading.objects.filter(reel_id__in=reel_ids).order_by("pk"):
            self.readings[reading.reel_id].append(reading)
        self.dismissals = defaultdict(list)
        for dismissal in LowAlertDismissal.objects.filter(reel_id__in=reel_ids).order_by("pk"):
            self.dismissals[dismissal.reel_id].append(dismissal)
        self.printer = printers.reel_info(self.reels, scope.plugin)
        self.exceptions = {
            reel.pk: reel_exceptions(reel, reel.stock_item, scope.opened_ids, reel.stock_item_id in self.in_stock_ids)
            for reel in self.reels
        }
        self.on_order = dict(
            Part.objects.filter(pk__in=self.part_ids)
            .annotate(on_order=annotate_on_order_quantity()).values_list("pk", "on_order")
        )
        self.retirements = []
        if start is not None:
            low, high = local_bounds(start, end)
            self.retirements = list(ReelRetirement.objects.filter(
                part_pk__in=self.part_ids, retired_at__gte=low, retired_at__lt=high, reversal__isnull=True,
            ))

    def kind(self, part_id):
        return "spool" if part_id in self.spools else "refill"

    @cached_property
    def reel_colours(self):
        return reel_colours(reel.part_pk for reel in self.reels)

    def alert(self, reel):
        return alert_state(self.readings[reel.pk], self.dismissals[reel.pk], self.scope.low_percent)

    def unknown_alert(self, reel):
        return unknown_remaining_alert_state(reel, self.readings[reel.pk])

    def item_state(self, item):
        reel = self.reel_by_item.get(item.pk)
        if reel is not None and any(p["code"] in ("moved", "sealed_opened") for p in self.exceptions[reel.pk]):
            return "exception"
        if self.scope.is_opened(item.location_id):
            return "opened"
        if item.location_id is None:
            return "unlocated"
        return "sealed"


def forecast(bucket, covered_days, cover_threshold, include_on_order):
    if not bucket["comparable"]:
        return None
    on_hand = bucket["_available"]
    consumed = bucket["consumed"]["quantity"]
    burn = consumed / covered_days if covered_days else None

    def cover(available):
        if not burn:
            return None
        return available / burn

    without_order = cover(on_hand)
    with_order = cover(on_hand + bucket["on_order"])
    active = with_order if include_on_order else without_order
    reorder_without = without_order is not None and without_order < cover_threshold
    reorder_with = with_order is not None and with_order < cover_threshold
    if not covered_days:
        state = "no_history"
    elif not consumed:
        state = "no_usage"
    else:
        state = "rate"
    return {
        "state": state,
        "available": num(on_hand),
        "available_with_order": num(on_hand + bucket["on_order"]),
        "estimated_reels": bucket["_estimated"],
        "nominal_reels": bucket["_nominal"],
        "burn_per_day": num(round(burn, 5)) if burn is not None else None,
        "burn_per_month": num(round(burn * DAYS_PER_MONTH, 3)) if burn is not None else None,
        "cover_days": num(round(active, 1)) if active is not None else None,
        "cover_days_without_order": num(round(without_order, 1)) if without_order is not None else None,
        "cover_days_with_order": num(round(with_order, 1)) if with_order is not None else None,
        "reorder": reorder_with if include_on_order else reorder_without,
        "on_order_changed": reorder_with != reorder_without,
        "preliminary": covered_days < PRELIMINARY_DAYS,
        "_cover": active,
        "_burn": burn,
    }


def serialize_bucket(bucket):
    out = {}
    for key, value in bucket.items():
        if key.startswith("_"):
            continue
        if isinstance(value, dict):
            out[key] = {k: num(v) if isinstance(v, Decimal) else v for k, v in value.items()}
        else:
            out[key] = num(value) if isinstance(value, Decimal) else value
    return out


def below_minimum(index, members):
    flagged = []
    for pk in members:
        minimum = index.parts[pk]["minimum_stock"] or 0
        if minimum > 0:
            stock = Part.objects.get(pk=pk).get_stock_count()
            if stock < minimum:
                flagged.append({"pk": pk, "name": index.parts[pk]["name"], "minimum": num(minimum), "stock": num(stock)})
    return flagged


def build_group(head, members, index, snapshot, covered_days, scope, include_on_order):
    buckets = {}

    def bucket_for(unit):
        key = unit_key(unit)
        if key not in buckets:
            buckets[key] = new_bucket(key)
        return buckets[key]

    member_set = set(members)
    rows = {pk: variant_row(pk, index, snapshot) for pk in members}
    in_stock_total = zero()
    open_reels = []
    for item in snapshot.items:
        if item.part_id not in member_set:
            continue
        bucket = bucket_for(item.part.units)
        kind = snapshot.kind(item.part_id)
        state = snapshot.item_state(item)
        reel = snapshot.reel_by_item.get(item.pk)
        in_stock_total += item.quantity
        if reel and state in ("opened", "exception"):
            open_reels.append(reel_payload(
                reel, scope, available=True, readings=snapshot.readings[reel.pk],
                dismissals=snapshot.dismissals[reel.pk], printer=snapshot.printer[reel.pk],
                hex_colour=snapshot.reel_colours.get(reel.part_pk),
            ))
        row = rows[item.part_id]
        row["in_stock"] += item.quantity
        row[state if state != "exception" else "review"] += item.quantity
        if state == "sealed":
            row["sealed_stock_entries"] += 1
            if not item.serialized:
                row["sealed_entries"] += 1
        if state == "opened" and reel:
            row["reels"] += 1
        if state == "exception":
            bucket["exceptions"]["quantity"] += item.quantity
            continue
        segment = bucket[state]
        segment["quantity"] += item.quantity
        segment["entries"] += 1
        if state == "unlocated":
            continue
        segment[kind] += item.quantity
        if state == "sealed":
            bucket["_available"] += item.quantity
            continue
        segment["identified" if reel else "unidentified"] += 1
        if not reel:
            row["unidentified_entries"] += 1
            if holds_several(item.part.units, item.quantity):
                row["unsplit_entries"] += 1
                segment["unsplit"] += 1
        if reel and snapshot.exceptions[reel.pk]:
            segment["remaining"] += item.quantity
            segment[f"remaining_{kind}"] += item.quantity
            continue
        readings = snapshot.readings[reel.pk] if reel else []
        remaining = readings[-1].fraction * reel.registered_quantity if readings else item.quantity
        if reel:
            row["in_use_loads"] += 1
            row["in_use_remaining"] += remaining
            if not readings:
                row["in_use_nominal"] += 1
        segment["remaining"] += remaining
        segment[f"remaining_{kind}"] += remaining
        bucket["_available"] += remaining
        if readings:
            bucket["_estimated"] += 1
        else:
            bucket["_nominal"] += 1

    exception_reels = low_alerts = 0
    for reel in snapshot.reels:
        part_id = reel.stock_item.part_id if reel.stock_item else reel.part_pk
        if part_id not in member_set:
            continue
        if snapshot.exceptions[reel.pk]:
            exception_reels += 1
            rows[part_id]["review_loads"] += 1
            bucket_for(reel.stock_item.part.units if reel.stock_item else reel.unit)["exceptions"]["reels"] += 1
        if snapshot.alert(reel) == "open":
            low_alerts += 1

    for pk in members:
        quantity = snapshot.on_order.get(pk) or zero()
        if quantity > 0:
            bucket_for(index.parts[pk]["units"])["on_order"] += quantity

    for record in snapshot.retirements:
        if record.part_pk not in member_set:
            continue
        bucket = bucket_for(record.unit)
        if record.reason == ReelRetirement.Reason.CONSUMED:
            if record.part_pk in rows:
                rows[record.part_pk]["used"] += record.quantity
                rows[record.part_pk]["used_reels"] += 1
            bucket["consumed"]["quantity"] += record.quantity
            bucket["consumed"]["reels"] += 1
            bucket["consumed"][record.kind] += 1
        else:
            bucket["retired_other"][record.reason] += 1

    ordered = sorted(buckets.values(), key=lambda b: (not b["comparable"], b["unit"] != "kg", b["unit"]))
    results = []
    for bucket in ordered:
        bucket_forecast = forecast(bucket, covered_days, scope.cover_days, include_on_order)
        payload = serialize_bucket(bucket)
        payload["forecast"] = {k: v for k, v in bucket_forecast.items() if not k.startswith("_")} if bucket_forecast else None
        payload["_forecast"] = bucket_forecast
        results.append(payload)

    minimum = below_minimum(index, members)
    forecasts = [b["_forecast"] for b in results if b["_forecast"]]
    head_row = index.parts[head]
    group = {
        "key": head,
        "head": {
            "pk": head, "name": head_row["name"], "IPN": head_row["IPN"] or "",
            "is_template": head_row["is_template"], "active": head_row["active"],
        },
        "variants": len(members) - 1,
        "full_group": len(members) > 1,
        "parts": visible_variants(head, members, index, rows),
        "buckets": results,
        "below_minimum": minimum,
        "exception_reels": exception_reels,
        "unsplit_entries": sum(rows[pk]["unsplit_entries"] for pk in members),
        "low_alerts": low_alerts,
        "reorder_cover": any(f["reorder"] for f in forecasts),
        "reorder_minimum": bool(minimum),
        "on_order_changed": any(f["on_order_changed"] for f in forecasts),
        # Least filament remaining first; reels without a reading count as full.
        "open_reels": sorted(
            open_reels,
            key=lambda r: (float(r["latest_reading"]["percent"]) if r["latest_reading"] else 100.0, r["code"]),
        ),
        "unidentified_entries": sum(rows[pk]["unidentified_entries"] for pk in members),
    }
    group["reorder"] = group["reorder_cover"] or group["reorder_minimum"]
    group["needs_review"] = bool(group["exception_reels"] or group["unsplit_entries"])
    covers = [f["_cover"] for f in forecasts if f["_cover"] is not None]
    burns = {b["unit"]: b["_forecast"]["_burn"] for b in results if b["_forecast"] and b["_forecast"]["_burn"]}
    group["_sort"] = {
        "cover": min(covers) if covers else None,
        "burn": burns.get("kg", burns.get("count")),
        "usage": sum(b["consumed"]["reels"] for b in results),
        "usage_qty": sum((Decimal(b["consumed"]["quantity"]) for b in results if b["unit"] == "kg"), zero()),
        "stock": in_stock_total,
        "name": head_row["name"].lower(),
        "IPN": (head_row["IPN"] or "").lower(),
        "created": head_row["creation_date"] or date.min,
    }
    for bucket in results:
        del bucket["_forecast"]
    return group


def variant_row(pk, index, snapshot):
    row = index.parts[pk]
    return {
        "pk": pk,
        "name": row["name"],
        "IPN": row["IPN"] or "",
        "kind": snapshot.kind(pk),
        "unit_bucket": unit_key(row["units"]),
        "is_template": row["is_template"],
        "active": row["active"],
        "minimum_stock": row["minimum_stock"] or zero(),
        "in_stock": zero(), "sealed": zero(), "opened": zero(), "unlocated": zero(), "review": zero(),
        "sealed_entries": 0, "sealed_stock_entries": 0, "reels": 0,
        "in_use_loads": 0, "in_use_remaining": zero(), "in_use_nominal": 0,
        "unidentified_entries": 0, "unsplit_entries": 0, "review_loads": 0,
        "on_order": snapshot.on_order.get(pk) or zero(),
        "used": zero(), "used_reels": 0,
        "last_order": None,
    }


def visible_variants(head, members, index, rows):
    """Every orderable variant of the group, whether or not it has stock.

    A template head is only listed when something is stocked, ordered or used against it directly.
    """
    shown = []
    for pk in members:
        row = rows[pk]
        busy = row["in_stock"] or row["on_order"] or row["used"] or row["review_loads"]
        if pk == head and len(members) > 1 and index.parts[pk]["is_template"] and not busy:
            continue
        shown.append({key: num(value) if isinstance(value, Decimal) else value for key, value in row.items()})
    return sorted(shown, key=lambda row: (row["kind"] != "spool", row["name"].lower(), row["pk"]))


def last_orders(part_ids):
    """Most recent placed, on-hold or completed purchase-order line per part."""
    latest = {}
    lines = (
        PurchaseOrderLineItem.objects.filter(part__part_id__in=list(part_ids), order__status__in=ORDERED_STATUSES)
        .annotate(ordered=Coalesce("order__issue_date", "order__creation_date"))
        .select_related("order", "part")
        .order_by("-ordered", "-order_id", "-pk")
    )
    for line in lines:
        pk = line.part.part_id
        if pk in latest:
            continue
        price = line.purchase_price
        latest[pk] = {
            "date": line.ordered.isoformat() if line.ordered else None,
            "order": line.order_id,
            "reference": line.order.reference,
            "status": line.order.status,
            "quantity": num(line.quantity),
            "price": num(price.amount) if price is not None else None,
            "currency": str(price.currency) if price is not None else None,
        }
    return latest


def filament_info(head, members, index, parameters, categories):
    """Descriptor values from the head part, falling back to the first variant that has each one."""
    info = {}
    for pk in [head] + [pk for pk in members if pk != head]:
        for key, value in parameters.get(pk, {}).items():
            info.setdefault(key, value)
    info["type"] = categories.get(index.parts[head]["category_id"], "")
    parts = [info.get("brand"), info.get("type"), info.get("colour")]
    info["title"] = " - ".join(part for part in parts if part) if info.get("brand") or info.get("colour") else ""
    info["missing"] = [key for key in REQUIRED_INFO_FIELDS if not info.get(key)]
    return info


def enrich(page, members, index, *, parameters=None, categories=None):
    """Attach images, filament descriptors and purchase history to one page of groups."""
    pks = {pk for group in page for pk in members[group["key"]]}
    images = thumbnails(pks)
    if parameters is None:
        parameters = info_parameters(pks)
    orders = last_orders(pks)
    if categories is None:
        categories = dict(PartCategory.objects.filter(
            pk__in={index.parts[group["key"]]["category_id"] for group in page},
        ).values_list("pk", "name"))
    for group in page:
        group_members = members[group["key"]]
        group["head"]["thumbnail"] = group_thumbnail(group_members, images)
        group["filament"] = filament_info(group["key"], group_members, index, parameters, categories)
        for row in group["parts"]:
            row["last_order"] = orders.get(row["pk"])
        dated = [(orders[pk]["date"] or "", orders[pk]["order"], pk) for pk in group_members if pk in orders]
        if dated:
            pk = max(dated)[2]
            group["last_order"] = dict(orders[pk], part=pk, part_name=index.parts[pk]["name"])
        else:
            group["last_order"] = None


def spectrum_entry(group, info, head_unit):
    """Compact colour-spectrum entry for one filtered filament group."""
    primary = group["buckets"][0] if group["buckets"] else None
    sealed = Decimal(primary["sealed"]["quantity"]) if primary else zero()
    sealed_spool = Decimal(primary["sealed"]["spool"]) if primary else zero()
    sealed_refill = Decimal(primary["sealed"]["refill"]) if primary else zero()
    opened_rem = Decimal(primary["opened"]["remaining"]) if primary else zero()
    opened_nom = Decimal(primary["opened"]["quantity"]) if primary else zero()
    opened_spool = Decimal(primary["opened"]["spool"]) if primary else zero()
    opened_refill = Decimal(primary["opened"]["refill"]) if primary else zero()
    unlocated = Decimal(primary["unlocated"]["quantity"]) if primary else zero()
    review = Decimal(primary["exceptions"]["quantity"]) if primary else zero()
    on_order = Decimal(primary["on_order"]) if primary else zero()
    return {
        "key": group["key"],
        "name": group["head"]["name"],
        "title": info.get("title") or group["head"]["name"],
        "type": info.get("type") or "",
        "brand": info.get("brand") or "",
        "colour": info.get("colour") or "",
        "hex": info.get("hex") or "",
        "unit": primary["unit"] if primary else unit_key(head_unit),
        "sealed": num(sealed),
        "sealed_spool": num(sealed_spool),
        "sealed_refill": num(sealed_refill),
        "opened": num(opened_rem),
        "opened_nominal": num(opened_nom),
        "opened_spool": num(opened_spool),
        "opened_refill": num(opened_refill),
        "unlocated": num(unlocated),
        "review": num(review),
        "on_order": num(on_order),
        "open_reels": len(group["open_reels"]),
        "unidentified_entries": group["unidentified_entries"],
        "reorder": group["reorder"],
        "needs_review": group["needs_review"],
        "has_stock": bool(sealed > 0 or opened_nom > 0 or unlocated > 0 or review > 0),
    }


def sort_groups(groups, ordering):
    def tie(group):
        return (group["_sort"]["name"], group["key"])

    descending = ordering.startswith("-")
    field = ordering.lstrip("-")
    if field == "urgency":
        def key(group):
            cover = group["_sort"]["cover"]
            return (not group["reorder"], cover is None, cover if cover is not None else 0, tie(group))
        return sorted(groups, key=key)
    if field in ("usage", "burn"):
        def key(group):
            if field == "usage":
                return (-group["_sort"]["usage"], -group["_sort"]["usage_qty"], tie(group))
            burn = group["_sort"]["burn"]
            return (burn is None, -(burn or 0), tie(group))
        return sorted(groups, key=key)
    fields = {"name": "name", "IPN": "IPN", "in_stock": "stock", "creation_date": "created"}
    groups = sorted(groups, key=tie)
    return sorted(groups, key=lambda group: group["_sort"][fields[field]], reverse=descending)


def summary(request, scope, params, panel_category, include_on_order):
    ordering = params.get("ordering") or "urgency"
    if ordering not in ORDERINGS:
        raise ValidationError({"ordering": "Choose a supported sort order."})
    try:
        limit = min(max(int(params.get("limit", 25)), 1), MAX_PAGE)
        offset = max(int(params.get("offset", 0)), 0)
    except ValueError:
        raise ValidationError({"limit": "Use numeric paging values."})
    focus_head = None
    if params.get("head") not in (None, ""):
        try:
            focus_head = int(params["head"])
        except (TypeError, ValueError):
            raise ValidationError({"head": "Use a numeric ID."})
    include_zero_stock = params.get("include_zero_stock") == "true"
    start, end = date_range(params)
    tracked, covered_days = coverage(start, end)

    index = PartIndex(scope)
    candidates = candidate_part_ids(request, scope, params, panel_category) & index.parts.keys()
    list_heads = sorted({index.head(pk) for pk in candidates})
    if (
        include_zero_stock
        and params.get("has_stock") == "true"
        and params.get(OPENED_FILAMENT_FILTER) != "true"
        and params.get(NEEDS_REVIEW_FILTER) != "true"
    ):
        spec_params = params.copy()
        spec_params.pop("has_stock", None)
        spec_candidates = candidate_part_ids(request, scope, spec_params, panel_category) & index.parts.keys()
        all_heads = sorted(set(list_heads) | {index.head(pk) for pk in spec_candidates})
    else:
        all_heads = list_heads

    members = {head: index.members(head) for head in all_heads}
    snapshot = Snapshot(scope, {pk for group in members.values() for pk in group}, start, end)
    built = {
        head: build_group(head, members[head], index, snapshot, covered_days, scope, include_on_order)
        for head in all_heads
    }
    groups = [built[head] for head in list_heads]
    spectrum_groups = [built[head] for head in all_heads]
    if params.get(NEEDS_REVIEW_FILTER) == "true":
        groups = [group for group in groups if group["needs_review"]]
        spectrum_groups = [group for group in spectrum_groups if group["needs_review"]]

    all_pks = {pk for group in spectrum_groups for pk in members[group["key"]]}
    parameters = info_parameters(all_pks)
    categories = dict(PartCategory.objects.filter(
        pk__in={index.parts[group["key"]]["category_id"] for group in spectrum_groups},
    ).values_list("pk", "name"))
    spectrum = [
        spectrum_entry(
            group,
            filament_info(group["key"], members[group["key"]], index, parameters, categories),
            index.parts[group["key"]]["units"],
        )
        for group in spectrum_groups
    ]

    total_count = len(groups)
    reorder_count = sum(1 for group in groups if group["reorder"])
    review_count = sum(1 for group in groups if group["needs_review"])

    visible = [group for group in groups if group["key"] == focus_head] if focus_head is not None else groups
    visible = sort_groups(visible, ordering)
    page = visible[offset:offset + limit]
    for group in built.values():
        group.pop("_sort", None)
    enrich(page, members, index, parameters=parameters, categories=categories)
    return {
        "count": len(visible),
        "total_count": total_count,
        "selected_head": focus_head,
        "spectrum": spectrum,
        "results": page,
        "range": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": (end - start).days + 1,
            "covered_days": covered_days,
            "tracking_start": tracked.isoformat() if tracked else None,
            "preliminary": covered_days < PRELIMINARY_DAYS,
        },
        "ordering": ordering,
        "include_on_order": include_on_order,
        "cover_threshold": scope.cover_days,
        "low_percent": scope.low_percent,
        "reorder_count": reorder_count,
        "review_count": review_count,
        "printer_health": printers.health(scope.plugin),
    }


# ── Detail payloads ──────────────────────────────────────────────────────────

def stamp(value):
    return value.isoformat() if value else None


def reading_payload(reading):
    if reading is None:
        return None
    return {
        "mode": reading.mode,
        "value": num(reading.entered_value),
        "percent": num(round(reading.fraction * 100, 1)),
        "recorded_at": stamp(reading.recorded_at),
        "recorded_by": reading.recorded_by_name,
        "source": reading.source,
        "observed_at": stamp(reading.observed_at),
        "slot": reading.slot_label,
    }


def retirement_payload(record):
    reversal = getattr(record, "reversal", None) if hasattr(record, "reversal") else None
    return {
        "id": record.pk,
        "code": record.reel.code,
        "rfid_uuid": None,
        "reason": record.reason,
        "reason_label": record.get_reason_display(),
        "note": record.note,
        "quantity": num(record.quantity),
        "unit": record.unit,
        "kind": record.kind,
        "part": {"pk": record.part_pk, "name": record.part_name, "exists": record.part_id is not None},
        "stock_item": record.stock_item_pk,
        "stock_exists": record.stock_item_id is not None,
        "location": record.location_name,
        "retired_at": stamp(record.retired_at),
        "retired_by": record.retired_by_name,
        "source": record.source,
        "counts_as_usage": record.reason == ReelRetirement.Reason.CONSUMED and reversal is None,
        "reversal": {
            "reversed_at": stamp(reversal.reversed_at),
            "reversed_by": reversal.reversed_by_name,
            "reason": reversal.reason,
            "stock_item": reversal.stock_item_pk,
            "replacement": reversal.replacement,
        } if reversal else None,
    }


def _reel_supplier_part(reel, item):
    from company.models import SupplierPart

    if item is not None and getattr(item, "supplier_part_id", None):
        sp = item.supplier_part
        if sp is not None:
            return sp
    part_pk = getattr(reel, "part_pk", None) or (item.part_id if item is not None else None)
    if part_pk:
        return (
            SupplierPart.objects.filter(part_id=part_pk, active=True)
            .order_by("-primary", "pk")
            .first()
        )
    return None


def reel_payload(reel, scope, *, available=None, readings=None, dismissals=None, printer=None, history=False, hex_colour=None):
    item = reel.stock_item
    if printer is None:
        printer = printers.reel_info([reel], scope.plugin)[reel.pk]
    if available is None:
        available = item is not None and StockItem.objects.filter(StockItem.IN_STOCK_FILTER, pk=item.pk).exists()
    if readings is None:
        readings = list(reel.readings.order_by("pk"))
    if dismissals is None:
        dismissals = list(reel.dismissals.order_by("pk"))
    active = reel.status == FilamentReel.Status.ACTIVE
    tags = printer["tags"]
    placement = printer["placement"]
    auto_rem = printer["auto_remaining"]
    sp = _reel_supplier_part(reel, item)
    has_telemetry = bool(
        active
        and printers.auto_enabled(scope.plugin)
        and not auto_rem["reel_excluded"]
        and not auto_rem["part_excluded"]
        and tags
        and (placement is None or placement.get("kind") != "external")
    )
    rfid_state = (
        "linked" if tags else (
            "no_tag" if reel.no_rfid_tag_at else (
                "deferred" if (reel.rfid_deferred_at and reel.sealed) else "missing"
            )
        )
    )
    payload = {
        "code": reel.code,
        "rfid_uuid": tags[0]["identifier"] if tags else None,
        "no_rfid_tag": bool(reel.no_rfid_tag_at) and not tags,
        "no_rfid_tag_at": stamp(reel.no_rfid_tag_at) if reel.no_rfid_tag_at else None,
        "rfid_deferred": bool(reel.rfid_deferred_at) and not tags and not reel.no_rfid_tag_at and reel.sealed,
        "rfid_deferred_at": stamp(reel.rfid_deferred_at) if reel.rfid_deferred_at else None,
        "rfid_state": rfid_state,
        "label_printed": bool(reel.label_printed_at),
        "label_printed_at": stamp(reel.label_printed_at) if reel.label_printed_at else None,
        "supplier_part": {
            "pk": sp.pk,
            "sku": sp.SKU or "",
            "barcode_data": sp.barcode_data or "",
            "has_barcode": bool(sp.barcode_hash or sp.barcode_data),
        } if sp is not None else None,
        "printer": printer,
        "status": reel.status,
        "status_label": reel.get_status_display(),
        "kind": reel.kind,
        "origin": reel.get_origin_display(),
        "part": {"pk": reel.part_pk, "name": reel.part_name, "exists": reel.part_id is not None},
        "unit": reel.unit,
        "unit_bucket": unit_key(reel.unit),
        "registered_quantity": num(reel.registered_quantity),
        "registered_at": stamp(reel.registered_at),
        "registered_by": reel.registered_by_name,
        "sealed": reel.sealed,
        "opened_at": stamp(reel.opened_at) if reel.opened_at else None,
        "location": reel.location_name,
        "stock": {
            "pk": item.pk,
            "part": item.part_id,
            "quantity": num(item.quantity),
            "location": location_name(item.location),
            "location_pk": item.location_id,
            "in_stock": available,
            "allocated": item.is_allocated() if available else False,
        } if item else None,
        "stock_item_pk": reel.stock_item_pk,
        "exceptions": reel_exceptions(reel, item, scope.opened_ids, available) if active else [],
        "reading_mode": reading_mode(reel),
        "hex": hex_colour,
        "remaining_thresholds": scope.remaining_thresholds,
        "latest_reading": reading_payload(readings[-1] if readings else None),
        "alert": alert_state(readings, dismissals, scope.low_percent) if active else "closed",
        "unknown_remaining_alert": unknown_remaining_alert_state(reel, readings) if active else "none",
        "has_telemetry": has_telemetry,
        "shelving": shelving(scope.layout, reel, item, placement, available) if active else None,
    }
    if history:
        source = opened_from(reel) if active else None
        payload["sealed_from"] = (
            {"pk": source.pk, "name": location_name(source)}
            if source and not scope.is_opened(source.pk) and source.pk not in scope.layout.printer_ids
            else None
        )
        if active and not reel.sealed:
            payload["mark_sealed_warning"] = mark_sealed_warning(reel, readings)
        if active:
            suggested_loc = None
            if payload["sealed_from"] is not None:
                suggested_loc = payload["sealed_from"]
            elif item is not None and item.location_id and item.location_id not in scope.layout.printer_ids:
                suggested_loc = {"pk": item.location_id, "name": location_name(item.location)}
            payload["void_info"] = {
                "in_slot": placement is not None,
                "has_live_stock": bool(item is not None and item.quantity > 0),
                "suggested_location": suggested_loc,
                "split_origin": split_origin_info(reel, scope) if item is not None and item.quantity > 0 else None,
            }
        payload["retirements"] = [
            retirement_payload(record)
            for record in reel.retirements.select_related("reel", "reversal").order_by("-retired_at", "-pk")
        ]
        events = reel.events.exclude(action=ReelEvent.Action.REMAINING, source="printer")
        payload["events"] = [
            {
                "action": event.action,
                "label": event.get_action_display(),
                "at": stamp(event.created_at),
                "by": event.user_name,
                "source": event.source,
                "reason": event.reason,
            }
            for event in events.order_by("-created_at", "-pk")[:HISTORY_LIMIT]
        ]
    return payload


def scoped_reels(scope):
    part_ids = Part.objects.filter(category_id__in=scope.category_ids).values("pk")
    return FilamentReel.objects.filter(
        Q(stock_item__part_id__in=part_ids)
        | (Q(stock_item__isnull=True) & (Q(part_pk__in=part_ids) | Q(part__isnull=True)))
    )


def part_lineage(pk):
    chain = []
    category = ""
    while pk and pk not in chain:
        row = Part.objects.filter(pk=pk).values_list("variant_of_id", "category__name").first()
        if row is None:
            break
        chain.append(pk)
        pk, name = row
        category = category or name
    return chain, category or ""


def lineage_thumbnail(pk, *, chain=None):
    """Image of the part, or of the nearest template above it (variants often have no image of their own)."""
    if chain is None:
        chain, _ = part_lineage(pk)
    images = thumbnails(chain) if chain else {}
    return next((images[pk] for pk in chain if pk in images), None)


def reel_filament(chain, category):
    """Prefer the reel's variant parameters, inheriting missing values from its templates."""
    parameters = info_parameters(chain)
    info = {"type": category}
    for pk in chain:
        for key, value in parameters.get(pk, {}).items():
            info.setdefault(key, value)
    return info


def reel_colours(part_ids):
    """Resolve variant colours in batches, including ancestors outside the filament category."""
    ids = set(part_ids) - {None}
    parents = {}
    pending = ids
    while pending:
        rows = dict(Part.objects.filter(pk__in=pending).values_list("pk", "variant_of_id"))
        parents.update(rows)
        pending = set(rows.values()) - parents.keys() - {None}
    parameters = info_parameters(parents)
    colours = {}
    for pk in ids:
        seen = set()
        ancestor = pk
        while ancestor and ancestor not in seen:
            colour = parameters.get(ancestor, {}).get("hex")
            if colour:
                colours[pk] = colour
                break
            seen.add(ancestor)
            ancestor = parents.get(ancestor)
    return colours


def lookup(scope, code):
    canonical = normalize_code(code)
    reel = scoped_reels(scope).select_related("stock_item__part", "stock_item__location").filter(code=canonical).first()
    if reel is None:
        raise NotFound("No filament reel has that ID.")
    payload = reel_payload(reel, scope, history=True)
    chain, category = part_lineage(reel.part_pk)
    payload["thumbnail"] = lineage_thumbnail(reel.part_pk, chain=chain)
    payload["filament"] = reel_filament(chain, category)
    payload["hex"] = payload["filament"].get("hex")
    return payload


def live_remaining(scope, codes):
    """Current estimates and slot observations, without looking up reel history or part descriptors."""
    latest = RemainingReading.objects.filter(reel_id=OuterRef("pk")).order_by("-pk")
    dismissal = LowAlertDismissal.objects.filter(reel_id=OuterRef("pk")).order_by("-pk")
    retirement = ReelRetirement.objects.filter(reel_id=OuterRef("pk"), reversal__isnull=True).order_by("-retired_at", "-pk")
    # The first reading below the dismissed fraction is also lower than the preceding reading.
    fell_after_dismissal = RemainingReading.objects.filter(
        reel_id=OuterRef("pk"), pk__gt=OuterRef("dismissed_reading"), fraction__lt=OuterRef("dismissed_fraction"),
    )
    reels = list(scoped_reels(scope).filter(code__in=codes).annotate(
        latest_reading_id=Subquery(latest.values("pk")[:1]),
        dismissed_reading=Subquery(dismissal.values("reading_id")[:1]),
        dismissed_fraction=Subquery(dismissal.values("fraction")[:1]),
        reopened=Exists(fell_after_dismissal),
        retirement_reason=Subquery(retirement.values("reason")[:1]),
    ))
    readings = RemainingReading.objects.in_bulk({r.latest_reading_id for r in reels if r.latest_reading_id})
    placements = printers.reel_placements([r.pk for r in reels], scope.plugin)
    items = StockItem.objects.select_related("part", "location").in_bulk({r.stock_item_id for r in reels if r.stock_item_id})
    available = set(StockItem.objects.filter(StockItem.IN_STOCK_FILTER, pk__in=items).values_list("pk", flat=True))
    result = {}
    threshold = Decimal(scope.low_percent) / 100
    for reel in reels:
        reading = readings.get(reel.latest_reading_id)
        item = items.get(reel.stock_item_id)
        in_stock = reel.stock_item_id in available
        active = reel.status == FilamentReel.Status.ACTIVE
        result[reel.code] = {
            "status": reel.status,
            "sealed": reel.sealed,
            "location": location_name(item.location) if item else reel.location_name,
            "exceptions": reel_exceptions(reel, item, scope.opened_ids, in_stock) if active else [],
            "remaining_thresholds": scope.remaining_thresholds,
            "latest_reading": reading_payload(reading),
            "low": bool(active and reading and reading.fraction <= threshold and (
                reel.dismissed_reading is None or reel.reopened
            )),
            "consumed": reel.status == FilamentReel.Status.RETIRED and reel.retirement_reason == ReelRetirement.Reason.CONSUMED,
            "placement": placements.get(reel.pk),
            "shelving": shelving(scope.layout, reel, item, placements.get(reel.pk), in_stock) if active else None,
        }
    return result


def snapshot_reel_payload(snapshot, reel):
    return reel_payload(
        reel, snapshot.scope, available=reel.stock_item_id in snapshot.in_stock_ids,
        readings=snapshot.readings[reel.pk], dismissals=snapshot.dismissals[reel.pk],
        printer=snapshot.printer[reel.pk], hex_colour=snapshot.reel_colours.get(reel.part_pk),
    )


def stock_payload(snapshot, item):
    reel = snapshot.reel_by_item.get(item.pk)
    return {
        "pk": item.pk,
        "part": item.part_id,
        "part_name": item.part.full_name,
        "kind": snapshot.kind(item.part_id),
        "unit": item.part.units or "",
        "unit_bucket": unit_key(item.part.units),
        "quantity": num(item.quantity),
        "unallocated": num(item.unallocated_quantity()),
        "serialized": item.serialized,
        "location": location_name(item.location),
        "location_pk": item.location_id,
        "state": snapshot.item_state(item),
        "reel": snapshot_reel_payload(snapshot, reel) if reel else None,
    }


INVENTORY_FILTERS = ("all", "opened", "sealed", "unidentified", "review", "shelving", "retired", "voided")
INVENTORY_SECTIONS = ("review", "unidentified", "opened", "sealed_labelled", "sealed", "retired", "voided")


def inventory_section(state, reel, review):
    """The one status section a stock entry or reel is listed under."""
    if state in ("retired", "voided"):
        return state
    if review:
        return "review"
    if state == "opened":
        return "opened" if reel else "unidentified"
    return "sealed_labelled" if reel else "sealed"


def reel_inventory(scope, params):
    """Current stock and active reel exceptions, grouped by filament type and then by status."""
    status = params.get("status", "all")
    if status not in INVENTORY_FILTERS:
        raise ValidationError({"status": "Choose a supported reel inventory filter."})
    try:
        chosen_type = int(params["type"]) if params.get("type") else None
    except ValueError:
        raise ValidationError({"type": "Choose a filament type."})
    terms = params.get("search", "").casefold().split()
    index = PartIndex(scope)
    snapshot = Snapshot(scope, index.parts.keys())
    parameters = info_parameters(index.parts.keys()) if terms else {}
    item_parts = {item.part_id for item in snapshot.items}
    reel_parts = {reel.stock_item.part_id if reel.stock_item else reel.part_pk for reel in snapshot.reels}
    closed_reels = [
        reel for reel in FilamentReel.objects.filter(
            status__in=(FilamentReel.Status.RETIRED, FilamentReel.Status.VOIDED),
        ).select_related("stock_item__part", "stock_item__location")
        if (reel.stock_item.part_id if reel.stock_item else reel.part_pk) in index.parts
    ]
    closed_parts = {reel.stock_item.part_id if reel.stock_item else reel.part_pk for reel in closed_reels}
    heads = {part: index.head(part) for part in item_parts | reel_parts | closed_parts | parameters.keys()}
    types = dict(PartCategory.objects.filter(pk__in=scope.category_ids).order_by("tree_id", "lft").values_list("pk", "name"))
    group_codes = defaultdict(set)
    for part, info in parameters.items():
        if info.get("code"):
            group_codes[heads[part]].add(info["code"])
    rows = []

    def add(part, item, reel, state, review):
        head = heads[part]
        name = item.part.full_name if item else reel.part_name
        stock_pk = item.pk if item else reel.stock_item_pk
        type_pk = index.parts[head]["category_id"]
        if terms:
            fields = [name, types.get(type_pk), reel.code if reel else "", f"stock #{stock_pk}" if stock_pk else "",
                      location_name(item.location) if item else reel.location_name]
            for pk in {head, part}:
                fields.extend((index.parts[pk]["name"], index.parts[pk]["IPN"]))
            fields.extend(group_codes[head])
            text = " ".join(field for field in fields if field).casefold()
            if not all(term in text for term in terms):
                return
        needs_shelving = False
        if item:
            needs_shelving = (
                shelving(scope.layout, reel, item, snapshot.printer[reel.pk]["placement"], True)["needed"]
                if reel else loose_stock_needs_shelving(scope.layout, item.location_id)
            )
        rows.append({
            "sort": (name.casefold(), stock_pk or 0, reel.code if reel else ""), "type": type_pk, "head": head,
            "part": part, "item": item, "reel": reel, "state": state, "review": review, "shelving": needs_shelving,
            "section": inventory_section(state, reel, review),
        })

    for item in snapshot.items:
        reel = snapshot.reel_by_item.get(item.pk)
        state = "unlocated" if item.location_id is None else "opened" if scope.is_opened(item.location_id) else "sealed"
        review = state == "unlocated" or (
            bool(snapshot.exceptions[reel.pk]) if reel else
            state == "opened" and holds_several(item.part.units, item.quantity)
        )
        add(item.part_id, item, reel, state, review)
    for reel in snapshot.reels:
        if reel.stock_item_id not in snapshot.in_stock_ids:
            part = reel.stock_item.part_id if reel.stock_item else reel.part_pk
            add(part, None, reel, "unavailable", True)
    for reel in closed_reels:
        part = reel.stock_item.part_id if reel.stock_item else reel.part_pk
        add(part, None, reel, reel.status, False)

    def matches(row, key):
        if key == "all":
            return row["state"] not in ("retired", "voided")
        return key == row["state"] or (key == "review" and row["review"]) or (
            key == "shelving" and row["shelving"]) or (
            key == "unidentified" and row["state"] == "opened" and not row["reel"])

    present = defaultdict(int)
    for row in rows:
        if status in ("retired", "voided"):
            if row["state"] == status:
                present[row["type"]] += 1
        elif row["state"] not in ("retired", "voided"):
            present[row["type"]] += 1
    if chosen_type is not None:
        rows = [row for row in rows if row["type"] == chosen_type]
    counts = {key: sum(1 for row in rows if matches(row, key)) for key in INVENTORY_FILTERS}
    rows = sorted((row for row in rows if matches(row, status)), key=lambda row: row["sort"])
    images = thumbnails({pk for row in rows for pk in (row["head"], row["part"])})
    row_heads = {row["head"] for row in rows}
    head_members = {head: index.members(head) for head in row_heads}
    all_member_pks = {pk for group in head_members.values() for pk in group}
    if not terms:
        parameters = info_parameters(all_member_pks)
    head_info = {
        head: filament_info(head, head_members[head], index, parameters, types)
        for head in row_heads
    }
    by_type = defaultdict(lambda: defaultdict(list))
    for row in rows:
        info = head_info.get(row["head"], {})
        by_type[row["type"]][row["section"]].append({
            "head": row["head"], "part": row["part"],
            "thumbnail": images.get(row["part"]) or images.get(row["head"]),
            "title": info.get("title") or "",
            "hex": parameters.get(row["part"], {}).get("hex") or info.get("hex"),
            "missing_params": info.get("missing", []),
            "state": row["state"], "needs_review": row["review"],
            "needs_shelving": row["shelving"],
            "stock": stock_payload(snapshot, row["item"]) if row["item"] else None,
            "unavailable_reel": (
                reel_payload(row["reel"], snapshot.scope, available=False, hex_colour=snapshot.reel_colours.get(row["reel"].part_pk))
                if row["state"] in ("retired", "voided")
                else (snapshot_reel_payload(snapshot, row["reel"]) if not row["item"] else None)
            ),
        })
    return {
        "entries": len(rows),
        "counts": counts,
        **({"shelving": {"shelves": shelves(scope.layout), "parents": shelf_parents(scope.layout)}}
           if status == "shelving" else {}),
        "types": [{"pk": pk, "name": name, "entries": present[pk]} for pk, name in types.items() if present[pk]],
        "groups": [
            {
                "type": {"pk": pk, "name": name},
                "entries": sum(len(entries) for entries in by_type[pk].values()),
                "sections": [
                    {"status": key, "rows": by_type[pk][key]} for key in INVENTORY_SECTIONS if by_type[pk][key]
                ],
            }
            for pk, name in types.items() if pk in by_type
        ],
    }


def group_detail(scope, head):
    index = PartIndex(scope)
    if head not in index.parts or index.head(head) != head:
        raise NotFound("That filament group is not in the filament category.")
    members = index.members(head)
    snapshot = Snapshot(scope, members)
    spools = snapshot.spools
    images = thumbnails(members)
    excluded = printers.excluded_part_ids(members)
    parameters = info_parameters(members)
    head_hex = parameters.get(head, {}).get("hex") or next(
        (parameters.get(pk, {}).get("hex") for pk in members if parameters.get(pk, {}).get("hex")), None,
    )
    parts = [
        {
            "pk": pk,
            "name": index.parts[pk]["name"],
            "IPN": index.parts[pk]["IPN"] or "",
            "kind": "spool" if pk in spools else "refill",
            "unit": index.parts[pk]["units"] or "",
            "unit_bucket": unit_key(index.parts[pk]["units"]),
            "is_template": index.parts[pk]["is_template"],
            "on_order": num(snapshot.on_order.get(pk) or 0),
            "minimum_stock": num(index.parts[pk]["minimum_stock"] or 0),
            "auto_remaining_excluded": pk in excluded,
            "thumbnail": images.get(pk) or group_thumbnail(members, images),
            "hex": parameters.get(pk, {}).get("hex") or head_hex,
        }
        for pk in members
    ]
    stock = [stock_payload(snapshot, item) for item in snapshot.items]
    missing = [
        snapshot_reel_payload(snapshot, reel)
        for reel in snapshot.reels if reel.stock_item_id not in snapshot.in_stock_ids
    ]
    history = ReelRetirement.objects.filter(part_pk__in=members).select_related("reel", "reversal").order_by("-retired_at", "-pk")

    return {
        "head": head,
        "name": index.parts[head]["name"],
        "thumbnail": group_thumbnail(members, images),
        "hex": head_hex,
        "parts": parts,
        "stock": stock,
        "unavailable_reels": missing,
        "retirements": [retirement_payload(record) for record in history[:HISTORY_LIMIT]],
    }


def _normalize_hex(value):
    text = (value or "").strip()
    if not text:
        return ""
    tokens = [token for token in re.split(r"[\s,;/+]+", text) if token]
    stops = []
    for token in tokens:
        match = HEX_RE.match(token)
        if not match or match.group(1).upper() == "00000000":
            raise ValidationError({"hex": "Enter valid HEX colour(s) like #01963A or #7F3696 + #006EC9."})
        raw = match.group(1).upper()
        if len(raw) == 3:
            raw = "".join(ch * 2 for ch in raw)
        elif len(raw) == 8 and raw.endswith("FF"):
            raw = raw[:6]
        norm = f"#{raw}"
        if norm not in stops:
            stops.append(norm)
            if len(stops) >= 8:
                break
    return " + ".join(stops)


def _parameter_template(key):
    aliases = INFO_PARAMETERS[key]
    part_type = ContentType.objects.get_for_model(Part)
    for alias in aliases:
        template = (
            ParameterTemplate.objects.filter(name__iexact=alias, model_type=part_type).first()
            or ParameterTemplate.objects.filter(name__iexact=alias, model_type__isnull=True).first()
            or ParameterTemplate.objects.filter(name__iexact=alias).first()
        )
        if template is not None:
            return template
    template, _ = ParameterTemplate.objects.get_or_create(name=aliases[0], defaults={"model_type": part_type})
    return template


def _infer_parameters(parts_qs, head_part, info, known_brands, colour_hex_catalog):
    suggestions = {}
    member_list = list(parts_qs)
    descriptions = [p.description.strip() for p in member_list if (p.description or "").strip()]
    names = [p.name.strip() for p in member_list if (p.name or "").strip()]
    ipns = [p.IPN.strip() for p in member_list if (p.IPN or "").strip()]
    combined_text = " \n ".join(descriptions + names)
    combined_with_ipn = " \n ".join(descriptions + names + ipns)

    # Brand
    if not info.get("brand"):
        brand = ""
        try:
            from company.models import ManufacturerPart

            mp = (
                ManufacturerPart.objects.filter(part_id__in=[p.pk for p in member_list], manufacturer__isnull=False)
                .select_related("manufacturer")
                .first()
            )
            if mp and mp.manufacturer and (mp.manufacturer.name or "").strip():
                brand = mp.manufacturer.name.strip()
        except Exception:  # noqa: BLE001 - optional metadata lookup
            brand = ""
        if not brand:
            for candidate in sorted(known_brands, key=len, reverse=True):
                if candidate and re.search(rf"(?<![A-Za-z0-9]){re.escape(candidate)}(?![A-Za-z0-9])", combined_text, re.I):
                    brand = candidate
                    break
        if not brand:
            tokens = re.findall(r"[A-Za-z0-9]+", combined_with_ipn.lower())
            for token in tokens:
                if token in BRAND_ALIASES:
                    brand = BRAND_ALIASES[token]
                    break
        if brand:
            suggestions["brand"] = brand

    # Colour
    if not info.get("colour"):
        colour = ""
        catalog_names = [name for name, _ in colour_hex_catalog.values()]
        for candidate in sorted(catalog_names, key=len, reverse=True):
            if re.search(rf"(?<![A-Za-z0-9]){re.escape(candidate)}(?![A-Za-z0-9])", combined_text, re.I):
                colour = candidate
                break
        if not colour:
            for candidate in sorted(COLOUR_HEX_MAP.keys(), key=len, reverse=True):
                if re.search(rf"(?<![A-Za-z0-9]){re.escape(candidate)}(?![A-Za-z0-9])", combined_text, re.I):
                    colour = candidate
                    break
        if not colour and descriptions:
            stripped = descriptions[0]
            active_brand = info.get("brand") or suggestions.get("brand") or ""
            if active_brand:
                stripped = re.sub(rf"(?<![A-Za-z0-9]){re.escape(active_brand)}(?![A-Za-z0-9])", " ", stripped, flags=re.I)
            cat_name = info.get("type") or ""
            for token in re.findall(r"[A-Za-z0-9]+", cat_name):
                if len(token) > 1:
                    stripped = re.sub(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", " ", stripped, flags=re.I)
            words = [
                word for word in re.findall(r"[A-Za-z][A-Za-z'-]*", stripped)
                if word.lower() not in NOISE_WORDS and word.lower() not in BRAND_ALIASES
            ]
            if 1 <= len(words) <= 3:
                colour = " ".join(word.capitalize() for word in words)
        if colour:
            suggestions["colour"] = colour

    # HEX
    if not info.get("hex"):
        target_colour = (info.get("colour") or suggestions.get("colour") or "").strip().lower()
        if target_colour:
            if target_colour in colour_hex_catalog and colour_hex_catalog[target_colour][1]:
                suggestions["hex"] = colour_hex_catalog[target_colour][1]
            else:
                for name, hx in COLOUR_HEX_MAP.items():
                    if name.lower() == target_colour:
                        suggestions["hex"] = hx
                        break

    # Code (5-digit Bambu-style filament code in IPN)
    if not info.get("code"):
        for ipn in ipns:
            match = re.search(r"-(\d{5})(?:-|$)", ipn)
            if match:
                suggestions["code"] = match.group(1)
                break

    return suggestions


def group_parameters(scope, head):
    index = PartIndex(scope)
    if head not in index.parts or index.head(head) != head:
        raise NotFound("That filament group is not in the filament category.")
    members = index.members(head)
    all_params = info_parameters(index.parts.keys())
    categories = dict(PartCategory.objects.filter(pk__in=scope.category_ids).values_list("pk", "name"))
    info = filament_info(head, members, index, all_params, categories)
    images = thumbnails(members)

    brand_set = set(KNOWN_BRANDS)
    colour_counts = defaultdict(Counter)
    colour_labels = {}
    for params in all_params.values():
        brand = (params.get("brand") or "").strip()
        if brand:
            brand_set.add(brand)
        colour = (params.get("colour") or "").strip()
        hx = (params.get("hex") or "").strip()
        if colour:
            key = colour.lower()
            colour_labels.setdefault(key, colour)
            if hx:
                try:
                    norm = _normalize_hex(hx)
                except ValidationError:
                    norm = ""
                if norm:
                    colour_counts[key][norm] += 1
                else:
                    colour_counts.setdefault(key, Counter())
            else:
                colour_counts.setdefault(key, Counter())

    colour_hex_catalog = {
        key: (colour_labels[key], counts.most_common(1)[0][0] if counts else "")
        for key, counts in colour_counts.items()
    }
    merged_colours = {name.lower(): (name, hx) for name, hx in COLOUR_HEX_MAP.items()}
    for key, (label, hx) in colour_hex_catalog.items():
        if hx or key not in merged_colours:
            merged_colours[key] = (label, hx)

    parts_qs = list(Part.objects.filter(pk__in=members).only("pk", "name", "IPN", "description", "category_id"))
    head_part = next((p for p in parts_qs if p.pk == head), None)
    suggestions = _infer_parameters(parts_qs, head_part, info, brand_set, colour_hex_catalog)

    return {
        "head": head,
        "name": index.parts[head]["name"],
        "description": (head_part.description or "") if head_part else "",
        "type": info.get("type", ""),
        "variants": len(members),
        "thumbnail": group_thumbnail(members, images),
        "values": {key: info.get(key, "") for key in ("brand", "colour", "hex", "code")},
        "missing": info["missing"],
        "suggestions": suggestions,
        "known_brands": sorted(brand_set, key=str.casefold),
        "known_colours": [
            {"name": name, "hex": hx}
            for name, hx in sorted(merged_colours.values(), key=lambda pair: pair[0].casefold())
        ],
    }


def save_group_parameters(scope, head, data):
    index = PartIndex(scope)
    if head not in index.parts or index.head(head) != head:
        raise NotFound("That filament group is not in the filament category.")
    part_ct = ContentType.objects.get_for_model(Part)
    for key in ("brand", "colour", "hex", "code"):
        if key not in data:
            continue
        raw = str(data.get(key) or "").strip()
        if len(raw) > 100:
            raise ValidationError({key: "Use at most 100 characters."})
        value = _normalize_hex(raw) if key == "hex" else raw
        template = _parameter_template(key)
        if value:
            Parameter.objects.update_or_create(
                model_type=part_ct, model_id=head, template=template, defaults={"data": value},
            )
        else:
            Parameter.objects.filter(model_type=part_ct, model_id=head, template=template).delete()
    return group_parameters(scope, head)


def variant_retirements(scope, part, offset=0):
    if not Part.objects.filter(pk=part, category__in=scope.category_ids).exists():
        raise NotFound("That variant is not in the filament category.")
    if offset < 0:
        raise ValidationError({"offset": "Use a non-negative offset."})
    records = list(ReelRetirement.objects.filter(
        part_pk=part, reel__status=FilamentReel.Status.RETIRED, reversal__isnull=True,
    ).select_related("reel", "reversal").order_by("-retired_at", "-pk")[offset:offset + RETIRED_PAGE_SIZE + 1])
    return {
        "results": [retirement_payload(record) for record in records[:RETIRED_PAGE_SIZE]],
        "next_offset": offset + RETIRED_PAGE_SIZE if len(records) > RETIRED_PAGE_SIZE else None,
    }


def attention(scope, user=None):
    """Active reels with stock exceptions, and open low-remaining alerts, across the filament scope."""
    index = PartIndex(scope)
    snapshot = Snapshot(scope, index.parts.keys())
    exceptions = []
    low = []
    unknown = []
    payloads = {}

    def payload(reel):
        if reel.pk not in payloads:
            payloads[reel.pk] = reel_payload(
                reel, scope, available=reel.stock_item_id in snapshot.in_stock_ids, readings=snapshot.readings[reel.pk],
                dismissals=snapshot.dismissals[reel.pk], printer=snapshot.printer[reel.pk],
            )
        return payloads[reel.pk]

    to_shelve = 0
    attention_reels = set()
    for reel in snapshot.reels:
        location_status = shelving(scope.layout, reel, reel.stock_item, snapshot.printer[reel.pk]["placement"],
                                   reel.stock_item_id in snapshot.in_stock_ids)
        if location_status["needed"]:
            to_shelve += 1
        if location_status["needed"] or location_status["slot_mismatch"]:
            attention_reels.add(reel.code)
        if snapshot.exceptions[reel.pk]:
            exceptions.append(payload(reel))
            attention_reels.add(reel.code)
        if snapshot.alert(reel) == "open":
            low.append(payload(reel))
            attention_reels.add(reel.code)
        if snapshot.unknown_alert(reel) == "open":
            unknown.append(payload(reel))
            attention_reels.add(reel.code)
    retire = [payload(reel) for reel in printers.retire_suggestions(scope.plugin, snapshot.reels, snapshot.readings)]
    attention_reels.update(reel["code"] for reel in retire)
    unsplit = [
        {
            "pk": item.pk, "part": {"pk": item.part_id, "name": item.part.full_name}, "quantity": num(item.quantity),
            "unit_bucket": unit_key(item.part.units), "location": location_name(item.location),
        }
        for item in snapshot.items
        if item.pk not in snapshot.reel_by_item and scope.is_opened(item.location_id)
        and holds_several(item.part.units, item.quantity)
    ]
    exceptions.sort(key=lambda reel: reel["code"])
    low.sort(key=lambda reel: (Decimal(reel["latest_reading"]["percent"]), reel["code"]))
    unknown.sort(key=lambda reel: reel["code"])
    retire.sort(key=lambda reel: (Decimal(reel["latest_reading"]["percent"]), reel["code"]))
    return {
        "exceptions": exceptions,
        "unsplit": unsplit,
        "low_alerts": low,
        "unknown_remaining": unknown,
        "retire_suggestions": retire,
        "low_percent": scope.low_percent,
        "printer_health": printers.health(scope.plugin),
        "settings_attention": printers.pending_settings_counts(user),
        "to_shelve": to_shelve,
        "reels_needing_attention": len(attention_reels),
    }


def reel_choices(scope):
    """Active reels and stock that can become a reel, grouped by filament with variants together.

    Used to pick the reel for a printer slot: reels are searchable by name, filament code, type and reel ID,
    and stock (sealed, or opened without an ID) is what a newly generated reel ID can come from.
    """
    index = PartIndex(scope)
    items = [
        item for item in StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=index.parts.keys())
        .select_related("part", "location").order_by("part_id", "pk")
        if not item.serialized
    ]
    by_item = {item.pk: item for item in items}
    reels = list(FilamentReel.objects.filter(status=FilamentReel.Status.ACTIVE, stock_item_id__in=by_item).order_by("code"))
    reeled = {reel.stock_item_id for reel in reels}
    info = printers.reel_info(reels, scope.plugin)
    latest = {}
    for reading in RemainingReading.objects.filter(reel_id__in=[reel.pk for reel in reels]).order_by("pk"):
        latest[reading.reel_id] = reading
    spools = spool_part_ids(index.parts.keys())

    variants = defaultdict(lambda: {"reels": [], "stock": []})
    for reel in reels:
        item = by_item[reel.stock_item_id]
        placement = info[reel.pk]["placement"]
        reading = latest.get(reel.pk)
        variants[item.part_id]["reels"].append({
            "code": reel.code,
            "sealed": reel.sealed,
            "location": location_name(item.location),
            "quantity": num(item.quantity),
            "remaining": num(round(reading.fraction * 100, 1)) if reading else None,
            "tagged": bool(info[reel.pk]["tags"]),
            "placement": {"slot": placement["slot"], "label": placement["label"], "source": placement["source"]} if placement else None,
        })
    for item in items:
        if item.pk in reeled or item.location_id is None:
            continue
        variants[item.part_id]["stock"].append({
            "pk": item.pk,
            "part": item.part_id,
            "part_name": item.part.full_name,
            "kind": "spool" if item.part_id in spools else "refill",
            "state": "opened" if scope.is_opened(item.location_id) else "sealed",
            "quantity": num(item.quantity),
            "unallocated": num(item.unallocated_quantity()),
            "unit_bucket": unit_key(item.part.units),
            "location": location_name(item.location),
            "location_pk": item.location_id,
        })

    heads = defaultdict(list)
    for pk in variants:
        heads[index.head(pk)].append(pk)
    members = {head: index.members(head) for head in heads}
    pks = {pk for group in members.values() for pk in group}
    images = thumbnails(pks)
    parameters = info_parameters(pks)
    categories = dict(PartCategory.objects.filter(
        pk__in={index.parts[head]["category_id"] for head in heads},
    ).values_list("pk", "name"))
    groups = []
    for head, used in heads.items():
        rows = [
            {
                "pk": pk,
                "name": index.parts[pk]["name"],
                "IPN": index.parts[pk]["IPN"] or "",
                "kind": "spool" if pk in spools else "refill",
                "unit_bucket": unit_key(index.parts[pk]["units"]),
                **variants[pk],
            }
            for pk in used
        ]
        rows.sort(key=lambda row: (row["kind"] != "spool", row["name"].lower(), row["pk"]))
        groups.append({
            "head": head,
            "name": index.parts[head]["name"],
            "IPN": index.parts[head]["IPN"] or "",
            "thumbnail": group_thumbnail(members[head], images),
            "filament": filament_info(head, members[head], index, parameters, categories),
            "variants": rows,
        })
    groups.sort(key=lambda group: (group["name"].lower(), group["head"]))
    return {"groups": groups}


def sealed_locations(scope):
    """Where sealed packages can be stored: every stock-holding location outside the opened tree."""
    locations = StockLocation.objects.filter(structural=False).exclude(pk__in=scope.opened_ids).order_by("pathstring")
    return [{"pk": location.pk, "name": location_name(location)} for location in locations]


def opened_locations(scope):
    locations = StockLocation.objects.filter(pk__in=scope.opened_ids, structural=False).order_by("pathstring")
    return [{"pk": location.pk, "name": location_name(location)} for location in locations]
