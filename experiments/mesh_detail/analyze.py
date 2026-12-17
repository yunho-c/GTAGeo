# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare static High geometry with the metric range samples of a GTAGeo atlas pair."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene
from panorama_projection_toolkit.utils import angles_to_R, get_orientations, rotate_vectors, vectors_from_grid

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
from atlas_media import media_names, read_pair


def read_range(capture, record):
    _, name = media_names(record)
    path = capture / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"][name]:
        raise ValueError("Range checksum mismatch")
    if path.suffix == ".jxl":
        return read_pair(capture, record)[1]
    # The Windows OpenCV wheel on the capture host can lack EXR support.
    import OpenEXR
    with OpenEXR.File(str(path)) as file:
        depth = file.channels()["Y"].pixels
    if (depth.shape != (2048, 4096) or depth.dtype != np.float32 or not np.isfinite(depth).all()
            or depth.min() < 0 or np.count_nonzero(depth) != record["range_positive"]):
        raise ValueError("Invalid metric range panorama")
    return depth


def sample_rays(record, shape, stride, *, sample_offset=None):
    """Reproduce the six-face depth stitch's integer source samples, excluding overlapping seams."""
    h, w = shape
    rows, cols = np.ogrid[:h:stride, :w:stride]
    grid = np.broadcast_arrays(*vectors_from_grid(rows, cols, h, w))
    hits = np.zeros(grid[0].shape, np.uint8)
    directions = np.zeros((*hits.shape, 3), np.float32)
    origins = np.zeros_like(directions)
    if sample_offset is not None:
        correction = np.ones(hits.shape, np.float32)
    for i, angles in enumerate(get_orientations(6)):
        view = record["views"][i]
        camera = view["camera"]
        side, height = camera["resolution"]
        if view["heading"] != "_" + "NSEWUD"[i] or side != height or shape != (2 * side, 4 * side):
            raise ValueError("Unexpected cubemap layout")
        a, b, c = rotate_vectors(angles_to_R(angles), *grid)
        mask = (b > 0) & (b >= abs(a) - 1e-6) & (b >= abs(c) - 1e-6)
        hits[mask] += 1
        def pixel(axis):
            return np.clip((axis[mask] / b[mask] + 1) * 0.5 * (side - 1), 0, side - 1).astype(np.int32)

        pixels = np.stack((pixel(a), pixel(c), np.ones(mask.sum())), axis=1)
        pose = np.asarray(camera["camera_to_world"])
        if (pose.shape != (4, 4) or not np.isfinite(pose).all()
                or np.linalg.norm(pose[:3, 3] - record["ground_center"]) > .02):
            raise ValueError("The six depth cameras must share the recorded centre")
        basis = pose[:3, :3] @ np.linalg.inv(camera["K"])
        rays = pixels @ basis.T
        if sample_offset is not None:
            # The atlas converted axial depth to range using the pixel centre.
            # Restore axial depth and evaluate the same sample on its subpixel ray.
            center_length = np.linalg.norm(rays, axis=1)
            rays += basis[:, :2] @ sample_offset
            correction[mask] = np.linalg.norm(rays, axis=1) / center_length
        directions[mask] = rays / np.linalg.norm(rays, axis=1, keepdims=True)
        origins[mask] = pose[:3, 3] - record["ground_center"]
    if sample_offset is not None:
        return origins, directions, hits == 1, correction
    return origins, directions, hits == 1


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


def read_geometry(folder, scene, *, visible=False):
    vertices = np.fromfile(folder / "vertices.f32", "<f4").reshape(-1, 8)
    faces = np.fromfile(folder / "faces.i32", "<i4").reshape(-1, 3)
    groups = scene["groups"]
    ids = np.repeat(np.arange(len(groups)), [g["triangles"] for g in groups])
    if (not len(faces) or len(ids) != len(faces) or faces.min() < 0 or faces.max() >= len(vertices)
            or not np.isfinite(vertices[:, :3]).all()):
        raise ValueError("Invalid indexed mesh")
    # Retain whole triangles whose bounding boxes can intersect the local sphere.
    # Alpha-tested materials are treated as solid. Blended surfaces and decals are omitted.
    materials = [g["material"] for g in groups]
    keep = np.array([m["bucket"] in (0, 3) and "shadow_proxy" not in m["name"]
                     and m["name"] != "cable.sps" for m in materials])[ids]
    if visible:
        keep &= np.array([bool(g["renderMask"] & 1) for g in groups])[ids]
    corners = vertices[faces, :3]
    nearest = np.clip(0., corners.min(axis=1), corners.max(axis=1))
    keep &= np.linalg.norm(nearest, axis=1) <= scene["radius"]
    return vertices, faces[keep], ids[keep]


def write_ply(path, vertices, faces, groups):
    """Indexed mesh in camera-centred world axes. Face group refers to scene.json."""
    used, remap = np.unique(faces.ravel(), return_inverse=True)
    header = f"""ply
format binary_little_endian 1.0
element vertex {len(used)}
property float x
property float y
property float z
element face {len(faces)}
property list uchar int vertex_indices
property int group_id
end_header
"""
    data = np.empty(len(faces), dtype=[("n", "u1"), ("xyz", "<i4", 3), ("group", "<i4")])
    data["n"], data["xyz"], data["group"] = 3, remap.reshape(-1, 3), groups
    with path.open("wb") as out:
        out.write(header.encode("ascii"))
        vertices[used, :3].astype("<f4").tofile(out)
        data.tofile(out)


