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

from PIL import Image

from static_geometry.glb import GLB
from static_geometry.reference import checksum
from .assets import prepare, preview_glb
from .collect import SELECTION, selection, validate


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
            payload = (cache / (kind + ".js")).read_text()
            binary = gzip.decompress(base64.b64decode(payload.split('"')[1]))
            self.assertEqual(binary, ply.read_bytes() if kind == "mesh" else preview_glb(path))
            self.assertEqual(checksum(source), receipt["files"][source.name])
        ply.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "checksum"):
            prepare(self.root, cache, receipt)


if __name__ == "__main__":
    unittest.main()
