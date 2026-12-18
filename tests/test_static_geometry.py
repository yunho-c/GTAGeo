# SPDX-License-Identifier: GPL-3.0-or-later
"""Exercise the reference workflow with small synthetic surveys and no game installation."""
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import process_metadata
from scripts import atlas_media
from static_geometry import Reference
from static_geometry.build import Extractor, build, fence_groups
from static_geometry.inputs import capture_hour, collect


class FixtureReader:
    def __init__(self, game):
        self.game = game
        self.calls = []
        self.group_fields = {}

    def provenance(self):
        return {"fixture": 1}

    def extract(self, stage, centers, radius):
        self.calls.append(centers)
        data = b"shared texture"
        name = hashlib.sha256(data).hexdigest() + ".dds"
        (stage / "textures").mkdir()
        (stage / "textures" / name).write_bytes(data)
        for key, center in centers.items():
            dest = stage / "scenes" / key
            dest.mkdir(parents=True)
            v = np.array([[-3, 2, -3], [3, 2, -3], [0, 2, 3]], "<f4")
            v.tofile(dest / "source.bin")
            np.column_stack((v, np.zeros((3, 5), "<f4"))).tofile(dest / "vertices.f32")
            np.arange(3, dtype="<i4").tofile(dest / "faces.i32")
            stream = dict(firstVertex=0, offset=0, stride=12, count=3,
                          layout=dict(Position=dict(offset=0, type="Float3")))
            mat = dict(name="default.sps", bucket=0, alpha=None, height=None, maps={"DiffuseSampler": {"file": name}})
            group = dict(material=mat, stream=stream, asset="sample.ydr", triangles=1, renderMask=255,
                         hash=123, **self.group_fields)
            (dest / "scene.json").write_text(json.dumps(dict(center=center, groups=[group], radius=radius)))


def row(name, x=0, yaw=0):
    return f"{name};[{x},20,10];[0,0,{yaw}];[1.5,0,1.5,0,1.5,1.5,0,0,1]\n"


def atlas(condition="fog"):
    camera = dict(K=[[4, 0, 3.5], [0, 4, 3.5], [0, 0, 1]], resolution=[8, 8],
                  camera_to_world=[[1, 0, 0, 0], [0, 0, 1, 20], [0, -1, 0, 10], [0, 0, 0, 1]])
    return dict(ground_center=[0, 20, 10], station_id="road/10", condition=condition,
                views=[dict(heading="_" + h, camera=camera) for h in "NSEWUD"],
                depth_projections=[dict(samples=4)] * 6)


class ReferenceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "reference"
        self.reader = FixtureReader(self.base / "game")
        self.run = self.base / "street-run"
        self.run.mkdir()
        self.csv = self.run / "metadata.csv"
        self.header = "file;position;rotation;K\n"
        self.csv.write_text(self.header + row("ground-view\\a", 1) + row("ground-view/a")
                            + row("ground-view/b", yaw=90) + row("aerial-view/c", 5), encoding="utf-8-sig")

    def entries(self):
        return collect([self.run], ["ground-view"])

    def add_atlas(self, record):
        path = self.base / "station-123" / record["condition"]
        path.mkdir(parents=True)
        (path / "capture.json").write_text(json.dumps(record))
        return path

    def test_shared_prop_archive_participates_in_build_identity(self):
        for name in ("GTA5.exe", "MeshDetail.dll", "CodeWalker.Core.dll", "Shaders.xml"):
            (self.base / name).touch()
        for letter in "acfghijklmnopqrstu":
            (self.base / f"x64{letter}.rpf").touch()
        reader = Extractor(Path("dotnet"), self.base / "MeshDetail.dll", self.base, self.base / "Shaders.xml")
        before = reader.provenance()
        (self.base / "x64c.rpf").write_bytes(b"changed")
        self.assertNotEqual(reader.provenance(), before)

    def test_append_reuse_relocate_and_verify(self):
        original = self.csv.read_bytes()
        items = self.entries()
        self.assertEqual([e.xyz for e in items], [[0., 20., 10.]] * 2)
        self.assertEqual(build(self.root, items, self.reader)["extracted"], 1)
        index = (self.root / "index.json").read_bytes()
        self.assertEqual(build(self.root, items, self.reader)["added"], 0)
        self.assertEqual((self.root / "index.json").read_bytes(), index)
        self.assertEqual(self.csv.read_bytes(), original)
        self.add_atlas(atlas())
        self.add_atlas(atlas("rain"))
        extra = collect([self.base], None)
        self.assertEqual(build(self.root, extra, self.reader)["added"], 2)
        self.assertEqual(len(self.reader.calls), 1)
        moved = self.base / "relocated"
        self.root.rename(moved)
        reference = Reference(moved)
        self.assertEqual(reference.verify(), dict(views=4, scenes=1, projections=0, textures=1))
        a = reference.for_view(self.run, "ground-view\\a")
        self.assertEqual(a.folder, reference.for_capture(atlas()).folder)
        with (moved / "views.csv").open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 4)
        self.assertTrue(all((moved / r["mesh"]).is_file() for r in rows))
        with self.assertRaisesRegex(ValueError, "changed"):
            reference.for_capture(dict(atlas(), ground_center=[1, 2, 3]))
        with self.assertRaisesRegex(ValueError, "without --ranges"):
            a.ranges()
        v, f, g = a.scene.mesh()
        np.testing.assert_array_equal(v[0] + a.scene.center, [-3, 22, 7])
        np.testing.assert_array_equal(f, [[0, 1, 2]])
        np.testing.assert_array_equal(g, [0])

    def test_refuse_stale_and_corrupted(self):
        items = self.entries()
        build(self.root, items, self.reader)
        with patch("static_geometry.build.PROXY_ASSETS", frozenset()):
            with self.assertRaisesRegex(ValueError, "settings"):
                build(self.root, items, self.reader)
        with self.assertRaisesRegex(ValueError, "settings"):
            build(self.root, items, self.reader, radius=10)
        self.csv.write_text(self.header + row("ground-view/a", 2))
        with self.assertRaisesRegex(ValueError, "Source changed"):
            build(self.root, self.entries(), self.reader)
        texture = next((self.root / "textures").glob("*.dds"))
        texture.write_bytes(b"wrong")
        with self.assertRaisesRegex(ValueError, "checksum"):
            build(self.root, items, self.reader)
        texture.write_bytes(b"shared texture")
        (Reference(self.root).for_view(self.run, "ground-view/a").folder / "vertices.f32").write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "checksum"):
            Reference(self.root).verify()
        self.assertEqual(len(self.reader.calls), 1)

    def test_failed_batch_preserves_earlier_views(self):
        items = collect([self.csv], None)
        original = self.reader.extract

        def fail_second(stage, centers, radius):
            if self.reader.calls:
                raise RuntimeError("interruption")
            original(stage, centers, radius)

        with patch.object(self.reader, "extract", side_effect=fail_second), self.assertRaises(RuntimeError):
            build(self.root, items, self.reader, batch_size=1)
        self.assertEqual(Reference(self.root).verify()["scenes"], 1)
        self.assertEqual(build(self.root, items, self.reader)["extracted"], 1)
        self.assertEqual(Reference(self.root).verify()["scenes"], 2)
        self.assertFalse(list(self.root.glob(".building-*")))

    def test_selection_and_boundaries(self):
        with self.assertRaises(ValueError):
            collect([self.run], ["nonexistent"])
        with self.assertRaises(ValueError):
            build(self.run, self.entries(), self.reader)
        with self.assertRaises(ValueError):
            build(self.reader.game / "out", self.entries(), self.reader)
        capture = self.add_atlas(atlas())
        with self.assertRaises(ValueError):
            build(capture / "mesh", collect([capture], None), self.reader)
        self.csv.write_text(self.header + row("ground-view/a", "NaN"))
        with self.assertRaises(ValueError):
            self.entries()
        self.assertFalse(self.root.exists())

    def test_default_street_runs_only_select_complete(self):
        runs = self.base / "street-runs"
        for name in ("finished", "busy"):
            folder = runs / name
            folder.mkdir(parents=True)
            (folder / "metadata.csv").write_bytes(self.csv.read_bytes())
        (runs / "finished" / "complete").touch()
        selected = collect([self.base], ["ground-view"])
        self.assertEqual([item.key[1] for item in selected], ["finished", "finished"])

    def test_atlas_join_preserves_pair_and_checks_record(self):
        capture = self.add_atlas(atlas())
        build(self.root, collect([capture], None), self.reader)
        reference = Reference(self.root)
        bgr, depth = object(), object()
        with patch.object(atlas_media, "read_pair", return_value=(bgr, depth)) as load:
            color, original, view = atlas_media.read_pair_with_geometry(capture, reference)
            self.assertIs(color, bgr)
            self.assertIs(original, depth)
            self.assertTrue((view.folder / "high.ply").is_file())
            (capture / "capture.json").write_text(json.dumps(dict(atlas(), ground_center=[2, 3, 4])))
            with self.assertRaisesRegex(ValueError, "changed"):
                atlas_media.read_pair_with_geometry(capture, reference)
            load.assert_called_once()

    def test_daylight_and_static_variants_remain_distinct(self):
        path = self.base / "daylight" / "station-123"
        path.mkdir(parents=True)
        daylight = atlas("daylight")
        (path / "capture.json").write_text(json.dumps(daylight))
        static = dict(daylight, static_scene={"views": 18}, needs_review=True)
        self.add_atlas(static)
        sources = collect([self.base], None)
        self.assertEqual(len(sources), 2)
        self.assertEqual(len(collect([path.parent], None)), 1)
        build(self.root, sources, self.reader)
        ref = Reference(self.root)
        a = ref.for_capture(daylight)
        b = ref.for_capture(static)
        self.assertEqual(a.folder, b.folder)
        self.assertNotEqual(a.entry["key"], b.entry["key"])
        self.assertTrue(b.entry["needs_review"])
        self.assertNotIn("needs_review", a.entry)

    def test_capture_clock_and_metadata_time(self):
        self.assertEqual(capture_hour(None), 11)
        self.assertEqual(capture_hour("00:00"), 0)
        self.assertEqual(capture_hour("23:59:59"), 23)
        for value in (24, "24:00", "06:60", "01:00:60", "night", ""):
            with self.subTest(value=value), self.assertRaises(ValueError):
                capture_hour(value)
        self.csv.write_text(self.header.rstrip() + ";time\n" + row("ground-view/a").rstrip() + ";06:30:00\n")
        build(self.root, self.entries(), self.reader)
        self.assertEqual(Reference(self.root).for_view(self.run, "ground-view/a").scene.hour, 6)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_hourly_visibility_shares_high_but_separates_projections(self):
        from static_geometry.occupancy import surfaces

        self.reader.group_fields = dict(timeFlags=(1 << 11) | (1 << 24))
        records = [dict(atlas(condition), requested_clock=clock) for condition, clock in
                   (("sun", "11:00"), ("fog", "11:59"), ("night", "22:00"), ("midnight", "00:00"))]
        sources = collect([self.add_atlas(r) for r in records], None)
        with patch("static_geometry.cameras.read_range", return_value=np.full((16, 32), 2., np.float32)):
            build(self.root, sources, self.reader, ranges=True)
        ref = Reference(self.root)
        self.assertEqual(ref.verify()["projections"], 3)
        self.assertEqual(len(self.reader.calls), 1)
        day, fog, night, midnight = map(ref.for_capture, records)
        self.assertEqual(day.entry["projection"], fog.entry["projection"])
        self.assertEqual(day.folder, night.folder)
        self.assertEqual(day.scene.time_flags_source, "embedded")
        self.assertTrue(day.ranges()["range_m"].any())
        catalog = self.base / "flags.json"
        catalog.write_text(json.dumps(dict(format="gtageo-time-flags-v1", flags={"123": 0})))
        embedded = Reference(self.root, time_flags=catalog).for_capture(records[0])
        self.assertEqual(embedded.scene.time_flags_source, "embedded")
        self.assertEqual(len(embedded.scene.mesh()[1]), 1)
        self.assertTrue(embedded.ranges()["range_m"].any())
        self.assertEqual(day.scene.raycast([[0, 1, 0]])[1][0], 0)
        self.assertEqual(surfaces(day.scene, .1875)[0].groups.tolist(), [0])
        for view in (night, midnight):
            self.assertFalse(view.ranges()["range_m"].any())
            self.assertEqual(view.scene.raycast([[0, 1, 0]])[1][0], -1)
            self.assertFalse(len(view.scene.mesh()[1]))
            self.assertFalse(len(surfaces(view.scene, .1875)[0].groups))
            self.assertEqual(len(view.scene.faces), 1)
        ref.index["projections"][night.entry["projection"]]["hour"] = 11
        (self.root / "index.json").write_text(json.dumps(ref.index))
        with self.assertRaisesRegex(ValueError, "wrong hour"):
            Reference(self.root)

    def test_outdated_native_reader_cannot_publish_a_new_batch(self):
        reader = Extractor(Path("dotnet"), self.base / "MeshDetail.dll", self.reader.game, Path("Shaders.xml"))
        with patch.object(Extractor, "extract", self.reader.extract), \
                patch.object(Extractor, "provenance", self.reader.provenance), \
                self.assertRaisesRegex(ValueError, "Recompile MeshDetail"):
            build(self.root, self.entries(), reader)
        self.assertFalse(Reference(self.root).index["views"])
        self.assertFalse(list((self.root / "scenes").iterdir()))

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_catalog_cannot_relabel_precomputed_ranges(self):
        record = dict(atlas(), requested_clock="22:00", depth_projections=[{}] * 6)
        build(self.root, collect([self.add_atlas(record)], None), self.reader, ranges=True)
        catalog = self.base / "flags.json"
        catalog.write_text(json.dumps(dict(format="gtageo-time-flags-v1", flags={"123": 1 << 11})))
        view = Reference(self.root, time_flags=catalog).for_capture(record)
        self.assertFalse(len(view.scene.mesh()[1]))
        with self.assertRaisesRegex(ValueError, "Rebuild saved ranges"):
            view.ranges()

    def test_legacy_schedule_catalog_and_unchanged_streams(self):
        record = dict(atlas(), requested_clock="22:00")
        build(self.root, collect([self.add_atlas(record)], None), self.reader)
        ref = Reference(self.root)
        # Legacy indices did not retain the capture hour.
        del ref.index["profile"]["preview_hour"]
        del ref.for_capture(record).entry["hour"]
        (self.root / "index.json").write_text(json.dumps(ref.index))
        catalog = self.base / "flags.json"

        def write(value):
            catalog.write_text(json.dumps(dict(format="gtageo-time-flags-v1", flags={"123": value})))

        write(1 << 11)
        upgraded = Reference(self.root, time_flags=catalog)
        scene = upgraded.for_capture(record).scene
        self.assertEqual(scene.hour, 22)
        self.assertEqual(scene.time_flags_source, "catalog")
        self.assertEqual(upgraded.time_flags_sha256, hashlib.sha256(catalog.read_bytes()).hexdigest())
        self.assertFalse(len(scene.mesh()[1]))
        original = Reference(self.root).for_capture(record).scene
        self.assertEqual(original.time_flags_source, "legacy-fallback")
        self.assertNotIn("timeFlags", original.groups[0])
        self.assertEqual(len(original.mesh()[1]), 1)
        for value in (-1, True, 1.5, 1 << 32):
            write(value)
            with self.assertRaisesRegex(ValueError, "time flags"):
                Reference(self.root, time_flags=catalog)

    @unittest.skipUnless(importlib.util.find_spec("OpenEXR"), "Install static_geometry/requirements.txt")
    def test_no_opencv_exr_codec(self):
        import OpenEXR
        path = self.base / "range_m.exr"
        original = np.arange(12, dtype=np.float32).reshape(3, 4)
        OpenEXR.File({}, {"Y": original}).write(str(path))
        with patch.object(atlas_media.cv2, "imread", return_value=None):
            np.testing.assert_array_equal(atlas_media._read_exr(path), original)

    def test_trace_only_tested_full_panels(self):
        m = dict(name="cutout_fence_normal.sps", alpha=True,
                 samplers={"DiffuseSampler": "Prop_Fnc_WiremeshProp_Fnc_Wiremesh_a"})
        gate = dict(material=m, asset="prop_fnclink_07gate2.ydr", usable=True, triangles=4)
        scene = unittest.mock.Mock(groups=[dict(gate, asset="other.ydr"), gate, gate])
        self.assertEqual(fence_groups(scene, np.repeat([0, 1, 2], [4, 4, 1])), [1])

    def test_process_metadata_keeps_trajectory_mode(self):
        self.csv.write_text(self.header + row("aerial-view-area/a", 7) + row("aerial-view-area/a", 8)
                            + row("ground-view/a"), encoding="utf-8-sig")
        config = dict(Paths=dict(Data=str(self.run), DataAerialViewArea="aerial-view-area", Logs="logs"),
                      Logging=dict(Level="INFO"))
        with patch.object(process_metadata, "load_config", return_value=config), \
                patch.object(process_metadata, "configure_logging"):
            process_metadata.main([])
        result = (self.run / "trajectory.csv").read_text().splitlines()
        self.assertEqual(len(result), 2)
        self.assertTrue(result[1].startswith("a_rgb.jpg;8.0;"))
        with patch("static_geometry.__main__.main") as entry:
            process_metadata.main(["--static-geometry", str(self.run)])
            entry.assert_called_once_with(["build", str(self.run)], build_prog="process_metadata.py --static-geometry")

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_aligned_image_rays_and_shared_mesh(self):
        build(self.root, self.entries(), self.reader, ranges=True)
        reference = Reference(self.root)
        self.assertEqual(reference.verify()["projections"], 2)
        a = reference.for_view(self.run, "ground-view/a")
        b = reference.for_view(self.run, "ground-view/b")
        self.assertEqual(a.folder, b.folder)
        self.assertAlmostEqual(float(a.ranges()["range_m"][1, 1]), 2., delta=1e-6)
        self.assertEqual(b.ranges()["range_m"][1, 1], 0.)
        self.assertEqual(b.ranges()["group_id"][1, 1], -1)
        d, g = a.scene.raycast([[0, 10, 0], [0, -5, 0]])
        np.testing.assert_allclose(d, [2, 0], atol=1e-6)
        np.testing.assert_array_equal(g, [0, -1])
        with self.assertRaises(ValueError):
            a.scene.raycast([0, 0, 0])
        (self.root / "projections" / (a.entry["projection"] + ".npz")).write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "checksum"):
            a.ranges()

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_atlas_sharing_and_invalid_capture(self):
        self.add_atlas(atlas())
        self.add_atlas(atlas("rain"))
        sources = collect([self.base], None)
        with patch("static_geometry.cameras.read_range", side_effect=ValueError("corrupt depth")):
            with self.assertRaisesRegex(ValueError, "corrupt depth"):
                build(self.root, sources, self.reader, ranges=True, stride=2)
        self.assertFalse(list((self.root / "scenes").iterdir()))
        self.assertFalse(list((self.root / "projections").iterdir()))
        with patch("static_geometry.cameras.read_range", return_value=np.full((16, 32), 2., np.float32)):
            build(self.root, sources, self.reader, ranges=True, stride=2)
        ref = Reference(self.root)
        self.assertEqual(ref.verify()["projections"], 1)
        view = ref.for_capture(atlas())
        data = view.ranges()
        self.assertEqual(data["range_m"].shape, (8, 16))
        self.assertEqual(data["valid_ray"].sum(), view.entry["agreement"]["valid"])
        self.assertTrue((data["capture_scale"] != 1).any())
        np.testing.assert_array_equal(data["group_id"] == -1, data["range_m"] == 0)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_unknown_sample_count_does_not_invent_depth_agreement(self):
        record = dict(atlas(), depth_projections=[{}] * 6)
        capture = self.add_atlas(record)
        build(self.root, collect([capture], None), self.reader, ranges=True)
        view = Reference(self.root).for_capture(capture)
        self.assertTrue(view.entry["uncalibrated"])
        self.assertNotIn("agreement", view.entry)
        np.testing.assert_array_equal(view.ranges()["capture_scale"], 1)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_projection_independent_of_world_translation(self):
        from static_geometry.cameras import perspective, project
        from static_geometry.raycast import score
        cam = dict(K=[4, 0, 4, 0, 4, 4, 0, 0, 1], rotation=[45, 0, -90])
        shape, basis = perspective(cam)
        self.assertEqual(shape, (8, 8))
        np.testing.assert_allclose(basis @ [4, 4, 1], [2**-.5, 0, 2**-.5], atol=1e-7)
        with self.assertRaisesRegex(ValueError, "six atlas faces"):
            project(None, dict(views=atlas()["views"], samples=[8]*6), 1)
        results = score(np.array([0., np.inf, 46.]), np.ones(3), 45)
        self.assertEqual((results["valid"], results["misses"], results["within_5cm"]), (3, 3, 0))


if __name__ == "__main__":
    unittest.main()