def errors(predicted, reference):
    delta = np.abs(predicted - reference)
    if not len(delta):
        return {"rays": 0}
    return dict(rays=len(delta), median_mm=float(1000 * np.median(delta)),
                p90_mm=float(1000 * np.percentile(delta, 90)),
                within_5cm=int((delta <= .05).sum()), within_20cm=int((delta <= .2).sum()))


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


def height_at(texture, uv):
    """Linear, repeating, top-left texture coordinates with samples at texel centres."""
    h, w = texture.shape
    x, y = (uv * [w, h] - .5).T
    i, j = np.floor(x).astype(int), np.floor(y).astype(int)
    dx, dy = x - i, y - j

    def row(k):
        return (1 - dx) * texture[k % h, i % w] + dx * texture[k % h, (i + 1) % w]

    return ((1 - dy) * row(j) + dy * row(j + 1)) / 255.


def trace_panel(vertices, faces, texture, *, supersample=1):
    """Trace tiled alpha at mip 0, clip to a planar UV footprint and triangulate its holes."""
    import cv2
    import shapely as sh

    h, w = texture.shape
    corners = vertices[faces]
    uv = corners[:, :, 6:8].astype(float) * [w, h]
    origin = np.floor(uv.min(axis=(0, 1))) - 1
    uv -= origin
    width, height = np.ceil(uv.max(axis=(0, 1))).astype(int) + 2
    if width * height > 5_000_000 or max(width, height) > 16000:
        raise ValueError("Mask footprint too large for panel tracing")
    a = np.column_stack((uv.reshape(-1, 2), np.ones(faces.size)))
    xyz = corners[:, :, :3].reshape(-1, 3)
    transform, _, rank, _ = np.linalg.lstsq(a, xyz, rcond=None)
    if rank < 3 or np.max(np.linalg.norm(a @ transform - xyz, axis=1)) > .002:
        raise ValueError("Panel requires a single affine UV-to-position mapping within 2 mm")
    # Pixel centres live at half-integers in the UV footprint.
    y, x = np.ogrid[:height, :width]
    mask = texture[(y + int(origin[1])) % h, (x + int(origin[0])) % w]
    if supersample not in (1, 2, 4, 8) or width * height * supersample**2 > 110_000_000:
        raise ValueError("Choose a smaller contour grid")
    if supersample > 1:
        mask = cv2.resize(mask, (width * supersample, height * supersample), interpolation=cv2.INTER_LINEAR)
    contours, tree = cv2.findContours((mask >= 128).astype(np.uint8), cv2.RETR_CCOMP,
                                      cv2.CHAIN_APPROX_SIMPLE)
    if tree is None:
        raise ValueError("No opaque pixels in panel")
    tolerance = max(.65, .18 * supersample)
    rings = [(cv2.approxPolyDP(c, tolerance, True).reshape(-1, 2) + .5) / supersample for c in contours]
    shapes = []
    for i, (_, _, child, parent) in enumerate(tree[0]):
        if parent >= 0 or len(rings[i]) < 3:
            continue
        holes = []
        while child >= 0:
            if len(rings[child]) >= 3:
                holes.append(rings[child])
            child = tree[0, child, 0]
        shapes.append(sh.Polygon(rings[i], holes).buffer(0))
    footprint = sh.union_all(sh.polygons(uv))
    clipped = sh.intersection(footprint, sh.union_all(shapes))
    triangles = sh.get_parts(sh.constrained_delaunay_triangles(clipped))
    if not len(triangles):
        raise ValueError("No traceable mask contours intersect panel")
    xy = sh.get_coordinates(triangles).reshape(-1, 4, 2)[:, :3]
    points, indices = np.unique(xy.reshape(-1, 2), axis=0, return_inverse=True)
    out = np.zeros((len(points), 8), np.float32)
    out[:, :3] = points @ transform[:2] + transform[2]
    out[:, 6:8] = (points + origin) / [w, h]

    def winding(p):
        u, v = p[:, 1] - p[:, 0], p[:, 2] - p[:, 0]
        return np.sign(u[:, 0] * v[:, 1] - u[:, 1] * v[:, 0])

    indices = indices.reshape(-1, 3)
    flip = winding(xy) < 0
    indices[flip] = indices[flip, ::-1]
    # Preserve front and back winding on a two-sided gate.
    sides = np.unique(winding(uv))
    return out, np.vstack([indices if side > 0 else indices[:, ::-1] for side in sides if side])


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


def capture_samples(scene, stride, sample_zero=False):
    capture = Path(scene["capture"])
    record = json.loads((capture / "capture.json").read_text(encoding="utf-8-sig"))
    if not np.allclose(record["ground_center"], scene["center"], atol=.0005, rtol=0):
        raise ValueError("Mesh and range capture have different centres")
    depth = read_range(capture, record)
    if sample_zero:
        counts = [p.get("samples") for p in record.get("depth_projections", [])]
        if counts != [4] * 6:
            raise ValueError("Calibrated only for these 4x sample-zero captures")
        origins, directions, valid, scale = sample_rays(
            record, depth.shape, stride, sample_offset=(-2/16, -6/16))
    else:
        origins, directions, valid = sample_rays(record, depth.shape, stride)
    reference = depth[::stride, ::stride]
    valid &= (reference > 0) & (reference <= scene["radius"])
    origins, directions, reference = origins[valid], directions[valid], reference[valid]
    if sample_zero:
        reference = reference * scale[valid]
    return record, origins, directions, reference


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
