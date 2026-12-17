# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare two references on the same zero-wind daylight training rays."""
import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
import re

import numpy as np

from static_geometry import Reference, Scene
from static_geometry.cameras import capture_samples, fence_pixel
from static_geometry.mesh import read_geometry
from static_geometry.occupancy import Mesh, rasterize


def category(asset):
    if re.fullmatch(r"prop_traffic_[0-9]{2}[a-z]?\.yft", asset):
        return "signal"
    for prefix, label in (("prop_streetlight_", "light"), ("prop_fire_hydrant", "hydrant"),
                          ("prop_fnclink_", "fence")):
        if asset.startswith(prefix):
            return label
    return "other"


def fixture(group):
    return category(group["asset"]), group["map"], group.get("interior"), group["entity"], group["asset"]


def placements(scene):
    v, f, groups = read_geometry(scene.folder, scene.scene, visible=True)
    bounds = {}
    for i, start, count in zip(*np.unique(groups, return_index=True, return_counts=True)):
        g = scene.groups[i]
        kind = category(g["asset"])
        if kind not in ("light", "signal"):
            continue
        key = fixture(g)
        z = v[f[start:start+count], 2]
        lo, hi = bounds.get(key, (np.inf, -np.inf))
        bounds[key] = min(lo, z.min()), max(hi, z.max())
    return {key: float(hi - lo) for key, (lo, hi) in bounds.items()}


def shaft_observations(old, new, measured, observations, predictions):
    """Independent diagnostic with a shared 18.75 cm world lattice and local 12 m crops."""
    cell = 12 / 64
    centres = {fixture(g): np.array(g["stream"]["position"]) for g in new.groups
               if category(g["asset"]) in ("light", "signal")}
    meshes = [scene.mesh() for scene in (old, new)]
    for key, base in centres.items():
        local = base - new.center
        if np.linalg.norm(local) > new.scene["radius"] - 5:
            continue  # avoid clipped shafts
        z = measured[:, 2] - local[2]
        column = measured[(z >= 1.) & (z < 4.)]
        pts = column[np.sum((column[:, :2] - local[:2])**2, axis=1) <= .20**2]
        if not len(pts):
            continue
        # Snapping to a fixed world lattice avoids placing every shaft exactly
        # on a four-cell boundary and inflating conservative overlap.
        origin = np.floor(base / cell) * cell - [6., 6., 0.] - new.center
        cells = np.floor((pts - origin) / cell).astype(int)
        observations[key].update(set(np.ravel_multi_index(cells.T, (64,)*3).tolist()))
        if key not in predictions:
            predictions[key] = []
            for scene, (v, f, ids) in zip((old, new), meshes):
                keep = np.array([fixture(g) == key for g in scene.groups])[ids]
                grid = rasterize(Mesh(v, f[keep], ids[keep]), origin, cell)
                predictions[key].append(set(np.flatnonzero(grid)))


def shaft_counts(observations, predictions):
    counts = Counter()
    for key, votes in observations.items():
        confirmed = {c for c, n in votes.items() if n >= 2}
        if len({c % 64 for c in confirmed}) < 4:
            continue
        before, after = predictions[key]
        counts["distinct_shafts"] += 1
        counts["confirmed_cells"] += len(confirmed)
        counts["old_covered"] += len(confirmed & before)
        counts["new_covered"] += len(confirmed & after)
    return counts


def compare(old, new, path, stride, shafts=None):
    if (not np.array_equal(old.center, new.center) or old.scene["radius"] != new.scene["radius"]
            or new.scene.get("fragmentPose") != "intact-bind-v1"):
        raise ValueError("Expected matching scenes and an intact fragment build")
    record, origins, rays, ref = capture_samples(dict(new.scene, capture=str(path)), stride, sample_zero=True)
    if shafts is not None:
        shaft_observations(old, new, origins + rays * ref[:, None], *shafts)
    before, _, old_limit = old.surface.reference_hits(origins, rays)
    after, group, new_limit = new.surface.reference_hits(origins, rays)
    filtered, _, _ = new.surface.reference_hits(origins, rays, fence_footprint=fence_pixel(record))
    solid, _, _ = new.surface.trace(origins, rays, "solid")
    counts = dict(valid=len(ref), old_limit=old_limit, new_limit=new_limit)
    for label, tol in (("5cm", .05), ("cell", .09375)):
        a = (before > 0) & (np.abs(before - ref) <= tol)
        b = (after > 0) & (np.abs(after - ref) <= tol)
        counts["old_" + label] = int(a.sum())
        counts["new_" + label] = int(b.sum())
        counts["filtered_" + label] = int(((filtered > 0) & (np.abs(filtered - ref) <= tol)).sum())
        counts["gained_" + label] = int((~a & b).sum())
        counts["lost_" + label] = int((a & ~b).sum())
    counts["premature_solid_fixed"] = int(((solid < ref - .5) & b).sum())
    groups = new.groups
    # Recovered hits are selected by the new mesh. Report gains AND losses,
    # independently of the all-ray counts above.
    labels = np.array([category(g["asset"]) if g["stream"].get("pose") else "" for g in groups])
    for label in ("signal", "light", "hydrant", "fence", "other"):
        hit = (group >= 0) & (labels[group] == label)
        counts[label + "_hits"] = int(hit.sum())
        counts[label + "_gained"] = int((hit & ~a & b).sum())
        counts[label + "_lost"] = int((hit & a & ~b).sum())
    old_heights, new_heights = placements(old), placements(new)
    for label in ("signal", "light"):
        keys = [k for k in new_heights if k[0] == label]
        counts[label + "_placements"] = len(keys)
        for name, values in (("old", old_heights), ("new", new_heights)):
            counts[name + "_" + label + "_over_1m"] = sum(values.get(k, 0) >= 1 for k in keys)
    return counts


def audit(original, repaired, captures, output, stride, shafts=False):
    old, new = Reference(original), Reference(repaired)
    plan = json.loads((captures / "catalog/plan/stations.json").read_bytes())
    train = {r["station_id"]: r["station"] for r in plan["stations"] if r["split"] == "train"}
    total = Counter()
    shaft_data = (defaultdict(Counter), {}) if shafts else None
    with output.open("x", encoding="utf-8", newline="") as stream:
        for i, entry in enumerate(new.index["views"].values()):
            kind, station_id, condition = entry["key"]
            if kind != "static" or condition != "daylight" or station_id not in train:
                raise ValueError("Supply a reference built from daylight training captures only")
            station = train[station_id]
            source = captures / station / condition
            view = new.for_capture(source)
            key = view.entry["scene"]
            if key != entry["scene"] or key not in old.index["scenes"]:
                raise ValueError(f"Reference mismatch at {station}")
            result = compare(Scene(old.root / "scenes" / key), view.scene, source, stride, shaft_data)
            if i == 0:
                writer = csv.DictWriter(stream, fieldnames=["station", "stride", *result])
                writer.writeheader()
            writer.writerow(dict(station=station, stride=stride, **result))
            stream.flush()
            total.update(result)
            print(station, result["gained_cell"], result["lost_cell"], flush=True)
    if shafts:
        total.update(shaft_counts(*shaft_data))
    print(json.dumps(total, sort_keys=True))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("original", "repaired", "captures", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--stride", type=int, default=4)
    parser.add_argument("--shafts", action="store_true", help="Check cells measured by multiple training cameras")
    audit(**vars(parser.parse_args()))
