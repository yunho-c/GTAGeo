# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare or verify one camera-centred inspection project in a bpy interpreter."""
import json
import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experiments.mesh_detail.inspect_scene import restore_layers, setup
from experiments.mesh_detail.verify_blender import verify


def prepare(folder, row):
    verify(folder)
    restore_layers(folder)
    yaw, pitch = math.radians(float(row["yaw_deg"])), math.radians(float(row["pitch_deg"]))
    forward = (math.sin(yaw)*math.cos(pitch), math.cos(yaw)*math.cos(pitch), math.sin(pitch))
    setup((0., 0., 0.), forward, float(row["lens_mm"]), 1440, 24)
    scene = bpy.context.scene
    scene.name = f"{row['station'][-5:]} - {row['road']}"
    scene.unit_settings.system = "METRIC"
    scene.camera.data.clip_start = .05
    scene.render.image_settings.color_mode = "RGB"
    scene.render.threads = 4
    scene.render.filepath = "//" + row["station"][-5:] + ".png"
    scene["GTAGeo_station"] = row["station"][-5:]
    scene["GTAGeo_station_id"] = row["station_id"]
    scene["GTAGeo_world_center_m"] = json.loads((folder / "scene.json").read_text(encoding="utf-8"))["center"]
    if row["sun_offset_deg"]:
        angle = yaw + math.radians(float(row["sun_offset_deg"]))
        sun = next(o for o in scene.objects if o.type == "LIGHT" and o.data.type == "SUN")
        sun.rotation_euler = Vector((math.sin(angle), math.cos(angle), -.86)).to_track_quat("-Z", "Y").to_euler()
        sun.data.energy = 5.6
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "layered.blend"), compress=True)


def preview(folder, blend, image):
    verify(folder, packed=True)
    scene = bpy.context.scene
    scene.render.resolution_percentage = 50
    scene.cycles.samples = 5
    scene.render.filepath = str(image)
    bpy.ops.render.render(write_still=True)
    (folder / "layered.blend").rename(blend)


if __name__ == "__main__":
    folder, blend, image = map(Path, sys.argv[1:4])
    if "--check" in sys.argv:
        preview(folder, blend, image)
    else:
        prepare(folder, json.loads(sys.argv[4]))
