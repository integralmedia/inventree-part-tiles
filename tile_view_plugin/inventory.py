"""Inventory walk-through, stock counting, location moves (with boundary guard), barcode resolution,
unlinked-RFID reel queries, 3D shelf/rack layouts, and Shelf & Geometry Manager services shared by
the Filament Dashboard and Pi Reader APIs.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, InvalidOperation
import json
from pathlib import Path
import re
import tempfile

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from part.models import Part, PartCategory
from stock.models import StockItem, StockLocation

from . import dashboard, locations, printers, reels, shelf_layout
from .models import FilamentReel, LocationLayout, ReelEvent, ReelTag, RemainingReading
from .scope import (
    FilamentScope,
    REFILL_BOX_DIMS_IN,
    SPOOL_BOX_DIMS_IN,
    box_dims_settings,
    info_parameters,
    unit_key,
)
from .stock_hooks import plugin_operation

LOC_PREFIX_RE = re.compile(r"^(?:LOC:|SL)(\d+)$", re.IGNORECASE)
STK_PREFIX_RE = re.compile(r"^(?:STK:|SI)(\d+)$", re.IGNORECASE)
REEL_PREFIX_RE = re.compile(r"^REEL:([A-HJ-NP-Z2-9]{4})$", re.IGNORECASE)

GAP_FILTERS = (
    "all",
    "unlabelled",
    "no_rfid",
    "rfid_deferred",
    "no_rfid_tag",
    "uncounted",
    "review",
    "sealed",
    "opened",
    "needs_shelving",
    "unknown_remaining",
)

ISO_PREVIEW_CACHE_DIR = Path(tempfile.gettempdir()) / "tileview_iso_cache"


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


def _latest_readings_map(reel_ids) -> dict[int, list[RemainingReading]]:
    if not reel_ids:
        return {}
    out: dict[int, list[RemainingReading]] = defaultdict(list)
    for reading in RemainingReading.objects.filter(reel_id__in=list(reel_ids)).order_by("pk"):
        out[reading.reel_id].append(reading)
    return out


def _supplier_parts_map(part_ids) -> dict[int, list[dict]]:
    from company.models import SupplierPart

    if not part_ids:
        return {}
    out: dict[int, list[dict]] = defaultdict(list)
    qs = (
        SupplierPart.objects.filter(part_id__in=list(part_ids), active=True)
        .select_related("supplier")
        .order_by("-primary", "pk")
    )
    for sp in qs:
        out[sp.part_id].append({
            "pk": sp.pk,
            "sku": sp.SKU or "",
            "supplier_name": sp.supplier.name if sp.supplier_id else "",
            "barcode_data": sp.barcode_data or "",
            "has_barcode": bool(sp.barcode_hash or sp.barcode_data),
            "primary": bool(getattr(sp, "primary", False)),
        })
    return out


def _category_names_for_parts(index, part_ids, heads) -> dict[int, str]:
    cat_ids = set()
    for pk in part_ids:
        info = index.parts.get(pk)
        if info and info.get("category_id"):
            cat_ids.add(info["category_id"])
        head = heads.get(pk)
        hinfo = index.parts.get(head) if head else None
        if hinfo and hinfo.get("category_id"):
            cat_ids.add(hinfo["category_id"])
    if not cat_ids:
        return {}
    cats = dict(PartCategory.objects.filter(pk__in=cat_ids).values_list("pk", "name"))
    result = {}
    for pk in part_ids:
        info = index.parts.get(pk) or {}
        head = heads.get(pk)
        hinfo = index.parts.get(head) or {}
        cat_id = info.get("category_id") or hinfo.get("category_id")
        result[pk] = cats.get(cat_id, "") if cat_id else ""
    return result


def _reel_rfid_state(reel, tag) -> str:
    if tag is not None:
        return "linked"
    if reel is None:
        return "missing"
    if reel.no_rfid_tag_at is not None:
        return "no_tag"
    if reel.rfid_deferred_at is not None and reel.sealed:
        return "deferred"
    return "missing"


def _serialize_layout(layout_obj: LocationLayout | None, *, is_opened: bool = False) -> dict:
    if layout_obj is None:
        return {
            "configured": False,
            "layout_type": LocationLayout.LayoutType.RACK if is_opened else LocationLayout.LayoutType.SHELF,
            "width_in": None,
            "depth_in": None,
            "usable_height_in": None,
            "volume_in3": None,
            "rack_column_rows": [],
            "orientation_mode": LocationLayout.OrientationMode.AUTO,
            "notes": "",
            "updated_at": None,
        }
    is_rack = layout_obj.layout_type == LocationLayout.LayoutType.RACK
    configured = (
        all(v is not None for v in (layout_obj.width_in, layout_obj.depth_in, layout_obj.usable_height_in))
        or (is_rack and bool(layout_obj.rack_column_rows))
    )
    return {
        "configured": configured,
        "layout_type": layout_obj.layout_type,
        "width_in": float(layout_obj.width_in) if layout_obj.width_in is not None else None,
        "depth_in": float(layout_obj.depth_in) if layout_obj.depth_in is not None else None,
        "usable_height_in": float(layout_obj.usable_height_in) if layout_obj.usable_height_in is not None else None,
        "volume_in3": layout_obj.volume_in3,
        "rack_column_rows": (
            layout_obj.normalized_rack_column_rows
            if is_rack
            else list(layout_obj.rack_column_rows or [])
        ),
        "orientation_mode": layout_obj.orientation_mode,
        "notes": layout_obj.notes or "",
        "updated_at": _stamp_date(layout_obj.updated_at),
    }


def _build_inventory_rows(scope, items, index, *, terms=None) -> list[dict]:
    """Build enriched inventory walk-through rows in batch (zero N+1 queries)."""
    if not items:
        return []
    item_pks = [i.pk for i in items]
    active_reels = {
        r.stock_item_id: r
        for r in FilamentReel.objects.filter(
            status=FilamentReel.Status.ACTIVE,
            stock_item_id__in=item_pks,
        ).select_related("home_location")
    }
    reel_list = list(active_reels.values())
    reel_ids = [r.pk for r in reel_list]
    tag_map = _active_tag_map(reel_ids)
    readings_map = _latest_readings_map(reel_ids)
    placements_map = printers.reel_placements(reel_ids, scope.plugin) if reel_ids else {}

    rel_parts = {i.part_id for i in items}
    heads = {pk: index.head(pk) for pk in rel_parts}
    all_lookup_parts = rel_parts | set(heads.values())
    params_map = info_parameters(all_lookup_parts)
    images = dashboard.thumbnails(all_lookup_parts)
    spools = dashboard.spool_part_ids(rel_parts) if rel_parts else set()
    cat_names = _category_names_for_parts(index, rel_parts, heads)
    sp_map = _supplier_parts_map(rel_parts)
    printer_ids = scope.layout.printer_ids

    rows = []
    for item in items:
        reel = active_reels.get(item.pk)
        head = heads[item.part_id]
        p_info = params_map.get(item.part_id) or {}
        h_info = params_map.get(head) or {}
        brand = p_info.get("brand") or h_info.get("brand") or ""
        colour = p_info.get("colour") or h_info.get("colour") or ""
        hex_col = p_info.get("hex") or h_info.get("hex") or ""
        fil_code = p_info.get("code") or h_info.get("code") or ""
        fil_type = cat_names.get(item.part_id) or ""
        title = item.part.full_name
        loc_name = reels.location_name(item.location)

        if terms:
            hay = " ".join(filter(None, [
                title, brand, fil_type, colour, fil_code, loc_name,
                reel.code if reel else "",
                f"#{item.pk}", f"stock #{item.pk}",
                "spool" if item.part_id in spools else "refill",
            ])).casefold()
            if not all(t in hay for t in terms):
                continue

        is_opened = item.location_id is not None and scope.is_opened(item.location_id)
        tag = tag_map.get(reel.pk) if reel else None
        rfid_state = _reel_rfid_state(reel, tag)
        excs = reels.reel_exceptions(reel, item, scope.opened_ids, True) if reel else []
        needs_review = bool(excs) or (item.location_id is None) or (
            reel is None and is_opened and reels.holds_several(item.part.units, item.quantity)
        )
        counted = item.stocktake_date is not None

        # Opened-spool telemetry & shelving metadata
        reel_readings = readings_map.get(reel.pk, []) if reel else []
        latest_reading = reel_readings[-1] if reel_readings else None
        remaining_percent = (
            float(round(latest_reading.fraction * 100, 1))
            if latest_reading is not None
            else None
        )
        if reel is not None:
            placement = placements_map.get(reel.pk)
            sh = locations.shelving(scope.layout, reel, item, placement, True)
            shelving_needed = bool(sh["needed"])
            slot_mismatch = bool(sh["slot_mismatch"])
            unknown_remaining = reels.unknown_remaining_alert_state(reel, reel_readings) == "open"
        else:
            shelving_needed = bool(locations.loose_stock_needs_shelving(scope.layout, item.location_id))
            slot_mismatch = False
            unknown_remaining = False

        # SupplierPart barcode info
        part_sps = sp_map.get(item.part_id, [])
        item_sp_id = getattr(item, "supplier_part_id", None)
        if item_sp_id:
            matching_sp = next((sp for sp in part_sps if sp["pk"] == item_sp_id), None)
            has_vendor_barcode = bool(matching_sp["has_barcode"]) if matching_sp else any(sp["has_barcode"] for sp in part_sps)
        else:
            has_vendor_barcode = any(sp["has_barcode"] for sp in part_sps)

        rows.append({
            "row_key": f"reel:{reel.code}" if reel else f"stock:{item.pk}",
            "stock_pk": item.pk,
            "part_pk": item.part_id,
            "part_name": item.part.full_name,
            "head": head,
            "title": title,
            "brand": brand,
            "type": fil_type,
            "colour": colour,
            "hex": hex_col,
            "color_sort": shelf_layout.color_sort_tuple_json(hex_col, colour),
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
            "rfid_state": rfid_state,
            "no_rfid_tag": bool(reel and reel.no_rfid_tag_at and tag is None),
            "no_rfid_tag_at": _stamp_date(reel.no_rfid_tag_at) if reel else None,
            "rfid_deferred": bool(reel and reel.rfid_deferred_at and reel.sealed and tag is None and not reel.no_rfid_tag_at),
            "rfid_deferred_at": _stamp_date(reel.rfid_deferred_at) if reel else None,
            "label_printed": bool(reel and reel.label_printed_at),
            "label_printed_at": _stamp_date(reel.label_printed_at) if reel else None,
            "counted": counted,
            "stocktake_date": _stamp_date(item.stocktake_date),
            "needs_review": needs_review,
            "exceptions": excs,
            "remaining_percent": remaining_percent,
            "shelving_needed": shelving_needed,
            "slot_mismatch": slot_mismatch,
            "unknown_remaining": unknown_remaining,
            "supplier_parts": part_sps,
            "has_vendor_barcode": has_vendor_barcode,
            "thumbnail_part_pk": item.part_id if item.part_id in images else (head if head in images else None),
            "thumbnail": images.get(item.part_id) or images.get(head),
            "is_printer_location": item.location_id in printer_ids if item.location_id else False,
        })
    return rows


def _swatch_preview_for_rows(rows: list[dict], max_swatches: int = 16) -> list[dict]:
    """Return rainbow-ordered unique colour swatch dots for a location card."""
    grouped: dict[tuple[str, str], dict] = {}
    for row in rows:
        colour = (row.get("colour") or "").strip()
        hex_norm = shelf_layout.normalize_hex(row.get("hex"), colour)
        mat_type = shelf_layout.extract_material_type(row)
        key = (hex_norm.upper(), colour.casefold())
        if key not in grouped:
            grouped[key] = {
                "hex": hex_norm,
                "colour": colour or hex_norm,
                "type": mat_type,
                "count": 0,
                "_sort": (
                    shelf_layout.material_sort_key(mat_type),
                    shelf_layout.color_sort_key(hex_norm, colour),
                ),
            }
        grouped[key]["count"] += 1
    ordered = sorted(grouped.values(), key=lambda g: g["_sort"])
    return [
        {"hex": g["hex"], "colour": g["colour"], "type": g["type"], "count": g["count"]}
        for g in ordered[:max_swatches]
    ]


def _compute_location_map(
    layout_obj: LocationLayout | None,
    rows: list[dict],
    *,
    is_opened: bool,
    spool_dims: tuple[float, float, float],
    refill_dims: tuple[float, float, float],
) -> tuple[dict, dict]:
    """Compute (shelf_map_payload, fit_summary) for a single storage location."""
    layout_dict = _serialize_layout(layout_obj, is_opened=is_opened)
    layout_type = layout_dict["layout_type"]

    if layout_type == LocationLayout.LayoutType.RACK:
        rack_res = shelf_layout.compute_rack_layout(layout_obj or layout_dict, rows)
        fit = rack_res["fit"]
        fit_summary = {
            "layout_type": "rack",
            "status": fit["status"],
            "capacity": fit["capacity"],
            "used": fit["used"],
            "overflow_count": fit["overflow_count"],
            "utilization_pct": fit["utilization_pct"],
            "column_rows": rack_res["column_rows"],
            "headline": fit["headline"],
        }
        shelf_map = {
            "layout_type": "rack",
            "layout": layout_dict,
            "sections": [],
            "placements": [],
            "rack_grid": rack_res,
            "overflow_items": rack_res["overflow_items"],
            "fit": fit,
            "preview_hash": None,
            "box_dims": {"spool": list(spool_dims), "refill": list(refill_dims)},
        }
        return shelf_map, fit_summary

    shelf_res = shelf_layout.compute_shelf_layout(
        layout_obj or layout_dict,
        rows,
        spool_box_in=spool_dims,
        refill_box_in=refill_dims,
    )
    fit = shelf_res["fit"]
    flat_count = fit["flat_top_count"] + fit["flat_stack_count"] + fit["flat_mode_count"]
    fit_summary = {
        "layout_type": layout_type,
        "status": fit["status"],
        "width_pct": fit["width_pct"],
        "volume_pct": fit["volume_pct"],
        "overflow_count": fit["overflow_count"],
        "flat_count": flat_count,
        "total_boxes": fit["total_boxes"],
        "placed_boxes": fit["placed_boxes"],
        "width_used_in": fit["width_used_in"],
        "width_in": shelf_res["dimensions"]["width_in"],
        "depth_in": shelf_res["dimensions"]["depth_in"],
        "usable_height_in": shelf_res["dimensions"]["usable_height_in"],
        "volume_in3": shelf_res["dimensions"]["volume_in3"],
        "headline": fit["headline"],
        "preview_hash": shelf_res["preview_hash"],
    }
    shelf_map = {
        "layout_type": layout_type,
        "layout": layout_dict,
        "sections": shelf_res["sections"],
        "placements": shelf_res["placements"],
        "dimensions": shelf_res["dimensions"],
        "rack_grid": None,
        "overflow_items": shelf_res["unplaced_overflow"],
        "fit": fit,
        "preview_hash": shelf_res["preview_hash"],
        "truncated_units": shelf_res["truncated_units"],
        "box_dims": {"spool": list(spool_dims), "refill": list(refill_dims)},
    }
    return shelf_map, fit_summary


def inventory_locations(scope, *, include_printers: bool = False) -> dict:
    """Return filament storage locations with live compliance, 3-state RFID, volume, and fit rollups.

    Excludes printer/AMS slot locations (`is_printer`) by default.
    """
    index = dashboard.PartIndex(scope)
    part_ids = list(index.parts.keys())
    items = list(
        StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=part_ids)
        .select_related("part", "location")
    )
    all_rows = _build_inventory_rows(scope, items, index)
    printer_ids = scope.layout.printer_ids
    spool_dims, refill_dims = box_dims_settings(scope.plugin)

    rows_by_loc: dict[int, list[dict]] = defaultdict(list)
    counts_by_loc = defaultdict(lambda: {
        "total_items": 0,
        "unlabelled_sealed": 0,
        "labelled_sealed": 0,
        "unlabelled_opened": 0,
        "labelled_opened": 0,
        "rfid_linked": 0,
        "rfid_no_tag": 0,
        "rfid_deferred": 0,
        "missing_rfid": 0,
        "label_printed": 0,
        "needs_review": 0,
        "needs_shelving": 0,
        "unknown_remaining": 0,
        "counted": 0,
        "uncounted": 0,
    })

    for row in all_rows:
        loc_pk = row["location_pk"] or 0
        rows_by_loc[loc_pk].append(row)
        c = counts_by_loc[loc_pk]
        c["total_items"] += 1
        if row["counted"]:
            c["counted"] += 1
        else:
            c["uncounted"] += 1
        if row["reel_code"] is None:
            if row["state"] == "opened":
                c["unlabelled_opened"] += 1
            else:
                c["unlabelled_sealed"] += 1
        else:
            if row["sealed"]:
                c["labelled_sealed"] += 1
            else:
                c["labelled_opened"] += 1
            state = row["rfid_state"]
            if state == "linked":
                c["rfid_linked"] += 1
            elif state == "no_tag":
                c["rfid_no_tag"] += 1
            elif state == "deferred":
                c["rfid_deferred"] += 1
            else:
                c["missing_rfid"] += 1
            if row["label_printed"]:
                c["label_printed"] += 1
        if row["needs_review"]:
            c["needs_review"] += 1
        if row["shelving_needed"] or row["slot_mismatch"]:
            c["needs_shelving"] += 1
        if row["unknown_remaining"]:
            c["unknown_remaining"] += 1

    layouts_by_loc = {
        ll.location_id: ll
        for ll in LocationLayout.objects.all()
    }

    loc_pks = {pk for pk in counts_by_loc.keys() if pk}
    loc_pks.update(scope.opened_ids)
    loc_pks.update(layouts_by_loc.keys())
    if not include_printers:
        loc_pks -= printer_ids

    locs = list(
        StockLocation.objects.filter(pk__in=loc_pks, structural=False)
        .order_by("pathstring", "name")
    )

    rows_out = []
    for loc in locs:
        is_printer = loc.pk in printer_ids
        if is_printer and not include_printers:
            continue
        is_opened = scope.is_opened(loc.pk)
        c = counts_by_loc[loc.pk]
        loc_rows = rows_by_loc.get(loc.pk, [])
        layout_obj = layouts_by_loc.get(loc.pk)
        layout_dict = _serialize_layout(layout_obj, is_opened=is_opened)
        _, fit_summary = _compute_location_map(
            layout_obj,
            loc_rows,
            is_opened=is_opened,
            spool_dims=spool_dims,
            refill_dims=refill_dims,
        )
        compliant = (
            c["uncounted"] == 0
            and c["unlabelled_sealed"] == 0
            and c["unlabelled_opened"] == 0
            and c["missing_rfid"] == 0
            and c["needs_review"] == 0
        )
        rows_out.append({
            "pk": loc.pk,
            "name": reels.location_name(loc),
            "short_name": loc.name,
            "is_opened": is_opened,
            "is_printer": is_printer,
            "role": scope.layout.role(loc.pk),
            "compliant": compliant,
            "layout": layout_dict,
            "fit_summary": fit_summary,
            "swatch_preview": _swatch_preview_for_rows(loc_rows),
            "preview_hash": fit_summary.get("preview_hash"),
            **c,
        })

    # Include an unlocated bucket if any stock lacks a location
    if counts_by_loc[0]["total_items"]:
        c0 = counts_by_loc[0]
        rows_out.append({
            "pk": 0,
            "name": "No location",
            "short_name": "No location",
            "is_opened": False,
            "is_printer": False,
            "role": "none",
            "compliant": False,
            "layout": _serialize_layout(None, is_opened=False),
            "fit_summary": None,
            "swatch_preview": _swatch_preview_for_rows(rows_by_loc.get(0, [])),
            "preview_hash": None,
            **c0,
        })

    count_keys = (
        "total_items",
        "unlabelled_sealed",
        "labelled_sealed",
        "unlabelled_opened",
        "labelled_opened",
        "rfid_linked",
        "rfid_no_tag",
        "rfid_deferred",
        "missing_rfid",
        "label_printed",
        "needs_review",
        "needs_shelving",
        "unknown_remaining",
        "counted",
        "uncounted",
    )
    totals = {key: sum(r[key] for r in rows_out) for key in count_keys}
    totals["total_locations"] = len(rows_out)
    totals["compliant_locations"] = sum(1 for r in rows_out if r["compliant"])
    return {"locations": rows_out, "totals": totals}


def inventory_items(scope, params) -> dict:
    """Return filterable inventory walk-through rows + deterministic 3D shelf_map / rack_grid."""
    gap = str(params.get("gap") or "all").strip().lower()
    if gap not in GAP_FILTERS:
        raise ValidationError({"gap": "Choose a supported inventory filter."})

    raw_limit = params.get("limit")
    if raw_limit in (None, ""):
        limit = 350
    else:
        try:
            limit = max(1, min(500, int(raw_limit)))
        except (TypeError, ValueError):
            raise ValidationError({"limit": "Use a numeric limit between 1 and 500."})

    raw_loc = params.get("location")
    include_children = str(params.get("include_children", "true")).lower() not in ("false", "0", "no")
    loc_filter = None
    selected_location = None
    selected_loc_obj = None
    if raw_loc not in (None, "", "all"):
        try:
            loc_pk = int(raw_loc)
        except (TypeError, ValueError):
            raise ValidationError({"location": "Use a numeric location ID."})
        if loc_pk == 0:
            loc_filter = {None}
            selected_location = {
                "pk": 0,
                "name": "No location",
                "short_name": "No location",
                "is_opened": False,
                "layout": _serialize_layout(None, is_opened=False),
            }
        else:
            loc_obj = StockLocation.objects.filter(pk=loc_pk).first()
            if loc_obj is None:
                raise NotFound("That stock location does not exist.")
            selected_loc_obj = loc_obj
            loc_filter = _location_tree_ids(loc_pk, include_children)
            layout_obj = LocationLayout.objects.filter(location_id=loc_obj.pk).first()
            is_opened = scope.is_opened(loc_obj.pk)
            selected_location = {
                "pk": loc_obj.pk,
                "name": reels.location_name(loc_obj),
                "short_name": loc_obj.name,
                "is_opened": is_opened,
                "is_printer": loc_obj.pk in scope.layout.printer_ids,
                "role": scope.layout.role(loc_obj.pk),
                "layout": _serialize_layout(layout_obj, is_opened=is_opened),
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

    all_rows = _build_inventory_rows(scope, items, index, terms=terms)

    def _matches(row, key):
        if key == "all":
            return True
        if key == "unlabelled":
            return row["reel_code"] is None
        if key == "no_rfid":
            return row["reel_code"] is not None and row["rfid_state"] == "missing"
        if key == "rfid_deferred":
            return row["reel_code"] is not None and row["rfid_state"] == "deferred"
        if key == "no_rfid_tag":
            return row["reel_code"] is not None and row["rfid_state"] == "no_tag"
        if key == "uncounted":
            return not row["counted"]
        if key == "review":
            return row["needs_review"]
        if key == "sealed":
            return row["sealed"]
        if key == "opened":
            return not row["sealed"] and row["state"] != "unlocated"
        if key == "needs_shelving":
            return row["shelving_needed"] or row["slot_mismatch"]
        if key == "unknown_remaining":
            return row["unknown_remaining"]
        return True

    progress = {
        "total": len(all_rows),
        "counted": sum(1 for r in all_rows if r["counted"]),
        "uncounted": sum(1 for r in all_rows if not r["counted"]),
        "labelled": sum(1 for r in all_rows if r["reel_code"] is not None),
        "unlabelled": sum(1 for r in all_rows if r["reel_code"] is None),
        "rfid_linked": sum(1 for r in all_rows if r["rfid_state"] == "linked"),
        "rfid_deferred": sum(1 for r in all_rows if r["rfid_state"] == "deferred"),
        "rfid_no_tag": sum(1 for r in all_rows if r["rfid_state"] == "no_tag"),
        "missing_rfid": sum(1 for r in all_rows if r["reel_code"] is not None and r["rfid_state"] == "missing"),
        "label_printed": sum(1 for r in all_rows if r["label_printed"]),
        "needs_review": sum(1 for r in all_rows if r["needs_review"]),
        "needs_shelving": sum(1 for r in all_rows if r["shelving_needed"] or r["slot_mismatch"]),
        "unknown_remaining": sum(1 for r in all_rows if r["unknown_remaining"]),
    }
    counts = {key: sum(1 for r in all_rows if _matches(r, key)) for key in GAP_FILTERS}
    filtered = [r for r in all_rows if _matches(r, gap)]
    filtered.sort(key=lambda r: (
        r["location"].casefold(),
        shelf_layout.material_sort_key(r["type"]),
        shelf_layout.color_sort_key(r["hex"], r["colour"]),
        0 if r["kind"] == "spool" else 1,
        0 if r["reel_code"] is not None else 1,
        r["reel_code"] or "",
        r["stock_pk"],
    ))

    shelf_map = None
    if selected_loc_obj is not None:
        layout_obj = LocationLayout.objects.filter(location_id=selected_loc_obj.pk).first()
        spool_dims, refill_dims = box_dims_settings(scope.plugin)
        is_sel_opened = scope.is_opened(selected_loc_obj.pk)
        shelf_map, _ = _compute_location_map(
            layout_obj,
            all_rows,
            is_opened=is_sel_opened,
            spool_dims=spool_dims,
            refill_dims=refill_dims,
        )
        ovf_units = list(shelf_map.get("unplaced_overflow") or shelf_map.get("overflow_items") or [])
        if ovf_units:
            shelf_map["overflow_suggestions"] = _overflow_suggestions_for_location(
                scope,
                source_pk=selected_loc_obj.pk,
                source_is_opened=is_sel_opened,
                overflow_units=ovf_units,
                spool_dims=spool_dims,
                refill_dims=refill_dims,
            )
        else:
            shelf_map["overflow_suggestions"] = []

    return {
        "location": selected_location,
        "gap": gap,
        "progress": progress,
        "counts": counts,
        "items": filtered[:limit],
        "truncated": len(filtered) > limit,
        "shelf_map": shelf_map,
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
                today = timezone.now().date()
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
            today = timezone.now().date()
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


def _supplier_part_resolution(scope, sp, raw_code: str) -> dict:
    index = dashboard.PartIndex(scope)
    head = index.head(sp.part_id)
    spools = dashboard.spool_part_ids([sp.part_id])
    stock_qs = list(
        StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id=sp.part_id)
        .select_related("location")
        .order_by("pk")
    )
    active_reels = {
        r.stock_item_id: r
        for r in FilamentReel.objects.filter(
            status=FilamentReel.Status.ACTIVE,
            part_pk=sp.part_id,
        )
    }
    matching_stock = []
    for item in stock_qs:
        reel = active_reels.get(item.pk)
        is_opened = item.location_id is not None and scope.is_opened(item.location_id)
        matching_stock.append({
            "stock_pk": item.pk,
            "location_pk": item.location_id,
            "location": reels.location_name(item.location) or "No location",
            "quantity": reels.num(item.quantity),
            "reel_code": reel.code if reel else None,
            "sealed": bool(reel.sealed) if reel else (not is_opened),
            "counted": item.stocktake_date is not None,
        })
    matching_reels = []
    for reel in sorted(active_reels.values(), key=lambda r: (0 if r.sealed else 1, r.code)):
        loc_pk = reel.stock_item.location_id if reel.stock_item_id and reel.stock_item else reel.location_pk
        loc_name = (
            reels.location_name(reel.stock_item.location)
            if (reel.stock_item_id and reel.stock_item and reel.stock_item.location)
            else reel.location_name
        )
        matching_reels.append({
            "code": reel.code,
            "stock_pk": reel.stock_item_id or reel.stock_item_pk,
            "location_pk": loc_pk,
            "location": loc_name or "No location",
            "sealed": bool(reel.sealed),
        })
    return {
        "kind": "supplier_part",
        "barcode": raw_code,
        "supplier_part": {
            "pk": sp.pk,
            "sku": sp.SKU or "",
            "supplier_name": sp.supplier.name if sp.supplier_id else "",
            "barcode_data": sp.barcode_data or raw_code,
        },
        "part_pk": sp.part_id,
        "part_name": sp.part.full_name,
        "head": head,
        "kind_variant": "spool" if sp.part_id in spools else "refill",
        "matching_stock": matching_stock,
        "matching_reels": matching_reels,
    }


def resolve_barcode(scope, raw_code: str) -> dict:
    """Resolve a scanned Reel ID, InvenTree location, stock item, SupplierPart vendor barcode, or Part barcode."""
    from company.models import SupplierPart
    from InvenTree.helpers import hash_barcode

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
        if "supplierpart" in parsed_json:
            sp = SupplierPart.objects.select_related("part", "supplier").filter(pk=int(parsed_json["supplierpart"])).first()
            if sp and sp.part_id and scope.part_in_scope(sp.part):
                return _supplier_part_resolution(scope, sp, raw)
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

    # 4. Native barcode_hash matching (hashed via hash_barcode AND raw fallback)
    bc_hash = hash_barcode(raw)
    hash_candidates = [bc_hash, raw] if bc_hash != raw else [raw]

    loc = StockLocation.objects.filter(barcode_hash__in=hash_candidates).first()
    if loc is not None:
        return {
            "kind": "location",
            "location": {"pk": loc.pk, "name": reels.location_name(loc), "is_opened": scope.is_opened(loc.pk)},
        }

    item = StockItem.objects.select_related("part", "location").filter(barcode_hash__in=hash_candidates).first()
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

    # 4b. Vendor barcode on SupplierPart (applies to all reels of that Spool/Refill variant)
    sp = SupplierPart.lookup_barcode(bc_hash) or SupplierPart.objects.select_related("part", "supplier").filter(barcode_hash=raw).first()
    if sp is not None:
        if not sp.part_id:
            sp = SupplierPart.objects.select_related("part", "supplier").filter(pk=sp.pk).first()
        if sp is not None and sp.part_id and scope.part_in_scope(sp.part):
            return _supplier_part_resolution(scope, sp, raw)

    part = Part.objects.filter(barcode_hash__in=hash_candidates).first()
    if part is not None and scope.part_in_scope(part):
        index = dashboard.PartIndex(scope)
        return {"kind": "part", "part_pk": part.pk, "head": index.head(part.pk), "part_name": part.full_name}

    return {"kind": "not_found", "barcode": raw}


@transaction.atomic
def link_supplier_barcode_direct(
    scope,
    user,
    *,
    barcode: str,
    supplier_part_pk=None,
    part_pk=None,
    stock_item=None,
    reel_code=None,
    force_reassign: bool = False,
) -> dict:
    """Link a vendor UPC/EAN barcode directly to a SupplierPart (works for unlabelled stock too).

    - Auto-selects when the part has 1 active SupplierPart (or the stock item specifies one).
    - Returns HTTP 200 `{ok: False, needs_supplier_part_choice: True, supplier_parts: [...]}`
      when multiple active SupplierParts exist and none was chosen.
    - Returns 409 conflict on collision with another SupplierPart unless `force_reassign=True`.
    """
    from company.models import SupplierPart
    from InvenTree.helpers import hash_barcode

    del user  # reserved for future audit log
    raw_bc = str(barcode or "").strip()
    if len(raw_bc) < 4 or len(raw_bc) > 128:
        raise ValidationError({"barcode": "Scan a valid supplier barcode (4–128 characters)."})
    if raw_bc.startswith("{") or raw_bc.upper().startswith(("REEL:", "LOC:", "SI:", "STK:")):
        raise ValidationError({"barcode": "Scan the supplier UPC/EAN barcode on the box, not an internal reel or location label."})

    target_part = None
    target_item = None
    if reel_code not in (None, ""):
        reel = reels.lock_reel(reel_code)
        target_item = reel.stock_item
        if reel.part_pk:
            target_part = Part.objects.filter(pk=reel.part_pk).first()
    if target_item is None and stock_item not in (None, ""):
        try:
            target_item = StockItem.objects.select_related("part").filter(pk=int(stock_item)).first()
        except (TypeError, ValueError):
            raise ValidationError({"stock_item": "Use a numeric stock item ID."})
        if target_item is None:
            raise NotFound("That stock item does not exist.")
        if target_part is None:
            target_part = target_item.part
    if target_part is None and part_pk not in (None, ""):
        try:
            target_part = Part.objects.filter(pk=int(part_pk)).first()
        except (TypeError, ValueError):
            raise ValidationError({"part_pk": "Use a numeric part ID."})
        if target_part is None:
            raise NotFound("That part does not exist.")

    sp = None
    if supplier_part_pk not in (None, "", 0, "0"):
        try:
            sp_id = int(supplier_part_pk)
        except (TypeError, ValueError):
            raise ValidationError({"supplier_part_pk": "Use a numeric supplier part ID."})
        sp = SupplierPart.objects.select_for_update().select_related("part", "supplier").filter(pk=sp_id).first()
        if sp is None:
            raise NotFound("That supplier part does not exist.")
        if target_part is not None and sp.part_id != target_part.pk:
            raise ValidationError({"supplier_part_pk": "Supplier part does not belong to the selected filament part."})
        target_part = sp.part

    if target_part is None:
        raise ValidationError({"detail": "Provide supplier_part_pk, part_pk, stock_item, or reel_code."})
    if not scope.part_in_scope(target_part):
        raise ValidationError({"part_pk": "That part is not in the filament category."})

    if sp is None and target_item is not None and getattr(target_item, "supplier_part_id", None):
        sp = SupplierPart.objects.select_for_update().select_related("supplier").filter(
            pk=target_item.supplier_part_id,
        ).first()

    if sp is None:
        active_sps = list(
            SupplierPart.objects.select_for_update()
            .select_related("supplier")
            .filter(part_id=target_part.pk, active=True)
            .order_by("-primary", "pk")
        )
        if not active_sps:
            raise NotFound(f"No active supplier part is configured for {target_part.full_name}.")
        if len(active_sps) > 1:
            return {
                "ok": False,
                "needs_supplier_part_choice": True,
                "part_pk": target_part.pk,
                "part_name": target_part.full_name,
                "barcode": raw_bc,
                "supplier_parts": [
                    {
                        "pk": cand.pk,
                        "sku": cand.SKU or "",
                        "supplier_name": cand.supplier.name if cand.supplier_id else "",
                        "barcode_data": cand.barcode_data or "",
                        "has_barcode": bool(cand.barcode_hash or cand.barcode_data),
                        "primary": bool(getattr(cand, "primary", False)),
                    }
                    for cand in active_sps
                ],
            }
        sp = active_sps[0]

    bc_hash = hash_barcode(raw_bc)
    existing = SupplierPart.lookup_barcode(bc_hash)
    reassigned_from_pk = None
    if existing is not None and existing.pk != sp.pk:
        existing_locked = (
            SupplierPart.objects.select_for_update()
            .select_related("part", "supplier")
            .filter(pk=existing.pk)
            .first()
        )
        if not force_reassign:
            part_label = existing_locked.part.full_name if (existing_locked and existing_locked.part_id) else ""
            sku_label = (existing_locked.SKU if existing_locked else "") or str(existing.pk)
            raise reels.ReelConflict(detail={
                "detail": f"Barcode '{raw_bc}' is already assigned to {part_label or 'another supplier part'} ({sku_label}).",
                "code": "barcode_collision",
                "existing_supplier_part": {
                    "pk": existing.pk,
                    "sku": sku_label,
                    "part_pk": existing_locked.part_id if existing_locked else None,
                    "part_name": part_label,
                    "supplier_name": existing_locked.supplier.name if (existing_locked and existing_locked.supplier_id) else "",
                },
            })
        if existing_locked is not None:
            existing_locked.barcode_data = ""
            existing_locked.barcode_hash = ""
            existing_locked.save(update_fields=["barcode_data", "barcode_hash"])
            reassigned_from_pk = existing_locked.pk

    if sp.barcode_hash != bc_hash or sp.barcode_data != raw_bc:
        sp.barcode_data = raw_bc
        sp.barcode_hash = bc_hash
        sp.save(update_fields=["barcode_data", "barcode_hash"])

    return {
        "ok": True,
        "needs_supplier_part_choice": False,
        "part_pk": target_part.pk,
        "part_name": target_part.full_name,
        "reassigned_from_pk": reassigned_from_pk,
        "supplier_part": {
            "pk": sp.pk,
            "sku": sp.SKU or "",
            "supplier_name": sp.supplier.name if sp.supplier_id else "",
            "barcode_data": sp.barcode_data or "",
            "has_barcode": bool(sp.barcode_hash or sp.barcode_data),
        },
    }


@transaction.atomic
def set_rfid_deferred(user, code, *, deferred: bool = True, reason: str = "", source: str = "dashboard") -> FilamentReel:
    """Mark/clear a sealed reel as 'RFID deferred until opened' (unreadable through box)."""
    reel = reels.lock_reel(code)
    flag = bool(deferred)
    if flag:
        if reel.status != FilamentReel.Status.ACTIVE:
            raise reels.ReelConflict(f"Reel {reel.code} is {reel.get_status_display().lower()}.")
        if not reel.sealed:
            raise reels.ReelConflict(f"Reel {reel.code} is already opened; only sealed reels can defer RFID.")
        if ReelTag.objects.filter(reel=reel, active=True).exists():
            raise reels.ReelConflict(f"Reel {reel.code} already has an RFID tag linked.")

    before = {
        "rfid_deferred": bool(reel.rfid_deferred_at),
        "no_rfid_tag": bool(reel.no_rfid_tag_at),
    }
    update_fields = []
    if (reel.rfid_deferred_at is not None) != flag:
        reel.rfid_deferred_at = timezone.now() if flag else None
        update_fields.append("rfid_deferred_at")
    if flag and reel.no_rfid_tag_at is not None:
        reel.no_rfid_tag_at = None
        update_fields.append("no_rfid_tag_at")
    if update_fields:
        reel.save(update_fields=update_fields)
        reels.record_event(
            reel,
            ReelEvent.Action.RFID_DEFERRED,
            user,
            source=str(source or "dashboard")[:30],
            reason=str(reason or "")[:250],
            before=before,
            after={
                "rfid_deferred": bool(reel.rfid_deferred_at),
                "no_rfid_tag": bool(reel.no_rfid_tag_at),
            },
        )
    return reel


@transaction.atomic
def mark_label_printed(user, codes, *, source: str = "dashboard", reason: str = "") -> dict:
    """Stamp `label_printed_at` on one or more reels after a successful label print."""
    if isinstance(codes, str):
        raw_list = [codes]
    elif isinstance(codes, (list, tuple)):
        raw_list = list(codes)
    else:
        raise ValidationError({"codes": "Send a reel code or list of reel codes."})
    if not raw_list:
        raise ValidationError({"codes": "Provide at least one reel code."})
    if len(raw_list) > 200:
        raise ValidationError({"codes": "Mark at most 200 reels at once."})

    canonical = []
    seen = set()
    for raw in raw_list:
        code = reels.normalize_code(raw)
        if not code:
            raise ValidationError({"codes": f"Invalid reel ID '{raw}'."})
        if code not in seen:
            seen.add(code)
            canonical.append(code)

    now = timezone.now()
    found = {
        r.code: r
        for r in FilamentReel.objects.select_for_update().filter(code__in=canonical)
    }
    marked = []
    not_found = []
    for code in canonical:
        reel = found.get(code)
        if reel is None:
            not_found.append(code)
            continue
        before = {"label_printed_at": _stamp_date(reel.label_printed_at)}
        reel.label_printed_at = now
        reel.save(update_fields=["label_printed_at"])
        reels.record_event(
            reel,
            ReelEvent.Action.LABEL_PRINTED,
            user,
            source=str(source or "dashboard")[:30],
            reason=str(reason or "")[:250],
            before=before,
            after={"label_printed_at": now.isoformat()},
        )
        marked.append(code)

    return {
        "marked": marked,
        "not_found": not_found,
        "label_printed_at": now.isoformat(),
    }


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
        rfid_state = _reel_rfid_state(r, None)
        rows.append({
            "code": r.code,
            "kind": r.kind,
            "kind_label": "Spool" if r.kind == "spool" else "Refill",
            "sealed": bool(r.sealed),
            "rfid_state": rfid_state,
            "no_rfid_tag": bool(r.no_rfid_tag_at),
            "rfid_deferred": bool(r.rfid_deferred_at and r.sealed and not r.no_rfid_tag_at),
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

    sealed_rows = sorted([x for x in rows if x["sealed"]], key=lambda x: x["registered_at"] or "", reverse=True)
    opened_rows = sorted([x for x in rows if not x["sealed"]], key=lambda x: x["registered_at"] or "", reverse=True)
    return {"reels": sealed_rows + opened_rows, "count": len(rows)}


# ── Shelf & Geometry Manager (LocationLayout CRUD + Preview PNG) ─────────────

def _parse_opt_decimal(val, field_name: str) -> Decimal | None:
    if val in (None, ""):
        return None
    try:
        dec = Decimal(str(val).strip())
    except (InvalidOperation, ValueError):
        raise ValidationError({field_name: "Enter a valid positive number in inches."})
    if dec <= 0 or dec > Decimal("9999.99"):
        raise ValidationError({field_name: "Enter a dimension between 0.1 and 9999.99 inches."})
    return dec.quantize(Decimal("0.01"))


def _parse_rack_rows_input(raw) -> list[int]:
    if raw in (None, "", []):
        return []
    if isinstance(raw, str):
        parts = [p.strip() for p in re.split(r"[,\s]+", raw.strip()) if p.strip()]
    elif isinstance(raw, (list, tuple)):
        parts = list(raw)
    else:
        raise ValidationError({"rack_column_rows": "Enter comma-separated positive integers (e.g. 10, 8, 5)."})
    out = []
    for p in parts[:32]:
        try:
            n = int(p)
        except (TypeError, ValueError):
            raise ValidationError({"rack_column_rows": f"'{p}' is not a valid positive integer."})
        if n < 1 or n > 100:
            raise ValidationError({"rack_column_rows": "Each column row count must be between 1 and 100."})
        out.append(n)
    return out


def _format_dims_str(dims: tuple[float, float, float]) -> str:
    return ",".join(f"{v:g}" for v in dims)


def _overflow_suggestions_for_location(
    scope,
    *,
    source_pk: int,
    source_is_opened: bool,
    overflow_units: list[dict],
    spool_dims,
    refill_dims,
    all_non_structural=None,
    rows_by_loc: dict | None = None,
    layouts_by_loc: dict | None = None,
) -> list[dict]:
    """Compute ranked destination shelves/racks for overflowing boxes on source_pk."""
    if not overflow_units:
        return []
    printer_ids = scope.layout.printer_ids
    unloaded_pk = scope.layout.unloaded.pk if scope.layout.unloaded else None

    if layouts_by_loc is None:
        layouts_by_loc = {ll.location_id: ll for ll in LocationLayout.objects.all()}
    if rows_by_loc is None:
        index = dashboard.PartIndex(scope)
        part_ids = list(index.parts.keys())
        stock_qs = list(
            StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=part_ids)
            .select_related("part", "location")
        )
        rows_by_loc = defaultdict(list)
        for r in _build_inventory_rows(scope, stock_qs, index):
            if r["location_pk"]:
                rows_by_loc[r["location_pk"]].append(r)
    if all_non_structural is None:
        all_non_structural = list(
            StockLocation.objects.filter(structural=False)
            .exclude(pk__in=printer_ids)
            .order_by("pathstring", "name")
        )

    active_pks = set(rows_by_loc.keys()) | set(scope.opened_ids) | set(layouts_by_loc.keys())
    active_pks -= printer_ids

    candidates = []
    for loc in all_non_structural:
        if loc.pk == source_pk or loc.pk not in active_pks:
            continue
        if unloaded_pk is not None and loc.pk == unloaded_pk:
            continue
        loc_opened = scope.is_opened(loc.pk)
        if loc_opened != source_is_opened:
            continue
        ll = layouts_by_loc.get(loc.pk)
        candidates.append({
            "pk": loc.pk,
            "name": reels.location_name(loc),
            "short_name": loc.name,
            "is_opened": loc_opened,
            "layout": _serialize_layout(ll, is_opened=loc_opened),
            "rows": rows_by_loc.get(loc.pk, []),
        })

    return shelf_layout.recommend_overflow_destinations(
        source_pk=source_pk,
        source_is_opened=source_is_opened,
        overflow_units=overflow_units,
        candidate_locations=candidates,
        spool_box_in=spool_dims,
        refill_box_in=refill_dims,
        max_results=3,
    )


def list_location_layouts(scope) -> dict:
    """Return active filament storage locations with geometry, Sealed/Opened tree info, and add-location options."""
    spool_dims, refill_dims = box_dims_settings(scope.plugin)
    printer_ids = scope.layout.printer_ids
    unloaded_pk = scope.layout.unloaded.pk if scope.layout.unloaded else None
    opened_root_pk = scope.location.pk

    index = dashboard.PartIndex(scope)
    part_ids = list(index.parts.keys())
    items = list(
        StockItem.objects.filter(StockItem.IN_STOCK_FILTER, part_id__in=part_ids)
        .select_related("part", "location")
    )
    all_rows = _build_inventory_rows(scope, items, index)
    rows_by_loc: dict[int, list[dict]] = defaultdict(list)
    for r in all_rows:
        if r["location_pk"]:
            rows_by_loc[r["location_pk"]].append(r)

    layouts_by_loc = {ll.location_id: ll for ll in LocationLayout.objects.all()}
    active_pks = set(rows_by_loc.keys()) | set(scope.opened_ids) | set(layouts_by_loc.keys())
    active_pks -= printer_ids

    all_non_structural = list(
        StockLocation.objects.filter(structural=False)
        .exclude(pk__in=printer_ids)
        .order_by("pathstring", "name")
    )

    locations_out = []
    available_out = []
    for loc in all_non_structural:
        is_opened = scope.is_opened(loc.pk)
        if loc.pk not in active_pks:
            available_out.append({
                "pk": loc.pk,
                "name": reels.location_name(loc),
                "short_name": loc.name,
                "is_opened": is_opened,
            })
            continue

        loc_rows = rows_by_loc.get(loc.pk, [])
        layout_obj = layouts_by_loc.get(loc.pk)
        layout_dict = _serialize_layout(layout_obj, is_opened=is_opened)
        loc_map, fit_summary = _compute_location_map(
            layout_obj,
            loc_rows,
            is_opened=is_opened,
            spool_dims=spool_dims,
            refill_dims=refill_dims,
        )
        ovf_units = list(loc_map.get("unplaced_overflow") or loc_map.get("overflow_items") or [])
        ovf_suggestions = (
            _overflow_suggestions_for_location(
                scope,
                source_pk=loc.pk,
                source_is_opened=is_opened,
                overflow_units=ovf_units,
                spool_dims=spool_dims,
                refill_dims=refill_dims,
                all_non_structural=all_non_structural,
                rows_by_loc=rows_by_loc,
                layouts_by_loc=layouts_by_loc,
            )
            if ovf_units
            else []
        )

        # Check whether this location can safely toggle Sealed <-> Opened
        can_toggle = True
        toggle_block_reason = ""
        if loc.pk == opened_root_pk:
            can_toggle = False
            toggle_block_reason = "Root Opened Filament location"
        elif unloaded_pk is not None and loc.pk == unloaded_pk:
            can_toggle = False
            toggle_block_reason = "Managed Unloaded queue"
        else:
            desc_ids = set(loc.getUniqueChildren().values_list("pk", flat=True))
            if desc_ids & printer_ids:
                can_toggle = False
                toggle_block_reason = "Contains printer slot locations"

        preview_hash = fit_summary.get("preview_hash")
        locations_out.append({
            "pk": loc.pk,
            "name": reels.location_name(loc),
            "short_name": loc.name,
            "parent_pk": loc.parent_id,
            "is_opened": is_opened,
            "role": scope.layout.role(loc.pk),
            "can_toggle_class": can_toggle,
            "toggle_block_reason": toggle_block_reason,
            "total_items": len(loc_rows),
            "layout": layout_dict,
            "fit_summary": fit_summary,
            "overflow_suggestions": ovf_suggestions,
            "preview_hash": preview_hash,
            "preview_url": (
                f"/plugin/tileview/filament/inventory/location-layouts/{loc.pk}/preview.png?h={(preview_hash or '')[:12]}"
                if layout_dict["layout_type"] != LocationLayout.LayoutType.RACK
                else None
            ),
        })

    # Candidate sealed parents (any non-printer, non-opened location, including structural ones)
    sealed_parents = [{"pk": None, "name": "(Top-level root)"}]
    for parent in StockLocation.objects.exclude(pk__in=scope.opened_ids | printer_ids).order_by("pathstring", "name"):
        sealed_parents.append({"pk": parent.pk, "name": reels.location_name(parent)})

    return {
        "box_dims": {
            "spool": list(spool_dims),
            "refill": list(refill_dims),
            "spool_raw": _format_dims_str(spool_dims),
            "refill_raw": _format_dims_str(refill_dims),
        },
        "opened_root": {
            "pk": scope.location.pk,
            "name": reels.location_name(scope.location),
            "parent_pk": scope.location.parent_id,
        },
        "sealed_parents": sealed_parents,
        "locations": locations_out,
        "available_locations": available_out,
    }


def _reparent_location_for_class(scope, loc: StockLocation, *, target_opened: bool, sealed_parent_pk=None):
    """Reparent a StockLocation inside/outside OPENED_FILAMENT_LOCATION so opened_ids stays the single source of truth."""
    printer_ids = scope.layout.printer_ids
    unloaded_pk = scope.layout.unloaded.pk if scope.layout.unloaded else None
    if loc.pk == scope.location.pk:
        raise ValidationError({"is_opened": "Cannot change the root Opened Filament location itself."})
    if unloaded_pk is not None and loc.pk == unloaded_pk:
        raise ValidationError({"is_opened": "Cannot change the managed Unloaded queue location."})
    desc_ids = set(loc.getUniqueChildren().values_list("pk", flat=True))
    if loc.pk in printer_ids or (desc_ids & printer_ids):
        raise ValidationError({"is_opened": "Cannot move a location that belongs to or contains printer slots."})

    if target_opened:
        target_parent = scope.location
    else:
        if sealed_parent_pk not in (None, "", "null"):
            try:
                sp_id = int(sealed_parent_pk)
            except (TypeError, ValueError):
                raise ValidationError({"sealed_parent_pk": "Use a numeric parent location ID."})
            target_parent = StockLocation.objects.filter(pk=sp_id).first()
            if target_parent is None:
                raise ValidationError({"sealed_parent_pk": "Chosen sealed parent location does not exist."})
            if target_parent.pk in scope.opened_ids or target_parent.pk in printer_ids:
                raise ValidationError({"sealed_parent_pk": "Choose a parent location outside the Opened Filament tree."})
        else:
            target_parent = scope.location.parent  # None -> top-level root

    if target_parent is not None and target_parent.pk in desc_ids:
        raise ValidationError({"is_opened": "Cannot move a location inside itself or one of its children."})

    if StockLocation.objects.filter(parent=target_parent, name=loc.name).exclude(pk=loc.pk).exists():
        parent_label = reels.location_name(target_parent) if target_parent else "top-level root"
        raise ValidationError({
            "is_opened": f"A location named '{loc.name}' already exists under {parent_label}. Rename it first.",
        })

    loc.parent = target_parent
    loc.save()


@transaction.atomic
def save_location_layouts(scope, user, data: dict) -> dict:
    """Create/update LocationLayout geometry rows, sync Sealed/Opened tree parent, and save box dimension defaults."""
    del user
    if not isinstance(data, dict):
        raise ValidationError({"detail": "Send a JSON object."})

    # 1. Optional box dimensions update
    box_dims = data.get("box_dims")
    if isinstance(box_dims, dict):
        for key, setting_key, label in (
            ("spool", SPOOL_BOX_DIMS_IN, "Spool box dimensions"),
            ("refill", REFILL_BOX_DIMS_IN, "Refill box dimensions"),
        ):
            if key in box_dims and box_dims[key] not in (None, ""):
                raw_val = box_dims[key]
                parsed = shelf_layout.parse_box_dims(raw_val, (0.0, 0.0, 0.0))
                if any(v <= 0 or v > 48.0 for v in parsed):
                    raise ValidationError({f"box_dims.{key}": f"{label} must be 3 positive numbers (L,H,T in inches, max 48)."})
                formatted = _format_dims_str(parsed)
                if scope.plugin is not None:
                    scope.plugin.set_setting(setting_key, formatted)

    # 2. Single-location or batch layout updates
    entries = data.get("layouts")
    if entries is None and "location_pk" in data:
        entries = [data]
    if entries is not None:
        if not isinstance(entries, list):
            raise ValidationError({"layouts": "Send a list of location layout objects."})
        valid_types = {c[0] for c in LocationLayout.LayoutType.choices}
        valid_orientations = {c[0] for c in LocationLayout.OrientationMode.choices}

        cur_scope = scope
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValidationError({"layouts": "Each layout entry must be a JSON object."})
            raw_pk = entry.get("location_pk")
            if raw_pk in (None, ""):
                raise ValidationError({"location_pk": "location_pk is required."})
            try:
                loc_pk = int(raw_pk)
            except (TypeError, ValueError):
                raise ValidationError({"location_pk": "Use a numeric location_pk."})
            loc = StockLocation.objects.filter(pk=loc_pk, structural=False).first()
            if loc is None:
                raise NotFound(f"Non-structural stock location #{loc_pk} does not exist.")
            if loc.pk in cur_scope.layout.printer_ids:
                raise ValidationError({"location_pk": "Printer slot locations cannot be configured as storage shelves."})

            # Optional Sealed <-> Opened tree sync
            if "is_opened" in entry and entry["is_opened"] is not None:
                want_opened = bool(entry["is_opened"])
                currently_opened = cur_scope.is_opened(loc.pk)
                if want_opened != currently_opened:
                    _reparent_location_for_class(
                        cur_scope,
                        loc,
                        target_opened=want_opened,
                        sealed_parent_pk=entry.get("sealed_parent_pk"),
                    )
                    cur_scope = FilamentScope(scope.plugin)

            existing = LocationLayout.objects.filter(location_id=loc.pk).first()
            default_type = (
                existing.layout_type
                if existing is not None
                else (LocationLayout.LayoutType.RACK if cur_scope.is_opened(loc.pk) else LocationLayout.LayoutType.SHELF)
            )
            layout_type = str(entry.get("layout_type") or default_type).strip().lower()
            if layout_type not in valid_types:
                raise ValidationError({"layout_type": f"Choose one of: {', '.join(sorted(valid_types))}."})

            orientation_mode = str(
                entry.get("orientation_mode")
                or (existing.orientation_mode if existing else LocationLayout.OrientationMode.AUTO)
            ).strip().lower()
            if orientation_mode not in valid_orientations:
                raise ValidationError({"orientation_mode": f"Choose one of: {', '.join(sorted(valid_orientations))}."})

            width_in = (
                _parse_opt_decimal(entry.get("width_in"), "width_in")
                if "width_in" in entry
                else (existing.width_in if existing else None)
            )
            depth_in = (
                _parse_opt_decimal(entry.get("depth_in"), "depth_in")
                if "depth_in" in entry
                else (existing.depth_in if existing else None)
            )
            usable_height_in = (
                _parse_opt_decimal(entry.get("usable_height_in"), "usable_height_in")
                if "usable_height_in" in entry
                else (existing.usable_height_in if existing else None)
            )
            rack_rows = (
                _parse_rack_rows_input(entry.get("rack_column_rows"))
                if "rack_column_rows" in entry
                else (list(existing.rack_column_rows or []) if existing else [])
            )
            notes = (
                str(entry.get("notes") or "").strip()[:200]
                if "notes" in entry
                else (existing.notes if existing else "")
            )

            LocationLayout.objects.update_or_create(
                location=loc,
                defaults={
                    "layout_type": layout_type,
                    "width_in": width_in,
                    "depth_in": depth_in,
                    "usable_height_in": usable_height_in,
                    "rack_column_rows": rack_rows,
                    "orientation_mode": orientation_mode,
                    "notes": notes,
                },
            )

    return list_location_layouts(FilamentScope(scope.plugin))


def render_location_preview_png(
    scope,
    loc_pk: int,
    *,
    width: int = 900,
    height: int = 480,
    include_children: bool = True,
    show_overflow: bool = True,
) -> tuple[bytes, str]:
    """Render (and cache) the deterministic isometric PNG preview for a storage location."""
    loc = StockLocation.objects.filter(pk=int(loc_pk), structural=False).first()
    if loc is None:
        raise NotFound("That stock location does not exist.")

    width = max(240, min(1600, int(width)))
    height = max(160, min(1000, int(height)))

    index = dashboard.PartIndex(scope)
    part_ids = list(index.parts.keys())
    loc_ids = _location_tree_ids(loc.pk, include_children)
    items = list(
        StockItem.objects.filter(
            StockItem.IN_STOCK_FILTER,
            part_id__in=part_ids,
            location_id__in=loc_ids,
        ).select_related("part", "location")
    )
    rows = _build_inventory_rows(scope, items, index)
    layout_obj = LocationLayout.objects.filter(location_id=loc.pk).first()
    spool_dims, refill_dims = box_dims_settings(scope.plugin)

    shelf_res = shelf_layout.compute_shelf_layout(
        layout_obj or _serialize_layout(None, is_opened=scope.is_opened(loc.pk)),
        rows,
        spool_box_in=spool_dims,
        refill_box_in=refill_dims,
    )
    preview_hash = shelf_res["preview_hash"]
    if layout_obj is not None and layout_obj.cached_preview_hash != preview_hash:
        layout_obj.cached_preview_hash = preview_hash
        layout_obj.save(update_fields=["cached_preview_hash"])

    png_bytes = shelf_layout.render_isometric_png(
        shelf_res,
        width=width,
        height=height,
        show_overflow=show_overflow,
        cache_dir=ISO_PREVIEW_CACHE_DIR,
    )
    return png_bytes, preview_hash
