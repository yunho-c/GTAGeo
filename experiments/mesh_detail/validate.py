# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate exported surfaces against checksummed atlas captures, with optional texture alpha."""
import argparse
from functools import lru_cache
import json
from pathlib import Path

import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene

if __package__:
    from . import analyze
    from .streams import Survey
else:
    import analyze
    from streams import Survey


class Surface:
    """Camera-centred front-facing triangles. Trace through holes without subdivision."""
    def __init__(self, survey, fragments=True, interiors=True, *, visible=False, two_sided=False):
        self.survey = survey
        self.v, faces, ids = analyze.read_geometry(survey.folder, survey.scene, visible=visible)
        c = self.v[faces, :3]
        normals = np.cross(c[:, 1] - c[:, 0], c[:, 2] - c[:, 0])
        keep = (normals * c[:, 0]).sum(axis=1) < 0
        if two_sided:
            keep |= np.array([g["material"]["name"].startswith("trees_") for g in survey.groups])[ids]
        if not fragments:
            keep &= np.array([not g["asset"].endswith(".yft") for g in survey.groups])[ids]
        if not interiors:
            keep &= np.array([g.get("interior") is None for g in survey.groups])[ids]
        self.faces, self.ids = faces[keep], ids[keep]
        self.scene = EmbreeScene()
        if len(self.faces):
            TriangleMesh(self.scene, np.ascontiguousarray(self.v[:, :3]), np.ascontiguousarray(self.faces))
        self.mask = np.array([1 + int(g["material"]["name"].startswith("trees_"))
                              if g["material"]["alpha"] else 0 for g in survey.groups])

    def first(self, origins, rays):
        if not len(self.faces):
            return np.full(len(rays), np.inf, np.float32), np.full(len(rays), -1), np.zeros((len(rays), 3))
        hit = self.scene.run(np.ascontiguousarray(origins, np.float32),
                             np.ascontiguousarray(rays, np.float32), output=1)
        face = hit["primID"]
        u, v = hit["u"], hit["v"]
        return np.where(face >= 0, hit["tfar"], np.inf), face, np.column_stack((1-u-v, u, v))

    def trace(self, origins, rays, policy="cutout", threshold=0.5, footprint=0., layers=32, foliage=None):
        limit = {"solid": 0, "cutout": 1, "all": 2}[policy]
        count = len(rays)
        depth = np.full(count, np.inf, np.float32)
        hits = np.full(count, -1, np.int32)
        active = np.arange(count)
        start = np.zeros(count, np.float32)
        for _ in range(layers):
            offset = start[active]
            d, face, weights = self.first(origins[active] + offset[:, None] * rays[active], rays[active])
            valid = face >= 0
            current = active[valid]
            if not len(current):
                active = current
                break
            distance, face = d[valid] + offset[valid], face[valid]
            group = self.ids[face]
            masked = (self.mask[group] > 0) & (self.mask[group] <= limit)
            skip = np.zeros(len(group), bool)
            if masked.any():
                weights = weights[valid]
                for i in np.unique(group[masked]):
                    idx = np.flatnonzero(group == i)
                    corners = self.v[self.faces[face[idx]]]
                    uv = (corners[:, :, 6:8] * weights[idx, :, None]).sum(axis=1)
                    m = self.survey.groups[i]["material"]["alpha"]
                    path = self.survey.folder / m["path"]
                    tex = pyramid(path, m["height"], m["width"])
                    if footprint > 0:
                        lod = mip_level(corners, rays[current[idx]], distance[idx], m, footprint)
                        alpha = sample_pyramid(tex, uv, lod)
                    else:
                        alpha = analyze.height_at(tex[0], uv)
                    cutoff = foliage if self.mask[i] == 2 and foliage is not None else threshold
                    skip[idx] = alpha < cutoff
            hits[current[~skip]] = face[~skip]
            depth[current[~skip]] = distance[~skip]
            active = current[skip]
            if not len(active):
                break
            start[active] = distance[skip] + .0001
        return depth, hits, len(active)


@lru_cache(maxsize=64)
def pyramid(path, height, width):
    import cv2
    levels = [np.fromfile(path, "u1").reshape(height, width)]
    while min(width, height) > 1:
        width, height = width // 2, height // 2
        levels.append(cv2.resize(levels[-1], (width, height), interpolation=cv2.INTER_AREA))
    return levels


