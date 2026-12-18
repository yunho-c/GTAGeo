# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify isolated Recovery.dll exports and write source and daytime PLYs."""
import argparse
from collections import Counter
from pathlib import Path

import numpy as np

from scripts.run_mesh_atlas import publish, table
from static_geometry.mesh import SURFACE_POLICY, read_geometry, write_ply
from static_geometry.reference import Scene, check_file, checksum
from .benchmark import read


def placement(group):
    return group["map"], group["interior"], group["entity"], group["hash"]


def check_skin(stream, attributes):
    palette = stream["boneIds"]
    weights = attributes["BlendWeights"]
    indices = attributes["BlendIndices"]
    if (stream["pose"] != {"kind":"skin_bind"} or not palette or
            not np.all(weights.sum(axis=1) == 255) or np.any(indices[weights != 0] >= len(palette))):
        raise ValueError("Inconsistent skin bind or bone weights")


def check_position(stream, positions, vertices, center):
    """Recompute the local-to-world transform independently in double precision."""
    xyz = positions.astype(np.float64)
    pose = stream["pose"]
    if pose and pose["kind"] == "rigid":
        matrix = np.array(pose["matrix"]).reshape(4,4)
        xyz = xyz @ matrix[:3,:3] + matrix[3,:3]
    xyz *= stream["scale"]
    q = np.array(stream["rotation"])
    cross = 2 * np.cross(q[:3], xyz)
    expected = xyz + q[3]*cross + np.cross(q[:3], cross) + stream["position"] - center
    error = np.abs(vertices - expected).max()
    if not np.isfinite(error) or error > .001:
        raise ValueError(f"Unexpected world transform error of {error} m")
    return float(error)


def inspect_scene(folder, sites, textures):
    scene = Scene(folder, mapped=False)
    by_key = {placement(s):s for s in sites}
    counts = Counter()
    error = 0.
    for i, group in enumerate(scene.groups):
        scene.indices(i)
        s = group["stream"]
        attributes = scene.attributes(i)
        start = s["firstVertex"]
        error = max(error, check_position(s, attributes["Position"],
                                          scene.vertices[start:start+s["count"],:3], scene.center))
        key = placement(group)
        counts[key] += group["triangles"]
        if folder.name != "casting":
            site = by_key[key]
            if group["asset"] != site["asset"] or s["position"] != site["position"] or s["scale"] != site["scale"]:
                raise ValueError(f"Incorrect asset or placement for {key}")
            if site["method"] == "skin_bind":
                check_skin(s, attributes)
            elif site["method"] == "start_model" and not group["asset"].endswith("_start.ydr"):
                raise ValueError(f"Expected the intact model at {key}")
        elif group["map"] != "replay.ymap" or group["interior"] != sites[0]["entity"]:
            raise ValueError("Unexpected editor set placement")
        material = group["material"]
        for image in material["maps"].values():
            if image is None:
                raise ValueError(f"Unresolved sampler for {key}")
            textures.add(scene.texture(image))
        for mask in (material["alpha"], material["height"]):
            if mask and (folder/mask["path"]).stat().st_size != mask["width"]*mask["height"]:
                raise ValueError(f"Invalid mask for {key}")
    if folder.name != "casting" and (set(counts) != set(by_key) or len(sites) != len(by_key)):
        raise ValueError("Incomplete or duplicate placement inventory")
    if folder.name == "casting" and len(counts) != 100:
        raise ValueError("Incomplete replay editor interior")
    v, f, ids = read_geometry(folder, scene.scene, visible=True, hour=11)
    visible = Counter(placement(scene.groups[i]) for i in ids)
    write_ply(folder/"high.ply",v,f,ids)
    raw_ids = np.repeat(np.arange(len(scene.groups)), np.diff(scene.starts))
    write_ply(folder/"source-high.ply",v,scene.faces,raw_ids)
    for site in sites:
        key = placement(site)
        if folder.name == "casting":
            site.update(triangles=len(scene.faces), daytime=len(f))
        else:
            site.update(triangles=counts[key], daytime=visible[key])
    return dict(placements=len(counts), groups=len(scene.groups), triangles=len(scene.faces),
                daytime=len(f), max_axis_error_m=error, center=scene.center.tolist())


def verify(root):
    sites = read(root/"placements.json")
    methods = Counter(s["method"] for s in sites)
    if methods != dict(skin_bind=121, start_model=31, map_controller=16, offshore_test=3, editor_set=1):
        raise ValueError("Expected the 172 placements from the original v2 atlas")
    scenes = {}
    textures = set()
    for name, categories in (("intact",{"skin_bind","start_model"}), ("offshore",{"offshore_test"}),
                             ("casting",{"editor_set"})):
        subset = [s for s in sites if s["method"] in categories]
        scenes[name] = inspect_scene(root/"scenes"/name,subset,textures)
    for path in textures:
        check_file(path,path.stem)
    for s in sites:
        if s["method"] == "map_controller":
            if not s["start"] or not s["end"]:
                raise ValueError("Missing map link")
            s.update(triangles=0, daytime=0)
    table(root/"placements.csv",sites)
    paths = [p for p in root.rglob("*") if p.is_file() and p != root/"summary.json"]
    summary = dict(methods=methods, scenes=scenes, textures=len(textures), surface_policy=SURFACE_POLICY,
                   files={p.relative_to(root).as_posix():checksum(p) for p in sorted(paths)})
    publish(root/"summary.json",summary)
    return scenes


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path,help="A completed Recovery.dll inspection folder")
    print(verify(parser.parse_args().output))
