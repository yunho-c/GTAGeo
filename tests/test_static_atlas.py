"""Dry queue and storage checks. No game, remote storage or atlas data required."""
from collections import Counter
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
with patch.dict(os.environ, LOCALAPPDATA=tempfile.gettempdir()):
    import run_static_atlas as atlas


class StaticAtlasTests(unittest.TestCase):
    def test_timing_selection_requires_tested_build_and_original_run(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            original, candidate = root / "runtime", root / "runtime-timing"
            with patch.object(atlas, "ROOT", root), patch.object(atlas, "RUNTIME", original):
                self.assertEqual(atlas.capture_runtime(), (original, None))
                atlas.save(root / "started.json", {"started": 1})
                files = ("mod/bin/x64/Release/DataGeneration.dll", "template.toml",
                         "mod/DataGenerator.cs", "mod/CaptureConditions.cs", "mod/StaticSceneGuard.cs",
                         "generate_data.py", "atlas_rgb.py", "scripts/atlas_media.py")
                for runtime in (original, candidate):
                    for name in files:
                        path = runtime / name
                        path.parent.mkdir(parents=True, exist_ok=True)
                        path.write_text(name)
                profile = dict(name="static-timing-v1", approved=False,
                               started_sha256=atlas.digest(root / "started.json"),
                               sha256={k: atlas.digest(candidate / k) for k in files})
                approval = root / "timing-approved.json"
                atlas.save(approval, profile)
                with self.assertRaisesRegex(ValueError, "approval"):
                    atlas.capture_runtime()
                profile["approved"] = True
                atlas.save(approval, profile)
                self.assertEqual(atlas.capture_runtime(), (candidate, profile))
                (candidate / "template.toml").write_text("different")
                with self.assertRaisesRegex(ValueError, "tested build"):
                    atlas.capture_runtime()
                atlas.save(root / "started.json", {"started": 2})
                with self.assertRaisesRegex(ValueError, "approval"):
                    atlas.capture_runtime()

    def test_temporary_status_lock(self):
        value = {"archived": 123}
        with patch.object(atlas, "save", side_effect=[PermissionError(), None]) as save, \
                patch.object(atlas.time, "sleep") as sleep:
            atlas.save_status(value)
            sleep.assert_called_once()
            self.assertEqual(save.call_count, 2)
            for args, _ in save.call_args_list:
                self.assertEqual(args, (atlas.ROOT / "status.json", value))

    def test_persistent_status_lock_and_disk_errors_propagate(self):
        with patch.object(atlas, "save", side_effect=PermissionError()) as save, \
                patch.object(atlas.time, "sleep"):
            with self.assertRaises(PermissionError):
                atlas.save_status({})
            self.assertGreater(save.call_count, 1)
            save.reset_mock()
            save.side_effect = OSError("out of space")
            with self.assertRaisesRegex(OSError, "out of space"):
                atlas.save_status({})
            save.assert_called_once()

    def test_full_pass_order_and_coverage(self):
        rows = [dict(station=f"station-{i:05}", station_id=str(i), xyz=[0,1,2],
                     baseline_center=[0,1,4], split="train" if i<=4021 else "test")
                for i in range(1,4257)]
        plan = atlas.plan_for(rows)
        completed = {}
        order = []
        while batch := atlas.next_batch(plan,completed,Counter(),set()):
            self.assertLessEqual(len(batch),144)
            self.assertEqual(len({r["condition"] for r in batch}),1)
            for row in batch:
                self.assertTrue(row["static_scene"])
                self.assertNotIn(row["key"],completed)
                completed[row["key"]] = True
                order.append(row["condition"])
        self.assertEqual(order,[name for name in ("daylight","0630-foggy","1830-rain","2200-overcast")
                                for _ in range(4256)])
        rows[2]["station_id"] = rows[1]["station_id"]
        with self.assertRaises(ValueError):
            atlas.plan_for(rows)

    def test_recovery_and_deferred_station(self):
        plan = {k:dict(key=k,condition=k.split("/")[1]) for k in
                ("a/daylight","b/daylight","c/daylight","a/0630-foggy")}
        done = {"a/daylight"}
        retry = {"b/daylight"}
        batch = atlas.next_batch(plan,done,Counter(),retry)
        self.assertEqual([(r["key"],r["attempt"]) for r in batch],[("c/daylight",1),("b/daylight",2)])
        done.add("c/daylight")
        failures = Counter({"b/daylight":3})
        self.assertEqual(atlas.next_batch(plan,done,failures,retry)[0]["key"],"a/0630-foggy")
        done.add("a/0630-foggy")
        self.assertEqual(atlas.next_batch(plan,done,failures,retry)[0]["key"],"b/daylight")

    def test_disconnected_drive_never_falls_back(self):
        with patch.object(atlas.storage,"root",side_effect=OSError("unavailable")) as root, \
                patch.object(atlas.storage,"send") as send:
            with self.assertRaises(OSError):
                atlas.send("a/daylight",{})
            root.assert_called_once_with(atlas.storage.LOCAL)
            send.assert_not_called()
