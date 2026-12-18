# SPDX-License-Identifier: GPL-3.0-or-later
"""Check recovered placement identity, rest transforms and packed skin attributes."""
import json
import os
from pathlib import Path
import tempfile
import unittest

import numpy as np

from static_geometry.reference import check_file
from .benchmark import read
from .recovery import check_position, check_skin, placement
from .recovery_audit import delta, placement_order, placements


class LandmassRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.layout = dict(maps=[dict(name="a")], tiles=["0_0"])
        self.first = dict(map=0, entity=1, interior=None, hash=11)
        self.last = dict(map=0, entity=2, interior=None, hash=22)
        self.site = dict(map="a", entity=3, interior=0, hash=33, position=[1,2,3], scale=[1,1,1])
        self.extra = dict(map=0, entity=3, interior=0, hash=33,
                          transform=dict(position=[1,2,3], scale=[1,1,1]))
        self.sites = {placement(self.site): self.site}

    def test_recovered_tile_indices_retain_source_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            worlds = []
            for name, records in (("v2", [self.first, self.last]), ("v3", [self.first, self.extra, self.last])):
                folder = Path(tmp) / name
                folder.mkdir()
                obj = dict(assets={}, placements=records, **self.layout)
                (folder/"world.json").write_text(json.dumps(obj, separators=(",", ":")), encoding="utf8")
                worlds.append(placements(folder))
            layout, mapping, additions = placement_order(*worlds, self.sites)
            self.assertEqual(layout, self.layout)
            self.assertEqual(mapping, [0, None, 1])
            self.assertEqual(additions, {placement(self.site): 1})

    def test_missing_shifted_duplicate_and_reordered_placements_fail(self):
        def stream(*items):
            yield self.layout
            yield from (json.dumps(i).encode() for i in items)

        moved = dict(self.extra, transform=dict(position=[1,2,4], scale=[1,1,1]))
        for records in ([self.first, self.last], [self.first, moved, self.last],
                        [self.first, self.extra, self.extra, self.last],
                        [self.last, self.extra, self.first], [self.first, self.extra]):
            with self.subTest(records=records), self.assertRaises(ValueError):
                placement_order(stream(self.first, self.last), stream(*records), self.sites)

    def test_separate_recovery_and_daylight_filter_even_with_zero_net_change(self):
        old = dict(station="station-00001", split="train", scene="one", tile_sha256="a", triangles="100")
        control = dict(old, v2_sha256="a", direct_sha256="b", tile_sha256="b", triangles="120", delta="20")
        current = dict(old, direct_sha256="c", tile_sha256="c")
        result = delta(old, current, control)
        self.assertEqual((result["recovered"], result["daylight_hidden"], result["net"]), (20, 20, 0))
        unchanged = dict(old, direct_sha256="a")
        self.assertEqual(delta(old, unchanged, None)["net"], 0)
        for bad in (dict(current, triangles="121"), dict(current, triangles="120"),
                    dict(current, direct_sha256="a"), dict(current, split="test")):
            with self.assertRaises(ValueError):
                delta(old, bad, control)


class RecoveryTests(unittest.TestCase):
    def test_placement_distinguishes_interior_and_outer_entities(self):
        a = dict(map="one", interior=0, entity=7, hash=1)
        for change in (dict(interior=None), dict(interior=2), dict(map="two"), dict(entity=8), dict(hash=2)):
            self.assertNotEqual(placement(a), placement(a | change))

    def test_palette_and_bind_weights(self):
        s = dict(boneIds=[0,3], pose={"kind":"skin_bind"})
        attrs = dict(BlendIndices=np.array([[1,0,9,9]],np.uint8),
                     BlendWeights=np.array([[128,127,0,0]],np.uint8))
        check_skin(s,attrs)
        with self.assertRaises(ValueError):
            check_skin(s | dict(pose=None),attrs)
        with self.assertRaises(ValueError):
            check_skin(s | dict(boneIds=[0]),attrs)
        with self.assertRaises(ValueError):
            check_skin(s,attrs | dict(BlendWeights=np.array([[128,126,0,0]],np.uint8)))

    def test_bind_vertices_already_in_model_space(self):
        local = np.array([[1.,2.,3.]])
        center = np.array([10.,20.,15.])
        s = dict(pose={"kind":"skin_bind"}, position=[11.,23.,15.], scale=[2.,1.,3.],
                 rotation=[0,0,2**-.5,2**-.5])
        expected = np.array([[-1.,5.,9.]])
        self.assertLess(check_position(s,local,expected,center),1e-12)
        with self.assertRaises(ValueError):
            check_position(s,local,expected+.002,center)
        with self.assertRaises(ValueError):
            check_position(s,local,expected*np.nan,center)

    def test_rigid_pose_precedes_entity_transform(self):
        matrix = np.eye(4)
        matrix[3,0] = 3
        s = dict(pose=dict(kind="rigid",matrix=matrix.ravel().tolist()), position=[0,1,2],
                 scale=[2.,1.,1.], rotation=[0,0,0,1])
        self.assertEqual(check_position(s,np.array([[1.,0,0]]),np.array([[8.,1,2]]),np.zeros(3)),0.)

    @unittest.skipUnless(os.environ.get("GTAGEO_RECOVERY_ROOT"), "Provide an isolated Recovery export")
    def test_real_export_does_not_mix_test_or_casting_geometry(self):
        root = Path(os.environ["GTAGEO_RECOVERY_ROOT"])
        summary = read(root/"summary.json")
        for name, sha in summary["files"].items():
            check_file(root/name,sha)
        sites = read(root/"placements.json")
        self.assertEqual(len({placement(r) for r in sites}),172)
        expected = {placement(r) for r in sites if r["method"] in ("start_model","skin_bind")}
        groups = read(root/"scenes/intact/scene.json")["groups"]
        self.assertEqual({placement(g) for g in groups},expected)
        self.assertEqual(len(expected),152)
        self.assertEqual(sum(g["triangles"] for g in groups),424331)
        self.assertEqual(summary["scenes"]["casting"]["placements"],100)
        self.assertEqual(summary["scenes"]["offshore"]["placements"],3)
