"""SQLite-backed label bundle cache, print job history, and 1-bit rendering/dispatch for bambu_collector."""

from __future__ import annotations

import copy
import json
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone

from .labels import (
    DEFAULT_BARCODE_FORMAT,
    compile_label,
    compute_bundle_version,
    get_label_spec,
    load_printer_profiles,
    render_label_1bit,
    render_label_data_url,
    sample_reel_data,
)
from .labels.transports import get_transport

MAX_JOBS = 200


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _builtin_default_bundle() -> dict:
    profiles, errors = load_printer_profiles()
    cleaned = {}
    for pid, prof in profiles.items():
        p = copy.deepcopy(prof)
        p.pop("source_path", None)
        cleaned[pid] = p
    printers = [{
        "id": None,
        "slug": "default-dymo",
        "name": "Dymo LabelWriter 450 Twin Turbo (Pi USB)",
        "profile_id": "dymo_lw450_twin_turbo",
        "transport": "dymo_usb_pi",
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
    }]
    policy = {"scan_verify_single": True, "scan_verify_batch": False}
    return {
        "layout_version": compute_bundle_version(cleaned, printers, policy),
        "profiles": cleaned,
        "printers": printers,
        "policy": policy,
        "custom_layouts": [],
        "profile_errors": errors,
    }


