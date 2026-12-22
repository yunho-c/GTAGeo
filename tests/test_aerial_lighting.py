"""Offline checks for the matched weather viewer."""

import csv
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from scripts.aerial import lighting, run, views


class LightingTests(unittest.TestCase):
    def test_metrics_use_original_gray_and_joint_valid_mm(self):
        a = np.array([[255, 0, 100, 0, 0]], dtype=np.uint8)
        b = np.array([[0, 255, 100, 0, 0]], dtype=np.uint8)
        za = np.array([[0, 0, 4000, 1000, 3000]], dtype=np.int32)
        zb = np.array([[0, 1, 3750, 1251, 3000]], dtype=np.int32)
        result = lighting.compare_pixels((a, za), (b, zb))
        self.assertEqual(result, lighting.compare_pixels((b, zb), (a, za)))
        self.assertEqual(result["gray_mae"], 102)
        self.assertEqual(result["joint_pixels"], 3)
        self.assertEqual(result["within_25cm"], 2)
        self.assertAlmostEqual(result["agreement_pct"], 200 / 3)
        with self.assertRaisesRegex(ValueError, "No overlapping depth"):
            lighting.compare_pixels((a, za), (b, np.zeros_like(zb)))

    def test_local_contrast_excludes_unmatched_pixels_and_changed_surfaces(self):
        a = np.tile(np.array([30, 50], np.uint8), (32, 32))
        b = np.tile(np.array([10, 50], np.uint8), (32, 32))
        za = np.full_like(a, 10000, dtype=np.int32)
        zb = za + 250
        # One missing row is tolerable. Two missing rows take the second
        # patch below 95% coverage, excluding that whole patch.
        za[0] = 0
        zb[1, 32:] += 1
        b[0] = 255
        b[:, 32:] = 99
        self.assertEqual(
            lighting.patch_contrast((a, za), (b, zb)),
            {"patches": 1, "original_patch_std": 10, "filtered_patch_std": 20},
        )
        za[1, :32] = 0
        with self.assertRaisesRegex(ValueError, "No matching patches"):
            lighting.patch_contrast((a, za), (b, zb))

    def setUp(self):
        work = TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.out = Path(work.name)
        rows = run.rows(run.HERE / "pilot-64.csv")
        unique = {(r["grid_x"], r["grid_y"]): r for r in rows}
        self.plan = [dict(r, seq=i) for i, r in enumerate(unique.values(), 1)]

    def survey(self, name, settings=None):
        root = self.out / name
        return SimpleNamespace(
            root=root,
            condition=settings,
            rgb_encoding=views.RGB_ENCODING,
            plan=self.plan,
            ids=set(range(1, 33)),
            faces=views.FACES,
            sha="grid",
            folder=lambda seq, face: root / str(seq) / face,
        )

    def test_chronological_conditions_and_matching_grids(self):
        sun = self.survey("sun")
        am = self.survey("am", run.make_condition("08:00", "CLEAR"))
        pm = self.survey("pm", run.make_condition("20:00", "RAIN"))
        with patch.object(lighting.multi, "Survey", side_effect=lambda s: s):
            surveys, jobs = lighting.prepare(self.out, [sun, pm, am])
            self.assertEqual(surveys, [am, sun, pm])
            self.assertEqual(len({(r["seq"], face) for r, face, _ in jobs}), 160)
            self.assertEqual(len({zone for _, _, zone in jobs}), 4)
            self.assertFalse(lighting.condition(sun)["preserve_atmosphere"])
            with self.assertRaisesRegex(ValueError, "distinct conditions"):
                lighting.prepare(self.out, [sun, sun])
            pm.ids.remove(5)
            with self.assertRaisesRegex(ValueError, "matching grids"):
                lighting.prepare(self.out, [sun, pm])
            am.sha = "other"
            with self.assertRaisesRegex(ValueError, "matching grids"):
                lighting.prepare(self.out, [sun, am])
            with self.assertRaisesRegex(ValueError, "Incomplete camera"):
                lighting.verify_sources(surveys, [])

    def test_same_weather_comparisons_keep_distinct_preview_keys(self):
        native = self.survey("morning", run.make_condition("08:00", "clear"))
        filtered = self.survey(
            "reduced", run.make_condition("08:00", "clear", fog_suppression_pct=50)
        )
        ninety = self.survey(
            "ninety", run.make_condition("08:00", "clear", fog_suppression_pct=90)
        )
        full = self.survey(
            "full", run.make_condition("08:00", "clear", fog_suppression_pct=100)
        )
        with patch.object(lighting.multi, "Survey", side_effect=lambda s: s):
            surveys, jobs = lighting.prepare(self.out, [full, ninety, filtered, native])
        self.assertEqual(len(jobs), 160)
        left, right, high, strongest = map(lighting.condition, surveys)
        self.assertEqual(left["id"], "0800-clear")
        self.assertEqual(left["fog_suppression_pct"], 0)
        self.assertEqual(right["unfiltered_id"], left["id"])
        self.assertEqual(right["fog_suppression_pct"], 50)
        self.assertEqual(high["id"], "0800-clear-fogcut90")
        self.assertEqual(high["fog_suppression_pct"], 90)
        self.assertEqual(high["unfiltered_id"], left["id"])
        self.assertEqual(strongest["id"], "0800-clear-fogcut100")
        self.assertEqual(strongest["label"], "08:00 · Clear · 100% filter")
        self.assertEqual(strongest["weather_label"], "Clear")
        self.assertEqual(strongest["unfiltered_id"], left["id"])
        self.assertNotEqual(left["id"], right["id"])
        self.assertEqual(
            lighting.condition(self.survey("sun"))["fog_suppression_pct"], 100
        )

    def test_strength_comparisons_require_same_time_and_weather(self):
        half = run.make_condition("16:00", "overcast", fog_suppression_pct=50)
        full = run.make_condition("16:00", "overcast", fog_suppression_pct=100)
        gray = np.tile(np.array([10, 20], np.uint8), (32, 16))
        z = np.full((32, 32), 124500, np.int32)
        a, b = (gray, z), (gray * 3, z)
        scores = lighting.pair_metrics(a, b, half, full)
        self.assertEqual(scores["patches"], 1)
        self.assertEqual(scores["original_patch_std"], 5)
        self.assertEqual(scores["filtered_patch_std"], 15)
        for other in (dict(full, time="08:00:00"), dict(full, weather="CLEAR")):
            self.assertNotIn("patches", lighting.pair_metrics(a, b, half, other))

    def test_sunny_reference_is_full_strength_and_keeps_original_links(self):
        reference = self.survey("original")
        native = self.survey("off", run.make_condition("11:00", "extrasunny"))
        filtered = self.survey(
            "pilot", run.make_condition("11:00", "extrasunny", fog_suppression_pct=95)
        )
        with patch.object(lighting.multi, "Survey", side_effect=lambda s: s):
            surveys, _ = lighting.prepare(self.out, [reference, filtered, native])
        off, high, full = map(lighting.condition, surveys)
        self.assertEqual(high["id"], "1100-extrasunny-fogcut95")
        self.assertEqual(high["unfiltered_id"], off["id"])
        self.assertNotEqual(off["id"], full["id"])
        self.assertEqual(full["id"], "1100-extrasunny")
        self.assertEqual(full["label"], "11:00 · Extra sunny · 100% filter")
        self.assertEqual(full["fog_suppression_pct"], 100)
        gray = np.tile(np.array([10, 20], np.uint8), (32, 16))
        z = np.full_like(gray, 200000, dtype=np.int32)
        score = lighting.pair_metrics((gray, z), (gray * 2, z), high, full)
        self.assertEqual(score["original_patch_std"], 5)
        self.assertEqual(score["filtered_patch_std"], 10)

    def test_haze_summary_pools_patch_counts_by_region_and_face(self):
        left = {"id": "native", "fog_suppression_pct": 0}
        right = {"id": "full", "fog_suppression_pct": 100}
        records = [{"zone": "coast", "face": "D"}, {"zone": "hillside", "face": "W"}]
        scores = [
            {"patches": 1, "original_patch_std": 5, "filtered_patch_std": 10},
            {"patches": 3, "original_patch_std": 10, "filtered_patch_std": 5},
        ]
        result = lighting.haze_result(left, right, records, scores)
        self.assertEqual(result["poses"], 2)
        self.assertEqual(result["improved"], 1)
        self.assertEqual(result["patches"], 4)
        self.assertAlmostEqual(result["all_change_pct"], 100 * (25 / 35 - 1))
        self.assertEqual(result["coast_change_pct"], 100)
        self.assertEqual(result["nadir_change_pct"], 100)
        self.assertEqual(result["hillside_change_pct"], -50)
        self.assertEqual(result["oblique_change_pct"], -50)

    def test_camera_mismatch_blocks_comparison(self):
        sun = self.survey("sun")
        pm = self.survey("pm", run.make_condition("20:00", "RAIN"))
        row = self.plan[0]
        for s in (sun, pm):
            folder = s.folder(1, "D")
            folder.mkdir(parents=True)
            run.save(folder / "capture.json", {})

        def frame(survey, *_):
            return (
                {
                    "camera": {
                        "K": [1],
                        "resolution": [2, 2],
                        "camera_to_world": [int(survey is pm)],
                    },
                    "observed": {"time": "11:00:00", "weather": "ExtraSunny"},
                    "valid_fraction": 1,
                },
                np.zeros((2, 2, 3), np.uint8),
                np.ones((2, 2), np.int32),
            )

        with (
            patch.object(lighting, "load_frame", side_effect=frame),
            patch.object(
                lighting, "save_preview", return_value=("preview.jpg", "hash")
            ),
            self.assertRaisesRegex(ValueError, "Camera does not match"),
        ):
            lighting.inspect_pose(self.out, [sun, pm], (row, "D", "coast"))

    def test_report_weights_depth_by_joint_pixels(self):
        sun = self.survey("sun")
        pm = self.survey("pm", run.make_condition("20:00", "RAIN"))

        def record(seq, count, within, delta):
            return {
                "seq": seq,
                "face": "D",
                "zone": "coast",
                "x": 0,
                "y": 0,
                "z": 100,
                "images": [
                    {
                        "condition": lighting.condition(s)["id"],
                        "directory": f"{seq}/D",
                        "gray_mean": 100,
                        "gray_std": 32,
                    }
                    for s in (sun, pm)
                ],
                "pairs": {
                    "0-1": {
                        "gray_mae": delta,
                        "joint_pixels": count,
                        "within_25cm": within,
                    }
                },
            }

        records = [record(1, 1, 0, 80), record(2, 9, 9, 20)]
        with patch.object(lighting, "verify_sources"):
            lighting.publish(self.out, [sun, pm], records)
        report = run.read(self.out / "catalog/lighting.json")
        self.assertEqual(report["views"], 4)
        self.assertEqual(report["comparisons"], 2)
        self.assertEqual(report["pairs"][0]["gray_mae"], 50)
        self.assertEqual(report["pairs"][0]["agreement_pct"], 90)
        with (self.out / "catalog/lighting-views.csv").open(
            newline="", encoding="utf-8"
        ) as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(rows[-1]["source"], (pm.root / "2/D").as_uri() + "/")
        page = (self.out / "preview.html").read_text(encoding="utf-8")
        self.assertIn("2000-rain", page)
        self.assertNotIn("__LIGHTING_DATA__", page)
