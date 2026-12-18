# SPDX-License-Identifier: GPL-3.0-or-later
"""Byte comparisons, checkpoint recovery and storage accounting without game files."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from . import atlas


class SyntheticTiles:
    manifest = "synthetic"

    def __init__(self):
        self.mismatch = False
        self.calls = 0

    def ply(self, output, centers, radius):
        self.calls += 1
        output.mkdir()
        paths = []
        for xyz in centers:
            p = output / (atlas.digest(xyz)[:32] + ".ply")
            p.write_bytes(b"abc" if xyz[0] or not self.mismatch else b"abd")
            paths.append(p)
        return paths


class ComparisonTest(unittest.TestCase):
    def test_status_reader_temporarily_blocks_atomic_publish(self):
        with patch.object(atlas, "publish", side_effect=[PermissionError(), None]) as write, \
                patch.object(atlas.time, "sleep") as sleep:
            atlas.publish_progress(self.out/"status.json", {"state":"checking"})
            self.assertEqual(write.call_count, 2)
            sleep.assert_called_once()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.args = SimpleNamespace(archive=base / "reference", output=base / "tiles",
                                    game=None, tool=None, controllers=None, batch_size=1)
        self.root = self.args.archive
        self.out = self.args.output
        self.reader = SyntheticTiles()
        self.jobs, self.rows = {}, []
        for i, x in enumerate((0., 64.), 1):
            pos = [x, 64., 0.]
            key = atlas.digest(pos)[:32]
            self.jobs[key] = pos
            mesh = f"scenes/{key}/high.ply"
            path = self.root / mesh
            path.parent.mkdir(parents=True)
            path.write_bytes(b"abc")
            self.rows.append(dict(station=f"station-{i:05d}", station_id=str(i), mesh=mesh,
                                  triangles="1", split="train", ply_sha256=atlas.checksum(path), ply_bytes="3"))
        atlas.publish(self.root / "coverage.json", dict(centres=2, bytes=dict(scenes=80, textures=20),
                                                        triangles=2, ply_bytes=6, tables={"station-metrics.csv": "x"}))
        atlas.publish(self.root / "geometry-complete.json",
                      dict(stations=2, remaining=0, sequences_complete=144, original_views=17022))
        for name, value in [("Reference", SimpleNamespace(index={"profile": {}})),
                            ("check_profile", {}), ("stations", (self.rows, self.jobs)),
                            ("build_world", (self.reader, 2)), ("volume", {"total": 19})]:
            self.enterContext(patch.object(atlas, name, return_value=value))
        self.enterContext(patch.object(atlas, "read", side_effect=self.read))

    @staticmethod
    def read(path):
        from .benchmark import read
        return {} if path.name == "timings.json" else read(path)

    def test_matches_and_resume(self):
        atlas.run(self.args)
        result = atlas.read(self.out / "summary.json")
        self.assertEqual((result["exact"], result["cross_tile"]), (2, 1))
        self.assertAlmostEqual(result["savings_fraction"], .81)
        self.assertAlmostEqual(result["savings_with_all_ply_fraction"], .75)
        atlas.run(self.args)
        self.assertEqual(self.reader.calls, 2)
        path = self.out / "batches/0000.json"
        record = atlas.read(path)
        record["rows"][0]["reconstructed_sha256"] = "changed"
        atlas.publish(path, record)
        with self.assertRaisesRegex(ValueError, "checkpoint"):
            atlas.run(self.args)

    def test_mismatch_records_both_sides_and_finishes_remaining_queries(self):
        self.reader.mismatch = True
        with self.assertRaisesRegex(ValueError, "mismatches"):
            atlas.run(self.args)
        self.assertFalse((self.out / "complete.json").exists())
        self.assertEqual(atlas.read(self.out / "summary.json")["mismatches"], 1)
        self.assertEqual(self.reader.calls, 2)

    def test_changed_baseline_is_not_counted_as_a_failed_replay(self):
        (self.root / self.rows[0]["mesh"]).write_bytes(b"xyz")
        with self.assertRaisesRegex(ValueError, "Repaired PLY changed"):
            atlas.run(self.args)


if __name__ == "__main__":
    unittest.main()
