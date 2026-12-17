# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a packed Blender inspection scene with full-resolution layered terrain."""
import argparse
import json
from pathlib import Path
import struct

import bpy
from mathutils import Vector

if __package__:
    from .verify_blender import verify
else:
    from verify_blender import verify


def terrain_nodes(material, survey, g):
    """Rebuild four-layer color and normal graphs on the original tiled UVs."""
    m = g["material"]
    nodes, links = material.node_tree.nodes, material.node_tree.links
    nodes.clear()

    def node(kind, x, y, label):
        n = nodes.new("ShaderNode" + kind)
        n.location = (x, y)
        n.label = label
        return n

    def texture(key, uv, x, y, data=True):
        info = m["maps"][key]
        path = survey.parents[1] / "textures" / info["file"]
        im = bpy.data.images.load(str(path), check_existing=True)
        if not im.pixels[:4] or tuple(im.size) != (info["width"], info["height"]):
            raise ValueError(f"Could not load {path}")
        im.colorspace_settings.name = "Non-Color" if data else "sRGB"
        im.name = m["samplers"][key]
        tex = node("TexImage", x, y, key)
        tex.image = im
        links.new(uv, tex.inputs["Vector"])
        return tex.outputs["Color"]

    def mix(a, b, factor, x, y):
        n = node("MixRGB", x, y, "Blend")
        links.new(factor, n.inputs[0])
        links.new(a, n.inputs[1])
        links.new(b, n.inputs[2])
        return n.outputs[0]

    uv = node("UVMap", -1220, 200, "Source UV0")
    uv.uv_map = "UVMap"
    colors = node("Attribute", -1130, 1350, "Terrain weights")
    colors.attribute_name = "_GT_COLOUR1"
    mask = colors.outputs["Color"]
    if m["maps"].get("lookupSampler"):
        uv1 = node("UVMap", -1450, 1750, "Source UV1")
        uv1.uv_map = "UVMap.002"  # The new atlas occupies slot 1.
        lookup = texture("lookupSampler", uv1.outputs[0], -1160, 1800)
        alpha = node("Attribute", -1120, 1110, "Lookup blend")
        alpha.attribute_name = "_GT_COLOUR0"
        mask = mix(lookup, mask, alpha.outputs["Alpha"], -760, 1400)
    channels = node("SeparateColor", -520, 1340, "Blue selects within pair, green between pairs")
    links.new(mask, channels.inputs[0])
    green, blue = channels.outputs[1], channels.outputs[2]

    def layered(prefix, y, data):
        layers = [texture(f"{prefix}_layer{i}", uv.outputs[0], -840, y-i*320, data) for i in range(4)]
        a = mix(layers[0], layers[1], blue, -400, y-160)
        b = mix(layers[2], layers[3], blue, -400, y-800)
        return mix(a, b, green, -150, y-480)

    diffuse = layered("TextureSampler", 930, False)
    normal = layered("BumpSampler", -370, True)
    convert = node("VectorMath", 90, -800, "Raw tangent Y to Blender")
    convert.operation = "MULTIPLY_ADD"
    convert.inputs[1].default_value = (1, -1, 1)
    convert.inputs[2].default_value = (0, 1, 0)
    links.new(normal, convert.inputs[0])
    detail = node("NormalMap", 330, -760, "Tangent normal")
    detail.uv_map = "UVMap"
    detail.inputs["Strength"].default_value = m["parameters"].get("bumpiness", 1.)
    links.new(convert.outputs[0], detail.inputs["Color"])
    shader = node("BsdfPrincipled", 620, 320, m["name"])
    shader.inputs["Roughness"].default_value = .8
    links.new(diffuse, shader.inputs["Base Color"])
    links.new(detail.outputs[0], shader.inputs["Normal"])
    output = node("OutputMaterial", 990, 300, "Preview")
    links.new(shader.outputs[0], output.inputs["Surface"])


