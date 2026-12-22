"""Synthetic geometry, occlusion, registration and nodata tests for the aerial products."""

import tempfile
import unittest
from pathlib import Path

import numpy as np

try:
    from scripts.aerial import mosaic as m
    from scripts.aerial import oblique
    from scripts.aerial import rasters as r
except ModuleNotFoundError as exc:
    if exc.name not in ("numba", "rasterio"):
        raise
    raise unittest.SkipTest("Install the optional aerial map dependencies") from exc


class RasterTests(unittest.TestCase):
    def test_center_sample_and_missing_rays(self):
        # An axial distance of f*pitch maps one source pixel to one output pixel.
        depth = np.full((8, 8), 8.0, np.float32)
        depth[1, 4] = 0
        depth[3, 2] = np.nan
        z = m.project(depth, 23.0, 8.0, 1.0, 80.0, 4)
        self.assertEqual(np.isfinite(z).sum(), 62)
        self.assertTrue(np.isneginf(z[3, 6]))
        self.assertTrue(np.isneginf(z[5, 4]))
        np.testing.assert_array_equal(z[np.isfinite(z)], 15)
        self.assertTrue(np.isneginf(z[:2]).all())

    def test_depth_test_color_order_and_axis_signs(self):
        img = np.zeros((32, 32, 3), np.uint8)
        img[:16, :16] = [8, 100, 249]
        high = np.full((8, 8), 12, np.float32)
        low = high - 1
        accum = np.zeros((8, 8, 5), np.float32)
        source = np.zeros((8, 8), np.uint16)
        for layer, tag in [(high, 12), (low, 3)]:
            m.shade(img, layer, high, 0, 0, 44.0, 32.0, 1.0, tag, accum, source)
        out = m.finish(high, accum)
        np.testing.assert_array_equal(out[1, 1], [249, 100, 8])
        np.testing.assert_array_equal(out[6, 6], [0, 0, 0])
        np.testing.assert_array_equal(source, 12)

    def test_each_oblique_agrees_with_known_plane_and_direction(self):
        n = 64
        focal = 56.0
        v = np.arange(n, dtype=np.float32)[:, None]
        depth = 32 / (oblique.C + oblique.S * (v - (n - 1) / 2) / focal)
        depth = np.tile(depth, (1, n))
        bgr = np.full((n, n, 3), [22, 31, 177], np.uint8)
        for hx, hy in oblique.BEARINGS.values():
            ids = np.zeros((96, 96), np.int32)
            y, x = 48 - hy * 22, 48 + hx * 22
            ids[y, x] = 1
            ids[48 + hy * 22, 48 - hx * 22] = 2
            ids[y + 1, x] = 3
            active = np.ones((12, 12), np.uint8)
            ref = np.array([np.nan, np.nan, 17.0], np.float32)
            z = np.zeros(3, np.float32)
            w = np.zeros_like(z)
            src = np.zeros(3, np.uint16)
            rgb = np.zeros((3, 3), np.uint8)
            oblique.recover(
                depth,
                bgr,
                42.0,
                focal,
                800.0,
                1.0,
                hx,
                hy,
                44,
                ids,
                active,
                ref,
                z,
                w,
                rgb,
                src,
            )
            np.testing.assert_array_equal(src, [44, 0, 0])
            self.assertAlmostEqual(float(z[0]), 10.0, places=4)
            np.testing.assert_array_equal(rgb[0], [177, 31, 22])

    def test_north_up_and_matching_coarse_extent(self):
        box = r.bounds([(-27, -29), (32, 60)])
        self.assertEqual(box, (-3456, -3712, 4224, 7808))
        for factor in (1, 8):
            config = r.profile(box, factor, "uint8", 4)
            window = r.window((-27, 60), box, factor)
            self.assertEqual((window.col_off, window.row_off), (0, 0))
            last = r.window((32, -29), box, factor)
            p = config["transform"]
            self.assertEqual(
                tuple(
                    r.rio.transform.xy(
                        p,
                        last.row_off + last.height,
                        last.col_off + last.width,
                        offset="ul",
                    )
                ),
                (4224, -3712),
            )
            self.assertEqual(
                (config["width"] * factor, config["height"] * factor), (61440, 92160)
            )
            self.assertEqual((p.a, p.e), (0.125 * factor, -0.125 * factor))

    def test_partial_box_mean_and_alpha(self):
        z = np.full((16, 16), np.nan, np.float32)
        z[:8, :8] = 2
        z[0, 0] = np.nan
        z[9, 3] = -10
        tile = {
            "source": np.isfinite(z).astype(np.uint16),
            "z": z,
            "count": np.isfinite(z).astype(np.uint8),
            "rgb": np.full((16, 16, 3), [30, 40, 50], np.uint8),
        }
        prod = r.products(tile)
        np.testing.assert_allclose(
            prod[r.SMALL_Z][0], [[2, np.nan], [-10, np.nan]], equal_nan=True
        )
        np.testing.assert_array_equal(prod[r.SMALL][:, 1, 0], [30, 40, 50, 255])
        np.testing.assert_array_equal(prod[r.SMALL][:, 1, 1], 0)

    def test_verified_tiles_only_patch_gaps(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            row = {"seq": "1"}
            for name in ("nadir", "fill"):
                (work / name).mkdir()
            a = np.zeros((m.SIDE, m.SIDE), np.float32)
            a[0, 0] = np.nan
            src = np.zeros(a.shape, np.uint16)
            src[0, 1] = 1
            m.write_tile(
                work / "nadir" / m.tile_name(row),
                {"z": a, "source": src, "rgb": np.zeros((*a.shape, 3), np.uint8)},
            )
            dest = work / "fill" / m.tile_name(row)
            for position in (0, 1, 2):
                m.write_tile(
                    dest,
                    {
                        "idx": np.array([position]),
                        "rgb": np.full((1, 3), 100, np.uint8),
                        "source": np.array([7]),
                        "z": np.array([10.0]),
                    },
                )
                if position:
                    with self.assertRaises(ValueError):
                        oblique.merged(work, row)
                else:
                    result = oblique.merged(work, row)
                    self.assertEqual(float(result["z"][0, 0]), 10.0)
                    self.assertEqual(result["source"][0, 0], 7)

    def test_geotiff_exact_metric_readback(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = r.profile((-128, -128, 0, 0), 1, "float32", 1)
            path = Path(tmp) / "z.tif"
            z = (
                np.arange(m.SIDE * m.SIDE, dtype=np.float32).reshape(m.SIDE, m.SIDE)
                / 1000
            )
            z[:10, :22] = np.nan
            with r.rio.open(path, "w", **config) as ds:
                ds.write(z, 1)
            with r.rio.open(path) as ds:
                self.assertEqual(ds.xy(0, 0), (-127.9375, -0.0625))
                self.assertEqual(r.checksum(ds.read(1)), r.checksum(z))
                self.assertTrue(np.isnan(ds.nodata))
