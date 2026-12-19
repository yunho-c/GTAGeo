# SPDX-License-Identifier: GPL-3.0-or-later
"""Portable, read-only access to a GTAGeo static geometry collection."""
from copy import copy
from functools import cached_property
import hashlib
import json
from pathlib import Path
import re

import numpy as np

from .inputs import DEFAULT_HOUR, atlas_key, capture_hour, center, checked_hour, digest, view_key
from .mesh import read_surface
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


def load_time_flags(path):
    """Read the extractor's optional hash-to-schedule catalog for older scenes."""
    raw = Path(path).read_bytes()
    catalog = json.loads(raw)
    flags = catalog.get("flags") if isinstance(catalog, dict) else None
    if not isinstance(flags, dict) or not flags or catalog.get("format") != "gtageo-time-flags-v1":
        raise ValueError("Invalid time flags catalog")
    result = {}
    for key, value in flags.items():
        if (not re.fullmatch(r"0|[1-9][0-9]{0,9}", key) or int(key) > 0xFFFFFFFF
                or type(value) is not int or not 0 <= value <= 0xFFFFFFFF):
            raise ValueError(f"Invalid time flags entry for {key}")
        result[int(key)] = value
    return result, hashlib.sha256(raw).hexdigest()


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
        if "hour" in entry or "preview_hour" in data["profile"]:
            checked_hour(entry.get("hour"))
        if data["profile"]["ranges"]:
            projection = data["projections"][identifier(entry["projection"])]
            if projection["scene"] != entry["scene"]:
                raise ValueError(f"Projection references the wrong scene for {key}")
            if ("hour" in projection or "hour" in entry) and (
                    checked_hour(projection.get("hour")) != entry.get("hour")):
                raise ValueError(f"Projection references the wrong hour for {key}")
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

    def __init__(self, folder, *, mapped=True, hour=DEFAULT_HOUR, time_flags=None,
                 placements=None, model_masks=False):
        self._hour = checked_hour(hour)
        super().__init__(folder, mapped=mapped)
        if model_masks and placements is None:
            raise ValueError("Model masks require a placement catalog")
        self.excluded = frozenset()
        self.grass_shapes = placements.shapes if model_masks else None
        if placements is not None:
            placements.apply(self)
        self.time_flags_source = "embedded"
        for group in self.groups:
            if "timeFlags" in group:
                continue
            if time_flags is None:
                self.time_flags_source = "legacy-fallback"
                break
            self.time_flags_source = "catalog"
            group["timeFlags"] = time_flags.get(group["hash"])

    @property
    def hour(self):
        return self._hour

    @property
    def center(self):
        return np.asarray(self.scene["center"], np.float64)

    def excluding(self, placements):
        """Make a view-local copy, retaining group numbers and raw streams."""
        from .placements import placement
        keys = set(placements)
        if None in keys:
            raise ValueError("Only exterior placements can be excluded")
        result = copy(self)
        result.__dict__.pop("surface", None)
        result.excluded = self.excluded | frozenset(
            i for i, g in enumerate(self.groups) if placement(g) in keys)
        return result

    def mesh(self):
        """Return compact XYZ vertices, oriented triangular faces and one group ID per face."""
        v, f, groups = read_surface(self)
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
    def __init__(self, reference, entry, *, hour=None):
        self.reference = reference
        self.entry = entry
        self.hour = entry.get("hour", DEFAULT_HOUR) if hour is None else hour
        if "hour" in entry and self.hour != entry["hour"]:
            raise ValueError("Capture hour differs from indexed view")
        self.folder = reference.root / "scenes" / identifier(entry["scene"])

    @cached_property
    def scene(self):
        return Scene(self.folder, hour=self.hour, time_flags=self.reference.time_flags,
                     placements=self.reference.placements, model_masks=self.reference.model_masks)

    def ranges(self):
        """Return range_m, group_id, valid_ray and, for atlas pairs, capture_scale."""
        if "projection" not in self.entry:
            raise ValueError("This collection was built without --ranges")
        if self.reference.placements is not None:
            raise ValueError("Rebuild saved ranges to apply the placement catalog")
        scene = self.reference.index["scenes"][self.entry["scene"]]
        if self.reference.time_flags is not None and scene.get("time_flags_source") != "embedded":
            raise ValueError("Rebuild saved ranges to apply the time flags catalog")
        key = self.entry["projection"]
        return load_projection(self.reference.root, key, self.reference.index["projections"][key])


class Reference:
    """Load an index without a game install, Blender or the extractor."""

    def __init__(self, root, *, time_flags=None, placements=None, model_masks=False):
        self.root = Path(root)
        self.index = read_index(self.root)
        self.placements = None
        self.model_masks = model_masks
        if placements is not None:
            from .placements import Catalog
            self.placements = Catalog(placements)
        elif model_masks:
            raise ValueError("Model masks require a placement catalog")
        self.time_flags = self.time_flags_sha256 = None
        if time_flags is not None:
            self.time_flags, self.time_flags_sha256 = load_time_flags(time_flags)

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
        return View(self, view, hour=capture_hour(capture.get("requested_clock")))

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
