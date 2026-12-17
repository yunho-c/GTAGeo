# SPDX-License-Identifier: GPL-3.0-or-later
"""Pack source normals, scalar maps and a disposable subdivision for the gallery."""
import hashlib
import json
from pathlib import Path
import struct

import numpy as np

from experiments.mesh_detail.analyze import family, subdivide
from static_geometry.mesh import height_at, read_geometry
from static_geometry.reference import check_file


def inspection_mesh(folder, receipt):
    """Use exactly the same compact vertex order and winding as write_ply."""
    for name in ("scene.json", "vertices.f32", "faces.i32"):
        check_file(folder / name, receipt["files"][name])
    scene = json.loads((folder / "scene.json").read_bytes())
    v, f, ids = read_geometry(folder, scene, visible=True)
    used, inverse = np.unique(f.ravel(), return_inverse=True)
    vertices, faces = v[used], inverse.reshape(-1, 3)
    raw = (folder / "high.ply").read_bytes().split(b"end_header\n", 1)[1]
    offset = len(used) * 12
    records = np.frombuffer(raw, dtype=[("n", "u1"), ("face", "<i4", 3), ("group", "<i4")], offset=offset)
    if (raw[:offset] != vertices[:, :3].tobytes() or not np.all(records["n"] == 3)
            or not np.array_equal(records["face"], faces) or not np.array_equal(records["group"], ids)):
        raise ValueError("PLY and inspection attributes do not share a vertex and face order")
    return scene["groups"], vertices, faces, ids


def focus_face(vertices, faces):
    """Prefer exposed faces away from the base and crown of tall objects."""
    tri = vertices[faces, :3].astype(float)
    centers = tri.mean(axis=1)
    normals = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    areas = np.linalg.norm(normals, axis=1)
    distance = np.linalg.norm(centers, axis=1)
    facing = -(normals * centers).sum(axis=1) / (np.maximum(areas, 1e-12) * np.maximum(.01, distance))
    score = np.sqrt(areas) * (.05 + np.maximum(0, facing)) / (1 + distance)
    z = tri[:, :, 2]
    if np.ptp(z) > 2:
        height = (centers[:, 2] - z.min()) / np.ptp(z)
        score /= 1 + (10 * (height - .3))**2
    return int(score.argmax())


def usable_groups(groups, ids, vertices, faces):
    for key, first, count in zip(*np.unique(ids, return_index=True, return_counts=True)):
        group = groups[key]
        m = group["material"]
        if (group["usable"] and m.get("height") and family(m) in ("dpm", "pxm")
                and "heightScale" in m["parameters"]):
            focus = focus_face(vertices, faces[first:first+count])
            yield group, int(first), int(count), int(first) + focus


def subdivision_levels(positions, faces, budget):
    """Use more samples on large flat panels than on dense foliage."""
    tri = positions[faces]
    sizes = np.linalg.norm(tri - np.roll(tri, 1, axis=1), axis=2)
    level = 0
    while (level < 6 and len(faces) * 4**(level+1) <= budget
           and sizes.mean() / 2**level > .035):
        level += 1
    return level


