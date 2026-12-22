"""Offline tests for grouped camera moves, recovery and the calibrated JXL products."""

import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from scripts.aerial import archive, multi, production, run, views


class FiveViewTests(unittest.TestCase):
    def test_aerial_quality_is_pinned_separately_from_street_view(self):
        self.assertEqual(
            views.RGB_ENCODING, {"codec": "jxl", "quality": 90, "effort": 7}
        )
        self.assertEqual(
            views.media.RGB_ENCODING, {"codec": "jxl", "distance": 0.5, "effort": 7}
        )
        self.assertEqual(views.survey_encoding({}), views.LEGACY_RGB)
        self.assertEqual(
            views.survey_encoding({"rgb_encoding": views.RGB_ENCODING}),
            views.RGB_ENCODING,
        )
        with self.assertRaisesRegex(ValueError, "Unsupported"):
            views.survey_encoding({"rgb_encoding": {"codec": "jxl", "quality": 80}})
        with patch.object(views.media, "_encode") as write:
            image = np.zeros((4, 4, 3), np.uint8)
            views.encode_rgb(image, views.RGB_ENCODING)
            write.assert_called_once_with(image, ".ppm", "-q", "90")
            views.encode_rgb(image, views.survey_encoding({}))
            write.assert_called_with(image, ".ppm", "-d", "0.5")

    def test_clock_and_weather_profile(self):
        condition = run.make_condition("16:00", "overcast")
        self.assertEqual(run.condition_line(condition), "16:00\tOVERCAST\n")
        self.assertEqual(
            run.condition_line(run.make_condition("20:00", "rain")), "20:00\tRAIN\n"
        )
        self.assertEqual(run.observed_weather("Raining"), "RAIN")
        self.assertEqual(run.observed_weather("Clouds"), "CLOUDS")
        with self.assertRaises(ValueError):
            run.make_condition("20:00", "Raining")
        for clock in ("16", "4:00", "12:60", "24:00", "12:59\n"):
            with self.assertRaises(ValueError):
                run.make_condition(clock, "clear")
        with self.assertRaises(ValueError):
            run.make_condition("16:00", "OVERCAST\nCLEAR")
        with self.assertRaises(ValueError):
            run.condition_line(dict(condition, preserve_atmosphere=False))

    def test_fog_suppression_is_optional_and_pinned(self):
        original = run.make_condition("08:00", "clear")
        self.assertEqual(run.condition_line(original), "08:00\tCLEAR\n")
        self.assertEqual(
            original, run.make_condition("08:00", "clear", fog_suppression_pct=0)
        )
        for pct in (1, 50, 100):
            reduced = run.make_condition("08:00", "clear", fog_suppression_pct=pct)
            self.assertFalse(reduced["preserve_atmosphere"])
            self.assertEqual(run.condition_line(reduced), f"08:00\tCLEAR\t{pct}\n")
            with self.assertRaises(ValueError):
                run.condition_line(dict(reduced, preserve_atmosphere=True))
        for bad in (-1, 101, 0.5, True, "50", None):
            with self.assertRaisesRegex(ValueError, "integer percentage"):
                run.make_condition("08:00", "clear", fog_suppression_pct=bad)

    def test_pilot_pairs_use_original_station_ids(self):
        rows = run.rows(run.HERE / "pilot-64.csv")
        unique = {(r["grid_x"], r["grid_y"]): r for r in rows}
        plan = [dict(r, seq=str(i)) for i, r in enumerate(unique.values(), 101)]
        ids = multi.pilot_stations(plan)
        self.assertEqual(ids, list(range(101, 133)))
        with self.assertRaises(ValueError):
            multi.pilot_stations(plan[1:])
        manifest = {"count": 3488, "station_ids": ids}
        self.assertEqual(multi.profile(manifest, {})["views"], 160)
        self.assertEqual(
            multi.profile(dict(manifest, nadir_only=True), {})["views"], 32
        )
        todo = multi.missing(plan, {(101, "D")}, {}, "D")
        self.assertEqual([int(r["seq"]) for r in todo], ids[1:])
        self.assertTrue(all(r["faces"] == "D" for r in todo))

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
            overcast = run.make_condition("16:00", "OVERCAST")
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.from_checkpoint(
                    flight, dest, row, "N", "hash", 1500, info, obs, condition=overcast
                )
            self.assertFalse(dest.exists())
            views.from_checkpoint(flight, dest, row, "N", "hash", 1500, info, obs)
            rec = views.verify(dest, row, "N", "hash", 1500)
            self.assertEqual(rec["rgb_encoding"], views.RGB_ENCODING)
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.verify(
                    dest, row, "N", "hash", 1500, rgb_encoding=views.LEGACY_RGB
                )
            old = dict(rec, rgb_encoding=views.LEGACY_RGB)
            views.check(old, row, "N", "hash", 1500, rgb_encoding=views.LEGACY_RGB)
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.check(
                    old, row, "N", "hash", 1500, rgb_encoding=views.RGB_ENCODING
                )
            rec["condition"] = overcast
            rec["observed"]["weather"] = "Overcast"
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.check(rec, row, "N", "hash", 1500, condition=overcast)
            rec["observed"]["time"] = "16:00:00"
            views.check(rec, row, "N", "hash", 1500, condition=overcast)
            filtered = run.make_condition("16:00", "OVERCAST", fog_suppression_pct=50)
            record = dict(rec, condition=filtered)
            with self.assertRaisesRegex(ValueError, "fog modifier"):
                views.check(record, row, "N", "hash", 1500, condition=filtered)
            marker = flight / "aerial-view" / (name + ".fog")
            for strength, index in ((50, -1), (30, 12), (50, 12)):
                marker.write_text(f"{strength}\t{index}")
                info, _ = views.station(flight, row, "N")
                record["fog_modifier"] = info["fog_modifier"]
                if strength == 50 and index == 12:
                    views.check(record, row, "N", "hash", 1500, condition=filtered)
                else:
                    with self.assertRaisesRegex(ValueError, "fog modifier"):
                        views.check(record, row, "N", "hash", 1500, condition=filtered)
            with self.assertRaisesRegex(ValueError, "Unexpected fog modifier"):
                views.check(record, row, "N", "hash", 1500, condition=overcast)
            rain = run.make_condition("20:00", "RAIN")
            evening = dict(
                rec,
                condition=rain,
                observed=dict(rec["observed"], time=rain["time"], weather="Raining"),
            )
            views.check(evening, row, "N", "hash", 1500, condition=rain)
            evening["observed"]["weather"] = "Overcast"
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.check(evening, row, "N", "hash", 1500, condition=rain)
            with self.assertRaisesRegex(ValueError, "Survey mismatch"):
                views.check(rec, row, "N", "hash", 1500)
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
