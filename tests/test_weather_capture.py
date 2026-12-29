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
    def test_after_fog_waits_for_signed_closed_catalog_and_preserves_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            root, fog, rain, day, archive = (base/name for name in ('overcast','fog','rain','day','archive'))
            catalog = archive/fog.name/'catalog/closeout'
            for path in (root,fog,rain,day,catalog):
                path.mkdir(parents=True)
            def save(p, obj):
                p.write_text(json.dumps(obj))
            save(root/'queued.json', {'source_sha256':'same-map'})
            save(day/'regions.json', {'crashes':{'second/daylight':1}})
            save(rain/'regions.json', {'crashes':{}})
            save(fog/'status.json', {'state':'paused after batch', 'archived':2})
            save(fog/'dispatch.json', {'state':'dispatching'})
            files = {}
            for name in ('index.json','quality.json','omissions.csv'):
                (catalog/name).write_text('content')
                files[name] = variant.digest(catalog/name)
            plan = {k+'/2200-overcast':dict(station=k) for k in ('tunnel','second','third')}
            original = {'tunnel/2200-overcast':'crash_prone_tunnel'}
            report = dict(run=fog.name, condition='0630-foggy', requested=3, verified=2, verified_files=6,
                          omitted={'tunnel/0630-foggy':'crash_prone_tunnel'}, files=files, source_sha256='same-map',
                          recorder_exits={'second/0630-foggy':1,'third/0630-foggy':1})
            with patch.multiple(variant, ROOT=root, FOG=fog, DAY=day, RAIN=rain, ARCHIVE=archive):
                self.assertFalse(variant.fog_closed())
                save(fog/'coverage-closeout.json',report)
                save(catalog/'coverage-closeout.json',report)
                self.assertFalse(variant.fog_closed())
                save(fog/'dispatch.json',{'state':'closed with omissions'})
                self.assertTrue(variant.fog_closed())
                (fog/'hold').touch()
                self.assertFalse(variant.fog_closed())
                (fog/'hold').unlink()
                expected = {**original, 'second/2200-overcast':'recorder_exit'}
                self.assertEqual(variant.fog_route(plan,original)['omitted'],expected)
                (catalog/'quality.json').write_text('changed')
                with self.assertRaisesRegex(ValueError,'Changed file'):
                    variant.fog_route(plan,original)
                save(catalog/'coverage-closeout.json',dict(report, verified=1))
                with self.assertRaisesRegex(ValueError,'signoff mismatch'):
                    variant.fog_route(plan,original)

    def test_repeat_exits_follow_station_across_weather_without_skipping_one_offs(self):
        stations = {f"station-{i:05}" for i in range(1, 8)}
        rain = {"station-00001/1830-rain": "crash_prone_tunnel",
                "station-00002/1830-rain": "recorder_exit",
                "station-00003/1830-rain": "stencil_validation",
                "station-00004/1830-rain": "interrupted_before_checkpoint"}
        history = [("daylight", {"station-00005/daylight": 2, "station-00006/daylight": 1}),
                   ("0630-foggy", {"station-00006/0630-foggy": 1, "station-00007/0630-foggy": 1})]
        self.assertEqual(variant.crash_omissions(stations, rain, history),
                         {"station-00001": "crash_prone_tunnel", "station-00002": "recorder_exit",
                          "station-00005": "recorder_exit", "station-00006": "recorder_exit"})
        for bad in [{"station-00008/daylight": 2}, {"station-00006/1830-rain": 2},
                    {"station-00006/daylight": True}, {"station-00006/daylight": -1}]:
            with self.assertRaisesRegex(ValueError, "Invalid recorder exit"):
                variant.crash_omissions(stations, rain, [("daylight", bad)])

    def test_history_uses_verified_matching_runs_and_keeps_prior_omissions_out_of_recovery(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            archive = base / "archive"
            day, rain, fog = (base / ("static-" + n) for n in ("daylight", "rain", "foggy"))
            for folder in (day, rain, fog):
                folder.mkdir()
            names = [f"station-{i:05}" for i in range(45)]
            plan = dict(source_sha256="match", stations=[dict(station=n) for n in names])
            (day / "regions.json").write_text(json.dumps(
                dict(crashes={n + "/daylight": 2 for n in names[:41]})))
            (rain / "regions.json").write_text(json.dumps(dict(crashes={})))
            report = dict(run=fog.name, condition="0630-foggy", source_sha256="match",
                          requested=45, verified=3, omitted={n + "/0630-foggy": "recorder_exit" for n in names[:42]},
                          recorder_exits={"station-00041/0630-foggy": 2, "station-00042/0630-foggy": 1})
            local = fog / "coverage-closeout.json"
            sealed = archive / fog.name / "catalog" / "closeout" / local.name
            sealed.parent.mkdir(parents=True)
            sealed.write_text(json.dumps(report))
            with patch.multiple(variant, BASE=base, RAIN=rain, DAY=day, ARCHIVE=archive):
                local.write_text(json.dumps(dict(report, source_sha256="other")))
                self.assertEqual(len(variant.prior_omissions(plan, dict(omitted={}))), 41)
                local.write_text(json.dumps(report))
                skip = variant.prior_omissions(plan, dict(omitted={}))
                self.assertEqual(set(skip), set(names[:42]))
                keys = {n + "/2200-overcast" for n in skip}
                rows = {k: {} for k in keys}
                def select(rows, blocked, failures, retry, limit):
                    self.assertTrue(keys <= blocked)
                    return []
                self.assertEqual(variant.choose_batch(select, rows, set(), Counter(), keys, keys, keys),
                                 ("closed", []))
                sealed.write_text("{}")
                with self.assertRaisesRegex(ValueError, "Invalid weather closeout"):
                    variant.prior_omissions(plan, dict(omitted={}))

    def test_pinned_route_only_extends_original_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rev = root / "route-v2"
            archived = root / "catalog" / rev.name
            rev.mkdir()
            archived.mkdir(parents=True)
            (root/"installation.json").write_text("{}")
            (root/"queued.json").write_text('{"prior_crash_omissions": 1}')
            (root/"omissions.json").write_text('{"a":"recorder_exit"}')
            (rev/"workers.py").touch()
            (rev/"variant.py").touch()
            c = SimpleNamespace(destination=lambda: root)
            def seal(skip):
                (rev/"omissions.json").write_text(json.dumps(skip))
                record = dict(installation_sha256=variant.digest(root/"installation.json"),
                              prior_crash_omissions=len(skip), files={
                                  name: variant.digest(rev/name)
                                  for name in ("workers.py","variant.py","omissions.json")})
                for folder in (rev, archived):
                    (folder/"revision.json").write_text(json.dumps(record))
                for name in record["files"]:
                    (archived/name).write_bytes((rev/name).read_bytes())
            with patch.multiple(variant, ROOT=root, ROUTE=rev):
                plan = dict.fromkeys("abc")
                seal({"b":"recorder_exit"})
                with self.assertRaisesRegex(ValueError, "Original omissions changed"):
                    variant.load_omissions(c, plan)
                seal({"a":"recorder_exit", "b":"recorder_exit"})
                self.assertEqual(set(variant.load_omissions(c, plan)), {"a","b"})
                (rev/"omissions.json").write_text("{}")
                with self.assertRaisesRegex(ValueError, "Changed file"):
                    variant.load_omissions(c, plan)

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
            (root / "queued.json").write_text('{"source_sha256":"test-map"}')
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
                variant.finish(job, c, d, skip, Counter({keys[0]: 1}))
            storage.verify.assert_called_once_with(root/keys[0], media)
            report = variant.read(root/"coverage-closeout.json")
            self.assertEqual(report["verified"], 1)
            self.assertEqual(report["source_sha256"], "test-map")
            self.assertEqual(report["recorder_exits"], {keys[0]: 1})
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
