"""Inventory walk-through, stock counting, location moves (with boundary guard), barcode resolution,
and unlinked-RFID reel queries shared by the Filament Dashboard and Pi Reader APIs.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from decimal import Decimal

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from part.models import Part
from stock.models import StockItem, StockLocation

from . import dashboard, locations, reels
from .models import FilamentReel, ReelEvent, ReelTag
from .scope import info_parameters, unit_key
from .stock_hooks import plugin_operation

LOC_PREFIX_RE = re.compile(r"^(?:LOC:|SL)(\d+)$", re.IGNORECASE)
STK_PREFIX_RE = re.compile(r"^(?:STK:|SI)(\d+)$", re.IGNORECASE)
REEL_PREFIX_RE = re.compile(r"^REEL:([A-HJ-NP-Z2-9]{4})$", re.IGNORECASE)


class BoundaryCrossingConflict(reels.ReelConflict):
    """Structured 409 conflict when a move crosses the sealed <-> opened boundary."""

    def __init__(self, detail: str, crossing: str):
        super().__init__(detail={"detail": detail, "code": "boundary_crossing", "crossing": crossing})


def _stamp_date(value):
    return value.isoformat() if value else None


def _location_tree_ids(loc_pk: int, include_children: bool) -> set[int]:
    loc = StockLocation.objects.filter(pk=loc_pk).first()
    if loc is None:
        return set()
    if not include_children:
        return {loc.pk}
    return set(loc.getUniqueChildren().values_list("pk", flat=True))


def _active_tag_map(reel_ids) -> dict[int, dict]:
    if not reel_ids:
        return {}
    out = {}
    for tag in ReelTag.objects.filter(reel_id__in=list(reel_ids), active=True).order_by("-linked_at", "-pk"):
        if tag.reel_id not in out:
            out[tag.reel_id] = {
                "namespace": tag.namespace,
                "identifier": tag.identifier,
            }
    return out


def _part_meta(part_ids, scope) -> tuple[dict, dict, dict]:
    """Return (index, params, images) for in-scope parts."""
    index = dashboard.PartIndex(scope)
    params = info_parameters(part_ids)
    images = dashboard.thumbnails(part_ids)
    return index, params, images


def inventory_locations(scope) -> dict:
    """Return all filament-relevant locations with live audit/gap rollup counts."""
    index = dashboard.PartIndex(scope)
    part_ids = list(index.parts.keys())
    items = list(
        StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=part_ids)
        .select_related("part", "location")
    )
    active_reels = {
        r.stock_item_id: r
        for r in FilamentReel.objects.filter(
            status=FilamentReel.Status.ACTIVE,
            stock_item_id__in=[i.pk for i in items],
        )
    }
    tag_map = _active_tag_map([r.pk for r in active_reels.values()])
    spools = scope.layout and dashboard.spool_part_ids(part_ids) if part_ids else set()
    del spools

    counts_by_loc = defaultdict(lambda: {
        "total_items": 0,
        "unlabelled_sealed": 0,
        "labelled_sealed": 0,
        "unlabelled_opened": 0,
        "labelled_opened": 0,
        "missing_rfid": 0,
        "needs_review": 0,
        "counted": 0,
        "uncounted": 0,
    })

    for item in items:
        loc_pk = item.location_id or 0
        c = counts_by_loc[loc_pk]
        c["total_items"] += 1
        reel = active_reels.get(item.pk)
        is_opened = item.location_id is not None and scope.is_opened(item.location_id)
        if item.stocktake_date:
            c["counted"] += 1
        else:
            c["uncounted"] += 1
        if reel is None:
            if is_opened:
                c["unlabelled_opened"] += 1
                if reels.holds_several(item.part.units, item.quantity):
                    c["needs_review"] += 1
            else:
                c["unlabelled_sealed"] += 1
        else:
            if reel.sealed:
                c["labelled_sealed"] += 1
            else:
                c["labelled_opened"] += 1
            if reel.pk not in tag_map:
                c["missing_rfid"] += 1
            if reels.reel_exceptions(reel, item, scope.opened_ids, True):
                c["needs_review"] += 1
        if item.location_id is None:
            c["needs_review"] += 1

    loc_pks = {pk for pk in counts_by_loc.keys() if pk}
    loc_pks.update(scope.opened_ids)
    locs = list(
        StockLocation.objects.filter(pk__in=loc_pks, structural=False)
        .order_by("pathstring", "name")
    )
    rows = []
    for loc in locs:
        c = counts_by_loc[loc.pk]
        rows.append({
            "pk": loc.pk,
            "name": reels.location_name(loc),
            "short_name": loc.name,
            "is_opened": scope.is_opened(loc.pk),
            "is_printer": loc.pk in scope.layout.printer_ids,
            **c,
        })
    # Include an unlocated bucket if any stock lacks a location
    if counts_by_loc[0]["total_items"]:
        rows.append({
            "pk": 0,
            "name": "No location",
            "short_name": "No location",
            "is_opened": False,
            "is_printer": False,
            **counts_by_loc[0],
        })

    totals = {
        key: sum(c[key] for c in counts_by_loc.values())
        for key in (
            "total_items", "unlabelled_sealed", "labelled_sealed", "unlabelled_opened",
            "labelled_opened", "missing_rfid", "needs_review", "counted", "uncounted",
        )
    }
    return {"locations": rows, "totals": totals}


GAP_FILTERS = ("all", "unlabelled", "no_rfid", "uncounted", "review", "sealed", "opened")


def inventory_items(scope, params) -> dict:
    """Return filterable inventory walk-through rows (unlabelled stock + active reels) with progress."""
    gap = str(params.get("gap") or "all").strip().lower()
    if gap not in GAP_FILTERS:
        raise ValidationError({"gap": "Choose a supported inventory filter."})

    raw_loc = params.get("location")
    include_children = str(params.get("include_children", "true")).lower() not in ("false", "0", "no")
    loc_filter = None
    selected_location = None
    if raw_loc not in (None, "", "all"):
        try:
            loc_pk = int(raw_loc)
        except (TypeError, ValueError):
            raise ValidationError({"location": "Use a numeric location ID."})
        if loc_pk == 0:
            loc_filter = {None}
            selected_location = {"pk": 0, "name": "No location", "is_opened": False}
        else:
            loc_obj = StockLocation.objects.filter(pk=loc_pk).first()
            if loc_obj is None:
                raise NotFound("That stock location does not exist.")
            loc_filter = _location_tree_ids(loc_pk, include_children)
            selected_location = {
                "pk": loc_obj.pk,
                "name": reels.location_name(loc_obj),
                "is_opened": scope.is_opened(loc_obj.pk),
            }

    raw_head = params.get("head")
    raw_part = params.get("part")
    terms = str(params.get("search") or "").casefold().split()

    index = dashboard.PartIndex(scope)
    part_ids = list(index.parts.keys())
    head_filter = None
    if raw_head not in (None, ""):
        try:
            head_filter = int(raw_head)
        except (TypeError, ValueError):
            raise ValidationError({"head": "Use a numeric filament head ID."})
    part_filter = None
    if raw_part not in (None, ""):
        try:
            part_filter = int(raw_part)
        except (TypeError, ValueError):
            raise ValidationError({"part": "Use a numeric part ID."})

    qs = StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=part_ids).select_related("part", "location")
    if loc_filter is not None:
        if None in loc_filter:
            qs = qs.filter(location_id__isnull=True)
        else:
            qs = qs.filter(location_id__in=loc_filter)
    items = list(qs)
    if head_filter is not None:
        allowed_parts = set(index.members(head_filter))
        items = [i for i in items if i.part_id in allowed_parts]
    if part_filter is not None:
        items = [i for i in items if i.part_id == part_filter]

    item_pks = [i.pk for i in items]
    active_reels = {
        r.stock_item_id: r
        for r in FilamentReel.objects.filter(status=FilamentReel.Status.ACTIVE, stock_item_id__in=item_pks)
    }
    tag_map = _active_tag_map([r.pk for r in active_reels.values()])
    rel_parts = {i.part_id for i in items}
    heads = {pk: index.head(pk) for pk in rel_parts}
    all_lookup_parts = rel_parts | set(heads.values())
    params_map = info_parameters(all_lookup_parts)
    images = dashboard.thumbnails(all_lookup_parts)
    spools = dashboard.spool_part_ids(rel_parts) if rel_parts else set()

    all_rows = []
    for item in items:
        reel = active_reels.get(item.pk)
        head = heads[item.part_id]
        p_info = params_map.get(item.part_id) or {}
        h_info = params_map.get(head) or {}
        brand = p_info.get("brand") or h_info.get("brand") or ""
        colour = p_info.get("colour") or h_info.get("colour") or ""
        hex_col = p_info.get("hex") or h_info.get("hex") or ""
        fil_code = p_info.get("code") or h_info.get("code") or ""
        title = item.part.full_name
        loc_name = reels.location_name(item.location)
        if terms:
            hay = " ".join(filter(None, [
                title, brand, colour, fil_code, loc_name,
                reel.code if reel else "",
                f"#{item.pk}", f"stock #{item.pk}",
                "spool" if item.part_id in spools else "refill",
            ])).casefold()
            if not all(t in hay for t in terms):
                continue

        is_opened = item.location_id is not None and scope.is_opened(item.location_id)
        tag = tag_map.get(reel.pk) if reel else None
        excs = reels.reel_exceptions(reel, item, scope.opened_ids, True) if reel else []
        needs_review = bool(excs) or (item.location_id is None) or (
            reel is None and is_opened and reels.holds_several(item.part.units, item.quantity)
        )
        counted = item.stocktake_date is not None
        row = {
            "row_key": f"reel:{reel.code}" if reel else f"stock:{item.pk}",
            "stock_pk": item.pk,
            "part_pk": item.part_id,
            "part_name": item.part.full_name,
            "head": head,
            "title": title,
            "brand": brand,
            "colour": colour,
            "hex": hex_col,
            "code_param": fil_code,
            "kind": "spool" if item.part_id in spools else "refill",
            "unit": item.part.units or "",
            "unit_bucket": unit_key(item.part.units),
            "quantity": reels.num(item.quantity),
            "unallocated": reels.num(item.unallocated_quantity()),
            "serialized": bool(item.serialized),
            "location_pk": item.location_id,
            "location": loc_name or "No location",
            "state": "unlocated" if item.location_id is None else ("opened" if is_opened else "sealed"),
            "sealed": bool(reel.sealed) if reel else (not is_opened),
            "reel_code": reel.code if reel else None,
            "reel_status": reel.status if reel else None,
            "has_rfid": tag is not None,
            "rfid_uuid": tag["identifier"] if tag else None,
            "rfid_namespace": tag["namespace"] if tag else None,
            "counted": counted,
            "stocktake_date": _stamp_date(item.stocktake_date),
            "needs_review": needs_review,
            "exceptions": excs,
            "thumbnail_part_pk": item.part_id if item.part_id in images else (head if head in images else None),
            "thumbnail": images.get(item.part_id) or images.get(head),
            "is_printer_location": item.location_id in scope.layout.printer_ids if item.location_id else False,
        }
        all_rows.append(row)

    def _matches(row, key):
        if key == "all":
            return True
        if key == "unlabelled":
            return row["reel_code"] is None
        if key == "no_rfid":
            return row["reel_code"] is not None and not row["has_rfid"]
        if key == "uncounted":
            return not row["counted"]
        if key == "review":
            return row["needs_review"]
        if key == "sealed":
            return row["sealed"]
        if key == "opened":
            return not row["sealed"] and row["state"] != "unlocated"
        return True

    progress = {
        "total": len(all_rows),
        "counted": sum(1 for r in all_rows if r["counted"]),
        "labelled": sum(1 for r in all_rows if r["reel_code"] is not None),
        "rfid_linked": sum(1 for r in all_rows if r["has_rfid"]),
        "unlabelled": sum(1 for r in all_rows if r["reel_code"] is None),
        "needs_review": sum(1 for r in all_rows if r["needs_review"]),
    }
    counts = {key: sum(1 for r in all_rows if _matches(r, key)) for key in GAP_FILTERS}
    filtered = [r for r in all_rows if _matches(r, gap)]
    filtered.sort(key=lambda r: (
        r["location"].casefold(),
        r["part_name"].casefold(),
        0 if r["reel_code"] is None else 1,
        r["reel_code"] or "",
        r["stock_pk"],
    ))
    return {
        "location": selected_location,
        "gap": gap,
        "progress": progress,
        "counts": counts,
        "items": filtered[:250],
        "truncated": len(filtered) > 250,
    }


@transaction.atomic
def count_stock(
    scope,
    user,
    *,
    stock_item=None,
    reel_code=None,
    counted_quantity,
    expected_quantity,
    resolution=None,
    split_keep=None,
    remaining=None,
    retire_reason="consumed",
    note="",
    source="dashboard",
) -> dict:
    """Record a physical stock count via native InvenTree stocktake (with reel mismatch handling)."""
    counted = reels.parse_decimal(counted_quantity, "counted_quantity")
    if counted < 0:
        raise ValidationError({"counted_quantity": "Count cannot be negative."})
    note_clean = str(note or "").strip()[:240]

    if reel_code not in (None, ""):
        reel = reels.lock_reel(reel_code)
        if reel.status != FilamentReel.Status.ACTIVE:
            raise reels.ReelConflict(f"Reel {reel.code} is {reel.get_status_display().lower()}.")
        item = reels.lock_item(reel.stock_item_id)
        if item is None:
            raise NotFound(f"Stock item for reel {reel.code} no longer exists.")
        reels._check_expected(item, expected_quantity)

        if counted == item.quantity:
            with plugin_operation():
                item.stocktake(item.quantity, user, notes=note_clean or f"Verified reel {reel.code}")
                today = timezone.localdate()
                if item.pk and item.stocktake_date != today:
                    item.stocktake_date = today
                    item.stocktake_user = user
                    item.save(update_fields=["stocktake_date", "stocktake_user"])
            item.refresh_from_db()
            return {
                "ok": True,
                "needs_resolution": False,
                "reel_code": reel.code,
                "stock_pk": item.pk,
                "quantity": reels.num(item.quantity),
                "stocktake_date": _stamp_date(item.stocktake_date),
                "message": f"Verified {reel.code} at {reels.num(item.quantity)}.",
            }

        # Mismatch on an active reel: return explicit options unless user picked a resolution
        if not resolution:
            opts = ["accept_quantity"]
            if counted > 0 and (not reels.counted(item.part.units) or counted > 1):
                opts.append("split")
            if counted == 0:
                opts = ["retire"]
            return {
                "ok": False,
                "needs_resolution": True,
                "reel_code": reel.code,
                "stock_pk": item.pk,
                "live_quantity": reels.num(item.quantity),
                "counted_quantity": reels.num(counted),
                "unit": item.part.units or "",
                "options": opts,
            }

        if resolution == "retire":
            if counted != 0:
                raise ValidationError({"resolution": "Retire resolution is only for a count of 0."})
            reels.retire_reel(
                scope, user,
                code=reel.code,
                reason=retire_reason if retire_reason in ("consumed", "damaged", "other") else "consumed",
                expected_quantity=item.quantity,
                expected_location=item.location_id,
                note=note_clean or "Retired during inventory count (0 on hand)",
                source=source,
            )
            return {"ok": True, "needs_resolution": False, "reel_code": reel.code, "retired": True, "message": f"Retired {reel.code}."}

        if resolution == "accept_quantity":
            with plugin_operation():
                item.stocktake(counted, user, notes=note_clean or f"Recounted reel {reel.code}")
            updated = reels.accept_quantity(
                scope, user,
                code=reel.code,
                expected_quantity=counted,
                reason=note_clean or f"Accepted inventory count ({reels.num(item.quantity)} → {reels.num(counted)})",
                source=source,
            )
            item.refresh_from_db()
            return {
                "ok": True,
                "needs_resolution": False,
                "reel_code": updated.code,
                "stock_pk": item.pk,
                "quantity": reels.num(item.quantity),
                "stocktake_date": _stamp_date(item.stocktake_date),
                "message": f"Updated {updated.code} to {reels.num(counted)}.",
            }

        if resolution == "split":
            with plugin_operation():
                item.stocktake(counted, user, notes=note_clean or f"Recounted before split on {reel.code}")
            keep = split_keep if split_keep not in (None, "") else (1 if reels.counted(item.part.units) else min(counted, Decimal(1)))
            updated, extra = reels.split_reel(
                scope, user,
                code=reel.code,
                expected_quantity=counted,
                quantity=keep,
                remaining=remaining if remaining not in (None, "") else (100 if reels.reading_mode(reel) == "percent" else keep),
                source=source,
            )
            return {
                "ok": True,
                "needs_resolution": False,
                "reel_code": updated.code,
                "split_stock": {"pk": extra.pk, "quantity": reels.num(extra.quantity)},
                "message": f"Split {updated.code}; extra stock moved to #{extra.pk}.",
            }

        raise ValidationError({"resolution": f"Unknown resolution '{resolution}'."})

    # Unlabelled stock item
    if stock_item in (None, ""):
        raise ValidationError({"stock_item": "Provide stock_item or reel_code."})
    item = reels.lock_item(int(stock_item))
    if item is None:
        raise NotFound("That stock item no longer exists.")
    if not scope.part_in_scope(item.part):
        raise ValidationError({"stock_item": "That stock item is not in the filament category."})
    existing_reel = FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).first()
    if existing_reel is not None:
        return count_stock(
            scope, user, reel_code=existing_reel.code,
            counted_quantity=counted_quantity, expected_quantity=expected_quantity,
            resolution=resolution, split_keep=split_keep, remaining=remaining,
            retire_reason=retire_reason, note=note_clean, source=source,
        )
    reels._check_expected(item, expected_quantity)
    before_qty = item.quantity
    with plugin_operation():
        item.stocktake(counted, user, notes=note_clean or "Inventory walk-through count")
        if item.pk and StockItem.objects.filter(pk=item.pk).exists():
            item.refresh_from_db()
            today = timezone.localdate()
            if item.stocktake_date != today:
                item.stocktake_date = today
                item.stocktake_user = user
                item.save(update_fields=["stocktake_date", "stocktake_user"])
    if StockItem.objects.filter(pk=item.pk).exists():
        item.refresh_from_db()
    return {
        "ok": True,
        "needs_resolution": False,
        "stock_pk": item.pk,
        "before_quantity": reels.num(before_qty),
        "quantity": reels.num(item.quantity),
        "stocktake_date": _stamp_date(item.stocktake_date),
        "message": f"Stock #{item.pk} counted at {reels.num(item.quantity)}.",
    }


@transaction.atomic
def move_inventory(scope, user, *, reel_codes=(), stock_items=(), location, transition=None, reason="", source="dashboard") -> dict:
    """Move filament reels and/or unlabelled stock items with sealed <-> opened boundary guard."""
    if not reel_codes and not stock_items:
        raise ValidationError({"detail": "Select at least one reel or stock item to move."})
    if len(reel_codes) + len(stock_items) > 200:
        raise ValidationError({"detail": "Move at most 200 items at once."})
    destination = StockLocation.objects.filter(pk=int(location)).first()
    if destination is None or destination.structural:
        raise ValidationError({"location": "Choose a valid non-structural destination location."})
    if destination.pk in scope.layout.printer_ids:
        raise ValidationError({"location": "Cannot move stock directly into a printer slot location. Assign it to a slot instead."})

    dest_is_opened = scope.is_opened(destination.pk)
    clean_transition = str(transition or "").strip().lower()
    if clean_transition not in ("", "open", "mark_sealed"):
        raise ValidationError({"transition": "Choose 'open', 'mark_sealed', or omit."})

    locked_reels = []
    for code in reel_codes:
        r = reels.lock_reel(code)
        if r.status != FilamentReel.Status.ACTIVE:
            raise reels.ReelConflict(f"Reel {r.code} is {r.get_status_display().lower()} and cannot be moved.")
        item = reels.lock_item(r.stock_item_id)
        if item is None or not reels.in_stock(item):
            raise reels.ReelConflict(f"Reel {r.code} has no available stock in InvenTree.")
        if r.sealed and dest_is_opened and clean_transition != "open":
            raise BoundaryCrossingConflict(
                f"Reel {r.code} is sealed. Moving it into {reels.location_name(destination)} will open it. "
                "Confirm opening, or choose a sealed storage location.",
                crossing="seal_to_open",
            )
        if (not r.sealed) and (not dest_is_opened) and clean_transition != "mark_sealed":
            raise BoundaryCrossingConflict(
                f"Reel {r.code} is opened. Moving it to {reels.location_name(destination)} will mark it as still sealed. "
                "Confirm marking sealed, or choose an opened shelf.",
                crossing="open_to_seal",
            )
        locked_reels.append((r, item))

    locked_items = []
    for pk in stock_items:
        item = reels.lock_item(int(pk))
        if item is None or not reels.in_stock(item):
            raise NotFound(f"Stock item #{pk} is not available in stock.")
        if not scope.part_in_scope(item.part):
            raise ValidationError({"stock_items": f"Stock item #{pk} is not in the filament category."})
        if FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).exists():
            raise ValidationError({"stock_items": f"Stock item #{pk} has a reel ID; move it by reel code."})
        is_opened = item.location_id is not None and scope.is_opened(item.location_id)
        if (not is_opened) and dest_is_opened and clean_transition != "open":
            raise BoundaryCrossingConflict(
                f"Stock #{item.pk} is in sealed storage. Moving it into {reels.location_name(destination)} crosses into opened filament. "
                "Confirm the move, or choose a sealed storage location.",
                crossing="seal_to_open",
            )
        if is_opened and (not dest_is_opened) and clean_transition != "mark_sealed":
            raise BoundaryCrossingConflict(
                f"Stock #{item.pk} is in opened filament. Moving it to {reels.location_name(destination)} crosses back into sealed storage. "
                "Confirm the move, or choose an opened shelf.",
                crossing="open_to_seal",
            )
        locked_items.append(item)

    dest_name = reels.location_name(destination)
    note = str(reason or "").strip() or f"Moved to {dest_name}"
    moved, unchanged = [], []

    for r, item in locked_reels:
        if item.location_id == destination.pk and (r.sealed != dest_is_opened):
            unchanged.append(r.code)
            continue
        if r.sealed and dest_is_opened:
            reels.open_sealed_reel(scope, user, code=r.code, location=destination.pk, source=source)
        elif (not r.sealed) and (not dest_is_opened):
            reels.mark_sealed(scope, user, code=r.code, location=destination.pk, reason=note, source=source)
        else:
            if r.sealed:
                with plugin_operation():
                    if not item.move(destination, note[:250], user):
                        raise reels.ReelConflict(f"InvenTree could not move {r.code}.")
                before = {"location": r.location_pk, "location_name": r.location_name}
                r.location_pk = destination.pk
                r.location_name = dest_name
                r.save(update_fields=["location_pk", "location_name"])
                reels.record_event(
                    r, ReelEvent.Action.MOVED, user, source=source, reason=note,
                    before=before, after={"location": destination.pk, "location_name": dest_name},
                )
            else:
                locations.move_reel(scope.layout, r, destination, user=user, source=source, reason=note)
        moved.append(r.code)

    for item in locked_items:
        if item.location_id == destination.pk:
            unchanged.append(f"#{item.pk}")
            continue
        with plugin_operation():
            if not item.move(destination, note[:250], user):
                raise reels.ReelConflict(f"InvenTree could not move stock item #{item.pk}.")
        moved.append(f"#{item.pk}")

    return {
        "moved": moved,
        "unchanged": unchanged,
        "location": {"pk": destination.pk, "name": dest_name, "is_opened": dest_is_opened},
    }


def resolve_barcode(scope, raw_code: str) -> dict:
    """Resolve a scanned Reel ID, InvenTree location barcode, stock item barcode, or part barcode."""
    raw = str(raw_code or "").strip()
    if not raw:
        raise ValidationError({"barcode": "Scan or enter a barcode value."})

    # 1. Reel code (REEL:XXXX or bare XXXX)
    m_reel = REEL_PREFIX_RE.match(raw)
    cand_code = m_reel.group(1).upper() if m_reel else reels.normalize_code(raw)
    if cand_code:
        reel = FilamentReel.objects.select_related("stock_item__location").filter(code=cand_code).first()
        if reel is not None:
            return {
                "kind": "reel",
                "code": reel.code,
                "reel": dashboard.reel_payload(reel, scope),
            }

    # 2. JSON barcode (InvenTree native format)
    parsed_json = None
    if raw.startswith("{") and raw.endswith("}"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                parsed_json = obj
        except json.JSONDecodeError:
            parsed_json = None

    if parsed_json:
        if "stocklocation" in parsed_json:
            loc = StockLocation.objects.filter(pk=int(parsed_json["stocklocation"])).first()
            if loc:
                return {
                    "kind": "location",
                    "location": {"pk": loc.pk, "name": reels.location_name(loc), "is_opened": scope.is_opened(loc.pk)},
                }
        if "stockitem" in parsed_json:
            item = StockItem.objects.select_related("part", "location").filter(pk=int(parsed_json["stockitem"])).first()
            if item:
                reel = FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).first()
                if reel:
                    return {"kind": "reel", "code": reel.code, "reel": dashboard.reel_payload(reel, scope)}
                return {
                    "kind": "stock_item",
                    "stock": {
                        "pk": item.pk, "part_pk": item.part_id, "part_name": item.part.full_name,
                        "location_pk": item.location_id, "location": reels.location_name(item.location),
                        "quantity": reels.num(item.quantity),
                    },
                }
        if "part" in parsed_json:
            part = Part.objects.filter(pk=int(parsed_json["part"])).first()
            if part and scope.part_in_scope(part):
                index = dashboard.PartIndex(scope)
                return {"kind": "part", "part_pk": part.pk, "head": index.head(part.pk), "part_name": part.full_name}

    # 3. Prefix shortcuts (LOC:123 / SL123, STK:456 / SI456)
    m_loc = LOC_PREFIX_RE.match(raw)
    if m_loc:
        loc = StockLocation.objects.filter(pk=int(m_loc.group(1))).first()
        if loc:
            return {
                "kind": "location",
                "location": {"pk": loc.pk, "name": reels.location_name(loc), "is_opened": scope.is_opened(loc.pk)},
            }
    m_stk = STK_PREFIX_RE.match(raw)
    if m_stk:
        item = StockItem.objects.select_related("part", "location").filter(pk=int(m_stk.group(1))).first()
        if item:
            reel = FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).first()
            if reel:
                return {"kind": "reel", "code": reel.code, "reel": dashboard.reel_payload(reel, scope)}
            return {
                "kind": "stock_item",
                "stock": {
                    "pk": item.pk, "part_pk": item.part_id, "part_name": item.part.full_name,
                    "location_pk": item.location_id, "location": reels.location_name(item.location),
                    "quantity": reels.num(item.quantity),
                },
            }

    # 4. Native barcode_hash matching
    loc = StockLocation.objects.filter(barcode_hash=raw).first()
    if loc is not None:
        return {
            "kind": "location",
            "location": {"pk": loc.pk, "name": reels.location_name(loc), "is_opened": scope.is_opened(loc.pk)},
        }
    item = StockItem.objects.select_related("part", "location").filter(barcode_hash=raw).first()
    if item is not None:
        reel = FilamentReel.objects.filter(stock_item=item, status=FilamentReel.Status.ACTIVE).first()
        if reel:
            return {"kind": "reel", "code": reel.code, "reel": dashboard.reel_payload(reel, scope)}
        return {
            "kind": "stock_item",
            "stock": {
                "pk": item.pk, "part_pk": item.part_id, "part_name": item.part.full_name,
                "location_pk": item.location_id, "location": reels.location_name(item.location),
                "quantity": reels.num(item.quantity),
            },
        }
    part = Part.objects.filter(barcode_hash=raw).first()
    if part is not None and scope.part_in_scope(part):
        index = dashboard.PartIndex(scope)
        return {"kind": "part", "part_pk": part.pk, "head": index.head(part.pk), "part_name": part.full_name}

    return {"kind": "not_found", "barcode": raw}


def unlinked_rfid_reels(scope, params) -> dict:
    """List active reels with no linked RFID tag (sealed reels first for quick post-batch linking)."""
    sealed_param = str(params.get("sealed") or "").strip().lower()
    kind_param = str(params.get("kind") or "").strip().lower()
    raw_head = params.get("head")
    raw_part = params.get("part")
    terms = str(params.get("search") or "").casefold().split()

    index = dashboard.PartIndex(scope)
    qs = (
        FilamentReel.objects.filter(status=FilamentReel.Status.ACTIVE)
        .select_related("stock_item__part", "stock_item__location")
        .exclude(tags__active=True)
    )
    if sealed_param in ("true", "1", "yes"):
        qs = qs.filter(opened_at__isnull=True)
    elif sealed_param in ("false", "0", "no"):
        qs = qs.filter(opened_at__isnull=False)
    if kind_param in ("spool", "refill"):
        qs = qs.filter(kind=kind_param)
    if raw_part not in (None, ""):
        try:
            qs = qs.filter(part_pk=int(raw_part))
        except (TypeError, ValueError):
            raise ValidationError({"part": "Use a numeric part ID."})

    reels_list = [r for r in qs if r.part_pk in index.parts]
    if raw_head not in (None, ""):
        try:
            head_pk = int(raw_head)
        except (TypeError, ValueError):
            raise ValidationError({"head": "Use a numeric filament head ID."})
        allowed = set(index.members(head_pk))
        reels_list = [r for r in reels_list if r.part_pk in allowed]

    part_ids = {r.part_pk for r in reels_list}
    heads = {pk: index.head(pk) for pk in part_ids}
    all_pks = part_ids | set(heads.values())
    params_map = info_parameters(all_pks)
    images = dashboard.thumbnails(all_pks)

    rows = []
    for r in reels_list:
        head = heads[r.part_pk]
        p_info = params_map.get(r.part_pk) or {}
        h_info = params_map.get(head) or {}
        brand = p_info.get("brand") or h_info.get("brand") or ""
        colour = p_info.get("colour") or h_info.get("colour") or ""
        hex_col = p_info.get("hex") or h_info.get("hex") or ""
        loc_name = reels.location_name(r.stock_item.location) if (r.stock_item and r.stock_item.location) else r.location_name
        if terms:
            hay = " ".join(filter(None, [r.code, r.part_name, brand, colour, r.kind, loc_name])).casefold()
            if not all(t in hay for t in terms):
                continue
        rows.append({
            "code": r.code,
            "kind": r.kind,
            "kind_label": "Spool" if r.kind == "spool" else "Refill",
            "sealed": bool(r.sealed),
            "quantity": reels.num(r.stock_item.quantity if r.stock_item else r.registered_quantity),
            "unit": r.unit,
            "part_pk": r.part_pk,
            "part_name": r.part_name,
            "head": head,
            "title": r.part_name,
            "brand": brand,
            "colour": colour,
            "hex": hex_col,
            "location_pk": r.stock_item.location_id if r.stock_item else r.location_pk,
            "location": loc_name or "No location",
            "stock_pk": r.stock_item_id or r.stock_item_pk,
            "registered_at": r.registered_at.isoformat() if r.registered_at else None,
            "thumbnail_part_pk": r.part_pk if r.part_pk in images else (head if head in images else None),
            "thumbnail": images.get(r.part_pk) or images.get(head),
        })

    rows.sort(key=lambda x: (0 if x["sealed"] else 1, x["registered_at"] or ""), reverse=False)
    # Within sealed/opened groups, newest first so freshly batch-printed reels appear on top
    sealed_rows = sorted([x for x in rows if x["sealed"]], key=lambda x: x["registered_at"] or "", reverse=True)
    opened_rows = sorted([x for x in rows if not x["sealed"]], key=lambda x: x["registered_at"] or "", reverse=True)
    return {"reels": sealed_rows + opened_rows, "count": len(rows)}
