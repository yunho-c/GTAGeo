"""Training geometry and RGB screening checks with synthetic inputs only."""
import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from scripts import atlas_media, static_rgb
from static_geometry.cameras import fence_pixel, project
from static_geometry.grass import GrassMask
from static_geometry.materials import tangents
from static_geometry.occupancy import Mesh, fence_pieces, rasterize, surfaces
from static_geometry.training import confidence


class RGBScreenTest(unittest.TestCase):
    def test_menu_requires_repetition_contrast_and_black(self):
        image = np.zeros((2048, 4096, 3), np.uint8)
        self.assertFalse(static_rgb.menu_repetition(image)["suspect"])
        image[940:1030, 40:365] = 180
        self.assertFalse(static_rgb.menu_repetition(image)["suspect"])
        image[:] = np.tile(image[:, :512], (1, 8, 1))
        self.assertTrue(static_rgb.menu_repetition(image)["suspect"])
        image[image == 0] = 80
        self.assertFalse(static_rgb.menu_repetition(image)["suspect"])

    def test_report_includes_first_collision_and_skips_test(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "source"
            plan = root / "catalog/plan"
            plan.mkdir(parents=True)
            rows = [dict(station=f"station-{i:05}", station_id=str(i), split="test" if i == 3 else "train")
                    for i in (1, 2, 3)]
            (plan / "stations.json").write_text(json.dumps(dict(stations=rows, conditions=[["daylight"]])))
            for row in rows:
                path = root / row["station"] / "daylight"
                path.mkdir(parents=True)
                receipt = path / "capture.json"
                if row["split"] == "test":
                    receipt.write_text("must never open")
                    continue
                hashes = {}
                for file, data in zip(atlas_media.JXL, (b"shared", row["station"].encode())):
                    (path / file).write_bytes(data)
                    hashes[file] = hashlib.sha256(data).hexdigest()
                record = dict(station_id=row["station_id"], condition="daylight", sha256=hashes,
                              rgb_stitch=dict(encoding=atlas_media.RGB_ENCODING,
                                              panorama_sha256=hashes[atlas_media.JXL[0]]),
                              range_encoding=dict(atlas_media.RANGE_ENCODING, shape=[2048, 4096]))
                receipt.write_text(json.dumps(record))
            with patch.object(atlas_media, "read_rgb", return_value=np.zeros((2048, 4096, 3), np.uint8)) as read:
                result = static_rgb.audit(root, Path(folder) / "audit")
                self.assertEqual(read.call_count, 1)
            self.assertEqual(result["excluded"], 2)
            self.assertEqual(result["distinct_excluded_depths"], 2)
            data = static_rgb.training_records(root)
            one, two = data
            data[two]["station_id"] = data[one]["station_id"]
            self.assertEqual(static_rgb.duplicate_keys(data), set())


class GeometryTargetTest(unittest.TestCase):
    def test_packed_grass_placements_and_legacy_scenes(self):
        import struct

        # The source coordinates are unsigned fractions of the batch AABB.
        payload = struct.pack("<3H10B", 16384, 32768, 0, *range(10))
        batch = dict(min=[100, 200, 10], max=[104, 206, 12],
                     instances=base64.b64encode(payload).decode())
        scene = dict(center=[101, 203, 10], grassBatches=[batch])
        grass = GrassMask(scene)
        np.testing.assert_allclose(grass.anchors, [[0, 0, 0]])
        np.testing.assert_array_equal(grass.contains(np.array([[0, 0, .3], [0, 0, -.4], [1, 0, .2]])),
                                      [True, False, False])
        grid = grass.grid([0, 0, 0], .25, (5, 5, 5))
        self.assertTrue(grid[0, 0, 1])
        self.assertFalse(grid[4, 4, 4])
        self.assertTrue(GrassMask(dict(grassBatches=[])).available)
        legacy = GrassMask({})
        self.assertFalse(legacy.available)
        self.assertFalse(legacy.grid([0, 0, 0], .25, (2, 2, 2)).any())
        batch["instances"] = base64.b64encode(payload[:-1]).decode()
        with self.assertRaises(ValueError):
            GrassMask(scene)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_grass_requires_close_opaque_support_and_retains_uncertainty(self):
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            grass = dict(name="grass_fur_mask.sps", bucket=3, alpha=None)
            ground = dict(name="terrain.sps", bucket=0, alpha=None)
            # Parallel triangles seen from the front. Keep both in the raw geometry.
            def trace(distance, material=ground, slope=0., radius=45.):
                v = np.zeros((6, 8), "<f4")
                v[:3, :3] = [[-1, 1, -1], [1, 1, -1], [0, 1, 1]]
                v[3:, :3] = v[:3, :3] * distance
                v.tofile(root / "vertices.f32")
                np.arange(6, dtype="<i4").tofile(root / "faces.i32")
                groups = [dict(triangles=1, renderMask=1, material=m) for m in (grass, material)]
                survey = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=radius, groups=groups))
                surface = Surface(survey, visible=True)
                self.assertEqual(len(surface.faces), 2 if distance <= radius else 1)
                origins = np.zeros((2, 3))
                rays = np.array([[0., 1., slope], [1., 0., 0.]])
                rays /= np.linalg.norm(rays, axis=1)[:, None]
                crossed = np.zeros(2, bool)
                depths, ids, limit = surface.reference_hits(origins, rays, through_mask=crossed)
                self.assertEqual(limit, 0)
                self.assertEqual((depths[1], ids[1], crossed[1]), (0., -1, False))
                self.assertAlmostEqual(depths[0], (1 if ids[0] == 0 else distance) / rays[0, 1], places=5)
                return ids[0], crossed[0]

            self.assertEqual(trace(1.2), (1, True))
            self.assertEqual(trace(1.2, radius=1.1), (0, False))
            self.assertEqual(trace(1.2, slope=-.2, radius=1.21), (0, False))
            self.assertEqual(trace(1.2, slope=-.4), (0, False))
            self.assertEqual(trace(2), (0, False))
            self.assertEqual(trace(1.1, grass), (0, False))
            self.assertEqual(trace(1.1, dict(ground, name="cutout.sps")), (0, False))
            grass["name"] = "grass_fur.sps"
            self.assertEqual(trace(1.01), (1, True))
            grass["name"] = "grass_fur_other.sps"
            self.assertEqual(trace(1.01), (0, False))

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_clear_cutout_and_foliage_paths_to_the_same_surface(self):
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            v = np.zeros((6, 8), "<f4")
            v[:3, :3] = [[-1, 1, -1], [1, 1, -1], [0, 1, 1]]
            v[3:, :3] = v[:3, :3] * 2
            v[:3, 6:8] = .25
            v.tofile(root / "vertices.f32")
            np.arange(6, dtype="<i4").tofile(root / "faces.i32")
            (root / "alpha.u8").write_bytes(bytes([0, 255, 255, 255]))
            mask = dict(width=2, height=2, path="alpha.u8")
            camera = dict(K=[[1, 0, .5], [0, 1, .5], [0, 0, 1]], rotation=[0, 0, 0])
            for shader in ("cutout.sps", "trees_normal.sps"):
                front = dict(name=shader, bucket=3, alpha=mask)
                wall = dict(name="wall", bucket=0, alpha=None)
                groups = [dict(triangles=1, material=m) for m in (front, wall)]
                info = dict(radius=45, groups=groups, center=[0, 0, 0])
                survey = SimpleNamespace(folder=root, groups=groups, scene=info)
                plain, _ = project(Surface(survey), camera, 1)
                self.assertEqual(plain["group_id"].item(), 1)
                self.assertEqual(plain["through_mask"].item(), shader.startswith("trees_"))
                self.assertFalse(plain["near_instance"].item())
                info["grassBatches"] = [dict(min=[0, 2, 0], max=[1, 3, 1],
                                            instances=base64.b64encode(bytes(16)).decode())]
                nearby, _ = project(Surface(survey), camera, 1)
                self.assertTrue(nearby["near_instance"].item())
                np.testing.assert_array_equal(nearby["range_m"], plain["range_m"])

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_standalone_cloth_and_banners_are_two_sided_without_duplicate_faces(self):
        from static_geometry.glb import GLB
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Both triangles face away. Only the tagged cloth should intercept the ray.
            v = np.zeros((6, 8), "<f4")
            v[:3, :3] = [[-1, 1, -1], [0, 1, 1], [1, 1, -1]]
            v[3:, :3] = v[:3, :3] * 2
            v.tofile(root / "vertices.f32")
            np.arange(6, dtype="<i4").tofile(root / "faces.i32")
            material = dict(name="cloth_normal_spec.sps", bucket=0, maps={}, samplers={}, alpha=None)
            frame = dict(asset="panel.yft", triangles=1, renderMask=255, material=material)
            banner = dict(frame, asset="ch1_07_banner_20_s.yft", cloth=False)
            pole = dict(frame, asset="ch1_07_banner_pole_03.ydr")
            rigid = dict(banner, material=dict(material, name="normal.sps"))
            for groups in ([frame, dict(frame, cloth=True)], [pole, banner], [rigid, banner]):
                survey = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups))
                surface = Surface(survey, visible=True, two_sided=True)
                distance, ids, _ = surface.reference_hits(np.zeros((1, 3)), np.array([[0., 1., 0.]]))
                self.assertAlmostEqual(distance[0], 2., places=5)
                self.assertEqual(ids[0], 1)
                solid, ignore = surfaces(survey, .1875)
                np.testing.assert_array_equal(solid.groups, [0, 1])
                self.assertEqual(len(ignore.faces), 0)
                out = GLB([0, 0, 0])
                for i, group in enumerate(groups):
                    idx = out.material(survey, group, None, False, i)
                    self.assertEqual(out.doc["materials"][idx].get("doubleSided", False), i == 1)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_proxy_layers_do_not_occlude_real_emissive_geometry(self):
        from static_geometry.raycast import Surface

        assets = ["DT1_02_RFL_PROXY.YDR", "dt1_14_dt1_emissive_dt1_14a.ydr",
                  "dt1_14_dt1_emissive_dt1_14b.ydr", "dt1_14_dt1_emissive_dt1_14c.ydr",
                  "id1_26_emissive.ydr", "hw1_08_emissive_e.ydr",
                  "id1_26_emissive_sign.ydr", "other_rfl_proxy.ydr", "hw1_08_emissive_w.ydr",
                  "SM_20_TUN1_REFLECT.YDR", "sm_20_tun1_reflect_sign.ydr", "sc1_11_carwash_nightshutters.ydr"]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            groups = []
            vertices = np.zeros((len(assets), 3, 8), "<f4")
            for i, asset in enumerate(assets):
                y = i + 1
                vertices[i, :, :3] = [[-1, y, -1], [1, y, -1], [0, y, 1]]
                shader = "default.sps" if "rfl_proxy" in asset.lower() else "emissive.sps"
                groups.append(dict(asset=asset, triangles=1, renderMask=255,
                                   material=dict(name=shader, bucket=0, alpha=None)))
            vertices.tofile(root / "vertices.f32")
            np.arange(3 * len(groups), dtype="<i4").tofile(root / "faces.i32")
            survey = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups))
            solid, ignore = surfaces(survey, .1875)
            np.testing.assert_array_equal(solid.groups, [6, 7, 8, 10])
            self.assertEqual(len(ignore.faces), 0)
            for visible in (True, False):
                surface = Surface(survey, visible=visible)
                depth, ids, _ = surface.reference_hits(np.zeros((1, 3)), np.array([[0., 1., 0.]]))
                self.assertAlmostEqual(depth[0], 7., places=5)
                self.assertEqual(ids[0], 6)
            for hour, extra in ((0, [1, 2, 3, 4, 5]), (6, [11]), (7, [11]), (8, []),
                                (20, [4, 5]), (21, [1, 2, 3, 4, 5]), (23, [1, 2, 3, 4, 5])):
                survey.hour = hour
                expected = sorted([6, 7, 8, 10] + extra)
                np.testing.assert_array_equal(surfaces(survey, .1875)[0].groups, expected)
                np.testing.assert_array_equal(Surface(survey, visible=True).ids, expected)
            # Explicit archetype metadata takes precedence over legacy asset names.
            survey.hour = 11
            groups[1]["timeFlags"] = None
            groups[6]["timeFlags"] = 0
            groups[9]["timeFlags"] = 1 << 11
            np.testing.assert_array_equal(surfaces(survey, .1875)[0].groups, [1, 7, 8, 10])

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_night_lamp_layer_respects_hour_and_archetype_schedule(self):
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            shaders = ["emissivenight_geomnightonly.sps", "emissivenight.sps", "normal.sps"]
            groups = [dict(asset="prop_streetlight_03c.yft", triangles=1, renderMask=1,
                           material=dict(name=s, bucket=0, alpha=None)) for s in shaders]
            survey = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups))
            vertices = np.zeros((3, 3, 8), "<f4")
            for y, v in enumerate(vertices, 1):
                v[:, :3] = [[-1, y, -1], [1, y, -1], [0, y, 1]]
            vertices.tofile(root / "vertices.f32")
            np.arange(9, dtype="<i4").tofile(root / "faces.i32")
            for hour in (0, 5, 6, 11, 18, 19, 20, 22, 23):
                with self.subTest(hour=hour):
                    survey.hour = hour
                    expected = [1, 2] if 6 <= hour < 20 else [0, 1, 2]
                    surface = Surface(survey, visible=True)
                    np.testing.assert_array_equal(surface.ids, expected)
                    np.testing.assert_array_equal(surfaces(survey, .1875)[0].groups, expected)
                    z, ids, _ = surface.reference_hits(np.zeros((1, 3)), np.array([[0., 1., 0.]]))
                    self.assertEqual(ids.item(), expected[0])
                    self.assertAlmostEqual(z.item(), expected[0] + 1, places=5)
            groups[0]["timeFlags"] = 1 << 11
            for hour in (11, 22):
                survey.hour = hour
                np.testing.assert_array_equal(Surface(survey).ids, [1, 2])

    def test_rigid_tangent_before_nonuniform_entity_scale(self):
        matrix = [[0, 1, 0, 0], [-1, 0, 0, 0], [0, 0, 1, 0], [5, 6, 7, 1]]
        stream = dict(rotation=[0, 0, 0, 1], scale=[2, 1, 1], pose=dict(kind="rigid", matrix=matrix))
        attrs = dict(Tangent=np.array([[1, 1, 0, 1]]))
        t = tangents(attrs, stream, np.array([[0, 0, 1]]))
        np.testing.assert_allclose(t[0], [-2/np.sqrt(5), 1/np.sqrt(5), 0, -1])
        stream["pose"] = dict(kind="skin_bind")
        np.testing.assert_allclose(tangents(attrs, stream, np.array([[0, 0, 1]]))[0],
                                   [2/np.sqrt(5), 1/np.sqrt(5), 0, -1])

    def test_fence_openings_and_periodic_uvs(self):
        # A single triangle spans a checker of transparent/solid vertical bands.
        corners = np.array([[[0, 0, 0, -1, .2], [1, 0, 0, 0, .2], [0, 1, 0, -1, 1.2]]], dtype=float)
        mask = np.zeros((4, 16), np.uint8)
        mask[:, 8:] = 255
        solid, unknown = fence_pieces(corners, mask, .04)
        self.assertGreater(len(solid), 0)
        self.assertGreater(len(unknown), 0)
        self.assertTrue((solid[:, :, 0] >= .5).all())
        grid = np.concatenate((solid, unknown))
        self.assertFalse(((grid[:, :, 0] > .15) & (grid[:, :, 0] < .35)).any())
        areas = np.cross(grid[:, 1, :3]-grid[:, 0, :3], grid[:, 2, :3]-grid[:, 0, :3])[:, 2]
        self.assertTrue((areas > 0).all())
        self.assertLess(areas.sum(), .8)
        solid, unknown = fence_pieces(corners, mask, .01, budget=1)
        self.assertEqual(len(solid), 0)
        np.testing.assert_array_equal(unknown, corners)

    def test_unknown_masks_are_never_solid_or_declared_empty(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            points = np.array([[0, 0, 0], [1, 0, 0], [0, 1, 0]], "<f4")
            np.column_stack((points, np.zeros((3, 5), "<f4"))).tofile(root / "vertices.f32")
            np.tile(np.arange(3, dtype="<i4"), (4, 1)).tofile(root / "faces.i32")
            groups = [dict(triangles=1, renderMask=1, usable=True, material=dict(name=name, bucket=b, alpha=m))
                      for name, b, m in [("normal.sps", 0, None), ("grass_fur.sps", 3, None),
                                         ("trees_normal.sps", 3, {"path": "unused"}),
                                         ("cutout_fence.sps", 3, None)]]
            scene = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups))
            solid, ignore = surfaces(scene, .1)
            np.testing.assert_array_equal(solid.groups, [0])
            np.testing.assert_array_equal(ignore.groups, [1, 2, 3])

    def test_voxels_intersect_triangles_not_bounding_boxes(self):
        mesh = Mesh(np.array([[.1, .1, .1], [3.9, .1, .1], [.1, 3.9, .1]]),
                    np.array([[0, 1, 2]]), np.array([0]))
        grid = rasterize(mesh, [0, 0, 0], 1., side=4)
        self.assertTrue(grid[0, 3, 0])
        self.assertTrue(grid[1, 1, 0])
        self.assertFalse(grid[3, 3, 0])
        self.assertFalse(grid[:, :, 1:].any())
        self.assertFalse(rasterize(mesh, [100]*3, .1).any())

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_only_filter_the_calibrated_fence_sampler(self):
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            # Centre ray passes exactly through an opaque texel on a sparse wire
            # texture. A broad pixel footprint sees the wall behind it.
            points = np.array([[-1, 2, -1], [1, 2, -1], [0, 2, 1]], "<f4")
            v = np.zeros((6, 8), "<f4")
            v[:3, :3], v[3:, :3] = points, points * 2
            v[:3, 6:] = np.array([[-1, -1], [1, -1], [0, 1]]) + .125
            v.tofile(root / "vertices.f32")
            np.arange(6, dtype="<i4").tofile(root / "faces.i32")
            texture = np.zeros((4, 4), np.uint8)
            texture[0, 0] = 255
            texture.tofile(root / "alpha.u8")
            mat = dict(name="cutout_fence.sps", bucket=3,
                       samplers=dict(DiffuseSampler="Prop_Fnc_WiremeshProp_Fnc_Wiremesh_a"),
                       alpha=dict(width=4, height=4, path="alpha.u8"))
            groups = [dict(triangles=1, material=m) for m in (mat, dict(name="wall", bucket=0, alpha=None))]
            survey = SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups))
            surface = Surface(survey)
            o, d = np.zeros((1, 3)), np.array([[0., 1., 0.]])
            self.assertAlmostEqual(surface.reference_hits(o, d)[0][0], 2, places=5)
            crossed = np.zeros(1, bool)
            distance, _, _ = surface.reference_hits(o, d, fence_footprint=1., through_mask=crossed)
            self.assertAlmostEqual(distance[0], 4, places=5)
            self.assertTrue(crossed[0])
            mat["samplers"]["DiffuseSampler"] = "other"
            self.assertAlmostEqual(surface.reference_hits(o, d, fence_footprint=1.)[0][0], 2, places=5)

    @unittest.skipUnless(importlib.util.find_spec("embreex"), "Install static_geometry/requirements.txt")
    def test_tree_alpha_uses_native_pixel_footprint_only_for_trees(self):
        from static_geometry.raycast import Surface

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            v = np.zeros((6, 8), "<f4")
            v[:3, :3] = [[-1, 2, -1], [1, 2, -1], [0, 2, 1]]
            v[3:, :3] = v[:3, :3] * 2
            v[:3, 6:] = v[:3, [0, 2]] + .125
            v.tofile(root / "vertices.f32")
            np.arange(6, dtype="<i4").tofile(root / "faces.i32")
            camera = dict(K=[[2, 0, .5], [0, 2, .5], [0, 0, 1]], rotation=[0, 0, 0])
            # Align the first panorama sample with the same ray as the perspective camera.
            cube = dict(K=[[2, 0, 1], [0, 2, 1], [0, 0, 1]], resolution=[4, 4],
                        camera_to_world=[[1, 0, 0, 0], [0, 0, 1, 0], [0, -1, 0, 0], [0, 0, 0, 1]])
            atlas = dict(views=[dict(heading="_" + h, camera=cube) for h in "NSEWUD"],
                         samples=[1]*6, ground_center=[0, 0, 0])
            # The centre texel is opaque on the sparse mask, transparent on the
            # dense one. The dense average lies between the two alpha cutoffs.
            for name, opaque, point, filtered in [
                    ("sparse", [0], 0, 1),
                    ("dense", [2, 6, 8, 9, 10], 1, 0)]:
                path = root / (name + ".u8")
                texture = np.zeros(16, np.uint8)
                texture[opaque] = 255
                texture.tofile(path)
                mask = dict(path=path.name, width=4, height=4)
                for shader in ("trees_normal.sps", "cutout.sps"):
                    mat = dict(name=shader, bucket=3, alpha=mask)
                    groups = [dict(triangles=1, material=m) for m in (mat, dict(name="wall", bucket=0, alpha=None))]
                    surface = Surface(SimpleNamespace(folder=root, groups=groups, scene=dict(radius=45, groups=groups)))
                    d = np.array([[0., 1., 0.]])
                    self.assertEqual(surface.reference_hits(np.zeros_like(d), d)[1].item(), point)
                    expected = filtered if shader.startswith("trees_") else point
                    for source, fences in [(camera, False), (atlas, False), (atlas, True)]:
                        arrays, _ = project(surface, source, 1, filter_fences=fences)
                        self.assertEqual(arrays["group_id"][0, 0], expected)
                        self.assertEqual(arrays["through_mask"][0, 0], shader.startswith("trees_") and expected == 1)
                    # A sharp source image stays sharp even when tracing only every fourth pixel.
                    sharp = dict(camera, K=[[12, 0, .5], [0, 12, .5], [0, 0, 1]])
                    self.assertEqual(project(surface, sharp, 4)[0]["group_id"].item(), point)

    def test_quality_masks_and_longitude_seam(self):
        measured = np.full((3, 9), 2., dtype=np.float32)
        measured[1, 0] = 3
        data = dict(valid_ray=np.ones_like(measured, bool), range_m=measured.copy(),
                    capture_scale=np.ones_like(measured), group_id=np.zeros_like(measured, int))
        data["group_id"][1, 3] = 1
        data["range_m"][1, 5] = 1.8
        data["group_id"][1, 6] = -1
        masks = confidence(data, measured, [dict(material=dict(bucket=i)) for i in (0, 3)], 45, .09375)
        self.assertTrue(masks["near_edge"][1, -1])
        self.assertTrue(masks["depth_match"][1, 3])
        self.assertFalse(masks["geometry_confident"][1, 3])
        self.assertTrue(masks["geometry_confident"][1, 4])
        self.assertFalse(masks["depth_match"][1, 5:7].any())
        for key in ("through_mask", "near_instance"):
            flagged = np.zeros_like(measured, bool)
            flagged[1, 4] = True
            updated = confidence(dict(data, **{key: flagged}), measured,
                                 [dict(material=dict(bucket=i)) for i in (0, 3)], 45, .09375)
            np.testing.assert_array_equal(updated["depth_match"], masks["depth_match"])
            self.assertFalse(updated["geometry_confident"][1, 4])
        camera = dict(views=[dict(camera=dict(K=np.diag([512, 512, 1])))] * 6)
        self.assertEqual(fence_pixel(camera), 1 / 512)
