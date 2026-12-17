# SPDX-License-Identifier: GPL-3.0-or-later
"""Reimport a self-contained preview in a fresh bpy process. Compare all oriented corners."""
import argparse
import json
from pathlib import Path

import bpy
import numpy as np


def triangles(objects):
    result = []
    for obj in objects:
        if obj.type != "MESH":
            continue
        mesh = obj.data
        v = np.empty((len(mesh.vertices), 3), np.float32)
        mesh.vertices.foreach_get("co", v.ravel())
        f = np.empty(len(mesh.loops), np.int32)
        mesh.loops.foreach_get("vertex_index", f)
        if len(f) != 3 * len(mesh.polygons):
            raise ValueError("Unexpected non-triangular face")
        transform = np.asarray(obj.matrix_world, np.float32)
        result.append((v @ transform[:3, :3].T + transform[:3, 3])[f].reshape(-1, 9))
    return np.concatenate(result)


def reference(folder):
    v = np.fromfile(folder / "vertices.f32", "<f4").reshape(-1, 8)
    f = np.fromfile(folder / "faces.i32", "<i4").reshape(-1, 3)
    scene = json.loads((folder / "scene.json").read_text())
    result = []
    start = 0
    for g in scene["groups"]:
        end = start + g["triangles"]
        m = g["material"]
        if (g["renderMask"] & 1 and m["bucket"] in (0, 3) and
                "shadow_proxy" not in m["name"] and m["name"] != "cable.sps"):
            p = v[f[start:end], :3]
            nearest = np.clip(0., p.min(axis=1), p.max(axis=1))
            result.append(p[np.linalg.norm(nearest, axis=1) <= scene["radius"]].reshape(-1, 9))
        start = end
    return np.concatenate(result)


def keys(faces):
    a = np.ascontiguousarray(faces, np.float32)
    a[a == 0] = 0  # Treat signed zero identically.
    return np.sort(a.view("V36").ravel())


def wire_reference(folder):
    """Compare with the indexed wire export or the original contour experiment."""
    path = folder / "wire.ply"
    if not path.exists():
        path = folder / "contour_1.ply"
    with path.open("rb") as f:
        for line in f:
            if line.startswith(b"element vertex "):
                count = int(line.split()[-1])
            if line == b"end_header\n":
                break
        points = np.fromfile(f, "<f4", count*3).reshape(-1, 3)
        faces = np.fromfile(f, [("n", "u1"), ("v", "<i4", 3), ("group", "<i4")])
    if not np.all(faces["n"] == 3):
        raise ValueError("Expected gate.py triangular PLY")
    return points[faces["v"]].reshape(-1, 9)


def verify(folder, wire=False, packed=False):
    if packed:
        path = folder / ("wire.blend" if wire else "layered.blend")
        bpy.ops.wm.open_mainfile(filepath=str(path), use_scripts=False)
        if bpy.context.scene.camera is None:
            raise ValueError(f"Missing inspection camera in {path}")
    else:
        path = folder / ("wire.glb" if wire else "high.glb")
        bpy.ops.wm.read_factory_settings(use_empty=True)
        bpy.ops.import_scene.gltf(filepath=str(path), import_pack_images=True,
                                  merge_vertices=False, import_shading="NORMALS", loglevel=40)
    bpy.context.view_layer.update()
    actual = triangles(bpy.context.scene.objects)
    expected = wire_reference(folder) if wire else reference(folder)
    matched = np.array_equal(keys(actual), keys(expected))
    # Packed PNGs are decoded lazily. Force a real pixel read before testing has_data.
    empty = 0
    images = [im for im in bpy.data.images if im.type != 'RENDER_RESULT']
    for image in images:
        pixel = image.pixels[:4]
        if (len(pixel) != 4 or not image.has_data or min(image.size) < 1
                or not image.packed_file or not np.isfinite(pixel).all()):
            empty += 1
    result = dict(blender=bpy.app.version_string, triangles=len(actual), expected=len(expected),
                  exact_oriented_positions=matched, materials=len(bpy.data.materials),
                  images=len(images), empty_images=empty)
    print("Roundtrip", folder.parent.name, path.name, result, flush=True)
    name = "wire-" if wire else ""
    name += "packed.json" if packed else "roundtrip.json"
    (folder / name).write_text(json.dumps(result, indent=2))
    if not matched or empty or (packed and not images):
        raise ValueError(f"Blender reimport failed validation for {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, nargs="+")
    parser.add_argument("--wire", action="store_true")
    parser.add_argument("--packed", action="store_true", help="Reopen saved .blend scenes and check packed images")
    args = parser.parse_args()
    for folder in args.folder:
        verify(folder.resolve(), args.wire, args.packed)
