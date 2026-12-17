# SPDX-License-Identifier: GPL-3.0-or-later
"""Pinned, screened Poisson relief on a real planar source patch, kept separate from High."""
import argparse
import json
from pathlib import Path

import numpy as np
from scipy.fft import dstn, idstn

if __package__:
    from . import analyze, gbuffer
    from .normal_audit import tangents, rgba, rg
    from .streams import Survey, angle, normalize
    from .validate import Surface
else:
    import analyze
    import gbuffer
    from normal_audit import tangents, rgba, rg
    from streams import Survey, angle, normalize
    from validate import Surface


def integrate(dx, dy, screen):
    """Minimize squared edge residuals + screen * sum(z²) with zero Dirichlet borders."""
    h, w = dx.shape[0], dy.shape[1]
    if dx.shape != (h, w-1) or dy.shape != (h-1, w) or min(h, w) < 3 or screen < 0:
        raise ValueError("Expected horizontal and vertical edge increments on a regular grid")
    rhs = np.zeros((h, w), float)
    rhs[:, 1:] += dx
    rhs[:, :-1] -= dx
    rhs[1:] += dy
    rhs[:-1] -= dy
    kx = np.pi * np.arange(1, w-1) / (w-1)
    ky = np.pi * np.arange(1, h-1) / (h-1)
    eigen = 4 + screen - 2 * np.cos(kx) - 2 * np.cos(ky[:, None])
    result = np.zeros_like(rhs)
    coeff = dstn(rhs[1:-1, 1:-1], type=1, norm="ortho")
    result[1:-1, 1:-1] = idstn(coeff / eigen, type=1, norm="ortho")
    return result


def square(triangle, tangent, size):
    """Inscribe a seam-free square in one triangle. Distances are in metres."""
    p = triangle.astype(float)
    edges = np.roll(p, -1, axis=0) - p
    normal = np.cross(edges[0], edges[1])
    lengths = np.roll(np.linalg.norm(edges, axis=1), -1)
    radius = np.linalg.norm(normal) / lengths.sum()
    if radius < .01 or size < 3 or size > 1025:
        raise ValueError("Choose a larger surface and a grid of 3 to 1025 points")
    center = np.average(p, weights=lengths, axis=0)
    n = normalize(normal)
    x = normalize(tangent - n * np.dot(n, tangent))
    y = np.cross(n, x)
    coord = np.linspace(-.68 * radius, .68 * radius, size)
    grid = center + x * coord[None, :, None] + y * coord[:, None, None]
    basis = np.column_stack((p[1]-p[0], p[2]-p[0]))
    b = (grid.reshape(-1, 3) - p[0]) @ np.linalg.pinv(basis).T
    weights = np.column_stack((1-b.sum(axis=1), b))
    if weights.min() < -1e-8:
        raise ValueError("Patch crossed the source triangle")
    i = np.arange(size * size).reshape(size, size)[:-1, :-1].ravel()
    f = np.vstack([np.column_stack((i, i+1, i+size+1)), np.column_stack((i, i+size+1, i+size))])
    return grid.reshape(-1, 3), f, weights, (x, y, n), coord[1] - coord[0]


