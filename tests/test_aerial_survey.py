"""Offline regression tests for the dedicated nadir recorder and its QA."""

import math
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import numpy as np

from scripts.aerial import archive, compare, ortho, plan, production, run


class AerialSurveyTests(unittest.TestCase):
    def test_production_route_requires_matching_grid_and_size(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "test.csv"
            r = run.rows(run.HERE / "pilot-64.csv")[0]
            r.pop("seq")
            r["square_px"] = "2048"
            plan.write(path, [r])
            self.assertEqual(len(production.validate_plan(path)), 1)
            contents = path.read_text()
            for key, value in (("2048", "1024"), ("-1728", "-1720")):
                path.write_text(contents.replace(key, value))
                with self.assertRaises(ValueError):
                    production.validate_plan(path)

    def test_exclusive_benchmark_guard(self):
        def proc(name, command="", path=""):
            return SimpleNamespace(Name=name, CommandLine=command, ExecutablePath=path)

        self.assertIsNone(
            production.busy([proc("steam.exe"), proc("pythonw.exe", "monitor.py")])
        )
        for p in [
            proc("GTA5.exe"),
            proc("htp_worker.exe"),
            proc("pwsh.exe", "audit_campaign.py runs/duo"),
            proc("other.exe", path=r"E:\Steam\steamapps\common\another\game.exe"),
        ]:
            self.assertTrue(production.busy([p]))

    def test_archive_streaming_and_independent_rejection(self):
        cv = archive.cv2
        if not cv.haveImageWriter(".exr"):
            self.skipTest("Requires the O16W EXR encoder")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            flight, out = root / "flight-test", root / "archive"
            data = flight / "aerial-view"
            data.mkdir(parents=True)
            row = {
                "world_x_m": "0",
                "world_y_m": "0",
                "camera_world_z_m": "200",
                "fov_deg": "90",
            }
            run.save(
                flight / "flight.json",
                {
                    "sha256": "dummy",
                    "size": 16,
                    "settle_ms": 1500,
                    "records": [dict(row, seq=str(i)) for i in (1, 2)],
                },
            )
            run.save(flight / "launch.json", {"time": 1})
            rgb = np.arange(256, dtype=np.uint8).reshape(16, 16)
            mask = np.zeros((16, 16), dtype=np.uint8)
            d = np.full((16, 16), 0.0015, dtype="f")
            camera = {
                "resolution": [16, 16],
                "camera_to_world": [
                    [1, 0, 0, 0],
                    [0, -1, 0, 0],
                    [0, 0, -1, 200],
                    [0, 0, 0, 1],
                ],
                "K": [[8, 0, 7.5], [0, 8, 7.5], [0, 0, 1]],
                "depth_encoding": "hardware_depth",
            }
            (flight / "metadata.csv").write_text(
                "file;time;weather;FOV\naerial-view/aerial_0000001;11:00:00;ExtraSunny;90\n"
            )
            name = "aerial_0000001"
            run.save(data / (name + "_camera.json"), camera)
            run.save(
                data / (name + "_projection.json"),
                {"device_depth_offset": 0, "device_depth_scale": 0.15},
            )
            for suffix, image in (
                ("rgb.jpg", rgb),
                ("stencil.png", mask),
                ("depth.exr", d),
            ):
                self.assertTrue(cv.imwrite(str(data / (name + "_" + suffix)), image))
            (data / (name + "_static.csv")).write_text("1,1,1,1,1,1,0,0")
            with self.assertRaises(ValueError):
                archive.archive(flight, out, checkpoint=0)
            (data / (name + ".ready")).write_text("1,2,3,4")
            archive.archive(flight, out, checkpoint=0)
            self.assertFalse((out / "16/flight-test.json").exists())
            self.assertAlmostEqual(
                archive.verify(out / "16" / name)["median_depth_m"], 100, places=4
            )
            (data / "aerial_0000002.ready").write_text("1,2,3,4")
            run.save(flight / "closed.json", {"time": 2})
            rejected = {}
            verified = archive.archive(flight, out, rejected=rejected)
            self.assertEqual([r["seq"] for r in verified], [1])
            self.assertEqual(set(rejected), {2})
            self.assertFalse((out / "16/aerial_0000002").exists())

    def test_pilot_route(self):
        rows = run.rows(run.HERE / "pilot-64.csv")
        self.assertEqual([int(r["seq"]) for r in rows], list(range(1, 65)))
        pairs = {}
        for r in rows:
            key = (r["zone"], r["world_x_m"], r["world_y_m"])
            pairs.setdefault(key, set()).add(int(r["fov_deg"]))
            clearance = float(r["camera_world_z_m"]) - float(r["max_surface_z_m"])
            self.assertGreaterEqual(
                clearance * math.tan(math.radians(float(r["fov_deg"]) / 2)), 80 - 0.001
            )
        self.assertEqual(len(pairs), 32)
        self.assertTrue(all(p == {60, 90} for p in pairs.values()))

    def test_route_rejects_oblique_and_duplicate(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "route.csv"
            row = run.rows(run.HERE / "pilot-64.csv")[0]
            row.pop("seq")
            plan.write(path, [dict(row, pitch_deg=-89)])
            with self.assertRaises(ValueError):
                run.rows(path)
            lines = (run.HERE / "pilot-64.csv").read_text().splitlines()
            path.write_text("\n".join([lines[0], lines[1], lines[1]]))
            with self.assertRaises(ValueError):
                run.rows(path)

    def test_negative_coordinates_and_tower_clearance(self):
        data = np.array(
            [[-7, -1, 1, 2, 3], [0, 1, 2, 3, 4], [0, 10, 20, 25, 200]], dtype=float
        )
        cells = plan.grid(data, 128, 90)
        self.assertEqual(cells[-1, 0]["world_x_m"], -64)
        self.assertAlmostEqual(cells[-1, 0]["camera_world_z_m"], 133, delta=0.011)
        self.assertEqual(cells[0, 0]["raised_for_clearance"], 1)
        self.assertAlmostEqual(cells[0, 0]["camera_world_z_m"], 280, delta=0.011)

    def test_projection_depth(self):
        projection = {"device_depth_scale": 0.15, "device_depth_offset": -0.000015}
        raw = np.array([0, 0.15 / 15 - 0.000015, 0.15 / 220 - 0.000015], dtype="f")
        np.testing.assert_allclose(
            archive.axial_depth(raw, projection), [0, 15, 220], rtol=1e-6
        )
        for wrong in (
            np.zeros_like(raw),
            np.array([1.1], dtype="f"),
            np.array([np.nan], dtype="f"),
        ):
            with self.assertRaises(ValueError):
                archive.axial_depth(wrong, projection)

    def test_matched_principal_point(self):
        row = {"fov_deg": 90, "world_x_m": 1, "world_y_m": 2, "camera_world_z_m": 3}

        def frame(n):
            pose = np.diag([1.0, -1.0, -1.0, 1.0])
            pose[:3, 3] = [1, 2, 3]
            camera = {
                "resolution": [n, n],
                "depth_encoding": "hardware_depth",
                "K": [[n / 2, 0, (n - 1) / 2], [0, n / 2, (n - 1) / 2], [0, 0, 1]],
                "camera_to_world": pose,
            }
            archive.check_pose(camera, row, n)
            return {
                "camera": camera,
                "seq": 12,
                "size": n,
                "settle_ms": 1500,
                "plan_sha256": "pilot",
            }

        a, b = frame(1024), frame(2048)
        compare.camera_match(a, b)
        b["camera"]["K"][0][2] += 0.5
        with self.assertRaises(AssertionError):
            compare.camera_match(a, b)

    def test_step_edge_and_resize_control(self):
        low = np.zeros((96, 96), dtype="f")
        low[:, 48:] = 190
        high = low.repeat(2, 0).repeat(2, 1)
        linear = compare.cv2.resize(
            low, (192, 192), interpolation=compare.cv2.INTER_LINEAR
        )
        native = compare.paired_edges(low, high)
        control = compare.paired_edges(low, linear)
        self.assertGreater(len(native), 5)
        self.assertGreater(np.median(native[:, 0] / native[:, 1]), 1.85)
        self.assertLess(np.median(control[:, 0] / control[:, 1]), 1.02)
        self.assertEqual(len(compare.paired_edges(low * 0, high)), 0)

    def test_depth_steps_match_at_two_resolutions(self):
        low = np.full((1024, 1024), 120, dtype="f")
        low[:, 512:] = 145
        high = low.repeat(2, axis=0).repeat(2, axis=1)
        coords = np.array([[511, 511, 1, 0], [511, 511, -1, 0], [511, 511, 0, 1]])
        for z in (low, high):
            np.testing.assert_array_equal(compare.depth_steps(z, coords), [25, -25, 0])
        low[:, 512:] = 0
        self.assertTrue(np.isnan(compare.depth_steps(low, coords)[0]))

    def test_damaged_archive_and_bad_marker(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            paths = [root / name for name in ("rgb.jpg", "z_m.exr", "stencil.png")]
            for p in paths:
                p.write_bytes(b"test")
            run.save(
                root / "capture.json",
                {"sha256": {p.name: run.digest(p) for p in paths}},
            )
            archive.verify(root)
            paths[0].write_bytes(b"damaged")
            with self.assertRaises(ValueError):
                archive.verify(root)
            marker = root / "frame.ready"
            marker.write_text("10,50,25,75")
            with self.assertRaises(ValueError):
                archive.timing_ms(marker)

    def test_north_up_depth_and_holes(self):
        pose = np.diag([1.0, -1.0, -1.0, 1.0])
        pose[2, 3] = 10
        camera = {
            "camera_to_world": pose,
            "K": [[2, 0, 0.5], [0, 2, 0.5], [0, 0, 1]],
            "far_clip": 800,
        }
        target = np.full((2, 2), -np.inf, dtype="f")
        depth = np.array([[2, 0], [2, 2]], dtype="f")
        ortho.splat(target, depth, camera, -1, 1, 1)
        np.testing.assert_array_equal(target, [[8, -np.inf], [8, 8]])
        # A lower sample cannot replace an observed higher surface.
        depth[0, 0] = 1
        ortho.splat(target, depth, camera, -1, 1, 1)
        ortho.splat(target, np.full_like(depth, 2), camera, -1, 1, 1)
        np.testing.assert_array_equal(target, [[9, 8], [8, 8]])
        self.assertEqual(ortho.rgb_coordinates(511.5, 511.5, 1024), (511.5, 511.5))


if __name__ == "__main__":
    unittest.main()
