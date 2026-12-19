# SPDX-License-Identifier: GPL-3.0-or-later
"""Camera-centred visibility, surface intersections and depth agreement."""
from functools import lru_cache

import numpy as np
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene

from .grass import GrassMask
from .mesh import GRASS_LAYERS, double_sided, height_at, masked, read_surface

ALPHA_CUTOFF = .5
TREE_CUTOFF = .25
GRASS_MAX_GAP_M = .5
GRASS_MAX_VERTICAL_M = .05


class Surface:
    """Camera-centred front-facing triangles. Trace through holes without subdivision."""
    def __init__(self, survey, fragments=True, interiors=True, *, visible=False, two_sided=False,
                 offset=None):
        self.folder, self.groups, self.radius = survey.folder, survey.groups, survey.scene["radius"]
        self.v, faces, ids = read_surface(survey, visible=visible)
        if offset is not None:
            # Recompute face culling around a supporting camera. Never modify
            # the primary scene or its mapped High stream.
            self.v = np.array(self.v, copy=True)
            self.v[:, :3] = self.v[:, :3] - offset
        c = self.v[faces, :3]
        normals = np.cross(c[:, 1] - c[:, 0], c[:, 2] - c[:, 0])
        keep = (normals * c[:, 0]).sum(axis=1) < 0
        if two_sided:
            keep |= np.array([double_sided(g) for g in survey.groups])[ids]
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
        self.grass = np.array([g["material"]["name"] in GRASS_LAYERS for g in survey.groups])
        self.opaque = np.array([not masked(g) for g in survey.groups])
        self.instances = GrassMask(survey.scene, getattr(survey, "grass_shapes", None))

    def first(self, origins, rays):
        if not len(self.faces):
            return np.full(len(rays), np.inf, np.float32), np.full(len(rays), -1), np.zeros((len(rays), 3))
        hit = self.scene.run(np.ascontiguousarray(origins, np.float32),
                             np.ascontiguousarray(rays, np.float32), output=1)
        face = hit["primID"]
        u, v = hit["u"], hit["v"]
        return np.where(face >= 0, hit["tfar"], np.inf), face, np.column_stack((1-u-v, u, v))

    def trace(self, origins, rays, policy="cutout", threshold=ALPHA_CUTOFF, footprint=0., layers=32, foliage=None,
              *, fence_footprint=0., tree_footprint=0., through_mask=None, skip_grass=False):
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
            skip = self.grass[group] if skip_grass else np.zeros(len(group), bool)
            if masked.any():
                weights = weights[valid]
                for i in np.unique(group[masked]):
                    idx = np.flatnonzero(group == i)
                    corners = self.v[self.faces[face[idx]]]
                    uv = (corners[:, :, 6:8] * weights[idx, :, None]).sum(axis=1)
                    material = self.groups[i]["material"]
                    m = material["alpha"]
                    path = self.folder / m["path"]
                    tex = pyramid(path, m["height"], m["width"])
                    pixel = footprint
                    if self.mask[i] == 2 and tree_footprint > 0:
                        pixel = tree_footprint
                    elif (fence_footprint > 0 and material["name"].startswith("cutout_fence")
                          and material["samplers"].get("DiffuseSampler", "").lower()
                          == "prop_fnc_wiremeshprop_fnc_wiremesh_a"):
                        pixel = fence_footprint
                    if pixel > 0:
                        lod = mip_level(corners, rays[current[idx]], distance[idx], m, pixel)
                        alpha = sample_pyramid(tex, uv, lod)
                    else:
                        alpha = height_at(tex[0], uv)
                    cutoff = foliage if self.mask[i] == 2 and foliage is not None else threshold
                    skip[idx] |= alpha < cutoff
                    if through_mask is not None:
                        # A transparent hole in foliage or a partially covered
                        # texel still makes the background uncertain.
                        uncertain = skip[idx] & ((self.mask[i] == 2) | (alpha > 0))
                        through_mask[current[idx[uncertain]]] = True
            hits[current[~skip]] = face[~skip]
            depth[current[~skip]] = distance[~skip]
            active = current[skip]
            if not len(active):
                break
            start[active] = distance[skip] + .0001
        return depth, hits, len(active)

    def reference_hits(self, origins, rays, *, fence_footprint=0., tree_footprint=0., through_mask=None):
        """Return radial metres, group IDs and overflow count. Zero footprints trace point rays."""
        options = dict(foliage=TREE_CUTOFF, tree_footprint=tree_footprint, fence_footprint=fence_footprint)
        depth, hit, limit = self.trace(origins, rays, "all", through_mask=through_mask, **options)
        valid = (hit >= 0) & (depth > 0) & (depth <= self.radius)
        groups = np.full(len(hit), -1, np.int32)
        groups[valid] = self.ids[hit[valid]]
        depth[~valid] = 0
        # Grass fur is an overlay. Keep the original hit across holes, at
        # silhouettes or when there is no nearby opaque backing in range.
        idx = np.flatnonzero(valid & self.grass[groups])
        if len(idx):
            back, face, _ = self.trace(origins[idx], rays[idx], "all", skip_grass=True, **options)
            j = np.flatnonzero((face >= 0) & (back <= self.radius))
            gap = back[j] - depth[idx[j]]
            support = (self.opaque[self.ids[face[j]]] & (gap > 0) & (gap <= GRASS_MAX_GAP_M)
                       & (np.abs(gap * rays[idx[j], 2]) <= GRASS_MAX_VERTICAL_M))
            j = j[support]
            depth[idx[j]] = back[j]
            groups[idx[j]] = self.ids[face[j]]
            if through_mask is not None:
                through_mask[idx[j]] = True
        return depth, groups, limit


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
            values[use] += weight[use] * height_at(tex, uv[use])
    return values


def errors(predicted, reference):
    delta = np.abs(predicted - reference)
    if not len(delta):
        return dict(rays=0, within_5cm=0, within_20cm=0)
    return dict(rays=len(delta), median_mm=float(1000 * np.median(delta)),
                p90_mm=float(1000 * np.percentile(delta, 90)),
                within_5cm=int((delta <= .05).sum()), within_20cm=int((delta <= .2).sum()))


def score(depth, reference, radius):
    hit = np.isfinite(depth) & (depth > 0) & (depth <= radius)
    result = errors(depth[hit], reference[hit])
    result["valid"] = len(reference)
    result["misses"] = int((~hit).sum())
    return result