def split_edges(vertices, faces, split):
    """Share each new midpoint across all incident triangles, preserving winding."""
    edges = np.stack((faces, np.roll(faces, -1, axis=1)), axis=2)
    keys, inverse = np.unique(np.sort(edges[split], axis=1), axis=0, return_inverse=True)
    mid = np.full_like(faces, -1)
    mid[split] = len(vertices) + inverse.ravel()
    count = split.sum(axis=1)
    out = [faces[count == 0]]
    for n in (1, 2, 3):
        use = count == n
        if not use.any():
            continue
        # Rotate cyclically so AB is the lone split (one) or unsplit (two) edge.
        first = (split[use] == (n == 1)).argmax(axis=1)
        order = (first[:, None] + np.arange(3)) % 3
        a, b, c = np.take_along_axis(faces[use], order, axis=1).T
        ab, bc, ca = np.take_along_axis(mid[use], order, axis=1).T
        if n == 1:
            parts = [(a, ab, c), (ab, b, c)]
        elif n == 2:
            parts = [(a, b, ca), (ca, b, bc), (ca, bc, c)]
        else:
            parts = [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
        out.extend(np.column_stack(part) for part in parts)
    return np.vstack((vertices, vertices[keys].mean(axis=1))), np.vstack(out)


def refine(vertices, faces, target, budget):
    """Spend spare triangles near the close-up. Edge tests are symmetric across neighbours."""
    for _ in range(8):
        remaining = budget - len(faces)
        if remaining <= 0:
            break
        start = vertices[faces, :3]
        end = np.roll(start, -1, axis=1)
        length = np.linalg.norm(end - start, axis=2)
        distance = np.linalg.norm((start + end) / 2 - target, axis=2)
        # Aim for 12 mm edges at the target and relax quadratically with distance.
        ratio = length / (.012 + .06 * np.maximum(distance - length / 2, 0)**2)
        split = ratio > 1
        if split.sum() > remaining:
            split = ratio > np.partition(ratio.ravel(), -remaining-1)[-remaining-1]
        if not split.any():
            break
        vertices, faces = split_edges(vertices, faces, split)
    return vertices, faces


def experiment(vertices, faces, material, pixels, budget, target=None):
    """Repeat the earlier trial's hypotheses. Keep the source surface untouched."""
    level = subdivision_levels(vertices[:, :3], faces, budget)
    dense, triangles = subdivide(vertices, faces, level)
    if target is not None:
        dense, triangles = refine(dense, triangles, target, budget + 8_000)
    params = material["parameters"]
    midpoint = -params["heightBias"] if family(material) == "dpm" else .5
    delta = params["heightScale"] * (height_at(pixels, dense[:, 6:8]) - midpoint)
    normals = dense[:, 3:6]
    length = np.linalg.norm(normals, axis=1, keepdims=True)
    valid = np.isfinite(length) & (length > 1e-6)
    unit = np.divide(normals, length, out=np.zeros_like(normals), where=valid)
    delta[~valid[:, 0]] = 0.
    if not np.isfinite(delta).all():
        raise ValueError("Nonfinite displacement")
    return dense[:, :3], unit, delta, triangles


def maps(folder, receipt, vertices, faces, groups):
    """Group ranges index the exact PLY. Preserve the original UVs and texel values."""
    binary = bytearray()
    textures, patches, cached = [], [], {}

    def append(data):
        binary.extend(bytes(-len(binary) % 4))
        start = len(binary)
        binary.extend(data)
        return start

    for group, first, count, focus in groups:
        m = group["material"]
        info = m["height"]
        name = info["path"]
        if Path(name).name != name:
            raise ValueError("Invalid height filename")
        check_file(folder / name, receipt["files"][name])
        image = (folder / name).read_bytes()
        if len(image) != info["width"] * info["height"]:
            raise ValueError("Unexpected height image dimensions")
        key = (info["width"], info["height"], hashlib.sha256(image).digest())
        if key not in cached:
            cached[key] = len(textures)
            textures.append(dict(width=key[0], height=key[1], offset=append(image)))
        indices = np.unique(faces[first:first+count])
        if indices[-1] - indices[0] + 1 != len(indices):
            raise ValueError("Expected compact group vertices")
        uv = vertices[indices, 6:8]
        patches.append(dict(first=first, count=count, focus=focus, start=int(indices[0]), vertices=len(indices),
                            uv=append(uv.astype("<f4").tobytes()), texture=cached[key],
                            asset=group["asset"], sampler=m["samplers"]["heightSampler"]))
    header = json.dumps(dict(textures=textures, patches=patches), separators=(",", ":")).encode()
    header += b" " * (-len(header) % 4)
    return struct.pack("<I", len(header)) + header + binary


def displacements(folder, vertices, faces, groups):
    """Pack independent patches together, sharing midpoints only within a material."""
    xyz, normals, amount, indices = [], [], [], []
    start = 0
    total = sum(n for _, _, n, _ in groups)
    for group, first, count, focus in groups:
        m = group["material"]
        info = m["height"]
        pixels = np.fromfile(folder / info["path"], "u1").reshape(info["height"], info["width"])
        # Split the per-scene budget between equal shares and original triangle count.
        budget = int(160_000 / len(groups) + 240_000 * count / total)
        target = vertices[faces[focus], :3].mean(axis=0)
        p, n, d, triangles = experiment(vertices, faces[first:first+count], m, pixels, budget, target)
        xyz.append(p)
        normals.append(n)
        amount.append(d)
        indices.append(triangles + start)
        start += len(p)
    arrays = [np.concatenate(chunks).astype("<f4").tobytes() for chunks in (xyz, normals, amount)]
    return struct.pack("<I", start) + b"".join(arrays) + np.concatenate(indices).astype("<u4").tobytes()
