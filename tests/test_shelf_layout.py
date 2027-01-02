"""Unit tests for shelf_layout.py (rainbow sorter, 3D packing solver, variable-row rack,
and cached Pillow isometric PNG renderer) plus LocationLayout / FilamentReel model checks.
"""

from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import sys
import tempfile
import unittest

# Support running both inside InvenTree's Django test runner and standalone on hosts without Django.
_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(_PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(_PLUGIN_ROOT))

try:
    from tile_view_plugin import shelf_layout as sl
    _HAS_DJANGO = True
except ModuleNotFoundError:
    _HAS_DJANGO = False
    _spec = importlib.util.spec_from_file_location(
        "tile_view_plugin_shelf_layout",
        _PLUGIN_ROOT / "tile_view_plugin" / "shelf_layout.py",
    )
    assert _spec is not None and _spec.loader is not None
    sl = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sl)


def _make_item(
    *,
    stock_pk: int,
    kind: str = "spool",
    mat_type: str = "PLA Basic",
    colour: str = "Black",
    hex_val: str = "#111111",
    reel_code: str | None = None,
    quantity: float = 1.0,
    head: int | None = None,
    brand: str = "Bambu Lab",
    counted: bool = True,
    needs_review: bool = False,
    rfid_state: str = "linked",
) -> dict:
    return {
        "row_key": f"reel:{reel_code}" if reel_code else f"stock:{stock_pk}",
        "stock_pk": stock_pk,
        "part_pk": (head or stock_pk) * 10 + (1 if kind == "spool" else 2),
        "head": head,
        "kind": kind,
        "type": mat_type,
        "brand": brand,
        "colour": colour,
        "hex": hex_val,
        "title": f"{brand} - {mat_type} - {colour}",
        "reel_code": reel_code,
        "quantity": quantity,
        "sealed": True,
        "counted": counted,
        "needs_review": needs_review,
        "rfid_state": rfid_state,
    }


def _assert_no_3d_overlaps(test_case: unittest.TestCase, placements: list[dict]) -> None:
    eps = 1e-3
    for i, a in enumerate(placements):
        for b in placements[i + 1:]:
            ox = min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])
            oy = min(a["y"] + a["d"], b["y"] + b["d"]) - max(a["y"], b["y"])
            oz = min(a["z"] + a["h"], b["z"] + b["h"]) - max(a["z"], b["z"])
            if ox > eps and oy > eps and oz > eps:
                test_case.fail(f"3D box overlap between {a['id']} ({a}) and {b['id']} ({b})")


