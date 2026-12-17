# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic tile and instancing checks. No GTA installation or live collection required."""
import json
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

import numpy as np

from static_geometry.__main__ import runtime
from static_geometry.inputs import digest
from static_geometry.mesh import read_geometry, write_ply
from .benchmark import cells


class CoverageTests(unittest.TestCase):
    def test_negative_cells_and_partial_corners(self):
        self.assertEqual(set(cells([-64, -64, 0])), {(-1, -1)})
        self.assertEqual(set(cells([128, 0, 0])), {(0,-1), (0,0), (1,-1), (1,0)})
        self.assertNotIn((-1,-1), set(cells([40, 40, 0])))


@unittest.skipUnless(os.environ.get("GTAGEO_TILE_TOOL"), "Set GTAGEO_TILE_TOOL to the experiment DLL")
class ReaderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.world = self.root / "world"
        (self.world / "tiles").mkdir(parents=True)
        self.tool = os.environ["GTAGEO_TILE_TOOL"]
        self.key = digest([0., 0., 0.])[:32]

    def fixture(self):
        # Two placements of one shared model. Repeat references across all four cells.
        # Reject a third instance whose interior parent lies outside the sphere.
        tiles = [f"{x}_{y}" for x,y in cells([0, 0, 0])]
        box = dict(min=[-1,-1,-1], max=[1,1,1])
        def transform(x):
            return dict(position=[x,0,0], scale=[1,1,1], rotation=[0,0,0,1])
        placements = [dict(map=0, entity=i, level="HD", hash=1, transform=transform(x))
                      for i,x in enumerate((-2, 2, 0))]
        placements[2].update(parent=transform(100), parentBox=box, interior=1)
        material = dict(name="default.sps", bucket=0, alpha=None, height=None, maps={})
        part = dict(offset=0, vertices=3, indices=3, mask=1, stride=12, shader=0, flags=1,
                    components=1, types=6, material=material)
        matrix = [1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,3,1]
        groups = [dict(part, mask=0), dict(part, rest=matrix, pose=dict(kind="rigid",matrix=matrix)),
                  dict(part,offset=42)]
        asset = dict(name="test.yft", box=box, lod=[3,0,0,0], groups=groups)
        meta = dict(format="gtageo-world-tiles-v1", width=128, tiles=tiles, assets={1:asset},
                    maps=[dict(name="test.ymap", min=[-200]*3, max=[200]*3)], placements=placements)
        (self.world / "world.json").write_text(json.dumps(meta))
        # The final face of the second placement is just beyond 45 m. Float32 length
        # would round it onto the boundary and introduce one extra triangle.
        data = struct.pack("<9f3H", -1,0,0, 1,0,0, 0,1,0, 2,0,1)
        data += struct.pack("<9f3H", 43,.001,0, 44,.001,0, 43,1,0, 0,1,2)
        (self.world / "assets.bin").write_bytes(data)
        for cell in tiles:
            (self.world / "tiles" / (cell+".json")).write_text("[2,1,0]")
        (self.root / "jobs.json").write_text(json.dumps({self.key:[0,0,0]}))

    def invoke(self, action, radius="45"):
        return subprocess.run([runtime(), self.tool, action, self.root / action,
                               self.root / "jobs.json", radius, self.world],
                              capture_output=True, text=True)

    def test_seams_order_hidden_parent_rest_and_precision(self):
        self.fixture()
        for action in ("ply", "replay"):
            result = self.invoke(action)
            self.assertEqual(result.returncode, 0, result.stderr)
        folder = self.root / "replay/scenes" / self.key
        meta = json.loads((folder / "scene.json").read_bytes())
        self.assertEqual(len(meta["groups"]), 6)
        v, f, g = read_geometry(folder, meta, visible=True)
        np.testing.assert_array_equal(g, [1, 2, 4])
        np.testing.assert_array_equal(v[f[0], 2], [3, 3, 3])
        expected = self.root / "expected.ply"
        write_ply(expected, v, f, g)
        self.assertEqual(expected.read_bytes(), (self.root / "ply" / (self.key+".ply")).read_bytes())

    def test_out_of_coverage_fails(self):
        self.fixture()
        result = self.invoke("ply", "150")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Missing coverage", result.stderr)
        self.assertFalse((self.root / "ply" / (self.key+".ply")).exists())


if __name__ == "__main__":
    unittest.main()
