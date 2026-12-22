"""Offline tests for grouped camera moves, recovery and the calibrated JXL products."""

import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from scripts.aerial import archive, multi, production, run, views


class FiveViewTests(unittest.TestCase):
    def test_compass_axes(self):
        # Cross-check GTA east/north signs, pitch from vertical, and handedness.
        directions = {"N": (0, 1), "E": (1, 0), "S": (0, -1), "W": (-1, 0)}
        angle = math.radians(35)
        for face, (x, y) in directions.items():
            R = archive.rotation(face)
            np.testing.assert_allclose(
                R[:, 2],
                [math.sin(angle) * x, math.sin(angle) * y, -math.cos(angle)],
                atol=1e-7,
            )
            np.testing.assert_allclose(R[:, 0], [y, -x, 0], atol=1e-7)
            np.testing.assert_allclose(R.T @ R, np.eye(3), atol=1e-7)
            self.assertAlmostEqual(np.linalg.det(R), 1)
        np.testing.assert_allclose(archive.rotation("D"), np.diag([1, -1, -1]))

    def test_sparse_retry_is_one_visit_per_station(self):
        rows = [{"seq": str(i)} for i in range(1, 6)]
        accepted = {(1, "D"), (3, "W"), (3, "S"), *((4, f) for f in "DNESW")}
        visits = multi.missing(rows, accepted, {2: 1})
        self.assertEqual(
            [(r["seq"], r["faces"]) for r in visits],
            [("1", "NESW"), ("3", "DNE"), ("5", "DNESW"), ("2", "DNESW")],
        )
        self.assertNotIn("faces", rows[0])
        self.assertEqual(
            len(multi.missing([{"seq": str(i)} for i in range(1, 501)], set(), {})),
            production.LIMIT,
        )

    def test_grouped_route_rejects_invalid_faces_before_launch(self):
        for invalid in ("", "NESWN", "WES", "NX"):
            with self.assertRaises(ValueError):
                run.prepare(None, [{"faces": invalid}], 2048, 1500, None)

    def test_position_and_bearing_both_matter(self):
        row = {
            "world_x_m": "128",
            "world_y_m": "0",
            "camera_world_z_m": "210",
            "fov_deg": "60",
        }
        R = np.eye(4)
        R[:3, :3] = archive.rotation("E")
        R[:3, 3] = [128, 0, 210]
        camera = {
            "resolution": [2048, 2048],
            "depth_encoding": "hardware_depth",
            "camera_to_world": R,
            "K": [[1773.62, 0, 1023.5], [0, 1773.62, 1023.5], [0, 0, 1]],
        }
        archive.check_pose(camera, row, 2048, "E")
        with self.assertRaises(AssertionError):
            archive.check_pose(camera, row, 2048, "W")
        R[0, 3] += 0.01
        with self.assertRaises(AssertionError):
            archive.check_pose(camera, row, 2048, "E")

    def test_verified_oblique_checkpoint_and_damage_detection(self):
        try:
            for exe in ("cjxl", "djxl"):
                views.media.tool(exe)
        except FileNotFoundError:
            self.skipTest("Requires the JPEG XL command line tools")
        cv = views.cv2
        if not cv.haveImageWriter(".exr"):
            self.skipTest("Requires the OpenEXR encoder")
        n = 64
        with TemporaryDirectory() as tmp, patch.object(views, "SIZE", n):
            root = Path(tmp)
            flight = root / "flight-example"
            data = flight / "aerial-view"
            data.mkdir(parents=True)
            row = {
                "seq": "1",
                "world_x_m": "10",
                "world_y_m": "20",
                "camera_world_z_m": "250",
                "pitch_deg": "-90",
                "yaw_deg": "0",
                "roll_deg": "0",
                "fov_deg": "60",
            }
            name = production.frame_name(1)
            key = name + "_N"
            R = np.eye(4)
            R[:3, :3] = archive.rotation("N")
            R[:3, 3] = [10, 20, 250]
            c = (n - 1) / 2
            f = n * math.sqrt(3) / 2
            camera = {
                "resolution": [n, n],
                "K": [[f, 0, c], [0, f, c], [0, 0, 1]],
                "depth_encoding": "hardware_depth",
                "camera_to_world": R.tolist(),
            }
            run.save(data / (key + "_camera.json"), camera)
            run.save(
                data / (key + "_projection.json"),
                {
                    "device_depth_scale": 0.15,
                    "device_depth_offset": 0,
                    "source": "rage_matrices.gWorldViewProj",
                },
            )
            z_raw = np.full((n, n), 0.0006, dtype="f")
            z_raw[0, :] = 0
            mask = np.full((n, n), 8, dtype=np.uint8)
            color = np.zeros((n, n, 3), dtype=np.uint8)
            color[n // 2 :] = [92, 110, 46]
            for suffix, image in [
                ("depth.exr", z_raw),
                ("rgb.bmp", color),
                ("stencil.png", mask),
            ]:
                self.assertTrue(cv.imwrite(str(data / (key + "_" + suffix)), image))
            (flight / "metadata.csv").write_text(
                "file;time;weather;FOV\naerial-view/"
                + key
                + ";11:00:00;ExtraSunny;60\n"
            )
            (data / (name + "_static.csv")).write_text("90,12,0,0,1,20,0,0")
            with self.assertRaises(FileNotFoundError):
                views.station(flight, row, "N")
            (data / (name + ".ready")).write_text("1,2,3,4")
            info, obs = views.station(flight, row, "N")
            dest = root / "views" / name / "N"
            views.from_checkpoint(flight, dest, row, "N", "hash", 1500, info, obs)
            _, z, loaded, cam = views.read_view(dest)
            np.testing.assert_array_equal(loaded, mask)
            self.assertEqual(cam, camera)
            np.testing.assert_array_equal(z[0], 0)
            np.testing.assert_array_equal(z[1:], 250)
            self.assertFalse((data / (key + "_depth.exr")).exists())
            self.assertTrue((data / (key + "_camera.json")).is_file())
            (dest / "rgb.jxl").write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
                views.verify(dest, row, "N", "hash", 1500)
