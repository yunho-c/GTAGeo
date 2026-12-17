# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare static High geometry with the metric range samples of a GTAGeo atlas pair."""
import argparse
from collections import Counter
import json
from pathlib import Path

import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene

if not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from static_geometry.cameras import read_range, sample_rays, capture_samples
from static_geometry.mesh import read_geometry, write_ply, height_at, trace_panel
from static_geometry.raycast import errors


def cast(vertices, faces, origins, rays):
    # Cull for validation only. All six cameras have the same optical centre.
    corners = vertices[faces, :3]
    normal = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0])
    front = np.flatnonzero(np.einsum("ij,ij->i", normal, corners[:, 0]) < 0)
    if not len(front):
        return np.full(len(rays), np.inf), np.full(len(rays), -1)
    scene = EmbreeScene()
    TriangleMesh(scene, np.ascontiguousarray(vertices[:, :3], np.float32),
                 np.ascontiguousarray(faces[front], np.int32))
    result = scene.run(origins, rays, output=1)
    hit = result["primID"]
    return result["tfar"], np.where(hit >= 0, front[hit], -1)


def family(material):
    name = material["name"]
    samplers = material["samplers"]
    if "_dpm" in name:
        return "dpm"
    if "_pxm" in name:
        return "layered_pxm" if name.startswith("terrain_") else "pxm"
    if any(key.startswith("BumpSampler") for key in samplers):
        return "normal"
    return "other"


def subdivide(vertices, faces, levels):
    """Share midpoints on indexed edges, retaining distinct vertices at UV seams."""
    if levels < 0 or levels > 10 or len(faces) * 4**levels > 1_000_000:
        raise ValueError("Choose a smaller trial (at most one million triangles)")
    used, ix = np.unique(faces.ravel(), return_inverse=True)
    vertices, faces = vertices[used], ix.reshape(-1, 3)
    for _ in range(levels):
        edges = np.stack((faces, np.roll(faces, -1, axis=1)), axis=2).reshape(-1, 2)
        unique, indices = np.unique(np.sort(edges, axis=1), axis=0, return_inverse=True)
        ab, bc, ca = (len(vertices) + indices.reshape(-1, 3)).T
        vertices = np.vstack((vertices, vertices[unique].mean(axis=1)))
        a, b, c = faces.T
        faces = np.vstack((np.stack((a, ab, ca), axis=1), np.stack((ab, b, bc), axis=1),
                           np.stack((ca, bc, c), axis=1), np.stack((ab, bc, ca), axis=1)))
    return vertices, faces


def cutouts(folder, groups, vertices, faces, ids, levels, trace=()):
    """Approximate coverage by keeping subtriangles opaque at their UV centroid."""
    active = [i for i in np.unique(ids) if groups[i]["usable"] and groups[i]["material"].get("alpha")]
    if trace:
        if not set(trace).issubset(active):
            raise ValueError("Every traced group needs an alpha texture and usable UVs")
        active = sorted(set(trace))
    if not active:
        raise ValueError("No resolved cutout masks for this mesh")
    masked = np.isin(ids, active)
    if not trace and (levels < 0 or levels > 10 or masked.sum() * 4**levels > 5_000_000):
        raise ValueError("Choose fewer cutout subdivisions (at most five million candidate faces)")
    parts, indices, labels = [vertices], [faces[~masked]], [ids[~masked]]
    offset = len(vertices)
    for i in active:
        channel = groups[i]["material"]["alpha"]
        mask = np.fromfile(folder / channel["path"], np.uint8).reshape(channel["height"], channel["width"])
        if trace:
            dense, triangles = trace_panel(vertices, faces[ids == i], mask)
        else:
            dense, triangles = subdivide(vertices, faces[ids == i], levels)
            opaque = height_at(mask, dense[triangles, 6:8].mean(axis=1)) >= .5
            triangles = triangles[opaque]
        parts.append(dense)
        indices.append(triangles + offset)
        labels.append(np.full(len(triangles), i))
        offset += len(dense)
    return np.vstack(parts), np.vstack(indices), np.concatenate(labels), masked


