# SPDX-License-Identifier: GPL-3.0-or-later
"""Prepare separate visibility and occupancy targets for screened static training captures."""
import argparse
import json
import math
from pathlib import Path
import tempfile
import warnings

import cv2
import numpy as np

from scripts import atlas_media, static_rgb
from .cameras import project, read_range
from .grass import MODEL_RADIUS_SCALE, OFFSET_Z_M, RADIUS_M
from .inputs import atlas_source
from .mesh import PROXY_ASSETS, SURFACE_POLICY, masked, read_surface, write_ply
from .occupancy import rasterize, surfaces
from .reference import Reference, check_file, verify_scene


def confidence(projection, measured, groups, radius, tolerance):
    """Keep measured agreement, edge ambiguity and mask status separately inspectable."""
    if measured.shape != projection["range_m"].shape or not 0 < tolerance < np.inf:
        raise ValueError("Expected aligned ranges and a positive tolerance")
    eligible = projection["valid_ray"] & (measured > 0) & (measured <= radius)
    target = measured * projection["capture_scale"]
    depth, group = projection["range_m"], projection["group_id"]
    hit = (group >= 0) & (depth > 0)
    match = eligible & hit & (np.abs(depth - target) <= tolerance)
    carrier = hit & np.array([masked(g) for g in groups])[group]
    uncertain = carrier | projection.get("through_mask", False) | projection.get("near_instance", False)
    # Wrap longitude, but do not join the top and bottom poles. A missing
    # neighbour or a 0.5 m jump in a 3x3 footprint makes the depth edge uncertain.
    padded = np.pad(np.where(eligible, target, 0), ((0, 0), (1, 1)), mode="wrap")
    near = cv2.erode(padded, None)[:, 1:-1]
    far = cv2.dilate(padded, None)[:, 1:-1]
    edge = (near <= 0) | (far - near > .5)
    return dict(eligible=eligible, depth_match=match, masked_hit=carrier, near_edge=edge,
                geometry_confident=match & ~edge & ~uncertain)


def export(view, source, output, *, cell_m, stride=1, tolerance=.09375, grid_origin=None,
           neighbors=None):
    """Write derived files outside the reference. Original groups and poses stay intact."""
    scene = view.scene
    if scene.hour != source.hour:
        raise ValueError("Training source and geometry use different hours")
    if scene.scene.get("fragmentPose") != "intact-bind-v1":
        raise ValueError("Rebuild this scene with the intact fragment reader before creating targets")
    if scene.time_flags_source == "legacy-fallback":
        warnings.warn("Incomplete hourly visibility on legacy High streams. "
                      "Supply --time-flags or rebuild the reference.")
    capture = source.path.parent
    record = json.loads(source.path.read_bytes())
    if source.uncalibrated or source.review or record["static_scene"]["flagged_pixels"]:
        raise ValueError(f"Review or calibrate {capture} before creating targets")
    rgb = atlas_media.JXL[0]
    check_file(capture / rgb, record["sha256"][rgb])
    if static_rgb.menu_repetition(atlas_media.read_rgb(capture / rgb))["suspect"]:
        raise ValueError(f"Suspected menu in {capture}")
    evidence = None
    if neighbors is not None:
        scene, evidence = neighbors.filter(capture.parent.name + "/" + capture.name, scene, source)
        write_ply(output / "visible-high.ply", *read_surface(scene))
    projection, overflow = project(scene.surface, source.camera, stride, filter_fences=True)
    measured = read_range(capture, record)[::stride, ::stride]
    quality = confidence(projection, measured, scene.groups, scene.scene["radius"], tolerance)
    np.savez_compressed(output / "visibility.npz", **projection, **quality)

    solid, unknown = surfaces(scene, cell_m)
    write_ply(output / "solid.ply", *solid)
    write_ply(output / "ignore.ply", *unknown)
    instances = scene.surface.instances
    if instances.available:
        np.save(output / "grass_positions.npy", instances.anchors)
    counts = {k: int(v.sum()) for k, v in quality.items()}
    for key in ("through_mask", "near_instance"):
        counts[key] = int(projection[key].sum())
    info = dict(scene=view.entry["scene"], capture_sha256=source.fingerprint, key=source.key,
                source_receipt=view.reference.index["scenes"][view.entry["scene"]]["receipt"],
                hour=scene.hour, time_flags_source=scene.time_flags_source,
                time_flags_sha256=view.reference.time_flags_sha256 if scene.time_flags_source == "catalog" else None,
                surface_policy=SURFACE_POLICY, excluded_proxy_assets=sorted(PROXY_ASSETS),
                placement_policy=scene.scene.get("placementPolicy"),
                placement_sha256=view.reference.placements.sha256 if view.reference.placements else None,
                visibility=evidence,
                grass_instances=len(instances.anchors) if instances.available else None,
                instance_mask="model-cylinder" if instances.modeled else "sphere",
                instance_radius_m=None if instances.modeled else RADIUS_M,
                instance_offset_z_m=None if instances.modeled else OFFSET_Z_M,
                model_radius_scale=MODEL_RADIUS_SCALE if instances.modeled else None,
                stride=stride, tolerance_m=tolerance, cell_m=cell_m, layer_limit=overflow,
                solid_triangles=len(solid.faces), ignore_triangles=len(unknown.faces), counts=counts)
    if grid_origin is not None:
        ignore = rasterize(unknown, grid_origin, cell_m)
        occupied = rasterize(solid, grid_origin, cell_m) & ~ignore
        # Procedural placements can explain returns in otherwise empty cells.
        # Their approximate neighbourhood must not erase confirmed solid ground.
        instance_ignore = instances.grid(grid_origin, cell_m, ignore.shape) & ~occupied
        ignore |= instance_ignore
        np.savez_compressed(output / "grid.npz", occupied=occupied, ignore=ignore,
                            instance_ignore=instance_ignore, origin=grid_origin, cell_m=cell_m)
        info.update(grid_origin=list(grid_origin), occupied=int(occupied.sum()), ignore=int(ignore.sum()),
                    instance_ignore=int(instance_ignore.sum()))
    (output / "targets.json").write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    return info


