"""Regional overlay checks with a temporary dispatcher snapshot."""
import json
from pathlib import Path
import tempfile
import unittest

from scripts.daylight_monitor.server import regional_status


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