class ShelfLayoutEngineTests(unittest.TestCase):
    def setUp(self):
        sl.clear_preview_cache()

    def test_parse_box_dims_and_rack_rows(self):
        self.assertEqual(sl.parse_box_dims("8.5,8.5,2.75"), (8.5, 8.5, 2.75))
        self.assertEqual(sl.parse_box_dims("7.25x7.25x2.5"), (7.25, 7.25, 2.5))
        self.assertEqual(sl.parse_box_dims([9, 9, 3]), (9.0, 9.0, 3.0))
        self.assertEqual(sl.parse_box_dims("bad", sl.DEFAULT_REFILL_BOX_IN), sl.DEFAULT_REFILL_BOX_IN)
        self.assertEqual(sl.parse_box_dims("8.5,-1,2.75", sl.DEFAULT_SPOOL_BOX_IN), sl.DEFAULT_SPOOL_BOX_IN)

        self.assertEqual(sl.normalize_rack_column_rows([10, 8, 5]), [10, 8, 5])
        self.assertEqual(sl.normalize_rack_column_rows("10, 8, 5"), [10, 8, 5])
        self.assertEqual(sl.normalize_rack_column_rows([]), [10])
        self.assertEqual(sl.normalize_rack_column_rows([0, -2, "x"]), [10])

    def test_rainbow_color_sort_split_neutrals_and_crimson_wrap(self):
        samples = [
            ("Brown", "#795548"),
            ("Black", "#000000"),
            ("Blue", "#228BE6"),
            ("White", "#FFFFFF"),
            ("Green", "#2F9E44"),
            ("Unknown", ""),
            ("Red", "#E03131"),
            ("Light Gray", "#CED4DA"),
            ("Yellow", "#FAB005"),
            ("Purple", "#7950F2"),
            ("Crimson", "#CC0011"),
            ("Orange", "#FD7E14"),
            ("Dark Gray", "#495057"),
            ("Pink", "#F06595"),
            ("Warm White", "#F8F4EC"),
            ("Cyan", "#15AABF"),
        ]
        ordered = [name for name, _hx in sorted(samples, key=lambda pair: sl.color_sort_key(pair[1], pair[0]))]

        # Light neutrals first
        self.assertLess(ordered.index("White"), ordered.index("Red"))
        self.assertLess(ordered.index("Warm White"), ordered.index("Red"))

        # Chromatic rainbow order: Crimson/Red -> Orange -> Yellow -> Green -> Cyan -> Blue -> Purple -> Pink
        self.assertLess(ordered.index("Crimson"), ordered.index("Orange"))
        self.assertLess(ordered.index("Red"), ordered.index("Orange"))
        self.assertLess(ordered.index("Orange"), ordered.index("Yellow"))
        self.assertLess(ordered.index("Yellow"), ordered.index("Green"))
        self.assertLess(ordered.index("Green"), ordered.index("Cyan"))
        self.assertLess(ordered.index("Cyan"), ordered.index("Blue"))
        self.assertLess(ordered.index("Blue"), ordered.index("Purple"))
        self.assertLess(ordered.index("Purple"), ordered.index("Pink"))

        # Grays -> Black -> Brown -> Unknown at end
        self.assertLess(ordered.index("Pink"), ordered.index("Light Gray"))
        self.assertLess(ordered.index("Light Gray"), ordered.index("Dark Gray"))
        self.assertLess(ordered.index("Dark Gray"), ordered.index("Black"))
        self.assertLess(ordered.index("Black"), ordered.index("Brown"))
        self.assertLess(ordered.index("Brown"), ordered.index("Unknown"))

    def test_missing_hex_uses_colour_name_fallback(self):
        self.assertEqual(sl.normalize_hex("", "Red"), "#E03131")
        self.assertEqual(sl.normalize_hex(None, "Dark Brown"), "#5C4033")
        self.assertEqual(sl.normalize_hex("#abc"), "#AABBCC")
        self.assertEqual(sl.normalize_hex("112233FF"), "#112233")
        # Red without hex still sorts before Blue without hex
        self.assertLess(sl.color_sort_key("", "Red"), sl.color_sort_key("", "Blue"))

    def test_material_sections_spools_front_refills_behind(self):
        layout = {"width_in": 48, "depth_in": 24, "usable_height_in": 12, "orientation_mode": "auto"}
        items = [
            _make_item(stock_pk=10, kind="refill", mat_type="PLA Basic", colour="Red", hex_val="#E03131", head=1, reel_code="R222"),
            _make_item(stock_pk=11, kind="spool", mat_type="PLA Basic", colour="Red", hex_val="#E03131", head=1, reel_code="S111"),
            _make_item(stock_pk=12, kind="refill", mat_type="PLA Basic", colour="Red", hex_val="#E03131", head=1, reel_code="R333"),
            _make_item(stock_pk=20, kind="spool", mat_type="PETG HF", colour="Blue", hex_val="#228BE6", head=2, reel_code="P111"),
        ]
        res = sl.compute_shelf_layout(layout, items)
        _assert_no_3d_overlaps(self, res["placements"])

        # Exact Filament Type sorted alphabetically: PETG HF before PLA Basic
        self.assertEqual([s["type"] for s in res["sections"]], ["PETG HF", "PLA Basic"])

        # PETG HF column sits at x=0; PLA Basic Red column starts at x=2.75
        by_code = {p["reel_code"]: p for p in res["placements"]}
        self.assertEqual(by_code["P111"]["x"], 0.0)
        self.assertEqual(by_code["S111"]["x"], 2.75)

        # On 24" depth: 1 Spool (8.5") + 2 Refills (7.25" + 7.25" = 14.5") = 23.0" <= 24.0" -> all 1 column!
        self.assertEqual(by_code["S111"]["y"], 0.0)
        self.assertEqual(by_code["R222"]["x"], 2.75)
        self.assertEqual(by_code["R222"]["y"], 8.5)
        self.assertEqual(by_code["R333"]["x"], 2.75)
        self.assertEqual(by_code["R333"]["y"], 15.75)
        self.assertEqual(res["fit"]["overflow_col_count"], 0)
        self.assertEqual(res["fit"]["status"], "fits")

    def test_depth_overflow_creates_adjacent_overflow_column(self):
        # SS5: 48 x 18 x 12" -> 1 Spool (8.5") + 1 Refill (7.25") = 15.75" fits; 2nd Refill overflows into adjacent col
        layout = {"width_in": 48, "depth_in": 18, "usable_height_in": 12, "orientation_mode": "auto"}
        items = [
            _make_item(stock_pk=1, kind="spool", colour="Red", hex_val="#E03131", head=1, reel_code="A111"),
            _make_item(stock_pk=2, kind="refill", colour="Red", hex_val="#E03131", head=1, reel_code="A222"),
            _make_item(stock_pk=3, kind="refill", colour="Red", hex_val="#E03131", head=1, reel_code="A333"),
            _make_item(stock_pk=4, kind="spool", colour="Blue", hex_val="#228BE6", head=2, reel_code="B111"),
        ]
        res = sl.compute_shelf_layout(layout, items)
        _assert_no_3d_overlaps(self, res["placements"])
        by_code = {p["reel_code"]: p for p in res["placements"]}

        # Red col 0 (x=0, w=2.75): A111 (y=0) + A222 (y=8.5)
        self.assertEqual(by_code["A111"]["x"], 0.0)
        self.assertFalse(by_code["A111"]["is_overflow_col"])
        self.assertEqual(by_code["A222"]["x"], 0.0)
        self.assertEqual(by_code["A222"]["y"], 8.5)
        # Red overflow col 1 (x=2.75, w=2.5 since refill-only): A333 (y=0)
        self.assertEqual(by_code["A333"]["x"], 2.75)
        self.assertEqual(by_code["A333"]["y"], 0.0)
        self.assertTrue(by_code["A333"]["is_overflow_col"])
        self.assertEqual(by_code["A333"]["w"], 2.5)
        # Blue starts immediately after Red's overflow col: x = 2.75 + 2.5 = 5.25
        self.assertEqual(by_code["B111"]["x"], 5.25)
        self.assertEqual(res["fit"]["overflow_col_count"], 1)

    def test_unlabelled_multi_quantity_expansion(self):
        layout = {"width_in": 48, "depth_in": 18, "usable_height_in": 12}
        items = [
            _make_item(stock_pk=50, kind="spool", colour="Green", hex_val="#2F9E44", head=5, reel_code=None, quantity=4),
            _make_item(stock_pk=51, kind="refill", colour="Yellow", hex_val="#FAB005", head=6, reel_code=None, quantity=2.2),
        ]
        res = sl.compute_shelf_layout(layout, items)
        _assert_no_3d_overlaps(self, res["placements"])
        # 4 spools + ceil(2.2)=3 refills = 7 physical boxes
        self.assertEqual(res["fit"]["total_boxes"], 7)
        self.assertEqual(res["fit"]["placed_boxes"], 7)
        self.assertEqual(len(res["placements"]), 7)

        # Guardrail against runaway gram typo
        huge_items = [_make_item(stock_pk=99, kind="spool", colour="Black", quantity=5000)]
        units, truncated = sl.expand_shelf_units(huge_items)
        self.assertEqual(len(units), sl.MAX_EXPANDED_BOXES_PER_ITEM)
        self.assertEqual(truncated, 5000 - sl.MAX_EXPANDED_BOXES_PER_ITEM)

    def test_width_overflow_auto_flat_top_and_true_overflow(self):
        # SS4: 48 x 24 x 12"
        # 17 spool columns * 2.75" = 46.75" width (34 spools on-edge, 2 deep).
        # Headroom = 12 - 8.5 = 3.5" >= 2.75" -> up to 5 x 2 = 10 flat_top spools fit on top of spines!
        # Remaining width = 1.25" < 8.5" -> no dedicated flat column -> 45th+ spools go to unplaced_overflow.
        layout = {"width_in": 48, "depth_in": 24, "usable_height_in": 12, "orientation_mode": "auto"}
        items = [
            _make_item(
                stock_pk=i + 1,
                kind="spool",
                colour=f"C{i // 2}",
                hex_val=f"#{(i * 13) % 256:02X}{(i * 37) % 256:02X}{(i * 71) % 256:02X}",
                head=100 + (i // 2),
                reel_code=f"R{i:03d}",
            )
            for i in range(48)
        ]
        res = sl.compute_shelf_layout(layout, items)
        _assert_no_3d_overlaps(self, res["placements"])

        self.assertEqual(res["fit"]["on_edge_count"], 34)
        self.assertEqual(res["fit"]["flat_top_count"], 10)
        self.assertEqual(res["fit"]["flat_stack_count"], 0)
        self.assertEqual(res["fit"]["overflow_count"], 4)
        self.assertEqual(len(res["unplaced_overflow"]), 4)
        self.assertEqual(res["fit"]["status"], "overflow")
        # All flat_top boxes sit cleanly at z = 8.5" and top out at 11.25" <= 12.0"
        flat_tops = [p for p in res["placements"] if p["orientation"] == "flat_top"]
        self.assertTrue(all(p["z"] == 8.5 and p["z"] + p["h"] == 11.25 for p in flat_tops))

        # Test exactly 36 spools -> 34 on-edge + 2 flat_top, 0 overflow -> status 'tight'
        res_tight = sl.compute_shelf_layout(layout, items[:36])
        _assert_no_3d_overlaps(self, res_tight["placements"])
        self.assertEqual(res_tight["fit"]["on_edge_count"], 34)
        self.assertEqual(res_tight["fit"]["flat_top_count"], 2)
        self.assertEqual(res_tight["fit"]["overflow_count"], 0)
        self.assertEqual(res_tight["fit"]["status"], "tight")

    def test_low_shelf_forces_dedicated_flat_stack_and_strict_on_edge_rejects(self):
        # 6" tall shelf cannot hold 8.5" spools upright -> auto mode uses flat_stack (2 high = 5.5" <= 6")
        low_layout = {"width_in": 20, "depth_in": 18, "usable_height_in": 6, "orientation_mode": "auto"}
        items = [_make_item(stock_pk=i + 1, kind="spool", head=1, reel_code=f"L{i:03d}") for i in range(6)]
        res = sl.compute_shelf_layout(low_layout, items)
        _assert_no_3d_overlaps(self, res["placements"])
        self.assertEqual(res["fit"]["on_edge_count"], 0)
        self.assertEqual(res["fit"]["flat_stack_count"], 6)
        self.assertEqual(res["fit"]["overflow_count"], 0)
        self.assertTrue(all(p["placement_reason"] == "flat_height" for p in res["placements"]))
        self.assertTrue(all(p["z"] + p["h"] <= 6.0 for p in res["placements"]))

        # Strict on_edge mode refuses flat-stacking
        strict_layout = {**low_layout, "orientation_mode": "on_edge"}
        res_strict = sl.compute_shelf_layout(strict_layout, items)
        self.assertEqual(res_strict["fit"]["placed_boxes"], 0)
        self.assertEqual(res_strict["fit"]["overflow_count"], 6)
        self.assertEqual(res_strict["fit"]["status"], "overflow")

        # Explicit flat mode places all boxes flat
        flat_layout = {"width_in": 20, "depth_in": 18, "usable_height_in": 12, "orientation_mode": "flat"}
        res_flat = sl.compute_shelf_layout(flat_layout, items)
        _assert_no_3d_overlaps(self, res_flat["placements"])
        self.assertEqual(res_flat["fit"]["flat_mode_count"], 6)
        self.assertEqual(res_flat["fit"]["on_edge_count"], 0)

    def test_unconfigured_shelf_uses_virtual_defaults(self):
        items = [
            _make_item(stock_pk=1, kind="spool", colour="Red", hex_val="#E03131", head=1, reel_code="U001"),
            _make_item(stock_pk=2, kind="refill", colour="Blue", hex_val="#228BE6", head=2, reel_code="U002"),
        ]
        res = sl.compute_shelf_layout(None, items)
        _assert_no_3d_overlaps(self, res["placements"])
        self.assertFalse(res["dimensions_configured"])
        self.assertEqual(res["fit"]["status"], "unconfigured")
        self.assertEqual(res["fit"]["placed_boxes"], 2)
        self.assertIsNone(res["dimensions"]["width_in"])
        self.assertGreaterEqual(res["dimensions"]["render_width_in"], sl.DEFAULT_VIRTUAL_MIN_WIDTH_IN)

    def test_variable_row_rack_layout_and_overflow(self):
        layout = {"layout_type": "rack", "rack_column_rows": [10, 8, 5]}
        items = [
            _make_item(
                stock_pk=i + 1,
                mat_type="PLA Basic" if i < 15 else "PETG HF",
                colour=f"Color{i}",
                hex_val="#E03131" if i % 2 == 0 else "#228BE6",
                reel_code=f"K{i:03d}",
            )
            for i in range(25)
        ]
        res = sl.compute_rack_layout(layout, items)
        self.assertEqual(res["column_rows"], [10, 8, 5])
        self.assertEqual(res["total_capacity"], 23)
        self.assertEqual(res["used_slots"], 23)
        self.assertEqual(len(res["columns"]), 3)
        self.assertEqual([c["row_count"] for c in res["columns"]], [10, 8, 5])
        self.assertEqual([c["used_count"] for c in res["columns"]], [10, 8, 5])
        self.assertEqual(len(res["overflow_items"]), 2)
        self.assertEqual(res["fit"]["status"], "overflow")

        # PETG HF items sort alphabetically before PLA Basic, filling Col 0 rows 0..9 top-to-bottom first
        col0_types = [slot["item"]["type"] for slot in res["columns"][0]["slots"]]
        self.assertEqual(col0_types, ["PETG HF"] * 10)
        # Slot numbers are 1-indexed top-to-bottom
        self.assertEqual([s["slot_number"] for s in res["columns"][2]["slots"]], [1, 2, 3, 4, 5])

    def test_isometric_png_render_and_deterministic_cache(self):
        from PIL import Image

        layout = {"width_in": 48, "depth_in": 24, "usable_height_in": 12, "orientation_mode": "auto"}
        items = [
            _make_item(stock_pk=1, kind="spool", colour="White", hex_val="#FFFFFF", head=1, reel_code="W001"),
            _make_item(stock_pk=2, kind="spool", colour="Red", hex_val="#E03131", head=2, reel_code="R001"),
            _make_item(stock_pk=3, kind="refill", colour="Red", hex_val="#E03131", head=2, reel_code="R002"),
            _make_item(stock_pk=4, kind="spool", colour="Blue", hex_val="#228BE6", head=3, reel_code=None, quantity=2),
            _make_item(stock_pk=5, kind="spool", colour="Black", hex_val="#111111", head=4, reel_code="B001", needs_review=True),
        ]
        res = sl.compute_shelf_layout(layout, items)
        h1 = sl.layout_payload_hash(res)
        h2 = sl.layout_payload_hash(sl.compute_shelf_layout(layout, list(reversed(items))))
        self.assertEqual(h1, h2)

        with tempfile.TemporaryDirectory() as tmpdir:
            png1 = sl.render_isometric_png(res, width=900, height=480, cache_dir=tmpdir)
            self.assertTrue(png1.startswith(b"\x89PNG\r\n\x1a\n"))
            im = Image.open(io.BytesIO(png1))
            self.assertEqual(im.size, (900, 480))

            # Disk cache file written
            cached_files = list(Path(tmpdir).glob("iso_*.png"))
            self.assertEqual(len(cached_files), 1)

            # In-memory cache hit returns exact same bytes
            png2 = sl.render_isometric_png(res, width=900, height=480, cache_dir=tmpdir)
            self.assertEqual(png1, png2)

            # Disk cache hit after clearing memory cache returns exact same bytes
            sl.clear_preview_cache()
            png3 = sl.render_isometric_png(res, width=900, height=480, cache_dir=tmpdir)
            self.assertEqual(png1, png3)

        # Empty & unconfigured shelves render cleanly too
        empty_res = sl.compute_shelf_layout(None, [])
        empty_png = sl.render_isometric_png(empty_res, width=450, height=240, use_cache=False)
        self.assertTrue(empty_png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(Image.open(io.BytesIO(empty_png)).size, (450, 240))

    def test_isometric_png_renders_overflow_zone_and_reel_ids(self):
        from PIL import Image

        # Tight 12" wide x 18" deep x 9" high shelf -> 6 spools fit on-edge/flat, remainder overflow!
        layout = {"width_in": 12, "depth_in": 18, "usable_height_in": 9, "orientation_mode": "on_edge"}
        items = [
            _make_item(stock_pk=i + 1, kind="spool", colour=col, hex_val=hx, head=i + 1, reel_code=f"R{i+1:02d}A", mat_type="PETG HF")
            for i, (col, hx) in enumerate([
                ("White", "#FFFFFF"),
                ("Red", "#E03131"),
                ("Orange", "#F76707"),
                ("Green", "#2F9E44"),
                ("Blue", "#1971C2"),
                ("Purple", "#7048E8"),
                ("Black", "#1A1B1E"),
                ("Silver", "#ADB5BD"),
                ("Yellow", "#FFD43B"),
                ("Cyan", "#15AABF"),
                ("Magenta", "#E64980"),
            ])
        ]
        res = sl.compute_shelf_layout(layout, items)
        self.assertGreater(res["fit"]["overflow_count"], 0)
        png = sl.render_isometric_png(res, width=900, height=480, show_overflow=True, use_cache=False)
        png_no_ovf = sl.render_isometric_png(res, width=900, height=480, show_overflow=False, use_cache=False)
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertTrue(png_no_ovf.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertNotEqual(png, png_no_ovf)
        self.assertEqual(Image.open(io.BytesIO(png)).size, (900, 480))
        self.assertEqual(Image.open(io.BytesIO(png_no_ovf)).size, (900, 480))

    def test_recommend_overflow_destinations_ranks_fit_and_material_similarity(self):
        overflow_units = [
            _make_item(stock_pk=901, kind="spool", colour="Red", hex_val="#E03131", head=91, reel_code="P901", mat_type="PETG HF"),
            _make_item(stock_pk=902, kind="spool", colour="Blue", hex_val="#1971C2", head=92, reel_code="P902", mat_type="PETG HF"),
        ]
        candidates = [
            # Shelf A: Full (cannot fit)
            {
                "pk": 10,
                "name": "Storage/Full",
                "short_name": "Full",
                "is_opened": False,
                "layout": {"layout_type": "shelf", "width_in": 6, "depth_in": 18, "usable_height_in": 9, "orientation_mode": "on_edge"},
                "rows": [
                    _make_item(stock_pk=1, kind="spool", colour="White", hex_val="#FFFFFF", head=1, reel_code="F001", mat_type="PETG HF"),
                    _make_item(stock_pk=2, kind="spool", colour="White", hex_val="#FFFFFF", head=1, reel_code="F002", mat_type="PETG HF"),
                    _make_item(stock_pk=3, kind="spool", colour="Black", hex_val="#111111", head=2, reel_code="F003", mat_type="PETG HF"),
                    _make_item(stock_pk=4, kind="spool", colour="Black", hex_val="#111111", head=2, reel_code="F004", mat_type="PETG HF"),
                ],
            },
            # Shelf B: Fits & holds PLA Basic (different material)
            {
                "pk": 20,
                "name": "Storage/PLA Shelf",
                "short_name": "PLA Shelf",
                "is_opened": False,
                "layout": {"layout_type": "shelf", "width_in": 48, "depth_in": 24, "usable_height_in": 12, "orientation_mode": "auto"},
                "rows": [
                    _make_item(stock_pk=10, kind="spool", colour="Green", hex_val="#2F9E44", head=10, reel_code="A010", mat_type="PLA Basic"),
                ],
            },
            # Shelf C: Fits & already holds PETG HF (BEST match!)
            {
                "pk": 30,
                "name": "Storage/PETG Shelf",
                "short_name": "PETG Shelf",
                "is_opened": False,
                "layout": {"layout_type": "shelf", "width_in": 48, "depth_in": 24, "usable_height_in": 12, "orientation_mode": "auto"},
                "rows": [
                    _make_item(stock_pk=20, kind="spool", colour="Orange", hex_val="#F76707", head=20, reel_code="P020", mat_type="PETG HF"),
                ],
            },
            # Shelf D: Opened rack (wrong storage class -> must be skipped!)
            {
                "pk": 40,
                "name": "Opened/Rack 1",
                "short_name": "Rack 1",
                "is_opened": True,
                "layout": {"layout_type": "rack", "rack_column_rows": [10, 8, 5]},
                "rows": [],
            },
        ]
        recs = sl.recommend_overflow_destinations(
            source_pk=99,
            source_is_opened=False,
            overflow_units=overflow_units,
            candidate_locations=candidates,
        )
        self.assertGreaterEqual(len(recs), 2)
        self.assertEqual(recs[0]["target_pk"], 30)
        self.assertTrue(recs[0]["fits_all"])
        self.assertEqual(recs[0]["shared_materials"], ["PETG HF"])
        self.assertEqual(recs[0]["move_payload"], {"location": 30, "reels": ["P901", "P902"], "stock_items": []})
        # Opened location pk=40 and completely full shelf pk=10 are excluded
        self.assertNotIn(40, [r["target_pk"] for r in recs])
        self.assertNotIn(10, [r["target_pk"] for r in recs])

    def test_flat_stacking_stability_full_support_and_larger_below_smaller(self):
        # 1) Exact 12x25x16" mixed shelf (2 spool cols = 5.5" @ h=8.5", 2 refill cols = 5.0" @ h=7.25"):
        #    Neither 5.5" nor 5.0" can fully support a 7.25" refill or 8.5" spool -> zero overhanging flat_top boxes!
        mixed_12 = {"width_in": 12, "depth_in": 25, "usable_height_in": 16, "orientation_mode": "auto"}
        mixed_items = [
            _make_item(stock_pk=1, kind="spool", colour="White", hex_val="#FFFFFF", head=1, reel_code="S01", quantity=4),
            _make_item(stock_pk=2, kind="refill", colour="White", hex_val="#FFFFFF", head=1, reel_code=None, quantity=8),
            _make_item(stock_pk=3, kind="spool", colour="Gray", hex_val="#6C757D", head=2, reel_code="S02", quantity=2),
            _make_item(stock_pk=4, kind="spool", colour="Brown", hex_val="#795548", head=3, reel_code="S03", quantity=2),
        ]
        res_mixed = sl.compute_shelf_layout(mixed_12, mixed_items)
        _assert_no_3d_overlaps(self, res_mixed["placements"])
        self.assertEqual(res_mixed["fit"]["flat_top_count"], 0)
        self.assertGreater(res_mixed["fit"]["overflow_count"], 0)

        # 2) 12x18x16" shelf with 4 upright spool columns (11.0" wide x 8.5" tall, 2 deep = 8 upright spools)
        #    plus 1 White Refill (sorts BEFORE Black!) and 1 Black Spool overflowing width:
        #    Spool (8.5x8.5) MUST sit below (z=8.5), Refill (7.25x7.25) MUST sit above (z=11.25), 100% supported!
        stable_12 = {"width_in": 12, "depth_in": 18, "usable_height_in": 16, "orientation_mode": "auto"}
        stable_items = [
            _make_item(stock_pk=10, kind="spool", colour="White", hex_val="#FFFFFF", head=10, reel_code=None, quantity=8),
            _make_item(stock_pk=11, kind="refill", colour="White", hex_val="#FFFFFF", head=10, reel_code="RF01", quantity=1),
            _make_item(stock_pk=12, kind="spool", colour="Black", hex_val="#1A1B1E", head=11, reel_code="SP99", quantity=1),
        ]
        res_stable = sl.compute_shelf_layout(stable_12, stable_items)
        _assert_no_3d_overlaps(self, res_stable["placements"])
        self.assertEqual(res_stable["fit"]["on_edge_count"], 8)
        self.assertEqual(res_stable["fit"]["flat_top_count"], 2)
        self.assertEqual(res_stable["fit"]["overflow_count"], 0)
        by_code = {p["reel_code"]: p for p in res_stable["placements"] if p["reel_code"]}
        # Larger Spool sits directly on top of upright spools at z=8.5"
        self.assertEqual(by_code["SP99"]["z"], 8.5)
        self.assertEqual(by_code["SP99"]["w"], 8.5)
        # Smaller Refill sits either on the adjacent depth slot at z=8.5" or on top of SP99 at z=11.25", NEVER beneath SP99!
        self.assertGreaterEqual(by_code["RF01"]["z"], by_code["SP99"]["z"])

        # Force 2 boxes onto the SAME single depth footprint (depth=10", 4 upright spools = 11x8.5x8.5)
        single_deep = {"width_in": 12, "depth_in": 10, "usable_height_in": 16, "orientation_mode": "auto"}
        single_deep_items = [
            _make_item(stock_pk=20, kind="spool", colour="White", hex_val="#FFFFFF", head=20, reel_code=None, quantity=4),
            _make_item(stock_pk=21, kind="refill", colour="White", hex_val="#FFFFFF", head=20, reel_code="RF02", quantity=1),
            _make_item(stock_pk=22, kind="spool", colour="Black", hex_val="#1A1B1E", head=21, reel_code="SP88", quantity=1),
        ]
        res_stack = sl.compute_shelf_layout(single_deep, single_deep_items)
        _assert_no_3d_overlaps(self, res_stack["placements"])
        stack_codes = {p["reel_code"]: p for p in res_stack["placements"] if p["reel_code"]}
        self.assertEqual(stack_codes["SP88"]["z"], 8.5)
        self.assertEqual(stack_codes["RF02"]["z"], 11.25)

        # 3) Flat-only mode: larger Spool always placed at z=0 below smaller Refill at z=2.75
        flat_only = {"width_in": 10, "depth_in": 10, "usable_height_in": 10, "orientation_mode": "flat"}
        flat_items = [
            _make_item(stock_pk=30, kind="refill", colour="White", hex_val="#FFFFFF", head=30, reel_code="RF03", quantity=1),
            _make_item(stock_pk=31, kind="spool", colour="Black", hex_val="#1A1B1E", head=31, reel_code="SP77", quantity=1),
        ]
        res_flat = sl.compute_shelf_layout(flat_only, flat_items)
        _assert_no_3d_overlaps(self, res_flat["placements"])
        flat_codes = {p["reel_code"]: p for p in res_flat["placements"] if p["reel_code"]}
        self.assertEqual(flat_codes["SP77"]["z"], 0.0)
        self.assertEqual(flat_codes["RF03"]["z"], 2.75)


if _HAS_DJANGO:
    from decimal import Decimal
    from django.test import TestCase
    from django.utils import timezone
    from stock.models import StockLocation
    from tile_view_plugin.models import FilamentReel, LocationLayout, ReelEvent

    class LocationLayoutModelTests(TestCase):
        def test_location_layout_volume_and_rack_rows(self):
            loc = StockLocation.objects.create(name="SS4 Test Shelf")
            layout = LocationLayout.objects.create(
                location=loc,
                layout_type=LocationLayout.LayoutType.SHELF,
                width_in=Decimal("48.00"),
                depth_in=Decimal("24.00"),
                usable_height_in=Decimal("12.00"),
                orientation_mode=LocationLayout.OrientationMode.AUTO,
            )
            self.assertEqual(layout.volume_in3, Decimal("13824.000000"))
            self.assertEqual(layout.normalized_rack_column_rows, [10])

            layout.layout_type = LocationLayout.LayoutType.RACK
            layout.rack_column_rows = [10, 8, 5]
            layout.save()
            layout.refresh_from_db()
            self.assertEqual(layout.normalized_rack_column_rows, [10, 8, 5])

            # Compute layout directly from the ORM model instance
            res = sl.compute_shelf_layout(layout, [])
            self.assertTrue(res["dimensions_configured"])
            self.assertEqual(res["dimensions"]["volume_in3"], 13824.0)

        def test_reel_audit_fields_and_event_actions(self):
            self.assertIn("rfid_deferred", ReelEvent.Action.values)
            self.assertIn("label_printed", ReelEvent.Action.values)
            action_field = ReelEvent._meta.get_field("action")
            self.assertGreaterEqual(action_field.max_length, 20)
            self.assertTrue(hasattr(FilamentReel, "rfid_deferred_at"))
            self.assertTrue(hasattr(FilamentReel, "label_printed_at"))
            now = timezone.now()
            reel = FilamentReel(
                code="A2B3",
                stock_item_pk=1,
                part_pk=1,
                part_name="Test",
                kind="spool",
                registered_quantity=Decimal("1"),
                origin=FilamentReel.Origin.SEALED,
                rfid_deferred_at=now,
                label_printed_at=now,
            )
            self.assertEqual(reel.rfid_deferred_at, now)
            self.assertEqual(reel.label_printed_at, now)


if __name__ == "__main__":
    unittest.main()
