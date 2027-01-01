"""Centralized label printers, declarative layouts, preview rendering, and print job queueing."""

from __future__ import annotations

import copy
import re

from django.db import transaction
from rest_framework.exceptions import NotFound, ValidationError

from .labels import (
    BARCODE_FORMATS,
    DEFAULT_BARCODE_FORMAT,
    compile_label,
    compute_bundle_version,
    get_label_spec,
    load_printer_profiles,
    render_label_data_url,
    sample_reel_data,
    validate_printer_profile,
)
from .models import CollectorCommand, FilamentReel, LabelLayout, LabelPrinter
from .scope import LABEL_SCAN_VERIFY_BATCH, LABEL_SCAN_VERIFY_SINGLE

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
VALID_TRANSPORTS = {c[0] for c in LabelPrinter.Transport.choices}
VALID_ROLLS = {"", "left", "right"}
VALID_BARCODE_FORMATS = {item["id"] for item in BARCODE_FORMATS}


def _bool_setting(plugin, key, default=False):
    try:
        return bool(plugin.get_setting(key))
    except Exception:
        return default


def _serialize_printer(row: LabelPrinter) -> dict:
    return {
        "id": row.pk,
        "slug": row.slug,
        "name": row.name,
        "profile_id": row.profile_id,
        "transport": row.transport,
        "address": row.address or "",
        "roll": row.roll or "left",
        "enabled": bool(row.enabled),
        "is_default": bool(row.is_default),
        "barcode_format": row.barcode_format or DEFAULT_BARCODE_FORMAT,
        "label_assignments": row.label_assignments if isinstance(row.label_assignments, dict) else {},
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def _default_virtual_printer() -> dict:
    return {
        "id": None,
        "slug": "default-dymo",
        "name": "Dymo LabelWriter 450 Twin Turbo (Pi USB)",
        "profile_id": "dymo_lw450_twin_turbo",
        "transport": LabelPrinter.Transport.DYMO_USB_PI,
        "address": "/dev/dymo-450-twin-turbo",
        "roll": "",
        "enabled": True,
        "is_default": True,
        "barcode_format": DEFAULT_BARCODE_FORMAT,
        "label_assignments": {
            "sealed": {"label_id": "30252", "length_mm": None},
            "opened": {"label_id": "30252", "length_mm": None},
        },
        "updated_at": None,
    }


def _clean_profile_for_bundle(profile: dict) -> dict:
    out = copy.deepcopy(profile)
    out.pop("source_path", None)
    return out


def build_label_bundle(plugin) -> dict:
    """Build the canonical versioned label bundle shared by Dashboard, collector, and Pi Readers."""
    base_profiles, errors = load_printer_profiles()
    profiles = {pid: _clean_profile_for_bundle(prof) for pid, prof in base_profiles.items()}

    # Apply DB layout overrides
    custom_layouts = []
    for row in LabelLayout.objects.order_by("profile_id", "label_id"):
        custom_layouts.append({
            "profile_id": row.profile_id,
            "label_id": row.label_id,
            "name": row.name,
            "enabled": bool(row.enabled),
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "updated_by_name": row.updated_by_name,
        })
        if not row.enabled:
            continue
        prof = profiles.get(row.profile_id)
        if prof is None or not isinstance(row.definition, dict):
            continue
        labels = prof.get("labels") or []
        replaced = False
        for idx, existing in enumerate(labels):
            if existing.get("id") == row.label_id:
                merged = copy.deepcopy(row.definition)
                merged["id"] = row.label_id
                labels[idx] = merged
                replaced = True
                break
        if not replaced:
            new_lbl = copy.deepcopy(row.definition)
            new_lbl["id"] = row.label_id
            labels.append(new_lbl)
        prof["labels"] = labels

    printers = [_serialize_printer(row) for row in LabelPrinter.objects.order_by("-is_default", "name", "slug")]
    if not printers:
        printers = [_default_virtual_printer()]

    policy = {
        "scan_verify_single": _bool_setting(plugin, LABEL_SCAN_VERIFY_SINGLE, True),
        "scan_verify_batch": _bool_setting(plugin, LABEL_SCAN_VERIFY_BATCH, False),
    }
    version = compute_bundle_version(profiles, printers, policy)
    return {
        "layout_version": version,
        "profiles": profiles,
        "printers": printers,
        "policy": policy,
        "custom_layouts": custom_layouts,
        "barcode_formats": BARCODE_FORMATS,
        "profile_errors": errors,
    }


def _resolve_target(bundle: dict, data: dict):
    printers = bundle.get("printers") or []
    printer_key = str(data.get("printer") or data.get("printer_id") or "").strip()
    printer = None
    if printer_key:
        for p in printers:
            if str(p.get("slug")) == printer_key or (p.get("id") is not None and str(p.get("id")) == printer_key):
                printer = p
                break
    if printer is None:
        printer = next((p for p in printers if p.get("is_default") and p.get("enabled", True)), None)
    if printer is None:
        printer = next((p for p in printers if p.get("enabled", True)), printers[0] if printers else _default_virtual_printer())

    roll = str(data.get("roll") or printer.get("roll") or "").strip().lower()
    if printer.get("profile_id") == "dymo_lw450_twin_turbo" and roll not in ("left", "right"):
        raise ValidationError({"roll": "Select Left or Right roll for Dymo LabelWriter 450 Twin Turbo."})

    profiles = bundle.get("profiles") or {}
    profile_id = str(data.get("profile_id") or printer.get("profile_id") or "").strip()
    profile = profiles.get(profile_id)
    if profile is None and profiles:
        profile = next(iter(profiles.values()))
        profile_id = profile["id"]
    if profile is None:
        raise ValidationError({"profile_id": "No label printer profiles are available."})

    context = str(data.get("context") or "reel").strip().lower()
    assigns = printer.get("label_assignments") or {}
    assigned = assigns.get(context) or assigns.get("reel") or {}
    label_id = str(data.get("label_id") or assigned.get("label_id") or profile.get("default_label_id") or "").strip()
    spec = get_label_spec(profile, label_id)
    if spec is None:
        raise ValidationError({"label_id": f"Label '{label_id}' not found in profile '{profile_id}'."})

    raw_len = data.get("length_mm", assigned.get("length_mm"))
    length_mm = None
    if raw_len not in (None, "", 0, "0"):
        try:
            length_mm = max(15.0, min(500.0, float(raw_len)))
        except (TypeError, ValueError):
            length_mm = None

    b_fmt = str(data.get("barcode_format") or printer.get("barcode_format") or DEFAULT_BARCODE_FORMAT).strip().lower()
    if b_fmt not in VALID_BARCODE_FORMATS:
        b_fmt = DEFAULT_BARCODE_FORMAT

    roll = str(data.get("roll") or printer.get("roll") or "left").strip().lower()
    if roll not in ("left", "right"):
        roll = "left"

    return printer, profile, spec, length_mm, b_fmt, roll


def _resolve_items_for_render(scope, data: dict) -> list[tuple[dict, dict]]:
    """Build (reel_dict, fil_dict) pairs from reel codes or raw item dicts."""
    from . import dashboard

    raw_codes = data.get("codes") or data.get("reel_codes")
    if isinstance(raw_codes, list) and raw_codes:
        pairs = []
        for code in raw_codes[:100]:
            c = str(code or "").strip().upper()
            reel = FilamentReel.objects.select_related("stock_item__part", "stock_item__location").filter(code=c).first()
            if reel is None:
                continue
            payload = dashboard.reel_payload(reel, scope)
            chain = dashboard.part_lineage(reel.part_pk)
            fil_info = dashboard.reel_filament(chain, scope.category)
            fil = {
                "brand": fil_info.get("brand") or "",
                "type": fil_info.get("type") or "",
                "colour": fil_info.get("colour") or "",
                "code": fil_info.get("code") or "",
                "hex": fil_info.get("hex") or payload.get("hex") or "",
                "title": fil_info.get("title") or reel.part_name,
                "part_name": reel.part_name,
            }
            pairs.append((payload, fil))
        if pairs:
            return pairs

    raw_items = data.get("items")
    if isinstance(raw_items, list) and raw_items:
        pairs = []
        for entry in raw_items[:100]:
            if not isinstance(entry, dict):
                continue
            if "reel" in entry and isinstance(entry["reel"], dict):
                pairs.append((entry["reel"], entry.get("filament") or {}))
            else:
                pairs.append((entry, entry.get("filament") or {}))
        if pairs:
            return pairs

    return [sample_reel_data()]


def render_preview(plugin, scope, data: dict) -> dict:
    import base64 as _b64
    import io as _io
    from PIL import Image
    from .labels import render_label_png
    from .labels.twoup import DEFAULT_2UP_GAP_PX, compose_2up_image, pair_2up_items

    bundle = build_label_bundle(plugin)
    printer, profile, spec, length_mm, b_fmt, roll = _resolve_target(bundle, data)
    pairs = _resolve_items_for_render(scope, data)
    is_2up = int(spec.get("up") or 1) == 2
    pair_mode = str(data.get("pair_mode") or "duplicate").strip().lower()
    if pair_mode not in ("duplicate", "sequential"):
        pair_mode = "duplicate"
    copies = max(1, min(99, int(data.get("copies", 1) or 1)))
    previews = []

    if is_2up:
        gap_px = int(spec.get("gap_px") or DEFAULT_2UP_GAP_PX)
        rows = pair_2up_items(pairs, copies=copies, mode=pair_mode)
        for (lr, lf), (rr, rf) in rows:
            cl = compile_label(profile, spec, lr, lf, purpose="reel", barcode_format=b_fmt, length_mm=length_mm)
            cr = compile_label(profile, spec, rr, rf, purpose="reel", barcode_format=b_fmt, length_mm=length_mm)
            l_img = Image.open(_io.BytesIO(render_label_png(cl, show_guides=False, show_margins=False, apply_print_rotation=False, monochrome=True)))
            r_img = Image.open(_io.BytesIO(render_label_png(cr, show_guides=False, show_margins=False, apply_print_rotation=False, monochrome=True)))
            comp_img = compose_2up_image(l_img, r_img, gap_px=gap_px, draw_guides=True)
            buf = _io.BytesIO()
            comp_img.save(buf, format="PNG")
            l_code = lr.get("code") or ""
            r_code = rr.get("code") or ""
            previews.append({
                "code": l_code if l_code == r_code else f"{l_code} | {r_code}",
                "data_url": f"data:image/png;base64,{_b64.b64encode(buf.getvalue()).decode('ascii')}",
                "width_px": comp_img.width,
                "height_px": comp_img.height,
                "dpi": cl.dpi,
                "size_text": f"2-Up {cl.size_text}",
                "barcode_data": f"{cl.barcode_data} | {cr.barcode_data}" if l_code != r_code else cl.barcode_data,
                "warnings": list(dict.fromkeys(cl.warnings + cr.warnings)),
                "up": 2,
            })
    else:
        for reel_dict, fil_dict in pairs:
            compiled = compile_label(
                profile,
                spec,
                reel_dict,
                fil_dict,
                purpose="reel",
                barcode_format=b_fmt,
                length_mm=length_mm,
            )
            data_url = render_label_data_url(
                compiled,
                show_guides=bool(data.get("show_guides", False)),
                show_margins=bool(data.get("show_margins", False)),
                apply_print_rotation=False,
                monochrome=True,
                max_preview_dim=900,
            )
            previews.append({
                "code": reel_dict.get("code") or "",
                "data_url": data_url,
                "width_px": compiled.width_px,
                "height_px": compiled.height_px,
                "dpi": compiled.dpi,
                "size_text": compiled.size_text,
                "barcode_data": compiled.barcode_data,
                "warnings": compiled.warnings,
                "up": 1,
            })
    return {
        "layout_version": bundle["layout_version"],
        "printer": printer,
        "profile_id": profile["id"],
        "profile_name": profile["name"],
        "label_id": spec["id"],
        "label_name": spec.get("name") or spec["id"],
        "barcode_format": b_fmt,
        "roll": roll,
        "up": 2 if is_2up else 1,
        "pair_mode": pair_mode,
        "previews": previews,
    }


def queue_dashboard_print(plugin, scope, user, data: dict) -> dict:
    from . import printers

    bundle = build_label_bundle(plugin)
    printer, profile, spec, length_mm, b_fmt, roll = _resolve_target(bundle, data)
    pairs = _resolve_items_for_render(scope, data)
    try:
        copies = max(1, min(99, int(data.get("copies", 1))))
    except (TypeError, ValueError):
        raise ValidationError({"copies": "Enter a print quantity between 1 and 99."})
    context = str(data.get("context") or "reel").strip().lower()
    if context not in ("sealed", "opened", "reel", "test"):
        context = "reel"
    pair_mode = str(data.get("pair_mode") or "duplicate").strip().lower()
    if pair_mode not in ("duplicate", "sequential"):
        pair_mode = "duplicate"

    job_payload = {
        "printer_slug": printer.get("slug"),
        "profile_id": profile["id"],
        "label_id": spec["id"],
        "length_mm": length_mm,
        "barcode_format": b_fmt,
        "roll": roll,
        "context": context,
        "copies": copies,
        "pair_mode": pair_mode,
        "layout_version": bundle["layout_version"],
        "items": [{"reel": r, "filament": f} for r, f in pairs],
    }
    cmd = printers.queue_command(
        user,
        "label_print",
        job_payload,
        message=f"Print {len(pairs)} label(s) × {copies} on {printer.get('name')} ({spec['id']})",
    )
    return {
        "command_id": cmd.pk,
        "status": cmd.status,
        "layout_version": bundle["layout_version"],
        "printer_name": printer.get("name"),
        "label_id": spec["id"],
        "copies": copies,
        "item_count": len(pairs),
        "transport": printer.get("transport"),
    }


def get_print_job_status(command_id: int) -> dict:
    cmd = CollectorCommand.objects.filter(pk=int(command_id), kind="label_print").first()
    if cmd is None:
        raise NotFound("Print job not found.")
    return {
        "command_id": cmd.pk,
        "status": cmd.status,
        "result": cmd.result if isinstance(cmd.result, dict) else {},
        "error": cmd.error or "",
        "created_at": cmd.created_at.isoformat() if cmd.created_at else None,
        "completed_at": cmd.completed_at.isoformat() if cmd.completed_at else None,
    }


@transaction.atomic
def save_label_printer(plugin, user, data: dict) -> dict:
    name = str(data.get("name") or "").strip()[:100]
    if not name:
        raise ValidationError({"name": "Enter a printer name."})
    raw_slug = str(data.get("slug") or "").strip().lower()
    if not raw_slug:
        raw_slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")[:48] or "printer"
    if not SLUG_RE.match(raw_slug):
        raise ValidationError({"slug": "Use lowercase letters, digits, hyphens, or underscores."})

    profiles, _ = load_printer_profiles()
    profile_id = str(data.get("profile_id") or "dymo_lw450_twin_turbo").strip()
    if profile_id not in profiles:
        raise ValidationError({"profile_id": f"Unknown printer profile '{profile_id}'."})

    transport = str(data.get("transport") or ("dymo_usb_pi" if profile_id == "dymo_lw450_twin_turbo" else "deferred")).strip().lower()
    if transport not in VALID_TRANSPORTS:
        raise ValidationError({"transport": f"Unsupported transport '{transport}'."})
    if profile_id == "dymo_lw450_twin_turbo" and transport not in (LabelPrinter.Transport.DYMO_USB_PI, LabelPrinter.Transport.DYMO_USB):
        raise ValidationError({"transport": "Dymo LabelWriter 450 Twin Turbo only supports USB connections (dymo_usb_pi or dymo_usb)."})

    roll = str(data.get("roll") or "").strip().lower()
    if profile_id == "dymo_lw450_twin_turbo" and roll not in ("left", "right"):
        raise ValidationError({"roll": "Select Left or Right roll for Dymo LabelWriter 450 Twin Turbo."})
    if roll not in VALID_ROLLS:
        raise ValidationError({"roll": "Choose left or right."})

    barcode_format = str(data.get("barcode_format") or DEFAULT_BARCODE_FORMAT).strip().lower()
    if barcode_format not in VALID_BARCODE_FORMATS:
        barcode_format = DEFAULT_BARCODE_FORMAT

    assignments = data.get("label_assignments")
    if not isinstance(assignments, dict):
        assignments = {}

    pk = data.get("id")
    if pk not in (None, ""):
        printer = LabelPrinter.objects.select_for_update().filter(pk=int(pk)).first()
        if printer is None:
            raise NotFound("Label printer not found.")
    else:
        printer = LabelPrinter.objects.select_for_update().filter(slug=raw_slug).first() or LabelPrinter(slug=raw_slug)

    printer.slug = raw_slug
    printer.name = name
    printer.profile_id = profile_id
    printer.transport = transport
    printer.address = str(data.get("address") or "").strip()[:255]
    printer.roll = roll or "left"
    printer.enabled = bool(data.get("enabled", True))
    printer.barcode_format = barcode_format
    printer.label_assignments = assignments
    make_default = bool(data.get("is_default", False))
    if not LabelPrinter.objects.exclude(pk=printer.pk).filter(is_default=True).exists():
        make_default = True
    printer.is_default = make_default
    printer.save()
    if make_default:
        LabelPrinter.objects.exclude(pk=printer.pk).filter(is_default=True).update(is_default=False)
    return build_label_bundle(plugin)


@transaction.atomic
def delete_label_printer(plugin, pk: int) -> dict:
    printer = LabelPrinter.objects.select_for_update().filter(pk=int(pk)).first()
    if printer is None:
        raise NotFound("Label printer not found.")
    was_default = printer.is_default
    printer.delete()
    if was_default:
        nxt = LabelPrinter.objects.order_by("name", "pk").first()
        if nxt is not None:
            nxt.is_default = True
            nxt.save(update_fields=["is_default"])
    return build_label_bundle(plugin)


@transaction.atomic
def save_label_layout(plugin, user, data: dict) -> dict:
    profile_id = str(data.get("profile_id") or "").strip()
    label_id = str(data.get("label_id") or "").strip()
    definition = data.get("definition")
    if not profile_id or not label_id or not isinstance(definition, dict):
        raise ValidationError({"detail": "Provide profile_id, label_id, and a JSON definition object."})

    profiles, _ = load_printer_profiles()
    profile = profiles.get(profile_id)
    if profile is None:
        raise ValidationError({"profile_id": f"Unknown printer profile '{profile_id}'."})

    test_profile = copy.deepcopy(profile)
    test_lbl = copy.deepcopy(definition)
    test_lbl["id"] = label_id
    test_profile["labels"] = [test_lbl]
    test_profile["default_label_id"] = label_id
    ok, errs = validate_printer_profile(test_profile)
    if not ok:
        raise ValidationError({"definition": "; ".join(errs)})

    LabelLayout.objects.update_or_create(
        profile_id=profile_id,
        label_id=label_id,
        defaults={
            "name": str(test_lbl.get("name") or label_id)[:120],
            "definition": test_lbl,
            "enabled": bool(data.get("enabled", True)),
            "updated_by_name": getattr(user, "username", "") or "",
        },
    )
    return build_label_bundle(plugin)


@transaction.atomic
def reset_label_layout(plugin, data: dict) -> dict:
    profile_id = str(data.get("profile_id") or "").strip()
    label_id = str(data.get("label_id") or "").strip()
    if not profile_id or not label_id:
        raise ValidationError({"detail": "Provide profile_id and label_id."})
    LabelLayout.objects.filter(profile_id=profile_id, label_id=label_id).delete()
    return build_label_bundle(plugin)
