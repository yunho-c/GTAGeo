# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the full-scale collector without Windows, GTA or external disks."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts import check_mesh_atlas, run_mesh_atlas as job
from tests.test_static_geometry import FixtureReader, atlas


def station(number=1):
    sid = f"road/{number}"
    visits = [dict(scene="sequence", part="0", run="1", position_in_run=str(n),
                   source_frame="00000000", station_id=sid, split="train", status="verified")
              for n in (2 * number - 1, 2 * number)]
    return dict(station=f"station-{number:05d}", station_id=sid, split="train", road="Road",
                baseline_center=[number, 20, 10], baseline=visits)


class MeshAtlasTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name)
        self.home, self.live = self.base / "home", self.base / "controller"
        self.home.mkdir()
        self.live.mkdir()
        self.reader = FixtureReader(self.base / "game")
        self.row = station()
        self.original = {self.row["station"]: {"daylight": self.capture("atlas", "daylight")}}
        self.enterContext(patch.object(job, "catalog", return_value=([self.row], self.original)))
        self.enterContext(patch.object(job, "destination", return_value=self.base))
        self.enterContext(patch.object(job, "free_memory", return_value=8.0))
        self.enterContext(patch.object(job, "guard", return_value=None))
        self.enterContext(patch.object(job.time, "sleep", side_effect=self.sleep))

    @staticmethod
    def sleep(delay):
        if delay > 1:
            raise AssertionError("Unexpected wait for new receipts")

    def capture(self, kind, condition, move=False, flagged=False):
        rec = atlas(condition)
        name = self.row["station"]
        rec.update(station_id=self.row["station_id"], ground_center=list(self.row["baseline_center"]))
        if move:
            rec["ground_center"][0] += .001
        if kind == "static":
            rec["static_scene"] = {"views": 18}
            root, relative = job.STATIC, name + "/" + condition
        else:
            root, relative = job.ARCHIVE, "daylight/" + name
        folder = self.base / root / relative
        folder.mkdir(parents=True)
        job.publish(folder / "capture.json", rec)
        receipt = dict(relative=relative, condition=condition, volume=job.storage.LOCAL,
                       split=self.row["split"], station_id=self.row["station_id"],
                       needs_review=flagged, flagged_samples=0,
                       sha256={"capture.json": job.checksum(folder / "capture.json")})
        if kind == "static":
            target = self.live / "receipts" / relative
            target.mkdir(parents=True)
            job.publish(target / "receipt.json", receipt)
        return receipt

    def test_repeated_frames_use_position_and_retain_sequence(self):
        rows = [station(), station(2)]
        places, visits = job.mapping(rows)
        self.assertEqual([r["position_in_run"] for r in visits], list("1234"))
        self.assertEqual(visits[0]["mesh"], places[0]["mesh"])
        index = dict(scenes={job.station_id(rows[0]): dict(triangles=1)}, views={})
        partial = job.coverage(index, rows, visits)
        self.assertEqual((partial["sequences_complete"], partial["visits"]), (0, 2))
        rows[1]["baseline"][0]["position_in_run"] = "1"
        with self.assertRaises(ValueError):
            job.mapping(rows)

    def test_receipt_binding_and_integrity(self):
        item = self.original[self.row["station"]]["daylight"]
        for bad in (dict(relative="../another"), dict(sha256={"capture.json": "00"}),
                    dict(station_id="another"), dict(split="test")):
            with self.assertRaises(ValueError):
                job.load_source(self.base, self.row, "atlas", "daylight", item | bad)

    def test_original_and_screened_static_share_one_build(self):
        receipt = self.capture("static", "daylight")
        receipt["sha256"][job.atlas_media.JXL[0]] = "a" * 64
        job.publish(self.live / "receipts" / receipt["relative"] / "receipt.json", receipt)
        job.table(self.home / "exclude-and-recapture.csv", [{"rgb_sha256": "a" * 64}])
        worker = job.Collection(self.home, self.live, self.reader, 2)
        worker.published = worker.published_receipts()
        worker.process([self.row], "atlas", self.original)
        self.assertEqual(len(self.reader.calls), 1)
        self.assertEqual(worker.stats["original_views"], 1)
        self.assertEqual(worker.stats["static_views"], 1)
        self.assertEqual(worker.stats["flagged_views"], 1)
        flags = {v["key"][0]: v.get("needs_review", False) for v in worker.index["views"].values()}
        self.assertEqual(flags, {"atlas": False, "static": True})

    def test_reject_legacy_extractor_before_publication(self):
        stage = self.base / "stage"
        scene = stage / "scenes" / "key" / "scene.json"
        scene.parent.mkdir(parents=True)
        reader = job.IntactExtractor(*([self.base] * 4))
        with patch.object(job.Extractor, "extract"):
            job.publish(scene, {})
            with self.assertRaisesRegex(SystemExit, "intact fragment"):
                reader.extract(stage, {"key": [0, 0, 0]}, 45)
            job.publish(scene, {"fragmentPose": "intact-bind-v1"})
            reader.extract(stage, {"key": [0, 0, 0]}, 45)

    def test_coverage_checks_visits_and_detects_truncated_mesh(self):
        class RepairedReader(FixtureReader):
            def extract(self, stage, centers, radius):
                super().extract(stage, centers, radius)
                for key in centers:
                    path = stage / "scenes" / key / "scene.json"
                    job.publish(path, job.read(path) | dict(fragmentPose="intact-bind-v1",
                                                            counts=dict(fragment_rigid=2)))

        worker = job.Collection(self.home, self.live, RepairedReader(self.base / "game"), 2)
        worker.process([self.row], "atlas", self.original)
        job.table(worker.root / "stations.csv", worker.locations)
        job.table(worker.root / "sequences.csv", worker.visits)
        worker.verify("geometry-complete")
        result = check_mesh_atlas.inventory(worker.root, worker.rows, self.original)
        self.assertEqual((result["centres"], result["visits"], result["runs"]), (1, 2, 1))
        self.assertEqual((result["fragment_rigid"], result["triangles"]), (2, 1))
        mesh = worker.root / worker.locations[0]["mesh"]
        mesh.write_bytes(mesh.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "Invalid PLY length"):
            check_mesh_atlas.inventory(worker.root, worker.rows, self.original)

    def test_build_then_follow_verified_receipts_and_resume(self):
        job.publish(self.live / "status.json", dict(archived=0))
        worker = job.Collection(self.home, self.live, self.reader, 2)
        worker.process([self.row], "atlas", self.original)
        for condition in job.CONDITIONS:
            self.capture("static", condition, move=condition == "1830-rain",
                         flagged=condition == "2200-overcast")
        worker.link(force=True)
        self.assertEqual(worker.stats["static_views"], 0)
        job.publish(self.live / "status.json", dict(archived=4))
        worker = job.Collection(self.home, self.live, self.reader, 2)
        worker.run()
        self.assertEqual(len(self.reader.calls), 2)
        output = self.base / job.RUN
        report = job.read(output / "complete.json")
        self.assertEqual((report["stations"], report["meshes"], report["visits"]), (1, 2, 2))
        self.assertEqual((report["original_views"], report["static_views"], report["flagged_views"]), (1, 4, 1))
        self.assertEqual(report["index_sha256"], job.checksum(output / "index.json"))
        self.assertEqual(job.Reference(output).verify()["views"], 5)
        job.Collection(self.home, self.live, self.reader, 2).run()
        self.assertEqual(len(self.reader.calls), 2)


if __name__ == "__main__":
    unittest.main()
