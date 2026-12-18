# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a versioned static geometry index from offline GTAGeo camera records."""
from collections import defaultdict
import csv
from dataclasses import dataclass
from itertools import batched
import json
import math
from pathlib import Path
import subprocess
import tempfile

import numpy as np

from .inputs import DEFAULT_HOUR, checked_hour, digest
from .mesh import PROXY_ASSETS, SURFACE_POLICY, read_surface, trace_panels, write_ply
from .reference import (SCHEMA, Scene, check_file, checksum, load_projection, read_index,
                        verify_scene)


def write_json(path, value):
    path.write_text(json.dumps(value, sort_keys=True, allow_nan=False, indent=2) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class Extractor:
    dotnet: Path
    dll: Path
    game: Path
    shaders: Path

    def provenance(self):
        # Cheap change detector for multi-GB archives. Hash the reader and shader table in full.
        archives = ["GTA5.exe"] + [f"x64{letter}.rpf" for letter in "acfghijklmnopqrstu"]
        inventory = {}
        for name in archives:
            stat = (self.game / name).stat()
            inventory[name] = [stat.st_size, stat.st_mtime_ns]
        return dict(legacy_inventory=inventory, shaders=checksum(self.shaders), extractor=checksum(self.dll),
                    codewalker=checksum(self.dll.with_name("CodeWalker.Core.dll")))

    def extract(self, stage, centers, radius):
        jobs = stage / "centers.json"
        write_json(jobs, centers)
        subprocess.run([self.dotnet, self.dll, self.game, self.shaders, stage, str(radius),
                        "--rich", "--fragments", "--interiors", f"--centers={jobs}"], check=True)


def fence_groups(scene, ids):
    # Only the validated planar chain-link material. IDs can change with map and radius.
    panels = []
    for i in np.unique(ids):
        g = scene.groups[i]
        m = g["material"]
        if (g["asset"] == "prop_fnclink_07gate2.ydr" and m["name"] == "cutout_fence_normal.sps"
                and m["alpha"] and g["usable"] and g["triangles"] == int((ids == i).sum())
                and m["samplers"].get("DiffuseSampler", "").lower() == "prop_fnc_wiremeshprop_fnc_wiremesh_a"):
            panels.append(int(i))
    return panels


def prepare_scene(folder, xyz, profile, *, require_time_flags=False):
    scene = Scene(folder, mapped=False)
    if require_time_flags and scene.time_flags_source != "embedded":
        raise ValueError("Recompile MeshDetail with timeFlags support before building a new reference")
    if scene.scene["center"] != xyz or not math.isclose(scene.scene["radius"], profile["radius_m"], rel_tol=1e-6):
        raise ValueError(f"Extractor returned a different centre or radius for {folder}")
    vertices, faces, ids = read_surface(scene)
    if not len(faces):
        raise ValueError(f"No visible static High faces at {xyz}")
    textures = set()
    missing = 0
    for i, group in enumerate(scene.groups):
        scene.indices(i)  # Check for cross-group indices even on hidden geometry.
        m = group["material"]
        for image in m["maps"].values():
            if image:
                texture = scene.texture(image)
                if not texture.is_file():
                    raise ValueError(f"Missing texture {texture.name} in group {i}")
                textures.add(texture.stem)
            else:
                missing += 1
        for mask in (m["height"], m["alpha"]):
            if mask and (folder / mask["path"]).stat().st_size != mask["height"] * mask["width"]:
                raise ValueError(f"Invalid sampler dimensions in group {i}")
    write_ply(folder / "high.ply", vertices, faces, ids)
    panels = fence_groups(scene, ids) if profile["trace_fences"] else []
    summary = dict(center=xyz, triangles=len(faces), groups=len(np.unique(ids)), missing_samplers=missing,
                   traced_panels=panels, time_flags_source=scene.time_flags_source)
    if panels:
        wire = trace_panels(scene, vertices, faces, ids, panels, 1)
        write_ply(folder / "wire.ply", *wire)
        summary["wire_triangles"] = len(wire[1])
    if profile["glb"]:
        from .glb import export
        high = export(scene, folder / "high.glb")
        if high["triangles"] != len(faces):
            raise ValueError("GLB triangle count differs from visible High")
        if panels:
            traced = export(scene, folder / "wire.glb", panels=panels)
            if traced["triangles"] != summary["wire_triangles"]:
                raise ValueError("Traced GLB triangle count differs from PLY")
    files = {p.name: checksum(p) for p in folder.iterdir() if p.is_file()}
    receipt = folder / "receipt.json"
    write_json(receipt, dict(**summary, files=files, textures=sorted(textures), profile=digest(profile)))
    return dict(**summary, receipt=checksum(receipt))


def publish(stage, root, scenes, index):
    """Publish complete files first. The index is the only commit point for a batch."""
    for path in (stage / "textures").glob("*.dds"):
        check_file(path, path.stem)
        target = root / "textures" / path.name
        if target.exists():
            check_file(target, path.stem)
        else:
            path.rename(target)
    for key, entry in scenes.items():
        folder = root / "scenes" / key
        if folder.exists():  # Recovery after a previous interruption before the index swap.
            verify_scene(root, key, entry, set(), index["profile"])
        else:
            (stage / "scenes" / key).rename(folder)
    for path in stage.glob("*.npz"):
        target = root / "projections" / path.name
        if target.exists():
            check_file(target, index["projections"][path.stem]["sha256"])
        else:
            path.rename(target)


def write_table(path, index):
    """A CSV join for clients without the Python reader. Paths are relative to the index."""
    with path.open("w", newline="", encoding="utf-8") as f:
        out = csv.writer(f)
        out.writerow(["kind", "station_id", "condition", "run", "file", "x", "y", "z", "triangles",
                      "mesh", "glb", "wire_mesh", "wire_glb", "projection", "stride",
                      "valid", "within_5cm", "within_20cm", "misses", "needs_review", "uncalibrated", "hour"])
        for view in sorted(index["views"].values(), key=lambda v: v["key"]):
            kind, a, b = view["key"]
            scene = index["scenes"][view["scene"]]
            folder = "scenes/" + view["scene"] + "/"
            stats = view.get("agreement", {})
            wire, glb = bool(scene["traced_panels"]), index["profile"]["glb"]
            paths = [folder + "high.ply", folder + "high.glb" if glb else "",
                     folder + "wire.ply" if wire else "", folder + "wire.glb" if wire and glb else ""]
            names = ["", "", a, b] if kind == "metadata" else [a, b, "", ""]
            projection = "projections/" + view["projection"] + ".npz" if "projection" in view else ""
            out.writerow([kind, *names, *scene["center"], scene["triangles"], *paths, projection,
                          index["profile"]["stride"] if projection else "",
                          *(stats.get(k, "") for k in ("valid", "within_5cm", "within_20cm", "misses")),
                          view.get("needs_review", False), view.get("uncalibrated", False), view["hour"]])


def add_views(stage, root, index, key, sources, checked):
    profile = index["profile"]
    surface_hour = surface = None
    last_id, arrays = None, None
    for item in sorted(sources, key=lambda s: (s.hour, s.projection_id)):
        if item.view_id in index["views"]:
            continue
        entry = dict(key=item.key, scene=key, source=item.fingerprint, hour=item.hour)
        if item.review:
            entry["needs_review"] = True
        if profile["ranges"]:
            from .cameras import agreement, project
            pid = item.projection_id
            entry["projection"] = pid
            stride = profile["stride"]
            if pid != last_id:
                if pid in index["projections"]:
                    arrays = load_projection(root, pid, index["projections"][pid])
                else:
                    if surface_hour != item.hour:
                        folder = stage / "scenes" / key
                        if not folder.exists():
                            folder = root / "scenes" / key
                        surface = Scene(folder, mapped=False, hour=item.hour).surface
                        surface_hour = item.hour
                    arrays, overflow = project(surface, item.camera, stride)
                    temporary = stage / (pid + ".npz")
                    np.savez_compressed(temporary, **arrays)
                    sha = checksum(temporary)
                    index["projections"][pid] = dict(scene=key, hour=item.hour, sha256=sha, layer_limit=overflow,
                                                      shape=list(arrays["range_m"].shape))
                last_id = pid
                checked.add(pid)
            if item.uncalibrated:
                # Early daylight records lack the MSAA count. Keep an explicitly unscored centre-ray map.
                entry["uncalibrated"] = True
            elif item.is_atlas:
                record = json.loads(item.path.read_text(encoding="utf-8-sig"))
                if digest(record) != item.fingerprint:
                    raise ValueError(f"Capture changed while building {item.path}")
                entry["agreement"] = agreement(item.path.parent, record, arrays, stride, profile["radius_m"])
        index["views"][item.view_id] = entry


def build(root, sources, extractor, *, radius=45., batch_size=8, ranges=False, stride=1,
          glb=False, trace_fences=False):
    """Append views, reusing only exact centres and camera matches under the same profile."""
    if not sources or not math.isfinite(radius) or radius <= 0 or batch_size < 1 or stride < 1:
        raise ValueError("Expected cameras, positive radius, batch size and stride")
    if not ranges and stride != 1:
        raise ValueError("--stride requires --ranges")
    root = Path(root).resolve()
    if root == extractor.game or extractor.game in root.parents:
        raise ValueError("Keep reference outputs outside the game installation")
    by_scene = defaultdict(list)
    for item in sources:
        checked_hour(item.hour)
        if item.path.parent == root or (item.is_atlas and item.path.parent in root.parents):
            raise ValueError("Choose a separate output directory outside the input captures")
        by_scene[item.scene_id].append(item)
    profile = dict(radius_m=float(radius), ranges=ranges, stride=stride, glb=glb, trace_fences=trace_fences,
                   preview_hour=DEFAULT_HOUR, surface_policy=SURFACE_POLICY,
                   excluded_proxy_assets=sorted(PROXY_ASSETS), extractor=extractor.provenance())
    root.mkdir(parents=True, exist_ok=True)
    manifest = root / "index.json"
    if manifest.exists():
        index = read_index(root)
        if index["profile"] != profile:
            raise ValueError("Reference settings or archive inventory changed. Choose a new output directory.")
    else:
        if any(root.iterdir()):
            raise ValueError("Expected an empty directory or existing static reference")
        index = dict(schema=SCHEMA, profile=profile, scenes={}, projections={}, views={})
        with tempfile.TemporaryDirectory(dir=root) as temp:
            initial = Path(temp) / "index.json"
            write_json(initial, index)
            initial.rename(manifest)
    for name in ("textures", "scenes", "projections"):
        (root / name).mkdir(exist_ok=True)
    for item in sources:
        old = index["views"].get(item.view_id)
        if old and (old["source"] != item.fingerprint or old["scene"] != item.scene_id or old["hour"] != item.hour):
            raise ValueError(f"Source changed for {item.key}. Choose a new output directory.")
        if old and ranges and item.is_atlas and not item.uncalibrated:
            from .cameras import checked_range_path
            checked_range_path(item.path.parent, json.loads(item.path.read_text(encoding="utf-8-sig")))
    checked_textures, checked_projections = set(), set()
    summary = dict(views=len(sources), scenes=len(by_scene), extracted=0, added=0)
    for batch in batched(by_scene, batch_size):
        jobs = {}
        pending = 0
        for key in batch:
            if key in index["scenes"]:
                verify_scene(root, key, index["scenes"][key], checked_textures, profile)
            else:
                jobs[key] = by_scene[key][0].xyz
            for item in by_scene[key]:
                view = index["views"].get(item.view_id)
                if view is None:
                    pending += 1
                elif ranges and view["projection"] not in checked_projections:
                    pid = view["projection"]
                    check_file(root / "projections" / (pid + ".npz"), index["projections"][pid]["sha256"])
                    checked_projections.add(pid)
        if not pending:
            continue
        with tempfile.TemporaryDirectory(dir=root, prefix=".building-") as temp:
            stage = Path(temp)
            prepared = {}
            if jobs:
                extractor.extract(stage, jobs, radius)
                prepared = {key: prepare_scene(stage / "scenes" / key, xyz, profile,
                                               require_time_flags=isinstance(extractor, Extractor))
                            for key, xyz in jobs.items()}
                index["scenes"].update(prepared)
            for key in batch:
                add_views(stage, root, index, key, by_scene[key], checked_projections)
            publish(stage, root, prepared, index)
            write_json(stage / "index.json", index)
            (stage / "index.json").replace(manifest)
        summary["extracted"] += len(jobs)
        summary["added"] += pending
        print(f"Indexed {len(index['views'])} views at {len(index['scenes'])} centres", flush=True)
    with tempfile.TemporaryDirectory(dir=root) as temp:
        table = Path(temp) / "views.csv"
        write_table(table, index)
        target = root / "views.csv"
        if not target.exists() or checksum(target) != checksum(table):
            table.replace(target)
    return summary
