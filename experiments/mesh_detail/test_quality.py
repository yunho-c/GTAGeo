# SPDX-License-Identifier: GPL-3.0-or-later
"""Synthetic tests. No installation, captured frames, GPU or Blender required."""
import json
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import numpy as np

from experiments.mesh_detail import analyze, compare_sollumz, export_glb, normal_audit, relief, terrain, validate
from experiments.mesh_detail.streams import Survey


class QualityTest(unittest.TestCase):
    def test_station_selection_requires_one_condition(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            day = root / "station-01" / "day"
            day.mkdir(parents=True)
            (day / "scene.json").touch()
            self.assertEqual(validate.station_folders(root, []), {"station-01": day})
            with self.assertRaises(ValueError):
                validate.station_folders(root, ["station-01", "station-02"])
            night = day.parent / "night"
            night.mkdir()
            (night / "scene.json").touch()
            with self.assertRaises(ValueError):
                validate.station_folders(root, [])

    def test_msaa_preserves_axial_depth(self):
        pose = np.eye(4)
        camera = dict(resolution=[8, 8], K=[[4, 0, 3.5], [0, 4, 3.5], [0, 0, 1]], camera_to_world=pose)
        record = dict(views=[dict(camera=camera, heading="_"+c) for c in "NSEWUD"], ground_center=[0]*3)
        _, center, keep = analyze.sample_rays(record, (16, 32), 1)
        _, ray, valid, scale = analyze.sample_rays(record, (16, 32), 1, sample_offset=(-.125, -.375))
        np.testing.assert_array_equal(keep, valid)
        np.testing.assert_allclose(ray[valid, 2]*scale[valid], center[valid, 2], atol=2e-7)
        np.testing.assert_allclose(ray[8, 16] / ray[8, 16, 2], [-.625/4, -.875/4, 1.], atol=1e-7)

    def test_reference_winding_and_distinct_faces(self):
        a = np.array([[0, 1, 2], [2, 1, 0], [1, 2, 3]])
        np.testing.assert_array_equal(compare_sollumz.match_faces(a, a[[1, 2]]), [1, 2])
        with self.assertRaises(ValueError):
            compare_sollumz.match_faces(a, a[:1])
        with self.assertRaises(ValueError):
            compare_sollumz.match_faces(a[:1], a[1:2])

    def test_duplicate_split_preserves_corner_values(self):
        f = np.array([[0, 1, 2], [2, 1, 0], [0, 2, 1]], np.uint32)
        attrs = dict(POSITION=np.eye(3), TEXCOORD_0=np.arange(6).reshape(3, 2))
        arrays, out, count = export_glb.split_duplicate_faces(attrs, f)
        self.assertEqual(count, 2)
        self.assertEqual(len(np.unique(np.sort(out, axis=1), axis=0)), 3)
        for k, a in arrays.items():
            np.testing.assert_array_equal(a[out], attrs[k][f])

    def test_wire_interpolation_keeps_opposite_normals(self):
        uv = np.array([[0, 0], [1, 0], [0, 1]], float)
        positions = np.column_stack((uv, np.zeros(3)))
        attrs = dict(POSITION=np.tile(positions, (2, 1)), TEXCOORD_0=np.tile(uv, (2, 1)),
                     NORMAL=np.repeat([[0., 0., 1.], [0., 0., -1.]], 3, axis=0))
        points = np.zeros((3, 8))
        points[:, 6:8] = uv * .5 + .1
        points[:, :2] = points[:, 6:8]
        traces = np.array([[0, 1, 2], [2, 1, 0]])
        out, faces = export_glb.panel_attributes(attrs, np.array([[0, 1, 2], [5, 4, 3]]), points, traces)
        self.assertEqual(len(np.unique(faces)), 6)
        np.testing.assert_allclose(out["NORMAL"][faces[:, 0], 2], [-1, 1])
        np.testing.assert_allclose(out["TEXCOORD_0"][faces[1]], points[:, 6:8])

    def test_terrain_pair_weights(self):
        corners = np.array([[.1, 0, 0], [.4, 0, 1], [.6, 1, 0], [.8, 1, 1]])
        np.testing.assert_allclose(terrain.four_weights(corners), np.eye(4))
        np.testing.assert_allclose(terrain.four_weights(np.full((1, 3), .5)), .25)
        values = np.linspace(0, 1, 50)
        np.testing.assert_allclose(terrain.srgb(terrain.linear(values)), values)

    def test_pinned_integration(self):
        y, x = np.mgrid[:33, :49]
        z = .008*np.sin(np.pi*x/48)*np.sin(np.pi*y/32)
        dx, dy = np.diff(z, axis=1), np.diff(z, axis=0)
        recovered = relief.integrate(dx, dy, 0)
        np.testing.assert_allclose(recovered, z, atol=1e-12)
        self.assertLess(np.linalg.norm(relief.integrate(dx, dy, .1)), np.linalg.norm(z))
        self.assertGreater(np.linalg.norm(relief.integrate(dx, -dy, 0)-z), .1)

    def test_patch_inside_triangle(self):
        tri = np.array([[0., 0., 0.], [2., 0., 0.], [0., 1., 0.]])
        p, f, w, (_, _, n), pitch = relief.square(tri, np.array([1., 0., 0.]), 17)
        self.assertTrue((w >= 0).all())
        np.testing.assert_allclose(w @ tri, p, atol=1e-12)
        a, b, c = p[f].transpose(1, 0, 2)
        np.testing.assert_allclose(np.cross(b-a, c-a) @ n, pitch*pitch)

    def test_tangent_transform(self):
        attrs = {"Tangent": np.array([[1, 0, 0, -1]], float)}
        stream = {"scale": [2, 1, 3], "rotation": [0, 0, 1, 1]}
        t = normal_audit.tangents(attrs, stream, np.array([[0., 0., 1.]]))
        np.testing.assert_allclose(t, [[0, 1, 0, 1]], atol=1e-7)
        np.testing.assert_allclose(export_glb.y_up(np.eye(3)), [[1, 0, 0], [0, 0, -1], [0, 1, 0]])

    def test_legacy_a8(self):
        with TemporaryDirectory() as tmp:
            h = bytearray(128)
            h[:4] = b"DDS "
            struct.pack_into("<2I", h, 12, 2, 2)
            struct.pack_into("<3I", h, 80, 2, 0, 8)
            p = Path(tmp) / "test.dds"
            p.write_bytes(h + bytes([10, 20, 30, 40]))
            data = normal_audit.rgba(p)
            np.testing.assert_array_equal(data[:, :, 3], [[10, 20], [30, 40]])
            self.assertFalse(data[:, :, :3].any())

    def test_two_sided_alpha_and_hidden_proxy(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            v = np.array([[-1, 1, -1, 0, -1, 0, .5, .5], [1, 1, -1, 0, -1, 0, .5, .5],
                          [0, 1, 1, 0, -1, 0, .5, .5]], np.float32)
            near, proxy, far = v.copy(), v.copy(), v.copy()
            proxy[:, 1] = .5
            far[:, 1] = 3
            np.vstack((near, proxy, far)).tofile(root/"vertices.f32")
            np.array([[2, 1, 0], [3, 4, 5], [6, 7, 8]], "<i4").tofile(root/"faces.i32")
            (root/"tree.u8").write_bytes(bytes([90]*4))
            tree = dict(name="trees_normal.sps", bucket=3, alpha=dict(path="tree.u8", width=2, height=2))
            other = dict(name="default.sps", bucket=0, alpha=None)
            groups = [dict(triangles=1, material=m, renderMask=b) for m, b in ((tree, 253), (other, 226), (other, 255))]
            s = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=10, groups=groups))
            o, r = np.zeros((1, 3), np.float32), np.array([[0, 1, 0]], np.float32)
            mesh = validate.Surface(s, visible=True, two_sided=True)
            self.assertAlmostEqual(mesh.trace(o, r, "all")[0][0], 3., delta=1e-6)
            self.assertAlmostEqual(mesh.trace(o, r, "all", foliage=.25)[0][0], 1., delta=1e-6)
            self.assertAlmostEqual(validate.Surface(s).first(o, r)[0][0], .5, delta=1e-6)

    def test_interleaved_source_and_glb(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = np.eye(3, dtype="<f4")
            p.tofile(root/"source.bin")
            np.column_stack((p, p, p[:, :2])).tofile(root/"vertices.f32")
            np.arange(3, dtype="<i4").tofile(root/"faces.i32")
            stream = dict(firstVertex=0, count=3, stride=12, offset=0,
                          layout=dict(Position=dict(offset=0, type="Float3")))
            mat = dict(name="default.sps", bucket=0, alpha=None, maps={}, samplers={})
            group = dict(map="test", entity=0, asset="triangle", triangles=1, stream=stream,
                         renderMask=255, material=mat)
            (root/"scene.json").write_text(json.dumps(dict(groups=[group], radius=10, center=[0]*3)))
            survey = Survey(root)
            np.testing.assert_array_equal(survey.attributes(0)["Position"], p)
            report = export_glb.export(survey, root/"test.glb")
            del survey  # Release memory-mapped input files before Windows cleans the directory.
            self.assertEqual(report["triangles"], 1)
            data = (root/"test.glb").read_bytes()
            self.assertEqual(struct.unpack("<4sII", data[:12]), (b"glTF", 2, len(data)))
            self.assertEqual(len(data) % 4, 0)


if __name__ == "__main__":
    unittest.main()
