import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

import atlas_rgb
from scripts import restitch_atlas_rgb as reference


class AtlasRgbTest(unittest.TestCase):
    @unittest.skipIf(int(cv2.__version__.split(".")[0]) < 5, "reference renderer uses OpenCV 5")
    def test_cached_maps_match_reference_and_taper_at_wrap(self):
        side = 32
        center = (side - 1) / 2
        angles = [(0, 0), (180, 0), (90, 0), (-90, 0), (0, 90), (0, -90),
                  (45, 0), (-45, 0), (135, 0), (-135, 0)]
        angles += [(yaw, pitch) for pitch in (45, -45) for yaw in (0, 180, 90, -90)]
        cameras, reference_faces = [], []
        rng = np.random.default_rng(8)
        for yaw, pitch in np.deg2rad(angles):
            forward = [np.sin(yaw)*np.cos(pitch), np.cos(yaw)*np.cos(pitch), np.sin(pitch)]
            right = [np.cos(yaw), -np.sin(yaw), 0]
            pose = np.eye(4, dtype=np.float32)
            pose[:3, :3] = np.column_stack((right, np.cross(forward, right), forward))
            cameras.append(dict(resolution=[side, side], camera_to_world=pose.tolist(),
                                K=[[side/2, 0, center], [0, side/2, center], [0, 0, 1]]))
            reference_faces.append((pose[:3, :3], rng.integers(256, size=(side, side, 3), dtype=np.uint8)))
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, LOCALAPPDATA=tmp), \
                patch.object(reference, "SIDE", side), patch.object(atlas_rgb, "SIDE", side):
            try:
                expected = reference.panorama(reference_faces)
                faces = [image for _, image in reference_faces]
                np.testing.assert_array_equal(atlas_rgb.stitch(faces, cameras), expected)
                np.testing.assert_array_equal(atlas_rgb.stitch(faces, cameras), expected)
                base = Path(tmp)/"GTAGeo/panorama-cache"
                cache, = base.iterdir()
                self.assertIn(atlas_rgb.VERSION, cache.name)
                rotation = atlas_rgb.camera_rotations(cameras).astype("<f4").tobytes()
                tiles, _, _, weights, norm = atlas_rgb._maps(base, rotation)
                for x in (0, 4*side-1):
                    y = side
                    values = [weights[offset+(y-top)*(right-left)+x-left] for face,top,bottom,left,right,offset in tiles
                              if face == atlas_rgb.HEADINGS.index("SW") and top <= y < bottom and left <= x < right]
                    self.assertEqual(sum(values), 0)
                    self.assertGreater(norm[y, x], 0)
                del _, weights, norm
            finally:
                atlas_rgb._maps.cache_clear()