def audit(folder, index, size=257, rank=1):
    s = Survey(folder)
    group = s.groups[index]
    stream, m = group["stream"], group["material"]
    capture = Path(s.scene["capture"])
    meta = json.loads((capture / "capture.json").read_text())
    frame = np.load(capture / "frame.npz")
    view, proj, depth = frame["view"], frame["proj"], frame["depth"]
    target = frame["normals"].reshape(-1, 3)
    offset = {2: (.25, .25), 4: (-.125, -.375)}[meta["msaa"]]
    xyz = gbuffer.samples(view, proj, depth, offset).reshape(-1, 3)
    measured = np.linalg.norm(xyz, axis=1)
    rays = normalize(xyz).astype(np.float32)
    mesh = Surface(s, visible=True)
    predicted, hits, _ = mesh.first(np.zeros_like(rays), rays)
    mask = (hits >= 0) & (mesh.ids[hits] == index)
    if not mask.any():
        raise ValueError("Group not visible")
    # Pick by image area alone. Neither normals nor depth residuals select the face.
    counts = np.bincount(hits[mask])
    if not 1 <= rank <= np.count_nonzero(counts):
        raise ValueError("Face rank must be within the visible set")
    face = np.argsort(-counts)[rank-1]
    tri = mesh.faces[face]
    v = s.vertices[tri].astype(float)
    attrs = {k: a[tri-stream["firstVertex"]] for k, a in s.attributes(index).items()}
    tangent = tangents(attrs, stream, v[:, 3:6])
    grid, f, weights, (x, y, n), pitch = square(v[:, :3], tangent[:, :3].mean(axis=0), size)
    uv = weights @ v[:, 6:8]
    normal = normalize(weights @ v[:, 3:6])
    t = normalize(weights @ tangent[:, :3])
    bitan = np.cross(normal, t) * np.sign(weights @ tangent[:, 3:])
    xy = rg(rgba(s.texture(m["maps"]["BumpSampler"])), uv) * m["parameters"].get("bumpiness", 1)
    # Integrate only the variation of the normal map relative to the source frame.
    slope_x = -(xy[:, 0] * (t @ x) + xy[:, 1] * (bitan @ x)).reshape(size, size)
    slope_y = -(xy[:, 0] * (t @ y) + xy[:, 1] * (bitan @ y)).reshape(size, size)
    dx = pitch * .5 * (slope_x[:, :-1] + slope_x[:, 1:])
    dy = pitch * .5 * (slope_y[:-1] + slope_y[1:])
    shade_rays = normalize(gbuffer.samples(view, proj, depth).reshape(-1, 3)).astype(np.float32)
    _, shade_hits, _ = mesh.first(np.zeros_like(rays), shade_rays)
    region = (hits == face) & (shade_hits == face) & (np.abs(np.linalg.norm(target, axis=1)-1) < .02)
    depth_rays, shade_rays = rays[region], shade_rays[region]
    origins = np.zeros_like(depth_rays)
    target, measured = target[region], measured[region]
    result = dict(group=index, rank=rank, asset=group["asset"], texture=m["samplers"]["BumpSampler"],
                  size=size, pitch_mm=float(1000*pitch), faces=len(f), tests={})
    trials = {}
    common = np.ones(len(measured), bool)
    for name, strength in (("flat", None), ("weak", 1e-5), ("medium", 1e-3), ("strong", .1)):
        z = np.zeros((size, size)) if strength is None else integrate(dx, dy, strength)
        clipped = np.clip(z, -.008, .008)
        points = (grid + clipped.reshape(-1, 1) * n).astype(np.float32)
        a, b, c = points[f].transpose(1, 0, 2)
        fn = normalize(np.cross(b-a, c-a))
        dist, hit = analyze.cast(points, f, origins, depth_rays)
        _, sh = analyze.cast(points, f, origins, shade_rays)
        valid = (hit >= 0) & (sh >= 0)
        common &= valid
        trials[name] = (np.abs(measured - dist), angle(fn[sh], target))
        result["tests"][name] = dict(screen=strength, clipped=int((clipped != z).sum()),
                peak_mm=float(abs(clipped).max()*1000), border_mm=float(abs(clipped[[0, -1], :]).max()*1000),
                flipped=int(((fn @ n) <= 0).sum()), supported=int(valid.sum()))
        analyze.write_ply(folder / f"patch-{index}-{rank}-{name}.ply", points, f, index)
    if not common.any():
        raise ValueError("No shared support")
    result["common"] = int(common.sum())
    # Report occlusion separately, never optimize or rank by this subset.
    aligned = common & (np.abs(predicted[region]-measured) < .005)
    result["source_within_5mm"] = int(aligned.sum())
    for name, (error, deviation) in trials.items():
        result["tests"][name].update(median_mm=float(np.median(error[common])*1000),
                                    p90_mm=float(np.percentile(error[common], 90)*1000),
                                    median_deg=float(np.median(deviation[common])),
                                    p90_deg=float(np.percentile(deviation[common], 90)))
        if aligned.any():
            result["tests"][name]["aligned_median_deg"] = float(np.median(deviation[aligned]))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--group", type=int, required=True)
    parser.add_argument("--size", type=int, default=257)
    parser.add_argument("--rank", type=int, default=1)
    args = parser.parse_args()
    results = audit(args.folder, args.group, args.size, args.rank)
    (args.folder / f"patch-{args.group}-{args.rank}.json").write_text(json.dumps(results, indent=2))
    print(results)
