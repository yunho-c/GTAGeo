"""Weather discovery, isolation, signoff and regional overlays on temporary queues."""
import gzip
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.daylight_monitor import server
from scripts.daylight_monitor.server import regional_status


class WeatherTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.archive = self.base / "archive"
        self.archive.mkdir()
        maps = patch.object(server, "MAP_DIR", self.base / "maps")
        maps.start()
        self.addCleanup(maps.stop)
        self.day = self.job("daylight")
        self.ui = server.Dashboard(self.day)

    def job(self, key, status=True, other_id=False):
        root = self.base / ("static-" + key)
        root.mkdir()
        conditions = [[key, *server.CONDITIONS[key]]]
        source = hashlib.sha256(b"plan").hexdigest()
        rows = [dict(station=f"station-{n:05}", road="Street", phase="infill",
                     xyz=[1, n, 0], station_id=str(n + other_id)) for n in range(1, 4)]
        queue = dict(run=root.name, archive=str(self.archive / root.name), stations=3,
                     conditions=conditions, queued="2026-12-24T15:00:00-05:00")
        if key == "daylight":
            queue["source_sha256"] = source
        (root / "expansion.csv").write_bytes(b"plan")
        (root / "queued.json").write_text(json.dumps(queue))
        (root / "stations.json").write_text(json.dumps(dict(
            conditions=conditions, source_sha256=source, stations=rows)))
        if not status:
            return root
        stamp = "2026-12-24T15:01:00-05:00"
        foreign = "0630-foggy" if key == "daylight" else "daylight"
        (root / "events.log").write_text(
            f"{stamp} Verified station-00001/{key} on O16W-E, review=True\n"
            f"{stamp} Verified station-00002/{foreign} on O16W-E, review=False\n")
        (root / "dispatch.log").write_text(f"Retry station-00002 {key}\nRetry station-00003 {foreign}\n")
        (root / "status.json").write_text(json.dumps(dict(
            state="paused after batch", updated=stamp, requested=3, archived=1,
            started=100, conditions={key: 1}, archived_bytes=24, pid=7,
            errors={f"station-00003/{key}": 2, f"station-00002/{foreign}": 3})))
        (root / "regions.json").write_text(json.dumps(dict(
            controller=7, phase="ordinary", crashes={f"station-00003/{key}": 2},
            deferred=[f"station-00002/{key}"])))
        return root

    def live(self, key):
        return json.loads(gzip.decompress(self.ui.live(key, self.ui.discover())))

    def test_hot_discovery_and_condition_isolation(self):
        self.assertEqual(self.live("1830-rain")["state"], "not started")
        self.job("1830-rain")
        self.job("2200-overcast", status=False)
        self.job("0630-foggy", other_id=True)
        rain = self.live("1830-rain")
        self.assertEqual(len(rain["runs"]), 4)
        self.assertEqual(rain["ids"], ["00001"])
        self.assertEqual(rain["retries"], ["00002"])
        self.assertEqual(rain["errors"], {"00003": 2})
        self.assertEqual(rain["regions"]["deferred"], ["00002"])
        self.assertEqual(rain["regions"]["crashes"], {"00003": 2})
        self.assertEqual(self.live("2200-overcast")["state"], "queued")
        fog = self.live("0630-foggy")
        self.assertEqual((fog["state"], fog["done"], fog["ids"]), ("not started", 0, []))
        self.assertEqual(self.live("daylight")["run"], self.day.name)

    def test_preview_cannot_cross_weather_or_use_unverified_key(self):
        root = self.job("1830-rain")
        m = self.ui.discover()["1830-rain"]
        with patch.object(server.subprocess, "run") as run:
            run.return_value.stdout = b"\xff\xd8image"
            self.assertIsNone(m.preview("00002"))
            run.assert_not_called()
            self.assertEqual(m.preview("00001"), b"\xff\xd8image")
            path = self.archive / root.name / "station-00001/1830-rain/panorama.jxl"
            self.assertEqual(run.call_args.args[0][1], str(path))

    def test_closeout_keeps_original_denominator_and_clears_retries(self):
        root = self.job("1830-rain")
        record = dict(run=root.name, requested=3, verified=1, condition="1830-rain",
                      omitted={"station-00002/1830-rain": "crash_prone_tunnel",
                               "station-00003/1830-rain": "recorder_exit"}, review=["station-00001"])
        (root / "coverage-closeout.json").write_text(json.dumps(record))
        s = self.live("1830-rain")
        self.assertEqual((s["done"], s["total"], s["state"]), (1, 3, "closed with omissions"))
        self.assertFalse(s["stale"])
        self.assertEqual(s["regions"]["deferred"], [])
        self.assertEqual(s["retries"], [])
        self.assertEqual(set(s["omitted"]), {"00002", "00003"})
        self.assertEqual(s["reviews"], ["00001"])
        self.assertIsNone(s["eta"])

    def test_partial_or_wrong_closeout_does_not_mark_run_complete(self):
        root = self.job("1830-rain")
        (root / "coverage-closeout.json").write_text(json.dumps(dict(
            run=root.name, requested=3, verified=1, condition="1830-rain",
            omitted={"station-00002/1830-rain": "recorder_exit"}, review=[])))
        self.assertEqual(self.live("1830-rain")["state"], "unavailable")
        self.assertEqual(self.live("daylight")["done"], 1)


class RegionalStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "regions.json"
        self.stations = {"00001", "00002", "00003"}
        self.info = dict(pid=10, archived=1, requested=3)
        self.selection = dict(
            controller=10, phase="recovery",
            crashes={"station-00001/daylight": 2, "station-00002/daylight": 1},
            deferred=["station-00002/daylight", "station-00003/daylight"],
            validation_deferred=["station-00003/daylight"])

    def snapshot(self, *verified):
        return regional_status(self.root, self.stations, verified, self.info)

    def test_live_receipts_reduce_queue_without_erasing_crashes(self):
        self.path.write_text(json.dumps(self.selection))
        first = self.snapshot("00001")
        self.assertEqual(first["crashes"], {"00001": 2, "00002": 1})
        self.assertEqual(first["phase"], "recovery")
        self.assertEqual(first["deferred"], ["00002", "00003"])
        self.assertFalse(first["previous"])
        self.info["archived"] = 2
        second = self.snapshot("00001", "00002")
        self.assertEqual(second["crashes"], first["crashes"])
        self.assertEqual(second["deferred"], ["00003"])
        self.assertEqual(second["validation"], ["00003"])
        self.info["archived"] = 3
        self.assertEqual(self.snapshot("00001", "00002")["deferred"], [])

    def test_exclusions_are_separate_from_pending_and_verified_stations(self):
        self.selection["excluded"] = ["station-00001/daylight", "station-00002/daylight"]
        self.path.write_text(json.dumps(self.selection))
        current = self.snapshot("00001")
        self.assertEqual(current["excluded"], ["00002"])
        self.assertEqual(current["deferred"], ["00003"])

    def test_previous_controller_and_older_schema(self):
        self.selection.pop("validation_deferred")
        self.selection["controller"] = 9
        self.path.write_text(json.dumps(self.selection))
        snapshot = self.snapshot("00001")
        self.assertTrue(snapshot["previous"])
        self.assertEqual(snapshot["validation"], [])
        self.assertEqual(snapshot["centers"], [])
        self.assertIsNone(snapshot["radius_m"])

    def test_only_dispatcher_triggers_receive_circles(self):
        self.selection.update(centers=["station-00001/daylight"], radius_xy_m=100.0)
        self.path.write_text(json.dumps(self.selection))
        snapshot = self.snapshot("00001")
        self.assertEqual(snapshot["centers"], ["00001"])
        self.assertEqual(snapshot["radius_m"], 100.0)
        self.assertEqual(snapshot["deferred"], ["00002", "00003"])
        self.selection["radius_xy_m"] = -1
        self.path.write_text(json.dumps(self.selection))
        self.assertEqual(self.snapshot()["centers"], [])
        self.assertEqual(len(self.snapshot()["crashes"]), 2)

    def test_missing_or_malformed_is_distinct_from_empty(self):
        self.assertIsNone(self.snapshot())
        self.path.write_text("{")
        self.assertIsNone(self.snapshot())
        self.selection["deferred"] = ["station-99999/daylight"]
        self.path.write_text(json.dumps(self.selection))
        self.assertIsNone(self.snapshot())
        self.selection.update(deferred=[], crashes={}, validation_deferred=[])
        self.path.write_text(json.dumps(self.selection))
        self.assertEqual(self.snapshot()["deferred"], [])
        self.assertEqual(self.snapshot()["crashes"], {})
