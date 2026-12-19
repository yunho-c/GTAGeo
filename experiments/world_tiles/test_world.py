# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic tile and instancing checks. No GTA installation or live collection required."""
import base64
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
from .build_reader import V1_WORLD, V1_SOURCE, V2_SOURCE, V3_SOURCE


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
        reader = Path(self.tool).with_name("reader.json")
        self.v2 = not reader.exists() or json.loads(reader.read_bytes())["World.cs"] != V1_WORLD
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
        version = "gtageo-world-tiles-v2" if self.v2 else "gtageo-world-tiles-v1"
        meta = dict(format=version, width=128, tiles=tiles, assets={1:asset},
                    maps=[dict(name="test.ymap", min=[-200]*3, max=[200]*3)], placements=placements)
        (self.world / "world.json").write_text(json.dumps(meta))
        # The final face of the second placement is just beyond 45 m. Float32 length
        # would round it onto the boundary and introduce one extra triangle.
        data = struct.pack("<9f3H", -1,0,0, 1,0,0, 0,1,0, 2,0,1)
        data += struct.pack("<9f3H", 43,.001,0, 44,.001,0, 43,1,0, 0,1,2)
        (self.world / "assets.bin").write_bytes(data)
        (self.world / "grass.json").write_text("[]")
        (self.world / "grass.bin").write_bytes(b"")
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

    def test_placement_upgrade_reindexes_tiles_and_preserves_interiors(self):
        manifest = Path(self.tool).with_name("reader.json")
        if manifest.exists() and json.loads(manifest.read_bytes())["Extract.cs"] in (V1_SOURCE, V2_SOURCE, V3_SOURCE):
            self.skipTest("Requires a placement-aware reader")
        self.fixture()
        path = self.world / "world.json"
        meta = json.loads(path.read_bytes())
        # Tall narrow model originally leans across y=0. Correcting the pose
        # brings it back inside the positive half-plane.
        meta["assets"]["1"]["box"] = dict(min=[-.2, -.2, -10], max=[.2, .2, 10])
        p = meta["placements"][0]["transform"]
        p.update(position=[-2, .45, 0], rotation=[.04, 0, 0, float(np.sqrt(1-.04**2))])
        path.write_text(json.dumps(meta))
        original = path.read_bytes()
        change = dict(map="test.ymap", entity=0, hash=1, position=p["position"], flags=0,
                      original=p["rotation"], rotation=[0, 0, 0, 1])
        catalog = self.root / "changes.json"
        catalog.write_text(json.dumps(dict(format="gtageo-placement-v1", changes=[change])))
        new = self.root / "new"
        subprocess.run([runtime(), self.tool, "upgrade", self.world, catalog, new], check=True)
        upgraded = json.loads((new / "world.json").read_bytes())
        self.assertEqual(upgraded["placements"][0]["transform"]["rotation"], [0,0,0,1])
        self.assertEqual(upgraded["placements"][2]["interior"], 1)
        self.assertNotIn(0, json.loads((new / "tiles/-1_-1.json").read_bytes()))
        self.assertIn(0, json.loads((new / "tiles/-1_0.json").read_bytes()))
        self.assertEqual(path.read_bytes(), original)
        again = subprocess.run([runtime(), self.tool, "upgrade", new, catalog, self.root / "again"],
                               capture_output=True, text=True)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("uncorrected", again.stderr)

    def test_embedded_visibility_cloth_and_grass_halo(self):
        if not self.v2:
            self.skipTest("v2 reader required")
        self.fixture()
        path = self.world / "world.json"
        meta = json.loads(path.read_bytes())
        asset = meta["assets"]["1"]
        asset["groups"][1]["cloth"] = True
        asset["groups"][2]["material"]["name"] = "emissivenight_geomnightonly.sps"
        meta["assets"]["2"] = dict(asset, timeFlags=8)
        meta["assets"]["3"] = dict(asset, name="sm_20_tun1_reflect.ydr")
        meta["placements"][1]["hash"] = 2
        meta["placements"][2] = dict(meta["placements"][0],hash=3)
        path.write_text(json.dumps(meta))
        # 45.5 m falls within the uncertainty halo, 46.5 m does not.
        packed = b"".join(struct.pack("<3H10B",x,0,0,*range(10)) for x in (46592,47616))
        block = dict(offset=0, length=len(packed), meta=dict(min=[0,0,0],max=[64,64,64],map="a",batch=2))
        (self.world / "grass.json").write_text(json.dumps([block]))
        (self.world / "grass.bin").write_bytes(packed)
        result = self.invoke("replay")
        self.assertEqual(result.returncode, 0, result.stderr)
        folder = self.root / "replay/scenes" / self.key
        scene = json.loads((folder / "scene.json").read_bytes())
        self.assertTrue(scene["groups"][1]["cloth"])
        self.assertIsNone(scene["groups"][1]["timeFlags"])
        self.assertEqual(scene["groups"][4]["timeFlags"], 8)
        self.assertEqual(base64.b64decode(scene["grassBatches"][0]["instances"]), packed[:16])
        for hour, expected in [(11,[1]), (3,[1,2,4])]:
            out = self.root / str(hour)
            subprocess.run([runtime(), self.tool, "ply", out, self.root/"jobs.json","45",self.world,str(hour)],
                           check=True)
            v, f, g = read_geometry(folder, scene, visible=True, hour=hour)
            np.testing.assert_array_equal(g, expected)
            write_ply(self.root/"expected.ply", v, f, g)
            self.assertEqual((out/(self.key+".ply")).read_bytes(), (self.root/"expected.ply").read_bytes())


if __name__ == "__main__":
    unittest.main()