class LabelStore:
    """Thread-safe persistent label bundle and print job log."""

    def __init__(self, path: str):
        self.path = path
        self._lock = threading.Lock()
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS bundle (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    layout_version TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS print_jobs (
                    job_id TEXT PRIMARY KEY,
                    source TEXT NOT NULL,
                    context TEXT NOT NULL,
                    printer_slug TEXT NOT NULL,
                    printer_name TEXT NOT NULL,
                    profile_id TEXT NOT NULL,
                    label_id TEXT NOT NULL,
                    copies INTEGER NOT NULL,
                    item_count INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    detail TEXT NOT NULL,
                    device_address TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT
                );
                """
            )
            self._conn.commit()
            cur = self._conn.execute("SELECT payload_json FROM bundle WHERE id = 1").fetchone()
            if cur is None:
                default_bundle = _builtin_default_bundle()
                self._conn.execute(
                    "INSERT INTO bundle (id, layout_version, payload_json, updated_at) VALUES (1, ?, ?, ?)",
                    (default_bundle["layout_version"], json.dumps(default_bundle), _utc_now()),
                )
                self._conn.commit()

    def get_bundle(self) -> dict:
        with self._lock:
            row = self._conn.execute("SELECT payload_json FROM bundle WHERE id = 1").fetchone()
        if row is None:
            return _builtin_default_bundle()
        return json.loads(row["payload_json"])

    @property
    def layout_version(self) -> str:
        with self._lock:
            row = self._conn.execute("SELECT layout_version FROM bundle WHERE id = 1").fetchone()
        return row["layout_version"] if row else ""

    def update_bundle(self, incoming: dict | None) -> tuple[bool, str]:
        """Update cached bundle if incoming has a new layout_version. Returns (changed, version)."""
        if not isinstance(incoming, dict) or not incoming.get("profiles"):
            return False, self.layout_version
        new_ver = str(incoming.get("layout_version") or "").strip()
        if not new_ver:
            new_ver = compute_bundle_version(
                incoming.get("profiles") or {},
                incoming.get("printers") or [],
                incoming.get("policy") or {},
            )
        bundle = dict(incoming)
        bundle["layout_version"] = new_ver
        with self._lock:
            cur = self._conn.execute("SELECT layout_version FROM bundle WHERE id = 1").fetchone()
            if cur and cur["layout_version"] == new_ver:
                return False, new_ver
            self._conn.execute(
                "INSERT OR REPLACE INTO bundle (id, layout_version, payload_json, updated_at) VALUES (1, ?, ?, ?)",
                (new_ver, json.dumps(bundle), _utc_now()),
            )
            self._conn.commit()
        return True, new_ver

    def record_job(self, job: dict) -> dict:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO print_jobs
                (job_id, source, context, printer_slug, printer_name, profile_id, label_id,
                 copies, item_count, status, detail, device_address, created_at, completed_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    job["job_id"], job["source"], job["context"], job["printer_slug"], job["printer_name"],
                    job["profile_id"], job["label_id"], int(job["copies"]), int(job["item_count"]),
                    job["status"], job.get("detail", ""), job.get("device_address", ""),
                    job["created_at"], job.get("completed_at"),
                ),
            )
            # Prune old jobs
            self._conn.execute(
                "DELETE FROM print_jobs WHERE job_id NOT IN (SELECT job_id FROM print_jobs ORDER BY created_at DESC LIMIT ?)",
                (MAX_JOBS,),
            )
            self._conn.commit()
        return job

    def update_job_status(self, job_id: str, status: str, detail: str = "") -> dict | None:
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                "UPDATE print_jobs SET status = ?, detail = ?, completed_at = ? WHERE job_id = ?",
                (status, str(detail or "")[:250], now, job_id),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM print_jobs WHERE job_id = ?", (job_id,)).fetchone()
        return dict(row) if row else None

    def list_jobs(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM print_jobs ORDER BY created_at DESC LIMIT ?",
                (max(1, min(MAX_JOBS, int(limit))),),
            ).fetchall()
        return [dict(r) for r in rows]


def _resolve_target(bundle: dict, req: dict):
    printers = bundle.get("printers") or []
    wanted = str(req.get("printer_slug") or req.get("printer_id") or req.get("printer") or "").strip()
    printer = None
    if wanted:
        for p in printers:
            if str(p.get("slug")) == wanted or (p.get("id") is not None and str(p.get("id")) == wanted):
                printer = p
                break
    if printer is None:
        printer = next((p for p in printers if p.get("is_default") and p.get("enabled", True)), None)
    if printer is None:
        printer = printers[0] if printers else _builtin_default_bundle()["printers"][0]

    profiles = bundle.get("profiles") or {}
    profile_id = str(req.get("profile_id") or printer.get("profile_id") or "").strip()
    profile = profiles.get(profile_id)
    if profile is None and profiles:
        profile = next(iter(profiles.values()))
        profile_id = profile["id"]
    if profile is None:
        raise ValueError("No printer profiles available in label bundle.")

    context = str(req.get("context") or "reel").strip().lower()
    assigns = printer.get("label_assignments") or {}
    assigned = assigns.get(context) or assigns.get("reel") or {}
    label_id = str(req.get("label_id") or assigned.get("label_id") or profile.get("default_label_id") or "").strip()
    spec = get_label_spec(profile, label_id)
    if spec is None:
        raise ValueError(f"Label '{label_id}' not found in profile '{profile_id}'.")

    raw_len = req.get("length_mm", assigned.get("length_mm"))
    length_mm = None
    if raw_len not in (None, "", 0, "0"):
        try:
            length_mm = max(15.0, min(500.0, float(raw_len)))
        except (TypeError, ValueError):
            length_mm = None

    b_fmt = str(req.get("barcode_format") or printer.get("barcode_format") or DEFAULT_BARCODE_FORMAT).strip().lower()
    roll = str(req.get("roll") or printer.get("roll") or "left").strip().lower()
    if roll not in ("left", "right"):
        roll = "left"

    eff_printer = dict(printer)
    eff_printer["roll"] = roll
    if req.get("transport"):
        eff_printer["transport"] = str(req["transport"]).strip().lower()
    if req.get("address"):
        eff_printer["address"] = str(req["address"]).strip()
    return eff_printer, profile, spec, length_mm, b_fmt, context


def _extract_pairs(req: dict) -> list[tuple[dict, dict]]:
    raw_items = req.get("items")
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


def render_items(store: LabelStore, req: dict) -> dict:
    import base64 as _b64
    import io as _io
    from PIL import Image
    from .labels import render_label_png
    from .labels.twoup import DEFAULT_2UP_GAP_PX, compose_2up_image, pair_2up_items

    bundle = store.get_bundle()
    printer, profile, spec, length_mm, b_fmt, _ = _resolve_target(bundle, req)
    pairs = _extract_pairs(req)
    is_2up = int(spec.get("up") or 1) == 2
    pair_mode = str(req.get("pair_mode") or "duplicate").strip().lower()
    if pair_mode not in ("duplicate", "sequential"):
        pair_mode = "duplicate"
    copies = max(1, min(99, int(req.get("copies", 1) or 1)))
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
                profile, spec, reel_dict, fil_dict,
                purpose="reel", barcode_format=b_fmt, length_mm=length_mm,
            )
            data_url = render_label_data_url(
                compiled,
                show_guides=bool(req.get("show_guides", False)),
                show_margins=bool(req.get("show_margins", False)),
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
        "label_id": spec["id"],
        "barcode_format": b_fmt,
        "up": 2 if is_2up else 1,
        "pair_mode": pair_mode,
        "previews": previews,
    }


def execute_print_job(store: LabelStore, req: dict, *, source: str = "pi_reader") -> dict:
    from .labels.twoup import DEFAULT_2UP_GAP_PX, compose_2up_image, pair_2up_items

    bundle = store.get_bundle()
    printer, profile, spec, length_mm, b_fmt, context = _resolve_target(bundle, req)
    pairs = _extract_pairs(req)
    copies = max(1, min(99, int(req.get("copies", 1))))
    is_2up = int(spec.get("up") or 1) == 2
    pair_mode = str(req.get("pair_mode") or "duplicate").strip().lower()
    if pair_mode not in ("duplicate", "sequential"):
        pair_mode = "duplicate"
    transport = get_transport(printer.get("transport") or "deferred")
    job_id = uuid.uuid4().hex[:16]
    created_at = _utc_now()

    statuses = []
    details = []
    relay_jobs = []
    device_addr = str(printer.get("address") or "")

    if is_2up:
        gap_px = int(spec.get("gap_px") or DEFAULT_2UP_GAP_PX)
        rows = pair_2up_items(pairs, copies=copies, mode=pair_mode)
        for (lr, lf), (rr, rf) in rows:
            cl = compile_label(profile, spec, lr, lf, purpose="reel", barcode_format=b_fmt, length_mm=length_mm)
            cr = compile_label(profile, spec, rr, rf, purpose="reel", barcode_format=b_fmt, length_mm=length_mm)
            l_1bit = render_label_1bit(cl, apply_print_rotation=False)
            r_1bit = render_label_1bit(cr, apply_print_rotation=False)
            row_1bit = compose_2up_image(l_1bit, r_1bit, gap_px=gap_px, draw_guides=False)
            code_tag = f"{lr.get('code') or ''}+{rr.get('code') or ''}"
            res = transport.send(
                printer, profile, spec, row_1bit,
                copies=1, job_name=f"2-Up {code_tag}",
            )
            statuses.append(res.status)
            if res.detail:
                details.append(res.detail)
            if res.device_address:
                device_addr = res.device_address
            if res.relay_payload_b64:
                relay_jobs.append({
                    "code": code_tag,
                    "device_address": res.device_address,
                    "payload_b64": res.relay_payload_b64,
                })
    else:
        for reel_dict, fil_dict in pairs:
            compiled = compile_label(
                profile, spec, reel_dict, fil_dict,
                purpose="reel", barcode_format=b_fmt, length_mm=length_mm,
            )
            img_1bit = render_label_1bit(compiled, apply_print_rotation=True)
            res = transport.send(
                printer, profile, spec, img_1bit,
                copies=copies, job_name=f"Reel {reel_dict.get('code') or 'label'}",
            )
            statuses.append(res.status)
            if res.detail:
                details.append(res.detail)
            if res.device_address:
                device_addr = res.device_address
            if res.relay_payload_b64:
                relay_jobs.append({
                    "code": reel_dict.get("code") or "",
                    "device_address": res.device_address,
                    "payload_b64": res.relay_payload_b64,
                })

    if "failed" in statuses:
        final_status = "failed"
    elif "relay_pending" in statuses:
        final_status = "relay_pending"
    elif "queued_deferred" in statuses:
        final_status = "queued_deferred"
    else:
        final_status = "printed"

    job = {
        "job_id": job_id,
        "source": source,
        "context": context,
        "printer_slug": str(printer.get("slug") or ""),
        "printer_name": str(printer.get("name") or ""),
        "profile_id": profile["id"],
        "label_id": spec["id"],
        "copies": copies,
        "item_count": len(pairs),
        "status": final_status,
        "detail": (details[0] if details else f"{len(pairs)} label(s) × {copies}")[:250],
        "device_address": device_addr,
        "created_at": created_at,
        "completed_at": None if final_status == "relay_pending" else _utc_now(),
    }
    store.record_job(job)
    out = dict(job)
    out["layout_version"] = bundle["layout_version"]
    if relay_jobs:
        out["relay_jobs"] = relay_jobs
    return out
