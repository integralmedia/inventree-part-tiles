"""Pluggable thermal label printer transports for bambu_collector.

All transports consume strict 1-bit PIL Images (mode='1', zero dithering) rendered at
exact native printer DPI so text and integer-module barcodes stay razor-sharp.
"""

from __future__ import annotations

import base64
import io
import os
import socket
import struct
import urllib.error
import urllib.parse
import urllib.request
from typing import NamedTuple


class PrintResult(NamedTuple):
    status: str  # "printed" | "queued_deferred" | "relay_pending" | "failed"
    detail: str = ""
    copies_sent: int = 0
    relay_payload_b64: str = ""
    device_address: str = ""


def _pack_1bit_rows(img_1bit, max_width_dots: int, *, justify: str = "center") -> tuple[list[bytes], int, int]:
    """Pack a 1-bit PIL Image (black=0, white=255) into thermal raster bytes (black=1 MSB-first).

    Returns ``(rows, offset_bytes, bytes_per_line)``.
    """
    mono = img_1bit.convert("1")
    w, h = mono.size
    if w > max_width_dots:
        # Crop strictly without resampling to preserve 1:1 dot sharpness
        crop_x = (w - max_width_dots) // 2 if justify == "center" else (w - max_width_dots if justify == "right" else 0)
        mono = mono.crop((crop_x, 0, crop_x + max_width_dots, h))
        w = max_width_dots
    bpl = (w + 7) // 8
    max_bytes = (max_width_dots + 7) // 8
    if justify == "right":
        offset_bytes = max(0, max_bytes - bpl)
    elif justify == "center":
        offset_bytes = max(0, (max_bytes - bpl) // 2)
    else:
        offset_bytes = 0

    raw_pixels = mono.load()
    rows: list[bytes] = []
    for y in range(h):
        row = bytearray(bpl)
        for x in range(w):
            # PIL mode '1': 0 is black, 255 is white
            if raw_pixels[x, y] == 0:
                row[x >> 3] |= 0x80 >> (x & 7)
        rows.append(bytes(row))
    return rows, offset_bytes, bpl


def encode_dymo_450_raster(
    img_1bit,
    *,
    roll: str,
    copies: int = 1,
    print_head_dots: int = 672,
) -> bytes:
    """Encode a 1-bit image into Dymo LabelWriter 450 Twin Turbo ESC/P raster bytes."""
    clean_copies = max(1, min(99, int(copies)))
    clean_roll = str(roll or "").strip().lower()
    if clean_roll not in ("left", "right"):
        raise ValueError("Select 'left' or 'right' roll for the Dymo LabelWriter 450 Twin Turbo.")

    mono = img_1bit.convert("1")
    w, h = mono.size
    if w > print_head_dots:
        crop_x = (w - print_head_dots) // 2
        mono = mono.crop((crop_x, 0, crop_x + print_head_dots, h))
        w = print_head_dots
    bpl = (w + 7) // 8
    max_bytes = (print_head_dots + 7) // 8
    offset_bytes = 0 if w <= 480 else max(0, (max_bytes - bpl) // 2)
    raw_pixels = mono.load()
    rows: list[bytes] = []
    for y in range(h):
        row = bytearray(bpl)
        for x in range(w):
            if raw_pixels[x, y] == 0:
                row[x >> 3] |= 0x80 >> (x & 7)
        rows.append(bytes(row))

    max_len = max(1200, h + 300)
    out = bytearray()
    # Sync sequence (100 ESC bytes / reset) to clear any partial buffer
    out.extend(b"\x1b" * 100)
    out.extend(b"\x1b@")
    # Select roll: '1' = left, '2' = right on Twin Turbo 450
    out.extend(b"\x1bq\x32" if clean_roll == "right" else b"\x1bq\x31")
    # Dot resolution: standard 300x300 dpi, dark density (ESC g verified on LW450 Twin Turbo)
    out.extend(b"\x1bh")
    out.extend(b"\x1bg")
    # Dot tab (horizontal offset in bytes) and bytes per line
    out.extend(b"\x1bB" + bytes([min(255, offset_bytes)]))
    out.extend(b"\x1bD" + bytes([min(255, bpl)]))
    # Max label length before feed-error
    out.extend(b"\x1bL" + max_len.to_bytes(2, "big", signed=False))

    for idx in range(clean_copies):
        for row in rows:
            out.append(0x16)  # SYN: uncompressed raster line
            out.extend(row)
        out.extend(b"\x1bE" if idx == clean_copies - 1 else b"\x1bG")

    return bytes(out)


def encode_brother_ql_raster(
    img_1bit,
    label_spec: dict,
    *,
    copies: int = 1,
    print_head_dots: int = 1296,
) -> bytes:
    """Encode a 1-bit image into Brother QL-1110NWBc raster bytes (300 DPI, auto-cut)."""
    clean_copies = max(1, min(99, int(copies)))
    rows, offset_bytes, bpl = _pack_1bit_rows(img_1bit, print_head_dots, justify="right")
    line_bytes = max(1, print_head_dots // 8)
    w_mm = int(round(float(label_spec.get("tape_width_mm") or 29)))
    h_mm = int(round(float(label_spec.get("tape_length_mm") or 0)))
    is_endless = str(label_spec.get("form_factor") or "") == "endless"
    media_type = 0x0A if is_endless else 0x0B

    out = bytearray()
    # Invalidate + initialize
    out.extend(b"\x00" * 400)
    out.extend(b"\x1b@")
    # Switch to raster graphics mode
    out.extend(b"\x1bia\x01")
    # Set media info (ESC i z)
    flags = 0x80 | 0x02 | 0x04 | (0x00 if is_endless else 0x08)
    out.extend(b"\x1biz")
    out.extend(bytes([flags, media_type, w_mm & 0xFF, (0 if is_endless else h_mm) & 0xFF]))
    out.extend(struct.pack("<I", len(rows)))
    out.extend(b"\x00\x00")
    # Auto-cut mode
    out.extend(b"\x1biM\x40")
    out.extend(b"\x1biA\x01")
    # Cut at end + expand mode
    out.extend(b"\x1biK\x08")
    feed_margin = max(0, min(255, int(label_spec.get("feed_margin_dots") or 0)))
    out.extend(b"\x1bid" + struct.pack("<H", feed_margin))

    left_pad = b"\x00" * max(0, min(line_bytes - bpl, offset_bytes))
    right_pad = b"\x00" * max(0, line_bytes - len(left_pad) - bpl)
    for copy_idx in range(clean_copies):
        for row in rows:
            padded = (left_pad + row + right_pad)[:line_bytes]
            out.extend(b"g\x00" + bytes([line_bytes]))
            out.extend(padded)
        # 0x0C = print without ending session, 0x1A = print & end
        out.append(0x1A if copy_idx == clean_copies - 1 else 0x0C)

    return bytes(out)


def _ipp_attr(tag: int, name: str, value: bytes) -> bytes:
    nb = name.encode("ascii")
    return bytes([tag]) + struct.pack(">H", len(nb)) + nb + struct.pack(">H", len(value)) + value


def build_ipp_print_job(uri: str, doc_bytes: bytes, *, job_name: str = "Filament Label", copies: int = 1, doc_format: str = "image/png") -> bytes:
    """Build a minimal IPP/1.1 Print-Job request payload."""
    clean_copies = max(1, min(99, int(copies)))
    buf = bytearray()
    # Version 1.1, Operation Print-Job (0x0002), request-id 1
    buf.extend(struct.pack(">BBHI", 1, 1, 0x0002, 1))
    # Operation attributes group (0x01)
    buf.append(0x01)
    buf.extend(_ipp_attr(0x47, "attributes-charset", b"utf-8"))
    buf.extend(_ipp_attr(0x48, "attributes-natural-language", b"en"))
    buf.extend(_ipp_attr(0x45, "printer-uri", uri.encode("utf-8")))
    buf.extend(_ipp_attr(0x42, "requesting-user-name", b"bambu-collector"))
    buf.extend(_ipp_attr(0x42, "job-name", job_name[:80].encode("utf-8")))
    buf.extend(_ipp_attr(0x49, "document-format", doc_format.encode("ascii")))
    # Job attributes group (0x02)
    buf.append(0x02)
    buf.extend(_ipp_attr(0x21, "copies", struct.pack(">i", clean_copies)))
    # End of attributes (0x03)
    buf.append(0x03)
    buf.extend(doc_bytes)
    return bytes(buf)


class PrintTransport:
    def send(self, printer_cfg: dict, profile: dict, label_spec: dict, img_1bit, *, copies: int = 1, job_name: str = "Filament Label") -> PrintResult:
        raise NotImplementedError


class DeferredTransport(PrintTransport):
    def send(self, printer_cfg, profile, label_spec, img_1bit, *, copies=1, job_name="Filament Label") -> PrintResult:
        return PrintResult(
            status="queued_deferred",
            detail=f"Rendered {copies} cop{'y' if copies == 1 else 'ies'} in deferred preview mode (no physical printer configured).",
            copies_sent=int(copies),
        )


class DymoUSBTransport(PrintTransport):
    def send(self, printer_cfg, profile, label_spec, img_1bit, *, copies=1, job_name="Filament Label") -> PrintResult:
        roll = str(printer_cfg.get("roll") or "").strip().lower()
        if roll not in ("left", "right"):
            return PrintResult(
                status="failed",
                detail="Select Left or Right roll for Dymo LabelWriter 450 Twin Turbo.",
            )
        head_dots = int(profile.get("print_head_dots") or 672)
        raster = encode_dymo_450_raster(img_1bit, roll=roll, copies=copies, print_head_dots=head_dots)
        device = str(printer_cfg.get("address") or "/dev/usb/lp0").strip() or "/dev/usb/lp0"
        mode = str(printer_cfg.get("transport") or "dymo_usb").strip().lower()

        if mode == "dymo_usb_pi":
            return PrintResult(
                status="relay_pending",
                detail=f"Ready to send {copies} cop{'y' if copies == 1 else 'ies'} ({len(raster)} bytes) to Pi USB {device} (roll: {roll}).",
                copies_sent=int(copies),
                relay_payload_b64=base64.b64encode(raster).decode("ascii"),
                device_address=device,
            )

        if not (device.startswith("/dev/usb/lp") or device.startswith("/dev/dymo")):
            return PrintResult(status="failed", detail=f"Invalid Dymo USB device path: {device}")
        if not os.path.exists(device):
            return PrintResult(status="failed", detail=f"Dymo USB device not found at {device}.")
        try:
            with open(device, "wb", buffering=0) as handle:
                handle.write(raster)
        except OSError as exc:
            return PrintResult(status="failed", detail=f"USB write failed ({device}): {exc}")
        return PrintResult(
            status="printed",
            detail=f"Sent {copies} cop{'y' if copies == 1 else 'ies'} to Dymo USB {device} (roll: {roll}).",
            copies_sent=int(copies),
            device_address=device,
        )


class BrotherQLNetworkTransport(PrintTransport):
    def send(self, printer_cfg, profile, label_spec, img_1bit, *, copies=1, job_name="Filament Label") -> PrintResult:
        raw_addr = str(printer_cfg.get("address") or "").strip()
        if not raw_addr:
            return PrintResult(status="failed", detail="Set the Brother QL printer IP/host in Label Printers settings.")
        if ":" in raw_addr:
            host, port_str = raw_addr.rsplit(":", 1)
            try:
                port = int(port_str)
            except ValueError:
                return PrintResult(status="failed", detail=f"Invalid port in printer address: {raw_addr}")
        else:
            host, port = raw_addr, 9100
        head_dots = int(profile.get("print_head_dots") or 1296)
        raster = encode_brother_ql_raster(img_1bit, label_spec, copies=copies, print_head_dots=head_dots)
        try:
            with socket.create_connection((host.strip("[]"), port), timeout=8.0) as sock:
                sock.settimeout(15.0)
                sock.sendall(raster)
        except OSError as exc:
            return PrintResult(status="failed", detail=f"Brother QL connection failed ({host}:{port}): {exc}")
        return PrintResult(
            status="printed",
            detail=f"Sent {copies} cop{'y' if copies == 1 else 'ies'} to Brother QL at {host}:{port}.",
            copies_sent=int(copies),
            device_address=f"{host}:{port}",
        )


class IPPCupsTransport(PrintTransport):
    def send(self, printer_cfg, profile, label_spec, img_1bit, *, copies=1, job_name="Filament Label") -> PrintResult:
        raw_uri = str(printer_cfg.get("address") or "").strip()
        if not raw_uri:
            return PrintResult(status="failed", detail="Set the IPP/CUPS printer URI in Label Printers settings.")
        if raw_uri.startswith("ipp://"):
            http_url = "http://" + raw_uri[6:]
            ipp_uri = raw_uri
        elif raw_uri.startswith("ipps://"):
            http_url = "https://" + raw_uri[7:]
            ipp_uri = raw_uri
        elif raw_uri.startswith(("http://", "https://")):
            http_url = raw_uri
            parsed = urllib.parse.urlparse(raw_uri)
            scheme = "ipps" if parsed.scheme == "https" else "ipp"
            ipp_uri = urllib.parse.urlunparse((scheme, parsed.netloc, parsed.path, "", "", ""))
        else:
            return PrintResult(status="failed", detail=f"Unsupported IPP URI: {raw_uri}")

        buf = io.BytesIO()
        img_1bit.save(buf, format="PNG")
        payload = build_ipp_print_job(ipp_uri, buf.getvalue(), job_name=job_name, copies=copies, doc_format="image/png")
        req = urllib.request.Request(http_url, data=payload, method="POST")
        req.add_header("Content-Type", "application/ipp")
        try:
            with urllib.request.urlopen(req, timeout=15.0) as resp:
                body = resp.read()
                if len(body) >= 4:
                    status_code = struct.unpack(">H", body[2:4])[0]
                    if status_code >= 0x0100:
                        return PrintResult(status="failed", detail=f"IPP printer rejected job (status 0x{status_code:04x}).")
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            return PrintResult(status="failed", detail=f"IPP submission failed ({http_url}): {exc}")
        return PrintResult(
            status="printed",
            detail=f"Submitted {copies} cop{'y' if copies == 1 else 'ies'} to IPP/CUPS queue.",
            copies_sent=int(copies),
            device_address=raw_uri,
        )


def get_transport(transport_name: str) -> PrintTransport:
    name = str(transport_name or "deferred").strip().lower()
    if name in ("dymo_usb", "dymo_usb_pi"):
        return DymoUSBTransport()
    if name == "brother_ql_net":
        return BrotherQLNetworkTransport()
    if name == "ipp_cups":
        return IPPCupsTransport()
    return DeferredTransport()
