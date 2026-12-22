"""Check that map-tile compression preserves position, masks and RGB channel order."""

import csv
import tempfile
import unittest
from pathlib import Path

import numpy as np

try:
    from scripts.aerial import jxl_height as height
    from scripts.aerial import jxl_map, run
    from scripts.aerial import jxl_tiles as j
    from scripts.aerial import rasters as r
except ModuleNotFoundError as exc:
    if exc.name not in {"numba", "rasterio"}:
        raise
    raise unittest.SkipTest("Install the optional aerial map dependencies") from exc


class TileTests(unittest.TestCase):
    def test_signed_height_zeros_and_plane_carries(self):
        z = np.array(
            [
                [-12.067, -0.001, -0.0001, 0.0, np.nan],
                [0.001, 65.535, 65.536, 805.153, 0.0625],
            ],
            dtype=np.float32,
        )
        planes = height.pack_height(z)
        self.assertEqual(planes.shape, (4, 5))
        self.assertEqual(planes.dtype, np.uint16)
        self.assertEqual(planes[0, 3], 0)
        self.assertEqual(planes[2, 3], 128)
        self.assertEqual(planes[2, 4], 0)
        got = height.unpack_height(planes)
        np.testing.assert_array_equal(
            got,
            [[-12.067, -0.001, 0, 0, np.nan], [0.001, 65.535, 65.536, 805.153, 0.062]],
        )
        self.assertLessEqual(np.nanmax(np.abs(got * 1000 - z.astype("f8") * 1000)), 0.5)
        planes[-1, 0] = 256
        with self.assertRaises(ValueError):
            height.unpack_height(planes)

    def test_height_out_of_range_fails_before_integer_cast(self):
        for invalid in (np.inf, -np.inf, -8388.608, 8388.608, 1e23):
            with self.assertRaises(ValueError):
                height.pack_height(np.array([[invalid]], dtype=np.float32))
        missing = np.full((3, 2), np.nan, np.float32)
        self.assertTrue(
            np.isnan(height.unpack_height(height.pack_height(missing))).all()
        )

    def test_masked_error(self):
        ref = np.zeros((2, 2, 4), np.uint8)
        ref[0, :, 3] = 255
        other = ref.copy()
        other[1, :, :3] = 255  # Missing colors are irrelevant.
        other[0, 1, :3] = (2, 4, 6)
        score = j.metrics(ref, other)
        self.assertEqual(score["rgb_sse"], 56)
        self.assertEqual(score["valid_pixels"], 2)
        self.assertAlmostEqual(score["rmse"], (56 / 6) ** 0.5)
        other[1, 1, 3] = 1
        with self.assertRaisesRegex(ValueError, "alpha"):
            j.metrics(ref, other)
        with self.assertRaisesRegex(ValueError, "Empty"):
            j.metrics(ref[1:], ref[1:])

    def test_invalid_options(self):
        for q in (-1, 0, 100, 101):
            with self.assertRaises(ValueError):
                j.encode(b"", q)
        for qs, workers in (([], 2), ([80, 80], 2), ([80], 0)):
            with self.assertRaises(ValueError):
                j.export(None, None, qs, workers)

    @staticmethod
    def mosaic(root):
        a = np.zeros((4, j.SIDE, j.SIDE), np.uint8)
        a[:3] = np.array([220, 91, 18], np.uint8)[:, None, None]
        a[:3, 300:600] = np.array([28, 64, 215], np.uint8)[:, None, None]
        a[3, 1:] = 255
        n = int((a[3] > 0).sum())
        box = r.bounds([(-2, 3)])
        with r.rio.open(root / r.FULL, "w", **r.profile(box, 1, "uint8", 4)) as ds:
            ds.descriptions = r.PRODUCTS[0][-1]
            ds.update_tags(frames_sha256="example")
            ds.write(a)
        z = np.full((j.SIDE, j.SIDE), -12.067, np.float32)
        z[0, :128] = np.nan
        z[1:4] = 0
        z[200:300] = 805.153
        z1 = r.area_mean(z, np.isfinite(z))
        for name, scale, data, band in [
            (r.DSM, 1, z, "surface_z_m"),
            (r.SMALL_Z, 8, z1, "mean_surface_z_m"),
        ]:
            with r.rio.open(
                root / name, "w", **r.profile(box, scale, "float32", 1)
            ) as ds:
                ds.descriptions = (band,)
                ds.update_tags(frames_sha256="example")
                ds.set_band_unit(1, "m")
                ds.write(data, 1)
        nz = int(np.isfinite(z).sum())
        idx = root / "cells.csv"
        with idx.open("w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow(
                [
                    "seq",
                    "grid_x",
                    "grid_y",
                    "rgb_valid",
                    "height_valid",
                    r.FULL + "_sha256",
                    r.DSM + "_sha256",
                    r.SMALL_Z + "_sha256",
                ]
            )
            writer.writerow(
                [37, -2, 3, n, nz, r.checksum(a), r.checksum(z), r.checksum(z1)]
            )
        run.save(
            root / "written.json",
            {"frames_sha256": "example", "cells_sha256": run.digest(idx)},
        )
        run.save(
            root / "verified.json",
            {
                "frames_sha256": "example",
                "cells": 1,
                "bounds_m": list(box),
                "rgb_valid": n,
                "height_valid": nz,
            },
        )
        return np.moveaxis(a, 0, -1)

    def test_paired_catalog_prefers_q90_and_matches_both_height_grids(self):
        try:
            for tool in ("cjxl", "djxl"):
                j.media.tool(tool)
        except FileNotFoundError:
            self.skipTest("Requires libjxl tools")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.mosaic(root)
            out = root / "jxl"
            manifest = jxl_map.export(root, workers=2)
            self.assertEqual(manifest["rgb_quality"], 90)
            self.assertFalse((out / "q80").exists())
            row = jxl_map.table(out / "tiles.csv")[37]
            self.assertEqual(row["rgb"], "q90/aerial_0000037.jxl")
            self.assertGreater(int(row["height_valid"]), int(row["rgb_valid"]))
            rgb, z = jxl_map.read_pair(out, 37)
            self.assertEqual(z.shape, rgb.shape[:2])
            self.assertTrue(np.isnan(z[0, 0]))
            self.assertEqual(z[0, -1], -12.067)
            self.assertEqual(z[1, 0], 0)
            self.assertEqual(z[225, 0], 805.153)
            _, z1 = jxl_map.read_pair(out, 37, coarse=True)
            self.assertEqual(z1.shape, (128, 128))
            self.assertTrue(np.isfinite(z1).all())
            self.assertEqual(z1[30, 0], 805.153)
            self.assertEqual(jxl_map.export(root, workers=2), manifest)
            (out / row["height"]).write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "damaged height"):
                jxl_map.assemble(root, out)

    def test_export_readback_and_damage(self):
        try:
            for tool in ("cjxl", "djxl"):
                j.media.tool(tool)
        except FileNotFoundError:
            self.skipTest("Requires libjxl tools")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pixels = self.mosaic(root)
            out = root / "jxl"
            j.export(root, out, [80, 90], 2)
            for q in (80, 90):
                dest = out / f"q{q}"
                manifest = run.read(dest / "manifest.json")
                self.assertEqual(manifest["quality"], q)
                self.assertEqual(
                    manifest["index_sha256"], run.digest(dest / "tiles.csv")
                )
                with (dest / "tiles.csv").open(encoding="utf-8") as f:
                    (record,) = csv.DictReader(f)
                self.assertEqual(record["file"], "aerial_0000037.jxl")
                self.assertEqual(int(record["west_m"]), -256)
                self.assertEqual(int(record["north_m"]), 512)
                tile = dest / record["file"]
                self.assertEqual(run.digest(tile), record["sha256"])
                self.assertEqual(tile.stat().st_size, manifest["bytes"])
                decoded = j.decode(tile.read_bytes())
                np.testing.assert_array_equal(decoded[..., 3], pixels[..., 3])
                np.testing.assert_allclose(decoded[100, 100, :3], [220, 91, 18], atol=8)
                np.testing.assert_allclose(decoded[500, 100, :3], [28, 64, 215], atol=8)
                self.assertAlmostEqual(
                    manifest["rgb_rmse"], j.metrics(pixels, decoded)["rmse"]
                )
            tile.write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Existing tile differs"):
                j.export(root, out, [90], 1)
            self.assertEqual(tile.read_bytes(), b"bad")
            with (root / "cells.csv").open("a") as f:
                f.write("\n")
            with self.assertRaisesRegex(ValueError, "grid"):
                j.export(root, out, [80], 1)
