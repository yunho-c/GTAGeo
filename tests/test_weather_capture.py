"""Check the archived O16W capture sources without starting a dispatcher or game."""
import ast
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from scripts.weather_capture import variant


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SOURCE = SCRIPTS / "weather_capture"
MOD = "mod/DataGenerator.cs"
GUARD = "mod/StaticSceneGuard.cs"
EXPECTED = {
    MOD: "4c723e03c50bfaba80e027b236c3d05916cdaa621df7c3b2299c5f2ebdfafda7",
    GUARD: "4ac5c472f8b0803ac427c4519f01550ea675554c94afff83293324ac41e0345a",
}


class WeatherCaptureTests(unittest.TestCase):
    def test_exclusions_and_bounded_retries_preserve_priority(self):
        rows = {str(n): dict(key=str(n), station=f"station-{n:05}", rain_batch=n//3)
                for n in range(8)}

        def original(plan, blocked, failures, retry, limit):
            return [dict(item, attempt=2 if key in retry else 1)
                    for key,item in plan.items() if key not in blocked][:limit]

        failures = Counter({"0": 2, "6": 1})
        skip = {"1"}
        done = set()
        for expected, phase in [(["2"], "ordinary"), (["3", "5"], "ordinary"),
                                (["6"], "ordinary"), (["7"], "ordinary"),
                                (["4"], "recovery"), ([], "closed")]:
            selected, items = variant.choose_batch(original, rows, done, failures, {"7"}, skip, {"4"})
            self.assertEqual(phase, selected)
            self.assertEqual([p["key"] for p in items], expected)
            done.update(expected)
        self.assertEqual(done, set(rows) - {"0", "1"})

    def test_closeout_reads_back_only_real_pairs_and_rejects_gaps(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "checks").mkdir()
            keys = [f"station-{i:05}/0630-foggy" for i in range(1, 4)]
            plan = {k: dict(station=k.split("/")[0], condition="0630-foggy", station_id=k,
                            baseline_center=[0,0,1], road="Example") for k in keys}
            media = {"panorama.jxl":"rgb", "range_m.jxl":"range", "capture.json":"capture"}
            qa = dict(station_id=keys[0], station="station-00001", actual=[0,0,1], sha256=media, review=[])
            (root/"checks/station-00001.json").write_text(json.dumps(qa))
            rec = dict(station_id=keys[0], relative=keys[0], condition="0630-foggy",
                       volume="expected", split="unassigned", sha256=media, bytes=10, needs_review=False)
            job = SimpleNamespace(plan=plan, receipts={keys[0]:rec}, failures=Counter(), status=Mock())
            storage = SimpleNamespace(LOCAL="expected", verify=Mock())
            c = SimpleNamespace(destination=lambda:root, storage=storage, FILES=list(media),
                                atlas_media=SimpleNamespace(JXL=list(media)[:2]), send=Mock(), event=Mock())
            d = SimpleNamespace(COND=["0630-foggy"], RUN="test", now=lambda:"today",
                                save=lambda p, obj:p.write_text(json.dumps(obj)))
            skip = {keys[1]:"crash_prone_tunnel"}
            with patch.object(variant, "ROOT", root), patch.object(variant, "TOTAL", 3):
                with self.assertRaisesRegex(ValueError, "Eligible captures"):
                    variant.finish(job, c, d, skip, Counter())
                job.failures[keys[2]] = 2
                variant.finish(job, c, d, skip, Counter())
            storage.verify.assert_called_once_with(root/keys[0], media)
            report = variant.read(root/"coverage-closeout.json")
            self.assertEqual(report["verified"], 1)
            self.assertEqual(set(report["omitted"]), set(keys[1:]))
            self.assertFalse(report["full_coverage"])
            self.assertFalse((root/"expansion-complete.json").exists())

    def test_pinned_dispatcher_inputs(self):
        # Read the pin table without importing Windows deployment code.
        module = ast.parse((SOURCE / "rain_run.py").read_text(encoding="utf-8"))
        pins = next(ast.literal_eval(node.value) for node in module.body
                    if isinstance(node, ast.Assign) and node.targets[0].id == "PIN")
        for name in ("daylight.py", "daylight_regions.py", "daylight_workers_regions.py",
                     "yaw-test-20261221/P2/player_anchor.py"):
            directory = SCRIPTS if name == "daylight_regions.py" else SOURCE
            path = directory / Path(name).name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), pins[name], name)

    def test_production_sources(self):
        runtime = os.environ.get("GTAGEO_STATIC_TIMING_RUNTIME")
        if not runtime:
            self.skipTest("Set GTAGEO_STATIC_TIMING_RUNTIME to an installed static-timing-v1 runtime")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "mod").mkdir()
            for name in EXPECTED:
                src = (Path(runtime) / name).read_text(encoding="utf-8")
                (root / name).write_bytes(src.encode())
            subprocess.run(["git", "apply", "-"], cwd=root, check=True,
                           input=(SOURCE / "static-rain.patch").read_bytes())
            for name, expected in EXPECTED.items():
                text = (root / name).read_text(encoding="utf-8")
                actual = hashlib.sha256(text.replace("\n", "\r\n").encode()).hexdigest()
                self.assertEqual(actual, expected, name)