def restore_layers(folder, wire=False):
    groups = json.loads((folder / "scene.json").read_text())["groups"]
    with (folder / ("wire.glb" if wire else "high.glb")).open("rb") as f:
        _, _, _, size, _ = struct.unpack("<4sIII4s", f.read(20))
        doc = json.loads(f.read(size))
    seen = set()
    for item in doc["nodes"]:
        mesh = doc["meshes"][item["mesh"]]
        start = 0
        for primitive in mesh["primitives"]:
            i = primitive["extras"]["group_id"]
            if "TerrainBake" in primitive["extras"]["uv_names"]:
                obj = bpy.data.objects[item["name"]]
                if obj["map"] != groups[i]["map"] or obj["entity"] != groups[i]["entity"]:
                    raise ValueError("Ambiguous map instance")
                slot = obj.data.polygons[start].material_index
                mat = obj.data.materials[slot]
                if mat.name in seen or not mat.name.startswith("terrain_"):
                    raise ValueError("Expected a separate terrain material")
                terrain_nodes(mat, folder, groups[i])
                seen.add(mat.name)
            start += doc["accessors"][primitive["indices"]]["count"] // 3
    bpy.data.orphans_purge(do_recursive=True)
    print("Rebuilt layers", len(seen))


def setup(position, target, lens, width, samples):
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    scene.cycles.max_bounces = 3
    scene.cycles.diffuse_bounces = 2
    scene.cycles.glossy_bounces = 1
    scene.cycles.transparent_max_bounces = 24
    scene.cycles.use_denoising = True
    scene.render.threads_mode = "FIXED"
    scene.render.threads = 6
    scene.render.resolution_x = width
    scene.render.resolution_y = round(width * .6)
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.view_settings.exposure = .4
    scene.world = bpy.data.worlds.new("Daylight")
    scene.world.use_nodes = True
    bg = scene.world.node_tree.nodes.get("Background")
    bg.inputs[0].default_value = (.43, .65, 1., 1.)
    bg.inputs[1].default_value = 1.05
    sun = bpy.data.lights.new("Afternoon light", "SUN")
    sun.energy, sun.color, sun.angle = 6.3, (1., .87, .67), .06
    light = bpy.data.objects.new("Sun", sun)
    scene.collection.objects.link(light)
    light.rotation_euler = Vector((.84, -.34, -.63)).to_track_quat("-Z", "Y").to_euler()
    cam = bpy.data.cameras.new("Inspection")
    camera = bpy.data.objects.new("Inspection", cam)
    scene.collection.objects.link(camera)
    scene.camera = camera
    camera.location = position
    camera.rotation_euler = (Vector(target)-camera.location).to_track_quat("-Z", "Y").to_euler()
    cam.lens, cam.clip_end = lens, 240
    for screen in bpy.data.screens:
        for area in screen.areas:
            if area.type == "VIEW_3D":
                space = area.spaces.active
                space.region_3d.view_perspective = "CAMERA"
                space.overlay.show_overlays = False
                space.shading.color_type = "TEXTURE"
                space.shading.light = "STUDIO"
    bpy.ops.object.select_all(action="DESELECT")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--position", nargs=3, type=float, default=(-1.45, 1.8, -.46))
    parser.add_argument("--target", nargs=3, type=float, default=(10., -7.5, -1.56))
    parser.add_argument("--lens", type=float, default=25)
    parser.add_argument("--width", type=int, default=1600)
    parser.add_argument("--samples", type=int, default=24)
    parser.add_argument("--draft", action="store_true")
    parser.add_argument("--wire", action="store_true")
    args = parser.parse_args()
    folder = args.folder.resolve()
    verify(folder, args.wire)
    restore_layers(folder, args.wire)
    setup(args.position, args.target, args.lens, args.width, args.samples)
    name = "wire" if args.wire else "layered"
    bpy.context.scene.render.filepath = "//" + name + ".png"
    if not args.draft:
        bpy.ops.file.pack_all()
        if any(not im.packed_file for im in bpy.data.images):
            raise ValueError("Unpacked image")
        bpy.ops.wm.save_as_mainfile(filepath=str(folder / (name + ".blend")), compress=True)
    else:
        bpy.context.scene.render.filepath = str(folder / "draft.png")
    bpy.ops.render.render(write_still=True)
