# SPDX-License-Identifier: GPL-3.0-or-later
"""Run inside a dedicated bpy environment with the unmodified Sollumz add-on."""
import argparse
from pathlib import Path

import bpy
import addon_utils  # bpy sets up the bundled scripts path.
import numpy as np


def values(collection, name, columns, dtype=np.float32):
    a = np.empty(len(collection) * columns, dtype)
    collection.foreach_get(name, a)
    return a.reshape(-1, columns)


def export_reference(path):
    from szio import VPath
    from szio.gta5 import try_load_asset
    from Sollumz.iecontext import ImportContext, ImportSettings, import_context_scope
    from Sollumz.ydr.ydrimport import create_drawable_as_asset

    file = VPath(path.resolve())
    name = path.name.split(".")[0]
    asset, target = try_load_asset(file, return_target=True)
    settings = ImportSettings(True, False, False, False)
    with import_context_scope(ImportContext(name, target, file.parent, settings)):
        obj = create_drawable_as_asset(asset, name)
    mesh = obj.data
    if len(mesh.loops) != 3 * len(mesh.polygons):
        raise ValueError("Expected an all-triangle reference")
    index = values(mesh.loops, "vertex_index", 1, np.int32).ravel()
    materials = np.array([m.shader_properties.filename for m in mesh.materials])
    slots = values(mesh.polygons, "material_index", 1, np.int32).ravel()
    data = dict(Position=values(mesh.vertices, "co", 3)[index],
                Normal=values(mesh.corner_normals, "vector", 3),
                shader=materials[slots], index=index, vertices=len(mesh.vertices))
    for layer in mesh.uv_layers:
        a = values(layer.data, "uv", 2)
        a[:, 1] = 1 - a[:, 1]  # Back to source convention.
        data["TexCoord" + layer.name.split()[-1]] = a
    for layer in mesh.color_attributes:
        if layer.name not in ("Color 1", "Color 2"):  # Exclude generated tint previews.
            continue
        a = values(layer.data, "color_srgb", 4)
        data["Colour" + str(int(layer.name.split()[-1]) - 1)] = np.rint(a * 255).astype(np.uint8)
    np.savez(path.with_suffix(".npz"), **data)
    print("Reference", name, len(mesh.vertices), len(mesh.polygons), list(data), flush=True)
    bpy.data.objects.remove(obj, do_unlink=True)
    bpy.data.meshes.remove(mesh)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    paths = sorted(args.reference.glob("*.ydr.xml"))
    if not paths:
        parser.error("No YDR XMLs found")
    module = addon_utils.enable("Sollumz", default_set=True)
    if module is None:
        raise RuntimeError("Set PYTHONPATH to the directory containing the Sollumz package")
    try:
        print("bpy", bpy.app.version, "Sollumz", module.bl_info["version"])
        for path in paths:
            export_reference(path)
    finally:
        addon_utils.disable("Sollumz", default_set=True)


if __name__ == "__main__":
    main()
