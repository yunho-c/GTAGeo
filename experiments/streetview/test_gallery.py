# SPDX-License-Identifier: GPL-3.0-or-later
"""Small fixtures for collection and offline viewer assets, with no game data."""
import base64
import gzip
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np
from PIL import Image

from static_geometry.glb import GLB
from static_geometry.mesh import write_ply
from static_geometry.reference import checksum
from .assets import prepare, prepare_inspection, preview_glb
from .collect import SELECTION, selection, validate
from .relief import experiment, refine, split_edges


def unpack(path):
    return gzip.decompress(base64.b64decode(path.read_text().split('"')[1]))


class GalleryTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_recipe(self):
        items = selection(SELECTION)
        self.assertEqual(len(items), 10)
        self.assertEqual(len({row["station_id"] for row in items}), len(items))
        for row in items:
            self.assertGreater(float(row["lens_mm"]), 0)

    def test_unflagged_daylight(self):
        n = 6 * 1024**2
        qc = dict(views=18, samples=n, actor_pixels=0, flagged_pixels=0, histogram={"0": n})
        record = dict(station_id="road", condition="daylight", static_scene=qc, needs_review=False,
                      pose_review=False, archived_center_offset_m=0, views=[{}]*18,
                      depth_projections=[{"samples": 4}]*6)
        validate(record, "road")
        for patch in [dict(needs_review=True), dict(pose_review=True), dict(station_id="other"),
                      dict(depth_projections=[]), dict(static_scene=qc | dict(flagged_pixels=1)),
                      dict(static_scene=qc | dict(histogram={"0": n-1, "33": 1}))]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                validate(record | patch, "road")

    def fixture(self):
        model = GLB([0, 0, 0])
        for mode in ("RGB", "RGBA"):
            png = io.BytesIO()
            Image.new(mode, (16, 8)).save(png, "PNG")
            view = model.view(png.getvalue())
            model.doc["images"].append(dict(bufferView=view, mimeType="image/png"))
        model.view(b"unchanged vertex stream")
        path = self.root / "high.glb"
        model.write(path)
        return path

    def test_preview_keeps_geometry_and_alpha(self):
        blob = preview_glb(self.fixture(), limit=8)
        magic, version, length, n, kind = struct.unpack_from("<4sIII4s", blob)
        self.assertEqual((magic, version, length, kind), (b"glTF", 2, len(blob), b"JSON"))
        doc = json.loads(blob[20:20+n])
        data = blob[28+n:]
        self.assertEqual(doc["buffers"][0]["byteLength"], len(data))

        def view(index):
            info = doc["bufferViews"][index]
            start = info["byteOffset"]
            self.assertEqual(start % 4, 0)
            return data[start:start + info["byteLength"]]

        for i, mode in enumerate(("RGB", "RGBA")):
            with Image.open(io.BytesIO(view(i))) as image:
                self.assertEqual(image.size, (8, 4))
                self.assertEqual(image.mode, mode)
        self.assertEqual(view(2), b"unchanged vertex stream")

    def test_payload_and_source_integrity(self):
        path = self.fixture()
        ply = self.root / "high.ply"
        ply.write_bytes(b"\x00\xff test")
        receipt = {"files": {p.name: checksum(p) for p in (ply, path)}}
        cache = self.root / "cache"
        prepare(self.root, cache, receipt)
        for kind, source in (("mesh", ply), ("textured", path)):
            binary = unpack(cache / (kind + ".js"))
            self.assertEqual(binary, ply.read_bytes() if kind == "mesh" else preview_glb(path))
            self.assertEqual(checksum(source), receipt["files"][source.name])
        ply.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            prepare(self.root, cache, receipt)

    def inspection_fixture(self, mapped=True):
        # The first vertex is unused. The visible triangle has reversed winding.
        vertices = np.array([[2, 3, 4, 1, 0, 0, 0, 0],
                             [0, 0, 0, 0, 0, -2, .25, .25],
                             [1, 0, 0, 0, 0, -1, .75, .25],
                             [0, 1, 0, 0, 0, -1, .25, .75]], dtype="<f4")
        faces = np.array([[1, 3, 2]], dtype="<i4")
        vertices.tofile(self.root / "vertices.f32")
        faces.tofile(self.root / "faces.i32")
        write_ply(self.root / "high.ply", vertices, faces, [0])
        height = dict(width=2, height=2, path="tile.u8")
        (self.root / "tile.u8").write_bytes(bytes([255, 0, 128, 64]))
        material = dict(name="normal_spec_dpm.sps", bucket=0, samplers={"heightSampler": "wall"},
                        parameters=dict(heightScale=.1, heightBias=-.25), height=height if mapped else None)
        group = dict(material=material, renderMask=1, usable=True, triangles=1, asset="panel")
        (self.root / "scene.json").write_text(json.dumps(dict(radius=45, groups=[group])))
        receipt = dict(files={p.name: checksum(p) for p in self.root.iterdir()})
        cache = self.root / "cache"
        cache.mkdir()
        return receipt, cache, vertices, faces, material

    def test_inspection_payloads(self):
        receipt, cache, vertices, _, _ = self.inspection_fixture()
        self.assertEqual(prepare_inspection(self.root, cache, receipt), 1)
        self.assertEqual(unpack(cache / "normals.js"), vertices[1:, 3:6].tobytes())
        binary = unpack(cache / "height.js")
        start = 4 + struct.unpack_from("<I", binary)[0]
        info = json.loads(binary[4:start])
        patch, = info["patches"]
        self.assertEqual((patch["first"], patch["count"], patch["start"], patch["vertices"]), (0, 1, 0, 3))
        self.assertEqual(patch["focus"], 0)
        image = start + info["textures"][patch["texture"]]["offset"]
        self.assertEqual(binary[image:image+4], (self.root / "tile.u8").read_bytes())
        uv = start + patch["uv"]
        self.assertEqual(binary[uv:uv+24], vertices[1:, 6:8].tobytes())
        binary = unpack(cache / "displacement.js")
        count, = struct.unpack_from("<I", binary)
        self.assertGreater(count, 3)
        np.testing.assert_array_equal(np.frombuffer(binary, "<f4", 9, 4).reshape(-1, 3), vertices[1:, :3])
        np.testing.assert_allclose(np.frombuffer(binary, "<f4", 3, 4+12*count), [0, 0, -1])
        np.testing.assert_allclose(np.frombuffer(binary, "<f4", 3, 4+24*count),
                                   [.075, -.025, .1*(128/255 - .25)])
        indices = np.frombuffer(binary, "<u4", offset=4+28*count).reshape(-1, 3)
        self.assertEqual(indices.max(), count-1)
        self.assertGreater(len(indices), 1)
        for name, digest in receipt["files"].items():
            self.assertEqual(checksum(self.root / name), digest)
        (self.root / "tile.u8").write_bytes(bytes(4))
        with self.assertRaisesRegex(ValueError, "checksum"):
            prepare_inspection(self.root, cache, receipt)

    def test_pxm_midpoint_and_invalid_normal(self):
        _, _, vertices, faces, material = self.inspection_fixture()
        vertices[1, 3:6] = 0
        material["name"] = "normal_spec_pxm.sps"
        pixels = np.full((2, 2), 255, dtype=np.uint8)
        _, normals, delta, _ = experiment(vertices, faces, material, pixels, budget=1)
        np.testing.assert_allclose(delta, [0, .05, .05])
        self.assertTrue(np.isfinite(normals).all())

    def test_all_edge_splits_preserve_area_and_winding(self):
        _, _, vertices, faces, _ = self.inspection_fixture()
        for code in range(8):
            split = (code & np.array([[1, 2, 4]])) != 0
            dense, triangles = split_edges(vertices, faces, split)
            a, b, c = dense[triangles, :3].transpose(1, 0, 2)
            areas = np.cross(b - a, c - a)[:, 2]
            self.assertEqual(len(areas), 1 + split.sum())
            self.assertTrue((areas < 0).all())
            self.assertEqual(areas.sum(), -1)

    def test_local_refinement_has_no_interior_cracks(self):
        square = np.array([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0]], dtype=float)
        dense, faces = refine(square, np.array([[0, 1, 2], [0, 2, 3]]), square[0], budget=500)
        self.assertGreater(len(faces), 100)
        self.assertLessEqual(len(faces), 500)
        edges = np.stack((faces, np.roll(faces, 1, axis=1)), axis=2).reshape(-1, 2)
        shared, counts = np.unique(np.sort(edges, axis=1), axis=0, return_counts=True)
        self.assertTrue((counts <= 2).all())
        boundary = dense[shared[counts == 1], :2]
        self.assertTrue((((boundary == 0).all(axis=1)) | ((boundary == 1).all(axis=1))).any(axis=1).all())

    def test_no_scalar_height_and_mismatched_ply(self):
        receipt, cache, vertices, faces, _ = self.inspection_fixture(mapped=False)
        self.assertEqual(prepare_inspection(self.root, cache, receipt), 0)
        self.assertEqual([p.name for p in cache.iterdir()], ["normals.js"])
        write_ply(self.root / "high.ply", vertices, faces[:, ::-1], [0])
        with self.assertRaisesRegex(ValueError, "face order"):
            prepare_inspection(self.root, cache, receipt)


if __name__ == "__main__":
    unittest.main()
