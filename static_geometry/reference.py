# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable, read-only access to a GTAGeo static geometry collection."""
from functools import cached_property
import hashlib
import json
from pathlib import Path
import re

import numpy as np

from .inputs import atlas_key, center, digest, view_key
from .mesh import read_geometry
from .streams import Survey

SCHEMA = "gtageo-static-geometry-v1"


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_file(path, expected):
    if checksum(path) != expected:
        raise ValueError(f"Static reference checksum mismatch at {path}")


def identifier(key):
    if not re.fullmatch("[a-f0-9]{32}", key):
        raise ValueError(f"Invalid reference ID {key}")
    return key


def read_index(root):
    data = json.loads((root / "index.json").read_text(encoding="utf-8"))
    if data.get("schema") != SCHEMA:
        raise ValueError("Unknown static geometry schema")
    for collection in ("scenes", "projections"):
        for key in data[collection]:
            identifier(key)
    for key, entry in data["views"].items():
        if digest(entry["key"])[:32] != key or entry["scene"] not in data["scenes"]:
            raise ValueError(f"Invalid view association {key}")
        if data["profile"]["ranges"]:
            projection = data["projections"][identifier(entry["projection"])]
            if projection["scene"] != entry["scene"]:
                raise ValueError(f"Projection references the wrong scene for {key}")
    return data


def verify_scene(root, key, entry, checked, profile):
    folder = root / "scenes" / identifier(key)
    check_file(folder / "receipt.json", entry["receipt"])
    receipt = json.loads((folder / "receipt.json").read_text(encoding="utf-8"))
    if (digest(center(entry["center"]))[:32] != key or receipt["profile"] != digest(profile)
            or any(receipt[k] != v for k, v in entry.items() if k != "receipt")):
        raise ValueError(f"Scene metadata mismatch at {folder}")
    required = {"scene.json", "source.bin", "vertices.f32", "faces.i32", "high.ply"}
    if entry["traced_panels"]:
        required.add("wire.ply")
    if profile["glb"]:
        required.add("high.glb")
        if entry["traced_panels"]:
            required.add("wire.glb")
    if required - receipt["files"].keys():
        raise ValueError(f"Incomplete scene at {folder}")
    for name, expected in receipt["files"].items():
        if Path(name).name != name:
            raise ValueError(f"Invalid scene filename {name}")
        check_file(folder / name, expected)
    for sha in set(receipt["textures"]) - checked:
        if not re.fullmatch("[a-f0-9]{64}", sha):
            raise ValueError("Invalid texture ID")
        check_file(root / "textures" / (sha + ".dds"), sha)
        checked.add(sha)


def load_projection(root, key, entry):
    path = root / "projections" / (identifier(key) + ".npz")
    check_file(path, entry["sha256"])
    with np.load(path, allow_pickle=False) as data:
        return {k: data[k] for k in data.files}


class Scene(Survey):
    """Local GTA axes in metres. Triangle group IDs index groups and original attributes."""

    @property
    def center(self):
        return np.asarray(self.scene["center"], np.float64)

    def mesh(self):
        """Return compact XYZ vertices, oriented triangular faces and one group ID per face."""
        v, f, groups = read_geometry(self.folder, self.scene, visible=True)
        used, local = np.unique(f.ravel(), return_inverse=True)
        return v[used, :3], local.reshape(-1, 3), groups

    @cached_property
    def surface(self):
        from .raycast import Surface
        return Surface(self, visible=True, two_sided=True)

    def raycast(self, directions):
        """Cast world-axis directions from this scene's centre. Misses have range 0, group -1."""
        d = np.asarray(directions, dtype=np.float64)
        if not d.ndim or d.shape[-1] != 3 or not np.isfinite(d).all():
            raise ValueError("Expected finite directions with shape (..., 3)")
        rays = d.reshape(-1, 3)
        norms = np.linalg.norm(rays, axis=1, keepdims=True)
        if not len(rays) or not (norms > 0).all() or not np.isfinite(norms).all():
            raise ValueError("Expected nonzero ray directions")
        rays = (rays / norms).astype(np.float32)
        depth, groups, _ = self.surface.reference_hits(np.zeros_like(rays), rays)
        return depth.reshape(d.shape[:-1]), groups.reshape(d.shape[:-1])


class View:
    def __init__(self, reference, entry):
        self.reference = reference
        self.entry = entry
        self.folder = reference.root / "scenes" / identifier(entry["scene"])

    @cached_property
    def scene(self):
        return Scene(self.folder)

    def ranges(self):
        """Return range_m, group_id, valid_ray and, for atlas pairs, capture_scale."""
        if "projection" not in self.entry:
            raise ValueError("This collection was built without --ranges")
        key = self.entry["projection"]
        return load_projection(self.reference.root, key, self.reference.index["projections"][key])


class Reference:
    """Load an index without a game install, Blender or the extractor."""

    def __init__(self, root):
        self.root = Path(root)
        self.index = read_index(self.root)

    def for_capture(self, capture):
        """Join a capture.json dictionary, file or condition directory by station ID and condition."""
        if not isinstance(capture, dict):
            path = Path(capture)
            if path.is_dir():
                path /= "capture.json"
            capture = json.loads(path.read_text(encoding="utf-8-sig"))
        key = atlas_key(capture)
        view = self.index["views"][digest(key)[:32]]
        if view["source"] != digest(capture):
            raise ValueError(f"Capture changed for {key}")
        return View(self, view)

    def for_view(self, run, file):
        """Join a metadata.csv run directory and its file column (without the RGB suffix)."""
        key = view_key(Path(run).name, file)
        return View(self, self.index["views"][digest(key)[:32]])

    def verify(self):
        checked = set()
        if not self.index["views"]:
            raise ValueError("No completed views in this reference")
        for key, scene in self.index["scenes"].items():
            verify_scene(self.root, key, scene, checked, self.index["profile"])
        for key, entry in self.index["projections"].items():
            check_file(self.root / "projections" / (identifier(key) + ".npz"), entry["sha256"])
        return dict(views=len(self.index["views"]), scenes=len(self.index["scenes"]),
                    projections=len(self.index["projections"]), textures=len(checked))
