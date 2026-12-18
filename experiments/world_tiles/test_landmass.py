# SPDX-License-Identifier: GPL-3.0-or-later
"""Land grid, file receipt and terrain diagnostics without game or image data."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

import numpy as np

from scripts.run_mesh_atlas import table
from static_geometry.__main__ import runtime
from static_geometry.reference import checksum
from .benchmark import cells
from .landmass import HEIGHTMAP, PLACEMENTS, grid, verify_and_seal
from .land_coverage import probes, sample_heights, tile_rows
from .land_report import asset_hashes, check_extent
from .report_v2 import check_previous_sites, primary
from .query import TileReader
from .validate_v2 import accept_checkpoint, checkpoint, compare_rich


class LandmassTests(unittest.TestCase):
    def test_off_route_checks_track_moved_probes_and_require_consistent_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp)/"old", Path(tmp)/"new"
            old.mkdir()
            new.mkdir()
            table(old/"off-route.csv", [dict(scene=i, direct_sha256="v1") for i in range(48)])
            former = dict(reports={"off-route.csv":checksum(old/"off-route.csv")})
            table(new/"off-route.csv", [dict(scene=i, direct_sha256="v2") for i in range(5,53)])
            repeats = [dict(scene=i, v1_sha256="v1", v2_direct_sha256="v2", v2_tile_sha256="v2",
                            changed=True, exact=True) for i in range(48)]
            table(new/"previous-sites.csv",repeats)
            self.assertEqual(check_previous_sites(new,old,former),dict(exact=48,changed=48,distinct_sites=53))
            repeats[-1].update(v2_direct_sha256="different",v2_tile_sha256="different")
            table(new/"previous-sites.csv",repeats)
            with self.assertRaisesRegex(ValueError, "site comparison"):
                check_previous_sites(new,old,former)

    def test_hour_requires_v2_and_valid_hour(self):
        reader = TileReader.__new__(TileReader)
        reader.game = Path.cwd() / "world"
        reader.receipt = {"profile":{}}
        with self.assertRaisesRegex(ValueError, "v2"):
            reader.ply(Path.cwd(), [[0.,0.,0.]], hour=3)
        reader.receipt["profile"]["format"] = "gtageo-world-tiles-v2"
        for hour in (-1, 24, 3.5, False):
            with self.assertRaisesRegex(ValueError, "hour"):
                reader.ply(Path.cwd(), [[0.,0.,0.]], hour=hour)

    def test_rich_check_includes_grass_and_source_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = (Path(tmp)/k for k in ("direct","replay"))
            header = dict(center=[1,2,3], radius=45, fragmentPose="intact-bind-v1", counts={},
                          groups=[dict(timeFlags=8, cloth=True)], grassBatches=[])
            for folder in a, b:
                folder.mkdir()
                (folder/"scene.json").write_text(json.dumps(header))
                (folder/"source.bin").write_bytes(b"abc")
            self.assertEqual(compare_rich(a,b,"test")["timed_groups"],1)
            (b/"source.bin").write_bytes(b"xyz")
            with self.assertRaises(ValueError):
                compare_rich(a,b,"test")
            (b/"scene.json").write_text(json.dumps(dict(header, grassBatches=[{}])))
            with self.assertRaisesRegex(ValueError, "grassBatches"):
                compare_rich(a,b,"test")

    def test_v2_primary_comparison_preserves_original_parts_across_added_cloth(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            group = dict(offset=0, stride=4, vertices=1, indices=0, material=dict(name="fabric"))
            def write(groups, data):
                asset = dict(name="test.yft", groups=groups)
                (path/"world.json").write_text(json.dumps(dict(assets={1:asset}), separators=(",",":")))
                (path/"assets.bin").write_bytes(data)
                return primary(path)
            before = write([group], b"body")
            mixed = [dict(group, cloth=True), dict(group,offset=4,cloth=False)]
            self.assertEqual(before, write(mixed, b"morebody"))
            self.assertNotEqual(before, write(mixed, b"morelost"))
            with self.assertRaisesRegex(ValueError, "Truncated"):
                write(mixed,b"more")

    def test_v2_checkpoint_binds_order_source_and_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"batch.json"
            data = [dict(scene="one"),dict(scene="two")]
            checkpoint(path,"profile",data)
            self.assertEqual(accept_checkpoint(path,"profile",["one","two"]),data)
            with self.assertRaisesRegex(ValueError,"Checkpoint"):
                accept_checkpoint(path,"changed",["one","two"])
            with self.assertRaisesRegex(ValueError,"Checkpoint"):
                accept_checkpoint(path,"profile",["two","one"])
            path.write_text(path.read_text().replace("one","three"))
            with self.assertRaisesRegex(ValueError,"Checkpoint"):
                accept_checkpoint(path,"profile",["three","two"])

    def test_hashes_ignore_offsets_and_detect_byte_and_material_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = Path(tmp)
            group = dict(vertices=1, stride=4, indices=0, offset=0, material="x" * (1 << 20))
            def write(first):
                group["offset"] = len(first)
                assets = {"2": dict(groups=[group])}
                if first:
                    assets = {"1": dict(groups=[dict(group, offset=0)]), **assets}
                (world / "world.json").write_text(json.dumps(dict(assets=assets), separators=(",",":")))
                (world / "assets.bin").write_bytes(first + b"data")
                return asset_hashes(world)["2"]
            before = write(b"")
            self.assertEqual(before, write(b"prev"))
            group["material"] = "other"
            changed = write(b"")
            self.assertEqual(before[0], changed[0])
            self.assertNotEqual(before[1], changed[1])
            (world / "assets.bin").write_bytes(b"oops")
            self.assertNotEqual(before[0], asset_hashes(world)["2"][0])
            (world / "assets.bin").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Truncated"):
                asset_hashes(world)

    @unittest.skipUnless(os.environ.get("GTAGEO_LAND_CHECKER"), "Set GTAGEO_LAND_CHECKER for triangle clipping")
    def test_clipped_peaks_include_slivers_and_exclude_points_beyond_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = Path(tmp)
            (world / "tiles").mkdir()
            (world / "tiles/0_0.json").write_text("[0]")
            transform = dict(position=[0,0,0], scale=[1,1,1], rotation=[0,0,0,1])
            part = dict(offset=0, vertices=3, indices=3, mask=1, stride=12, flags=1, components=1,
                        types=6, material=dict(name="default.sps", bucket=0))
            asset = dict(name="slope", groups=[part], box=dict(min=[1,1,-4],max=[11,11,6]))
            data = dict(width=128, placements=[dict(hash=1,transform=transform)], assets={1:asset})
            (world / "world.json").write_text(json.dumps(data))
            (world / "assets.bin").write_bytes(struct.pack("<9f3H", 1,1,-4, 11,1,6, 1,11,-4, 0,1,2))
            (world / "bounds.json").write_text("[[2,3,2,3],[2,5.01,2,3],[1,10,6,8]]")
            subprocess.run([runtime(), os.environ["GTAGEO_LAND_CHECKER"], "refine", world,
                            world / "bounds.json", world], check=True)
            rows = json.loads((world / "peaks.json").read_bytes())
            np.testing.assert_allclose([r["peak"] for r in rows], [-2,.01,1], atol=1e-5)

    def test_grid_includes_overhanging_edges_and_complete_camera_discs(self):
        squares = grid(HEIGHTMAP, PLACEMENTS)
        self.assertEqual((squares[0], squares[-1], len(squares)), ((-33,-37), (41,66), 7800))
        for x0, y0, x1, y1 in (HEIGHTMAP, PLACEMENTS):
            for x in (x0, x1):
                for y in (y0, y1):
                    self.assertTrue(set(cells([x,y,0])).issubset(squares))
        self.assertTrue(all(list(cells([(x+.5)*128, (y+.5)*128, 0])) == [(x,y)] for x,y in squares))
        plan = dict(first=squares[0], last=squares[-1], width_m=128,
                    height_bounds=list(HEIGHTMAP), placement_bounds=list(PLACEMENTS))
        census = dict(height=dict(min=list(HEIGHTMAP[:2]), max=list(HEIGHTMAP[2:])),
                      min=list(PLACEMENTS[:2]), max=list(PLACEMENTS[2:]))
        coverage = dict(covered_bounds=[-4224,-4736,5376,8576])
        check_extent(plan, census, coverage)
        census["max"][1] += 1
        with self.assertRaisesRegex(ValueError, "bounds"):
            check_extent(plan, census, coverage)

    def test_store_detects_damage_and_inventory_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            tool = Path(tmp) / "tool"
            tool.write_bytes(b"pinned")
            world = Path(tmp) / "world"
            world.mkdir()
            data = world / "assets.bin"
            data.write_bytes(b"abc")
            args = (world, {"test": True}, tool, lambda *args, **kwargs: None)
            self.assertEqual(verify_and_seal(*args), 1)
            self.assertIn("assets.bin", json.loads((world/"receipt.json").read_bytes())["files"])
            self.assertEqual(verify_and_seal(*args), 1)
            data.write_bytes(b"xyz")
            with self.assertRaisesRegex(ValueError, "Readback"):
                verify_and_seal(*args)
            data.unlink()
            with self.assertRaisesRegex(ValueError, "inventory"):
                verify_and_seal(*args)

    def test_height_sampling_respects_offsets_and_missing_values(self):
        survey = dict(x0=-128, y0=-128, step=4)
        h = dict(min=[-50,-50,0], max=[50,50,800], width=2, height=2)
        z = np.full((64,64), -np.inf)
        z[31,31], z[32,32], z[35,33], z[30,33], z[10,33] = 5, 15, 9, -4, 500
        np.testing.assert_array_equal(sample_heights(z,survey,h), [[5,-4],[-np.inf,15]])
        rows = list(tile_rows(z, survey, {f"{x}_{y}":1 for x in (-1,0) for y in (-1,0)}, {(-1,-1)}))
        self.assertEqual([r["positive"] for r in rows], [1,1,0,2])
        self.assertEqual([r["street_view"] for r in rows], [True, False, False, False])
        self.assertIsNone(rows[2]["top_m"])

    def test_locations_avoid_old_footprint_and_select_separate_islands(self):
        z = np.full((500,500), -5., np.float32)
        z[30:300,50:280] = 6
        z[150:210,150:210] = 500
        z[380:396, 400:418] = 8
        z[380:395, 230:250] = 4
        original = {(2, 2)}
        result = list(probes(z,dict(step=4,x0=0,y0=0),original,per_group=2))
        self.assertEqual(len(result), 8)
        for row in result:
            self.assertFalse(original.intersection(cells([row["x_m"],row["y_m"],row["z_m"]])))
        self.assertEqual({p["z_m"] for p in result if p["area"] == "island"}, {10.,6.})
