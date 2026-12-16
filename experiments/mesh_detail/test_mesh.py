# SPDX-License-Identifier: GPL-3.0-or-later
"""Small deterministic tests independent of the game and atlas."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import numpy as np

from experiments.mesh_detail import analyze as mesh


class MeshTest(unittest.TestCase):
    def test_integer_source_pixel_and_world_axes(self):
        # The centre of an even-sized N face falls between two pixels.
        # The atlas samples by truncation at (side - 1), not by rounding.
        camera = dict(resolution=[8, 8], K=[[4, 0, 3.5], [0, 4, 3.5], [0, 0, 1]],
                      camera_to_world=[[1, 0, 0, 3], [0, 0, 1, 4], [0, -1, 0, 5], [0, 0, 0, 1]])
        views = [dict(camera=camera, heading="_" + h) for h in "NSEWUD"]
        record = dict(views=views, ground_center=[3, 4, 5])
        o, d, valid = mesh.sample_rays(record, (16, 32), 1)
        self.assertTrue(valid[8, 16])
        np.testing.assert_allclose(o[8, 16], 0)
        np.testing.assert_allclose(d[8, 16], np.array([-.5, 4., .5]) / np.sqrt(16.5), atol=1e-6)
        np.testing.assert_allclose(np.linalg.norm(d[valid], axis=1), 1., atol=1e-6)

    def test_cast_skips_backface_and_preserves_indices(self):
        v = np.array([[-1, 1, -1], [1, 1, -1], [0, 1, 1]], np.float32)
        v = np.vstack((v, 3 * v))
        f = np.array([[2, 1, 0], [3, 4, 5]])
        rays = np.array([[0, 1, 0], [1, 0, 0]], np.float32)
        distances, hit = mesh.cast(v, f, np.zeros_like(rays), rays)
        np.testing.assert_array_equal(hit, [1, -1])
        self.assertAlmostEqual(distances[0], 3., delta=1e-6)

    def test_shared_edges_and_winding(self):
        square = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], np.float32)
        indices = np.array([[0, 1, 2], [0, 2, 3]])
        v, f = mesh.subdivide(square, indices, 2)
        self.assertEqual((len(v), len(f)), (25, 32))
        a, b, c = v[f].transpose(1, 0, 2)
        np.testing.assert_allclose(np.cross(b - a, c - a)[:, 2], 1 / 16)
        with self.assertRaises(ValueError):
            mesh.subdivide(square, indices, 10)

    def test_height_wrap_and_uv_orientation(self):
        image = np.array([[0, 20], [80, 100]], np.uint8)
        uv = np.array([[.25, .25], [.25, .75], [-.25, 1.25], [.5, .5], [0., .25]])
        np.testing.assert_allclose(mesh.height_at(image, uv) * 255, [0, 80, 20, 50, 10])

    def test_trace_double_sided_gate(self):
        vertices = np.zeros((4, 8), np.float32)
        vertices[:, :3] = [[-1, 2, -1], [1, 2, -1], [1, 2, 1], [-1, 2, 1]]
        vertices[:, 6:] = [[-1, 0], [0, 0], [0, 1], [-1, 1]]
        faces = np.array([[0, 1, 2], [0, 2, 3], [2, 1, 0], [3, 2, 0]])
        mask = np.full((32, 32), 255, np.uint8)
        mask[8:24, 8:24] = 0
        v, f = mesh.trace_panel(vertices, faces, mask)
        rays = np.array([[0, 1, 0], [.4, 1, 0]], np.float32)
        _, hit = mesh.cast(v, f, np.zeros_like(rays), rays)
        self.assertEqual(hit[0], -1)
        self.assertGreaterEqual(hit[1], 0)
        np.testing.assert_allclose(v[:, 1], 2.)
        vertices[1, 1] += .1
        with self.assertRaisesRegex(ValueError, "affine"):
            mesh.trace_panel(vertices, faces, mask)

    def test_known_displacement_and_ply(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / "tex.u8").write_bytes(bytes([255]) * 4)
            material = dict(name="normal_spec_dpm.sps", samplers={"heightSampler": "synthetic"},
                            parameters={"heightScale": .016, "heightBias": -.5},
                            height=dict(path="tex.u8", width=2, height=2))
            scene = dict(groups=[dict(usable=True, asset="plane", material=material)], radius=10)
            vs = np.array([[-1, 2, -1, 0, -1, 0, 0, 0], [1, 2, -1, 0, -1, 0, 1, 0],
                           [0, 2, 1, 0, -1, 0, .5, 1]], np.float32)
            rays = np.array([[0, 1, 0]], np.float32)
            result = mesh.trial(folder, scene, vs, np.array([[0, 1, 2]]), np.array([0]), 0, 2,
                                np.zeros_like(rays), rays, np.array([1.992]), np.array([2.]))
            med = {k: v["median_mm"] for k, v in result["all_common"].items()}
            for name, expected in dict(base=8, control=8, relief=0, flat_offset=0, inverted=16).items():
                self.assertAlmostEqual(med[name], expected, places=3)
            header, body = (folder / "trial-0-L2-relief.ply").read_bytes().split(b"end_header\n")
            self.assertIn(b"element face 16\n", header)
            self.assertEqual(len(body), 15 * 12 + 16 * 17)
            np.testing.assert_allclose(vs[:, 1], 2.)


if __name__ == "__main__":
    unittest.main()
