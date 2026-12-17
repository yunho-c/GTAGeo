# SPDX-License-Identifier: GPL-3.0-or-later
"""Conservative surface targets. Masked visibility is still handled by Surface."""
from typing import NamedTuple

import numpy as np

from .mesh import read_geometry


class Mesh(NamedTuple):
    vertices: np.ndarray
    faces: np.ndarray
    groups: np.ndarray


def masked(group):
    material = group["material"]
    return bool(material.get("alpha") or material["bucket"] == 3)


def _mask_bounds(uv, summed, shape):
    """Bound every bilinear sample in a triangle by its wrapped texel neighbourhood."""
    size = np.array(shape[::-1])
    texels = uv.astype(float) * size - .5
    low = np.floor(texels.min(axis=1)).astype(np.int64)
    high = np.floor(texels.max(axis=1)).astype(np.int64) + 2
    span = np.minimum(high - low, size)
    x, y = (low % size).T
    w, h = span.T
    count = summed[y+h, x+w] - summed[y+h, x] - summed[y, x+w] + summed[y, x]
    return count == 0, count == w*h


def fence_pieces(triangles, alpha, resolution, budget=65536):
    """Classify fence triangles at the requested scale, using the 0.5 cutout threshold.

    Each corner contains XYZ and UV0. Drop a piece only if its entire footprint is
    transparent. Unresolved edges and subcell wire go to the ignore mesh.
    """
    if not np.isfinite(resolution) or resolution <= 0 or budget < 1:
        raise ValueError("Expected positive resolution and subdivision budget")
    if (not np.isfinite(triangles).all() or np.abs(triangles[:, :, 3:]).max() > 1e8
            or alpha.size > 2048**2 or alpha.size == 0):
        return triangles[:0], triangles
    summed = np.pad(np.tile(alpha >= 128, (2, 2)), ((1, 0), (1, 0))).astype(np.int32)
    summed.cumsum(axis=0, out=summed)
    summed.cumsum(axis=1, out=summed)
    solid, unknown = [triangles[:0]], [triangles[:0]]
    active = triangles
    remaining = budget - len(active)
    removed = False
    while len(active):
        clear, opaque = _mask_bounds(active[:, :, 3:], summed, alpha.shape)
        removed |= bool(clear.any())
        solid.append(active[opaque])
        mixed = active[~(clear | opaque)]
        if not len(mixed):
            break
        xyz = mixed[:, :, :3]
        lengths = np.sum((xyz - np.roll(xyz, -1, axis=1))**2, axis=2)
        split = lengths.max(axis=1) > resolution**2
        if not split.any() or split.sum() > remaining:
            unknown.append(mixed)
            break
        remaining -= int(split.sum())
        unknown.append(mixed[~split])
        longest = lengths[split].argmax(axis=1)
        order = (longest[:, None] + np.arange(3)) % 3
        a, b, c = np.take_along_axis(mixed[split], order[:, :, None], axis=1).transpose(1, 0, 2)
        mid = (a+b) * .5
        active = np.concatenate((np.stack((a, mid, c), axis=1), np.stack((mid, b, c), axis=1)))
    # Avoid expanding a fine lattice into thousands of equally uncertain pieces.
    if not removed and not any(len(x) for x in solid):
        return triangles[:0], triangles
    return np.concatenate(solid), np.concatenate(unknown)


def surfaces(scene, resolution):
    """Return (solid, ignore) in local GTA metres, retaining the original group IDs."""
    if not np.isfinite(resolution) or resolution <= 0:
        raise ValueError("Expected a positive resolution in metres")
    v, f, ids = read_geometry(scene.folder, scene.scene, visible=True)
    uncertain = np.array([masked(g) for g in scene.groups])[ids]
    refined = np.zeros(len(f), bool)
    pieces = ([], [])
    for i, first, count in zip(*np.unique(ids, return_index=True, return_counts=True)):
        group = scene.groups[i]
        material = group["material"]
        mask = material.get("alpha")
        if not (mask and group["usable"] and material["name"].startswith("cutout_fence")):
            continue
        region = slice(first, first+count)
        corners = v[f[region]][:, :, [0, 1, 2, 6, 7]]
        texture = np.fromfile(scene.folder / mask["path"], "u1").reshape(mask["height"], mask["width"])
        opaque, ambiguous = fence_pieces(corners, texture, resolution)
        if ambiguous is corners:
            continue
        refined[region] = True
        for dest, triangles in zip(pieces, (opaque, ambiguous)):
            if len(triangles):
                dest.append((i, triangles[:, :, :3]))

    def compact(keep, extras):
        used, local = np.unique(f[keep], return_inverse=True)
        points, indices, labels = [v[used, :3]], [local.reshape(-1, 3)], [ids[keep]]
        start = len(used)
        for key, triangles in extras:
            xyz, index = np.unique(triangles.reshape(-1, 3), axis=0, return_inverse=True)
            points.append(xyz)
            indices.append(index.reshape(-1, 3) + start)
            labels.append(np.full(len(triangles), key))
            start += len(xyz)
        return Mesh(np.vstack(points), np.vstack(indices), np.concatenate(labels))

    return compact(~uncertain & ~refined, pieces[0]), compact(uncertain & ~refined, pieces[1])


def rasterize(mesh, origin, cell_m, side=64):
    """Conservative triangle-box intersections, indexed [x, y, z] from the lower corner."""
    origin = np.asarray(origin, dtype=float)
    if (origin.shape != (3,) or not np.isfinite(origin).all() or not 0 < cell_m < np.inf
            or not isinstance(side, int) or not 1 <= side <= 256):
        raise ValueError("Expected a finite grid origin, positive cell width and side in 1..256")
    result = np.zeros((side, side, side), bool)
    triangles = ((mesh.vertices - origin) / cell_m)[mesh.faces]
    # The box axes are handled by the candidate bounds. Include contacts on either side.
    lo = np.maximum(np.ceil(triangles.min(axis=1) - 1), 0)
    hi = np.minimum(np.floor(triangles.max(axis=1)), side-1)
    keep = (hi >= lo).all(axis=1)
    triangles = triangles[keep]
    lo, hi = lo[keep].astype(int), hi[keep].astype(int)
    size = hi - lo + 1
    ends = size.prod(axis=1).cumsum()
    axes = np.eye(3)
    for start in range(0, int(ends[-1]) if len(ends) else 0, 65536):
        flat = np.arange(start, min(start+65536, ends[-1]))
        face = np.searchsorted(ends, flat, side="right")
        index = ends[face] - flat - 1
        nx, ny, _ = size[face].T
        cells = lo[face] + np.column_stack((index % nx, (index // nx) % ny, index // (nx*ny)))
        tri = triangles[face] - (cells[:, None, :] + .5)
        edges = np.roll(tri, -1, axis=1) - tri
        overlap = np.ones(len(flat), bool)

        def intersect(axis):
            projection = np.einsum("ijk,ik->ij", tri, axis)
            radius = .5 * np.abs(axis).sum(axis=1) + 1e-10
            return (projection.min(axis=1) <= radius) & (projection.max(axis=1) >= -radius)

        overlap &= intersect(np.cross(edges[:, 0], edges[:, 1]))
        for edge in edges.transpose(1, 0, 2):
            for axis in axes:
                overlap &= intersect(np.cross(edge, axis))
        result[tuple(cells[overlap].T)] = True
    return result
