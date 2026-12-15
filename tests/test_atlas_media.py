"""Codec invariants, including JXL readback if libjxl tools are installed."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from scripts import atlas_media as media


class TestDepth(unittest.TestCase):
    def test_layout_and_boundary(self):
        x = np.array([[0, .001, 1.5], [65.535, 65.536, 4990.0347]], np.float32)
        planes = media.pack_range(x)
        self.assertEqual(planes.shape, (4, 3))
        self.assertEqual(planes.dtype, np.uint16)
        np.testing.assert_array_equal(planes[:, :2], [[0, 1], [65535, 0], [0, 0], [0, 1]])
        decoded = media.unpack_range(planes)
        np.testing.assert_array_equal(decoded == 0, x == 0)
        np.testing.assert_allclose(decoded, x, atol=.00051, rtol=0)

    def test_invalid_or_out_of_range(self):
        for x in [-1, np.nan, np.inf]:
            with self.subTest(x=x), self.assertRaises(ValueError):
                media.pack_range(np.array([[x]], np.float32))
        for x in [.0001, 17000]:
            with self.subTest(x=x), self.assertRaises(media.UnrepresentableRange):
                media.pack_range(np.array([[x]], np.float32))
        for invalid in (np.zeros((3, 4), np.uint16), np.zeros((2, 4), np.uint8),
                        np.array([[0], [256]], np.uint16)):
            with self.assertRaises(ValueError):
                media.unpack_range(invalid)

    def test_corrupted_readback_fails(self):
        x = np.ones((4, 3), np.float32)
        with (tempfile.TemporaryDirectory() as d,
              patch.object(media, "_encode", return_value=b"test"),
              patch.object(media, "_decode", return_value=np.zeros((8, 3), np.uint16)),
              self.assertRaises(ValueError)):
            media.write_range(Path(d) / "range.jxl", x)


class TestInventory(unittest.TestCase):
    def test_legacy_and_jxl(self):
        self.assertEqual(media.media_names({"sha256": dict.fromkeys(media.LEGACY)}), media.LEGACY)
        record = dict(sha256=dict.fromkeys(media.JXL, "digest"),
                      rgb_stitch=dict(encoding=media.RGB_ENCODING, panorama_sha256="digest"),
                      range_encoding=dict(media.RANGE_ENCODING, shape=[2048, 4096]))
        self.assertEqual(media.media_names(record), media.JXL)
        with self.assertRaises(ValueError):
            media.media_names(dict(record, sha256=dict.fromkeys(media.JXL, "different")))
        with self.assertRaises(ValueError):
            media.media_names(dict(record, range_encoding=dict(record["range_encoding"], shape=[4096, 2048])))
        with self.assertRaises(ValueError):
            media.media_names(dict(record, sha256={"../a": "digest", "range_m.jxl": "digest"}))
        record.update(sha256=dict.fromkeys(media.FALLBACK, "digest"),
                      range_encoding=dict(codec="float32-exr"))
        self.assertEqual(media.media_names(record), media.FALLBACK)


class TestLibJxl(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            media.tool("cjxl")
            media.tool("djxl")
        except FileNotFoundError as exc:
            raise unittest.SkipTest(str(exc))

    def test_codec_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            depth = np.linspace(0, 5050, 64 * 128, dtype=np.float32).reshape(64, 128)
            depth[::3, ::3] = 0
            decoded = media.write_range(Path(folder) / "range_m.jxl", depth)
            np.testing.assert_allclose(decoded, depth, rtol=0, atol=.00051)
            np.testing.assert_array_equal(decoded == 0, depth == 0)
            bgr = np.zeros((64, 128, 3), np.uint8)
            bgr[:, :64] = [190, 100, 30]
            bgr[:, 64:] = [40, 60, 230]
            path = Path(folder) / "panorama.jxl"
            path.write_bytes(media.encode_rgb(bgr))
            self.assertGreater(cv2.PSNR(media.read_rgb(path), bgr), 35)
            path.write_bytes(b"corrupt")
            with self.assertRaises(OSError):
                media.read_rgb(path)