def mip_level(corners, rays, distance, mask, footprint):
    """Isotropic area approximation in texels per pixel, with foreshortening."""
    edges = corners[:, 1:] - corners[:, :1]
    projected = np.abs((np.cross(edges[:, 0, :3], edges[:, 1, :3]) * rays).sum(axis=1))
    uv = np.abs(edges[:, 0, 6] * edges[:, 1, 7] - edges[:, 0, 7] * edges[:, 1, 6])
    density = np.sqrt(uv * mask["width"] * mask["height"] / np.maximum(projected, 1e-12))
    return np.log2(np.maximum(1., density * footprint * distance))


def sample_pyramid(textures, uv, lod):
    level = np.minimum(lod, len(textures)-1)
    values = np.zeros(len(uv))
    for i, tex in enumerate(textures):
        weight = 1 - np.abs(level - i)
        use = weight > 0
        if use.any():
            values[use] += weight[use] * analyze.height_at(tex, uv[use])
    return values


def atlas_samples(survey, stride, sample_zero=False):
    return analyze.capture_samples(survey.scene, stride, sample_zero)[1:]


def score(depth, reference, radius):
    hit = np.isfinite(depth) & (depth <= radius)
    result = analyze.errors(depth[hit], reference[hit])
    result["valid"] = len(reference)
    result["misses"] = int((~hit).sum())
    return result


def station_folders(root, requested):
    """Resolve every requested station exactly once before writing partial scores."""
    folders = {}
    for path in sorted(root.glob("station-*/*/scene.json")):
        name = path.parents[1].name
        if requested and name not in requested:
            continue
        if name in folders:
            raise ValueError(f"Multiple capture conditions for {name} in {root}")
        folders[name] = path.parent
    missing = set(requested) - folders.keys()
    if missing or not folders:
        raise ValueError(f"No scene data for {sorted(missing) or root}")
    return folders


def evaluate(folder, stride, variants, sample_zero=False, visible=False):
    survey = Survey(folder)
    origins, rays, ref = atlas_samples(survey, stride, sample_zero)
    record = {}
    for fragments in (False, True):
        if not any(v[0] == fragments for v in variants.values()):
            continue
        surface = Surface(survey, fragments, interiors=fragments)
        for name, (include, policy, footprint) in variants.items():
            if include != fragments:
                continue
            depth, face, overflow = surface.trace(origins, rays, policy, footprint=footprint)
            stats = score(depth, ref, survey.scene["radius"])
            stats["layer_limit"] = overflow
            record[name] = stats
    if visible:
        for two_sided in (False, True):
            mesh = Surface(survey, visible=True, two_sided=two_sided)
            for cutoff in ((.5, .25) if two_sided else (.5,)):
                key = ("two_sided" if cutoff == .5 else "preview") if two_sided else "visible"
                depth, _, overflow = mesh.trace(origins, rays, "all", foliage=cutoff)
                record[key] = score(depth, ref, survey.scene["radius"])
                record[key]["layer_limit"] = overflow
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("stations", nargs="*")
    parser.add_argument("--stride", type=int, default=4)
    parser.add_argument("--sample-zero", action="store_true")
    parser.add_argument("--visible", action="store_true", help="Compare render masks and two-sided foliage")
    parser.add_argument("--out", default="validation.json")
    args = parser.parse_args()
    if args.stride < 1:
        parser.error("stride must be positive")
    variants = {"original": (False, "solid", 0), "fragments": (True, "solid", 0),
                "cutout": (True, "cutout", 0), "all": (True, "all", 0),
                "filtered": (True, "all", 1/512)}
    if args.visible:
        variants = {"original": (False, "solid", 0), "all": (True, "all", 0)}
    report = dict(stride=args.stride, sample_zero=args.sample_zero, variants=variants.copy(), stations={})
    if args.visible:
        report["variants"].update(visible="render bit 0", two_sided="also two-sided trees",
                                  preview="also tree alpha >= 0.25")
    for name, folder in station_folders(args.root, args.stations).items():
        scores = evaluate(folder, args.stride, variants, args.sample_zero, args.visible)
        report["stations"][name] = scores
        print(name, *(f"{k} {100 * v['within_5cm']/v['valid']:.2f}" for k, v in scores.items()), flush=True)
        (args.root / args.out).write_text(json.dumps(report, indent=2))
