# SPDX-License-Identifier: GPL-3.0-or-later
"""Procedural YMAP placements are evidence of uncertainty, not solid geometry."""
import base64

import numpy as np
from scipy.spatial import cKDTree


# The extractor writes the original 16-byte record in little-endian order.
INSTANCE = np.dtype([("position", "<u2", 3), ("normal", "u1", 2), ("color", "u1", 3),
                     ("scale", "u1"), ("ao", "u1"), ("pad", "u1", 3)])
RADIUS_M = .5
OFFSET_Z_M = .25
MODEL_RADIUS_SCALE = .7


def _batches(scene):
    for batch in scene.get("grassBatches") or []:
        records = np.frombuffer(base64.b64decode(batch["instances"], validate=True), INSTANCE)
        lo, hi = np.asarray(batch["min"], float), np.asarray(batch["max"], float)
        if (lo.shape != (3,) or hi.shape != (3,) or not len(records)
                or not np.isfinite([lo, hi]).all() or (lo > hi).any()):
            raise ValueError("Invalid grass instance batch")
        xyz = (lo - scene["center"]) + records["position"] * ((hi - lo) / 65536.)
        yield batch, records, xyz


def positions(scene):
    """Return local XYZ anchors. Older readers did not record these batches."""
    parts = [xyz for _, _, xyz in _batches(scene)]
    return np.vstack(parts) if parts else np.empty((0, 3))


class GrassMask:
    """Conservative neighbourhood of each placement, independent of camera depth."""
    def __init__(self, scene, shapes=None):
        self.available = scene.get("grassBatches") is not None
        batches = list(_batches(scene))
        self.anchors = np.vstack([p for _, _, p in batches]) if batches else np.empty((0, 3))
        self.modeled = shapes is not None
        if not self.modeled or not batches:
            self.tree = cKDTree(self.anchors + [0, 0, OFFSET_Z_M])
            return
        cylinders = []
        for b, records, xyz in batches:
            radius, lo, hi = shapes[b["hash"]]
            small, large, _ = b["scaleRange"]
            scale = small + (large - small) * (records["scale"] / 255.)
            if not np.isfinite(scale).all() or (scale < 0).any():
                raise ValueError("Invalid procedural scale")
            axis = np.zeros_like(xyz)
            if b["orientToTerrain"]:
                axis[:, :2] = records["normal"] / 127.5 - 1.
            axis[:, 2] = np.sqrt(np.maximum(0, 1 - (axis[:, :2]**2).sum(axis=1)))
            axis /= np.linalg.norm(axis, axis=1)[:, None]
            center = xyz + axis * (scale * ((lo + hi) / 2))[:, None]
            cylinders.append(np.column_stack((center, axis, scale * radius * MODEL_RADIUS_SCALE,
                                               scale * ((hi - lo) / 2))))
        data = np.vstack(cylinders)
        self.axis, self.radii, self.half = data[:, 3:6], data[:, 6], data[:, 7]
        self.tree = cKDTree(data[:, :3])
        self.extent = np.hypot(self.radii, self.half).max()

    def contains(self, xyz, margin=0.):
        if not self.tree.n:
            return np.zeros(xyz.shape[:-1], bool)
        if self.modeled:
            points = xyz.reshape(-1, 3)
            result = np.zeros(len(points), bool)
            for offset in range(0, len(points), 8192):
                block = points[offset:offset + 8192]
                pairs = cKDTree(block).sparse_distance_matrix(self.tree, self.extent + margin,
                                                               output_type="ndarray")
                i, j = pairs["i"], pairs["j"]
                delta = block[i] - self.tree.data[j]
                height = (delta * self.axis[j]).sum(axis=1)
                planar = np.linalg.norm(delta - self.axis[j] * height[:, None], axis=1)
                hit = ((np.abs(height) <= self.half[j] + margin) & (planar <= self.radii[j] + margin))
                result[offset+i[hit]] = True
            return result.reshape(xyz.shape[:-1])
        distance, _ = self.tree.query(xyz, distance_upper_bound=RADIUS_M + margin)
        return np.isfinite(distance)

    def grid(self, origin, cell_m, shape):
        """Allow for a cell's half diagonal so boundary contacts are included."""
        if not self.tree.n:
            return np.zeros(shape, bool)
        centers = np.moveaxis(np.indices(shape, dtype=float), 0, -1)
        centers = np.asarray(origin) + (centers + .5) * cell_m
        return self.contains(centers, np.sqrt(3) * cell_m / 2)
