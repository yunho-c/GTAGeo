# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare explicit wire contours from a fixed world mesh at multiple existing poses."""
import argparse
import json
from pathlib import Path

import numpy as np

if __package__:
    from . import analyze
    from .streams import Survey
    from .validate import atlas_samples, mip_level, pyramid, sample_pyramid, score
else:
    import analyze
    from streams import Survey
    from validate import atlas_samples, mip_level, pyramid, sample_pyramid, score


def panel_surface(s, v, f, i, scale):
    m = s.groups[i]["material"]["alpha"]
    texture = np.fromfile(s.folder / m["path"], "u1").reshape(m["height"], m["width"])
    points, triangles = analyze.trace_panel(v, f, texture, supersample=scale)
    p = points[triangles, :3].astype(float)
    area = np.linalg.norm(np.cross(p[:, 1]-p[:, 0], p[:, 2]-p[:, 0]), axis=1)
    return points, triangles[area > 1e-12]


def trace(s, v, f, ids, panels, scale):
    keep = ~np.isin(ids, panels)
    pieces, faces, labels = [v], [f[keep]], [ids[keep]]
    start = len(v)
    for i in panels:
        points, triangles = panel_surface(s, v, f[ids == i], i, scale)
        pieces.append(points)
        faces.append(triangles + start)
        labels.append(np.full(len(triangles), i))
        start += len(points)
    return np.vstack(pieces), np.vstack(faces), np.concatenate(labels)


def projected_masks(s, meshes, panels, plane, shift, origins, rays, first):
    v, f, ids = meshes["solid"]
    point = origins + rays * plane[:, None] - shift
    result = {k: np.zeros(len(rays), bool) for k in ("texture", "filtered")}
    for i in panels:
        use = ids[first] == i
        if not use.any():
            continue
        corners = v[f[first[use]]]
        tri = v[f[ids == i][0]].astype(float)
        coords = (point[use] - tri[0, :3]) @ np.linalg.pinv(tri[1:, :3] - tri[:1, :3])
        uv = tri[0, 6:] + coords @ (tri[1:, 6:] - tri[:1, 6:])
        mask = s.groups[i]["material"]["alpha"]
        levels = pyramid(s.folder / mask["path"], mask["height"], mask["width"])
        lod = mip_level(corners, rays[use], plane[use], mask, 1/512)
        result["texture"][use] = analyze.height_at(levels[0], uv) >= .5
        result["filtered"][use] = sample_pyramid(levels, uv, lod) >= .5
    return result


def evaluate(s, other, meshes, panels, stride):
    o, r, ref = atlas_samples(other, stride, True)
    shift = (np.asarray(s.scene["center"]) - other.scene["center"]).astype(np.float32)
    out = {}

    def record(mode, d, wire, triangles):
        row = score(d, ref, s.scene["radius"])
        row["triangles"] = triangles
        row["wire_iou"] = float((near & wire).sum() / max(1, (near | (behind & wire)).sum()))
        row["nearer_excluded_iou"] = int((~(near | behind)).sum())
        out[mode] = row

    for mode, (v, f, ids) in meshes.items():
        d, hit = analyze.cast(v[:, :3] + shift, f, o, r)
        wire = (hit >= 0) & (d <= s.scene["radius"]) & np.isin(ids[hit], panels)
        if mode == "solid":
            if not wire.any():
                raise ValueError("No visible panel at " + str(other.folder))
            o, r, ref, d = o[wire], r[wire], ref[wire], d[wire]
            near, behind = abs(ref-d) <= .05, ref-d > .05
            plane = d
            masks = projected_masks(s, meshes, panels, plane, shift, o, r, hit[wire])
            wire = np.ones(len(d), bool)
        record(mode, d, wire, len(f))
        if mode == "open":
            for key, opaque in masks.items():
                record(key, np.where(opaque, plane, d), opaque, len(meshes["solid"][1]))
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("others", type=Path, nargs="*")
    parser.add_argument("--groups", nargs="+", type=int, required=True)
    parser.add_argument("--stride", type=int, default=2)
    args = parser.parse_args()
    s = Survey(args.folder)
    v, f, ids = analyze.read_geometry(args.folder, s.scene, visible=True)
    keep = ~np.isin(ids, args.groups)
    meshes = dict(solid=(v, f, ids), open=(v, f[keep], ids[keep]))
    for scale in (1, 4):
        meshes[f"contour_{scale}"] = trace(s, v, f, ids, args.groups, scale)
    result = {}
    for path in [args.folder, *args.others]:
        metrics = evaluate(s, Survey(path), meshes, args.groups, args.stride)
        result[path.parent.name] = metrics
        print(path.parent.name, {k: (v["triangles"], round(v["within_5cm"]/v["valid"], 4),
                                   round(v["wire_iou"], 4)) for k, v in metrics.items()}, flush=True)
    (args.folder / "gate.json").write_text(json.dumps(dict(groups=args.groups, stride=args.stride,
                                                         results=result), indent=2))
    for key in ("solid", "contour_1", "contour_4"):
        analyze.write_ply(args.folder / (key + ".ply"), *meshes[key])


if __name__ == "__main__":
    main()