def trial(folder, scene, vertices, faces, ids, index, levels, origins, rays, reference, base):
    """Test only rays that hit this group first in the original scene, without fitting to depth."""
    group = scene["groups"][index]
    material = group["material"]
    info = material["height"]
    if not info or not group["usable"] or family(material) not in ("dpm", "pxm"):
        raise ValueError("Trial requires resolved single-layer height, UV0 and normals")
    if not len(base):
        raise ValueError("Selected group is not visible in this sample")
    selected = faces[ids == index]
    dense, triangles = subdivide(vertices, selected, levels)
    texture = np.fromfile(folder / info["path"], np.uint8).reshape(info["height"], info["width"])
    params = material["parameters"]
    # Both are hypotheses. PXM's bias is not assumed to be a metric offset.
    midpoint = -params["heightBias"] if family(material) == "dpm" else .5
    displacement = params["heightScale"] * (height_at(texture, dense[:, 6:8]) - midpoint)
    normals = dense[:, 3:6]
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    if not np.isfinite(length).all() or (length < 1e-6).any() or not np.isfinite(displacement).all():
        raise ValueError("Invalid interpolated normals or UVs")
    unit = normals / length
    # Is detail helping, or is an overall shift of the surface enough?
    p = dense[triangles, :3]
    weights = np.linalg.norm(np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]), axis=1)
    offset = np.average(displacement[triangles].mean(axis=1), weights=weights)
    tag = f"trial-{index}-L{levels}"
    write_ply(folder / f"{tag}-base.ply", vertices, selected, index)
    result = dict(group=index, asset=group["asset"], shader=material["name"],
                  texture=material["samplers"]["heightSampler"], midpoint=midpoint,
                  assumed_scale_m=params["heightScale"], levels=levels, mean_offset_mm=float(offset * 1000),
                  base_triangles=len(selected), trial_triangles=len(triangles),
                  displacement_mm=[float(d * 1000) for d in (displacement.min(), displacement.max())],
                  base=errors(base, reference))
    predictions = {"base": base}
    shared = np.ones(len(base), dtype=bool)
    for name, distance in (("control", 0), ("relief", displacement[:, None]),
                           ("flat_offset", offset), ("inverted", -displacement[:, None])):
        xyz = (dense[:, :3] + distance * unit).astype(np.float32)
        if name == "relief":
            write_ply(folder / f"{tag}-relief.ply", xyz, triangles, index)
        predicted, hit = cast(xyz, triangles, origins, rays)
        common = (hit >= 0) & (predicted <= scene["radius"])
        predictions[name] = predicted
        shared &= common
        result[name] = dict(misses=int((~common).sum()), base_on_common=errors(base[common], reference[common]),
                            trial_on_common=errors(predicted[common], reference[common]))
    result["all_common"] = {k: errors(v[shared], reference[shared]) for k, v in predictions.items()}
    return result


