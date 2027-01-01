"""Declarative label profiles, barcode encoders, markup compiler, and renderer."""

from .encoders import (
    code128_modules_to_bars,
    decode_code128,
    encode_code128,
    encode_qr_matrix,
)
from .markup import CompiledLabel, compile_label
from .profiles import (
    DEFAULT_BARCODE_FORMAT,
    BARCODE_FORMATS,
    build_reel_context,
    compute_bundle_version,
    format_barcode_payload,
    get_label_spec,
    get_printer_profile,
    list_profile_labels,
    load_printer_profiles,
    sample_reel_data,
    validate_printer_profile,
)
from .renderer import render_label_1bit, render_label_data_url, render_label_png

__all__ = [
    "BARCODE_FORMATS",
    "CompiledLabel",
    "DEFAULT_BARCODE_FORMAT",
    "build_reel_context",
    "code128_modules_to_bars",
    "compile_label",
    "compute_bundle_version",
    "decode_code128",
    "encode_code128",
    "encode_qr_matrix",
    "format_barcode_payload",
    "get_label_spec",
    "get_printer_profile",
    "list_profile_labels",
    "load_printer_profiles",
    "render_label_1bit",
    "render_label_data_url",
    "render_label_png",
    "sample_reel_data",
    "validate_printer_profile",
]
