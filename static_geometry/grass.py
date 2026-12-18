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


def positions(scene):
    """Return local XYZ anchors. Older readers did not record these batches."""
    parts = []
    for batch in scene.get("grassBatches") or []:
        records = np.frombuffer(base64.b64decode(batch["instances"], validate=True), INSTANCE)
        lo, hi = np.asarray(batch["min"], float), np.asarray(batch["max"], float)
        if (lo.shape != (3,) or hi.shape != (3,) or not len(records)
                or not np.isfinite([lo, hi]).all() or (lo > hi).any()):
            raise ValueError("Invalid grass instance batch")
        xyz = (lo - scene["center"]) + records["position"] * ((hi - lo) / 65536.)
        parts.append(xyz)
    return np.vstack(parts) if parts else np.empty((0, 3))


class GrassMask:
    """Conservative neighbourhood of each placement, independent of camera depth."""
    def __init__(self, scene):
        self.available = scene.get("grassBatches") is not None
        self.anchors = positions(scene)
        self.tree = cKDTree(self.anchors + [0, 0, OFFSET_Z_M])

    def contains(self, xyz, margin=0.):
        if not self.tree.n:
            return np.zeros(xyz.shape[:-1], bool)
        distance, _ = self.tree.query(xyz, distance_upper_bound=RADIUS_M + margin)
        return np.isfinite(distance)

    def grid(self, origin, cell_m, shape):
        """Allow for a cell's half diagonal so boundary contacts are included."""
        if not self.tree.n:
            return np.zeros(shape, bool)
        centers = np.moveaxis(np.indices(shape, dtype=float), 0, -1)
        centers = np.asarray(origin) + (centers + .5) * cell_m
        return self.contains(centers, np.sqrt(3) * cell_m / 2)
