# SPDX-License-Identifier: GPL-3.0-or-later
"""Test normal-map conventions against replayed frames, independently of panorama range."""
import argparse
from collections import defaultdict
from functools import lru_cache
import json
from pathlib import Path
import struct

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

if __package__:
    from . import analyze, gbuffer
    from .validate import Surface, score
    from .streams import Survey, angle, normalize
else:
    import analyze, gbuffer
    from validate import Surface, score
    from streams import Survey, angle, normalize


def tangents(attrs, stream, normals):
    """Transform tangents as directions, keeping UVs in top-left convention."""
    t = attrs["Tangent"].astype(float)
    rotated = Rotation.from_quat(stream["rotation"]).apply(t[:, :3] * stream["scale"])
    rotated -= (rotated * normals).sum(axis=1, keepdims=True) * normals
    # Source W is relative to the opposite V convention.
    return np.column_stack((normalize(rotated), np.where(t[:, 3] < 0, 1., -1.)))


@lru_cache(maxsize=16)
def rgba(path):
    # Legacy DDS A8 stores alpha only. The source color for these swatches is black.
    with path.open("rb") as f:
        header = f.read(128)
        if (header[:4] == b"DDS " and len(header) == 128 and
                struct.unpack_from("<3I", header, 80) == (2, 0, 8)):
            h, w = struct.unpack_from("<2I", header, 12)
            if not 0 < w * h <= 16_777_216:
                raise ValueError("Invalid A8 texture dimensions")
            image = np.zeros((h, w, 4), np.uint8)
            image[:, :, 3] = np.frombuffer(f.read(w*h), np.uint8).reshape(h, w)
            return image
    with Image.open(path) as image:
        return np.asarray(image.convert("RGBA"))


def rg(image, uv):
    return np.column_stack([analyze.height_at(image[:, :, k], uv) * 2 - 1 for k in (0, 1)])


def detail(survey, material, uv):
    scale = material["vectors"]["detailSettings"]
    image = rgba(survey.texture(material["maps"]["DetailSampler"]))
    spec = material["maps"].get("SpecSampler")
    mask = analyze.height_at(rgba(survey.texture(spec))[:, :, 3], uv)[:, None] if spec else 1.
    uv = uv * scale[2:]
    return (rg(image, uv) + rg(image, uv * 3.17)) * mask * scale[1]


def summarize(errors):
    return dict(count=len(errors), median=float(np.median(errors)), p90=float(np.percentile(errors, 90)),
                within_5deg=int((errors < 5).sum()))


def measure(folder):
    s = Survey(folder)
    path = Path(s.scene["capture"])
    meta = json.loads((path / "capture.json").read_text())
    with np.load(path / "frame.npz") as data:
        view, proj, d, n = (data[k] for k in ("view", "proj", "depth", "normals"))
    if not np.allclose(s.scene["center"], view[3, :3], rtol=0, atol=1e-5):
        raise ValueError("Mesh and frame origins differ")
    if meta["alignment"]["world_median_deg"] > 10:
        raise ValueError("Unverified world-space G-buffer layout")
    offset = {2: (.25, .25), 4: (-.125, -.375)}[meta["msaa"]]
    xyz = gbuffer.samples(view, proj, d, offset)
    distance = np.linalg.norm(xyz, axis=2)
    valid = (d > 0) & (distance <= s.scene["radius"])
    xyz, distance, n = xyz[valid], distance[valid], n[valid]
    rays = normalize(xyz).astype(np.float32)
    origins = np.zeros_like(rays)
    exterior = Surface(s, interiors=False)
    outside, _, _ = exterior.first(origins, rays)
    mesh = Surface(s)
    p, hit, _ = mesh.first(origins, rays)
    close = (hit >= 0) & (np.abs(p - distance) <= .005)
    report = dict(camera=meta, depth=score(p, distance, s.scene["radius"]),
                  exterior=score(outside, distance, s.scene["radius"]), materials={})
    visible = Surface(s, visible=True, two_sided=True)
    final, _, overflow = visible.trace(origins, rays, "all", foliage=.25)
    report["preview"] = score(final, distance, s.scene["radius"])
    report["preview"]["layer_limit"] = overflow
    # Single-frequency pixel shading can use a different position from MSAA depth.
    center = normalize(gbuffer.samples(view, proj, d)[valid]).astype(np.float32)
    _, face, weights = mesh.first(origins, center)
    ok = close & (face == hit) & (abs(np.linalg.norm(n, axis=-1) - 1) < .02)
    groups = mesh.ids[face]
    aggregate = defaultdict(lambda: defaultdict(list))
    for i in np.unique(groups[ok]):
        group = s.groups[i]
        m, stream = group["material"], group["stream"]
        bump = m["maps"].get("BumpSampler")
        if not bump or "Tangent" not in stream["layout"] or not group["usable"]:
            continue
        idx = np.flatnonzero(ok & (groups == i))
        tri = mesh.faces[face[idx]]
        w = weights[idx, :, None]
        vertex = (s.vertices[tri] * w).sum(axis=1)
        normal, uv = normalize(vertex[:, 3:6]), vertex[:, 6:8]
        local = tri - stream["firstVertex"]
        src = s.vertices[stream["firstVertex"]:stream["firstVertex"]+stream["count"], 3:6]
        tx = tangents(s.attributes(i), stream, src)
        t = (tx[local] * w).sum(axis=1)
        tangent = normalize(t[:, :3])
        bitangent = np.cross(normal, tangent) * np.sign(t[:, 3:])
        xy = rg(rgba(s.texture(bump)), uv)
        gain = m["parameters"].get("bumpiness", 1)
        target = n[idx]

        def error(slopes):
            return angle(normal + tangent * slopes[:, :1] + bitangent * slopes[:, 1:], target)

        models = {"vertex": angle(normal, target), "mapped": error(gain * xy),
                  "reversed_green": error(gain * xy * [1, -1])}
        if m["maps"].get("DetailSampler") and "detailSettings" in m["vectors"]:
            models["two_detail_scales"] = error(gain * (xy + detail(s, m, uv)))
        report["materials"][int(i)] = dict(asset=group["asset"], shader=m["name"],
                normal=m["samplers"]["BumpSampler"], scores={k: summarize(e) for k, e in models.items()})
        for k, errors in models.items():
            aggregate[m["name"]][k].append(errors)
    report["by_shader"] = {name: {k: summarize(np.concatenate(rows)) for k, rows in models.items()}
                           for name, models in aggregate.items()}
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="+")
    args = parser.parse_args()
    for folder in args.folder:
        results = measure(folder)
        (folder / "normal-audit.json").write_text(json.dumps(results, indent=2))
        print(folder.parent.name, results["depth"])
        for shader, metrics in results["by_shader"].items():
            print(shader, metrics["mapped"]["count"], {k: round(v["median"], 3) for k, v in metrics.items()})
