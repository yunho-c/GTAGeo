# SPDX-License-Identifier: GPL-3.0-or-later
"""Apply the Legacy placement catalog to an existing rich High survey in memory."""
import hashlib
import json
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation


POLICY = "gtageo-placement-v1"


def placement(group):
    """Identify an exterior placement across surveys, independent of group order."""
    if group.get("interior") is not None:
        return None
    return group["map"], group["entity"], group["hash"]


class Catalog:
    def __init__(self, path):
        data = Path(path).read_bytes()
        self.sha256 = hashlib.sha256(data).hexdigest()
        document = json.loads(data)
        if document["format"] != POLICY:
            raise ValueError("Unknown placement catalog")
        self.shapes = {int(k): v for k, v in document["shapes"].items()}
        for r, lo, hi in self.shapes.values():
            if not np.isfinite([r, lo, hi]).all() or r <= 0 or hi <= lo:
                raise ValueError("Invalid model dimensions")
        rows = document["changes"]
        self.changes = {}
        for row in rows:
            key = placement(row)
            if key is None or key in self.changes or row["flags"] & 1:
                raise ValueError(f"Invalid placement at {key}")
            self.changes[key] = row
        if rows:
            # Validate the compact sidecar before using it on any survey.
            old = np.asarray([r["original"] for r in rows], dtype=np.float32)
            new = np.asarray([r["rotation"] for r in rows], dtype=np.float32)
            if old.shape != (len(rows), 4) or new.shape != old.shape or not np.isfinite(old).all():
                raise ValueError("Invalid placement quaternion")
            half = np.sign(old[:, 2]) * np.arccos(np.clip(old[:, 3].astype(float), -1, 1))
            if (np.any(np.max(np.abs(old[:, :2]), axis=1) > .05)
                    or np.any(np.linalg.norm(old[:, :2], axis=1) < np.sin(np.deg2rad(.01)))
                    or np.any(new[:, :2]) or not np.allclose(new[:, 2], np.sin(half), rtol=0, atol=1e-6)
                    or not np.allclose(new[:, 3], np.cos(half), rtol=0, atol=1e-6)):
                raise ValueError("Placement does not satisfy the yaw rule")

    def apply(self, scene):
        embedded = scene.scene.get("placementPolicy")
        if embedded == POLICY:
            return
        if embedded is not None:
            raise ValueError("Incompatible placement policy")
        copied = False
        for group in scene.groups:
            key = placement(group)
            entry = self.changes.get(key)
            if entry is None:
                continue
            stream = group["stream"]
            q = np.asarray(stream["rotation"])
            pivot = np.asarray(stream["position"])
            if (not np.allclose(q, entry["original"], rtol=0, atol=1e-6)
                    or not np.allclose(pivot, entry["position"], rtol=0, atol=.003)):
                raise ValueError(f"Different placement at {key}")
            if not copied:
                scene.vertices = np.array(scene.vertices, copy=True)
                copied = True
            delta = Rotation.from_quat(entry["rotation"]) * Rotation.from_quat(q).inv()
            start = stream["firstVertex"]
            v = scene.vertices[start:start + stream["count"]]
            local = pivot - scene.center
            v[:, :3] = local + delta.apply(v[:, :3] - local)
            v[:, 3:6] = delta.apply(v[:, 3:6])
            # Tangents are transformed from the original interleaved source.
            stream["rotation"] = entry["rotation"]
        scene.scene["placementPolicy"] = POLICY
