# SPDX-License-Identifier: GPL-3.0-or-later
"""Placement, training-only evidence, and procedural uncertainty controls."""
import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
from scipy.spatial.transform import Rotation

from static_geometry.grass import GrassMask, INSTANCE
from static_geometry.inputs import Source
from static_geometry.placements import Catalog, POLICY
from static_geometry.reference import Scene
from static_geometry.visibility import Neighbors, decide, evidence, off_edge, screened


class PlacementTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.key = ("a.ymap", 1, 111)
        self.pivot = [10, 2, 0]
        self.original = Rotation.from_euler("x", 4, degrees=True).as_quat().tolist()
        self.row = dict(map="a.ymap", entity=1, hash=111, flags=0, position=self.pivot,
                        original=self.original, rotation=[0, 0, 0, 1])
        change = dict(format=POLICY, changes=[self.row], shapes={})
        path = self.root / "catalog.json"
        path.write_text(json.dumps(change))
        self.catalog = Catalog(path)

    def survey(self, *, embedded=False, interior=None):
        groups, parts = [], []
        for i, y in enumerate([2, 4]):
            rot = self.original if not i and not embedded else [0, 0, 0, 1]
            stream = dict(firstVertex=i*3, count=3, stride=12, offset=i*36,
                          rotation=rot, position=[10, y, 0], scale=[1, 1, 1])
            material = dict(name="default.sps", bucket=0, alpha=None)
            groups.append(dict(stream=stream, triangles=1, renderMask=1, material=material,
                               asset="test.ydr", map="a.ymap", entity=i+1, hash=111, interior=interior))
            r = Rotation.from_quat(rot)
            xyz = r.apply([[-2, 0, -2], [2, 0, -2], [0, 0, 2]]) + [0, y, 0]
            parts.append(np.column_stack((xyz, r.apply([[0, -1, 0]]*3), np.zeros((3, 2)))))
        data = dict(groups=groups, center=[10, 0, 0], radius=45)
        if embedded:
            data["placementPolicy"] = POLICY
        (self.root / "scene.json").write_text(json.dumps(data))
        (self.root / "source.bin").write_bytes(bytes(72))
        np.vstack(parts).astype("<f4").tofile(self.root / "vertices.f32")
        np.arange(6, dtype="<i4").tofile(self.root / "faces.i32")
        return Scene(self.root, placements=self.catalog, mapped=False)

    def test_pivot_normals_and_source_are_preserved(self):
        scene = self.survey()
        np.testing.assert_allclose(scene.mesh()[0][:3, 1], 2, atol=1e-6)
        np.testing.assert_allclose(scene.vertices[0, 3:6], [0, -1, 0], atol=1e-6)
        self.assertEqual(scene.groups[0]["stream"]["rotation"], [0, 0, 0, 1])
        self.assertFalse(np.allclose(Scene(self.root, mapped=False).vertices[:3, 1], 2))
        np.testing.assert_allclose(self.survey(embedded=True).vertices[:3, 1], 2)
        self.assertFalse(np.allclose(self.survey(interior=0).vertices[:3, 1], 2))

    def test_rejects_invalid_rotation_overrides(self):
        for override in (dict(flags=1), dict(original=[.051, 0, 0, .9987]),
                         dict(rotation=[0, 0, 1, 0])):
            path = self.root / "bad.json"
            path.write_text(json.dumps(dict(format=POLICY, changes=[dict(self.row, **override)], shapes={})))
            with self.assertRaises(ValueError):
                Catalog(path)

    def test_exclusions_are_local_and_rebuild_cached_surface(self):
        scene = self.survey()
        d = [[0., 1., 0.]]
        self.assertAlmostEqual(scene.raycast(d)[0][0], 2., places=5)
        filtered = scene.excluding([self.key])
        np.testing.assert_array_equal(filtered.mesh()[2], [1])
        self.assertAlmostEqual(filtered.raycast(d)[0][0], 4., places=5)
        self.assertAlmostEqual(scene.raycast(d)[0][0], 2., places=5)
        with self.assertRaises(ValueError):
            scene.excluding([None])

    def test_neighbor_must_recover_the_background(self):
        scene = self.survey()
        def observation(depth):
            return np.zeros(3), np.tile([0., 1., 0.], (len(depth), 1)), np.array(depth), .001
        with patch("static_geometry.visibility.observation", side_effect=[
                observation([4]*5), observation([2]*5), observation([4]*4),
                observation([4]*5 + [2]), observation([9]*6)]):
            yes, veto, sparse, loss, wrong = [evidence(scene, None) for _ in range(5)]
        self.assertEqual(decide([yes]), [self.key])
        self.assertEqual(decide([yes, veto]), [])
        self.assertEqual(decide([sparse, loss, wrong]), [])

    def test_neighbor_screening_spacing_and_split(self):
        record = dict(static_scene=dict(actor_pixels=0, flagged_pixels=0),
                      wind=dict(target_mps=0, max_after_mps=0, checks=60),
                      archived_center_offset_m=0, split="train")
        def source(i):
            return Source(None, ["static", str(i), "daylight"], [i, 0, 0],
                          dict(samples=[4]*6), str(i))
        self.assertTrue(screened(source(0), record))
        self.assertFalse(screened(source(0), dict(record, split="test")))
        self.assertFalse(screened(source(0), dict(record, wind={})))
        from scipy.spatial import cKDTree
        near = Neighbors(self.root, {}, reserve={"2"})
        near.sources = {str(i): source(i) for i in [0, 1, 2, 3, 4, 6, 44]}
        near.keys = list(near.sources)
        near.tree = cKDTree([s.xyz for s in near.sources.values()])
        self.assertEqual([s.xyz[0] for s in near.select("0", 45)], [3, 6])

    def test_longitude_band_and_scaled_model_mask(self):
        z = np.ones((15, 20), np.float32)
        z[0, 0] = 0
        core = off_edge(z)
        self.assertFalse(core[3, -1])
        self.assertTrue(core[-1, -1])
        data = np.zeros(1, dtype=INSTANCE)
        data["scale"] = 255
        data["normal"] = (255, 128)
        b = dict(hash=1, min=[0]*3, max=[1]*3, scaleRange=[1, 2, 0], orientToTerrain=0,
                 instances=base64.b64encode(data.tobytes()).decode())
        scene = dict(center=[0]*3, grassBatches=[b])
        shapes = {1: [.5, 0, 1]}
        p = np.array([[.69, 0, 1.9], [.71, 0, 1.9], [1.9, 0, 0], [0, 0, 2.1]])
        mask = GrassMask(scene, shapes)
        np.testing.assert_array_equal(mask.contains(p), [True, False, False, False])
        self.assertFalse(mask.contains(p, .15)[2])
        self.assertTrue(mask.contains(p, .15)[3])
        b["orientToTerrain"] = 1
        np.testing.assert_array_equal(GrassMask(scene, shapes).contains(p), [False, False, True, False])