def analyze(folder, stride, export, trials=(), levels=3, alpha=False, trace=(), sample_zero=False):
    scene = json.loads((folder / "scene.json").read_text())
    record, origins, directions, reference = capture_samples(scene, stride, sample_zero)
    vertices, faces, ids = read_geometry(folder, scene)
    if not len(faces) or not len(reference):
        raise ValueError("No local mesh or range samples")
    if export:
        write_ply(folder / "high.ply", vertices, faces, ids)
    ranges, hit = cast(vertices, faces, origins, directions)
    paired = (hit >= 0) & (ranges <= scene["radius"])
    group = ids[hit[paired]]
    groups = scene["groups"]
    kinds = np.array([family(g["material"]) for g in groups])
    matched = np.abs(ranges[paired] - reference[paired]) <= .05
    stats = dict(station=record["station_id"], stride=stride, sample_zero=sample_zero, radius_m=scene["radius"],
                 counts=scene["counts"], triangles=len(faces), valid_rays=len(reference),
                 paired=errors(ranges[paired], reference[paired]),
                 hit_by_family=dict(Counter(kinds[group])),
                 within_5cm_by_family=dict(Counter(kinds[group[matched]])))
    counts = np.bincount(group, minlength=len(groups))
    close = np.bincount(group[matched], minlength=len(groups))
    stats["single_layer"] = [
        dict(group=int(i), asset=groups[i]["asset"], family=kinds[i], hits=int(counts[i]),
             within_5cm=int(close[i]), ready=bool(groups[i]["usable"] and groups[i]["material"]["height"]))
        for i in np.argsort(-counts) if kinds[i] in ("pxm", "dpm") and groups[i]["material"]["bucket"] == 0
    ]
    stats["visible_masks"] = [
        dict(group=int(i), asset=groups[i]["asset"], shader=groups[i]["material"]["name"],
             hits=int(counts[i]), within_5cm=int(close[i]))
        for i in np.argsort(-counts)
        if counts[i] and groups[i]["usable"] and groups[i]["material"].get("alpha")
    ]
    if alpha or trace:
        v, f, labels, masked = cutouts(folder, groups, vertices, faces, ids, levels, trace)
        changed, intersect = cast(v, f, origins, directions)
        visible = (intersect >= 0) & (changed <= scene["radius"])
        affected = paired & masked[hit]
        common = affected & visible
        comparison = dict(stride=stride, sample_zero=sample_zero, levels=None if trace else levels,
                          trace=trace, threshold=.5, triangles=len(f),
                          input_masked_faces=int(masked.sum()), valid_rays=len(reference),
                          base=stats["paired"], cutout=errors(changed[visible], reference[visible]),
                          base_mask_hits=int(affected.sum()), new_misses=int((affected & ~visible).sum()),
                          base_on_common=errors(ranges[common], reference[common]),
                          cutout_on_common=errors(changed[common], reference[common]))
        tag = "traced-" + "-".join(map(str, trace)) if trace else f"cutout-L{levels}"
        if export:
            write_ply(folder / f"{tag}.ply", v, f, labels)
        (folder / f"{tag}.json").write_text(json.dumps(comparison, indent=2) + "\n")
        print(folder, tag, comparison["base_on_common"], comparison["cutout_on_common"], flush=True)
    for index in trials:
        if not 0 <= index < len(groups):
            raise ValueError(f"Group {index} is outside this scene")
        chosen = paired.copy()
        chosen[paired] = group == index
        result = trial(folder, scene, vertices, faces, ids, index, levels, origins[chosen],
                       directions[chosen], reference[chosen], ranges[chosen])
        result["stride"] = stride
        result["sample_zero"] = sample_zero
        path = folder / f"trial-{index}-L{levels}.json"
        path.write_text(json.dumps(result, indent=2) + "\n")
        print(path, result["relief"], flush=True)
    (folder / "audit.json").write_text(json.dumps(stats, indent=2) + "\n")
    print(folder, stats["triangles"], stats["valid_rays"], stats["paired"], flush=True)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--stride", type=int, default=4)
    parser.add_argument("--sample-zero", action="store_true", help="Use calibrated 4x MSAA sample-zero rays")
    parser.add_argument("--export", action="store_true", help="Write the local High mesh as a PLY")
    parser.add_argument("--trial", type=int, action="append", default=[], help="Group index from audit.json")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--cutouts", action="store_true", help="Evaluate diffuse alpha masks as geometry")
    modes.add_argument("--trace", type=int, nargs="+", default=[], help="Trace planar alpha groups by index")
    parser.add_argument("--levels", type=int, default=3, help="Midpoint subdivisions for the selected group")
    args = parser.parse_args()
    if args.stride < 1:
        parser.error("stride must be positive")
    if (args.trial or args.trace) and (len(args.folders) != 1 or min(args.trial + args.trace) < 0):
        parser.error("Select one station folder and nonnegative trial group IDs")
    for directory in args.folders:
        analyze(directory, args.stride, args.export, args.trial, args.levels, args.cutouts, args.trace,
                args.sample_zero)