def prepare(reference, captures, output, stations, condition, *, time_flags=None, placements=None,
            model_masks=False, cross_view=False, **options):
    reference, captures, output = (Path(p).resolve() for p in (reference, captures, output))
    if any(p == output or p in output.parents for p in (reference, captures)):
        raise ValueError("Use a separate destination outside the reference and captures")
    ref = Reference(reference, time_flags=time_flags, placements=placements, model_masks=model_masks)
    records = static_rgb.training_records(captures)
    duplicates = static_rgb.duplicate_keys(records)
    neighbors = None
    if cross_view:
        from .visibility import Neighbors
        neighbors = Neighbors(captures, records, condition)
    checked = set()
    for station in stations:
        key = station + "/" + condition
        if key not in records or key in duplicates:
            raise ValueError(f"Missing, non-training or duplicate RGB pair at {key}")
        path = captures / key / "capture.json"
        source = atlas_source(path)
        view = ref.for_capture(path)
        if (source.key[0] != "static" or source.fingerprint != view.entry["source"]
                or view.entry.get("needs_review")):
            raise ValueError(f"Expected a reviewed static capture at {key}")
        scene_id = view.entry["scene"]
        verify_scene(reference, scene_id, ref.index["scenes"][scene_id], checked, ref.index["profile"])
        destination = output / key
        if destination.exists():
            raise FileExistsError(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
            stage = Path(temp) / "targets"
            stage.mkdir()
            info = export(view, source, stage, neighbors=neighbors, **options)
            stage.rename(destination)
        print(key, json.dumps(info), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("reference", "captures", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("stations", nargs="+")
    parser.add_argument("--condition", default="daylight")
    parser.add_argument("--time-flags", type=Path, help="MeshDetail schedule catalog for older High streams")
    parser.add_argument("--placements", type=Path, help="MeshDetail placement and procedural model catalog")
    parser.add_argument("--model-masks", action="store_true", help="Use optional model bounds from --placements")
    parser.add_argument("--cross-view", action="store_true", help="Use independent zero-wind training cameras")
    parser.add_argument("--cell-m", type=float, required=True, help="Fence resolution and optional grid cell width")
    parser.add_argument("--grid-origin", type=float, nargs=3, help="Lower XYZ corner of a local 64-cubed crop")
    parser.add_argument("--stride", type=int, default=1)
    parser.add_argument("--tolerance", type=float, default=.09375)
    args = parser.parse_args()
    if not math.isfinite(args.cell_m) or args.cell_m <= 0:
        parser.error("Expected a positive cell width in metres")
    prepare(**vars(args))
