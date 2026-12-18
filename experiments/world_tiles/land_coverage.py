# SPDX-License-Identifier: GPL-3.0-or-later
"""Measure coverage of the landmass store and test High geometry away from surveyed roads."""
import argparse
from collections import Counter
from itertools import batched
import os
from pathlib import Path
import subprocess
import tempfile

import cv2
import numpy as np

from scripts.run_mesh_atlas import now, pin_worker, publish, table
from static_geometry import mesh
from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor
from static_geometry.inputs import digest
from static_geometry.reference import checksum, check_file
from .atlas import ready
from .benchmark import RADIUS, WIDTH, cells, read
from .query import TileReader


def sample_heights(z, surface, height):
    """Highest 4 m sample in each native height-map cell, with axes increasing east and north."""
    step = surface["step"]
    for axis, count in ((0, height["width"]), (1, height["height"])):
        start = surface["x0" if axis == 0 else "y0"]
        centers = start + (np.arange(z.shape[1-axis]) + .5) * step
        edges = np.linspace(height["min"][axis], height["max"][axis], count + 1)
        ids = np.searchsorted(centers, edges)
        if edges[0] < start or edges[-1] > centers[-1] + step/2 or np.any(np.diff(ids) == 0):
            raise ValueError("Height cell extends outside the survey or has no samples")
        cropped = z[:, :ids[-1]] if axis == 0 else z[:ids[-1], :]
        z = np.maximum.reduceat(cropped, ids[:-1], axis=1-axis)
    return z


def tile_rows(z, surface, members, original):
    n = WIDTH // surface["step"]
    for row in range(0, z.shape[0], n):
        for col in range(0, z.shape[1], n):
            key = (surface["x0"]//WIDTH + col//n, surface["y0"]//WIDTH + row//n)
            tile = z[row:row+n, col:col+n]
            samples = np.isfinite(tile).sum()
            yield dict(x=key[0], y=key[1], placements=members[f"{key[0]}_{key[1]}"],
                       street_view=key in original, samples=int(samples), positive=int((tile > 0).sum()),
                       top_m=round(float(tile.max()), 2) if samples else None)


def probes(z, surface, original, *, per_group=12):
    """Spread checks across mountains, shore, isolated offshore patches and the inland gaps."""
    step = surface["step"]
    dry = cv2.morphologyEx((z > .25).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((3,3), np.uint8))
    _, labels, stats, _ = cv2.connectedComponentsWithStats(dry)
    main = 1 + stats[1:, cv2.CC_STAT_AREA].argmax()
    mainland = labels == main
    # The outer sea is connected to the empty margin. Exclude inland lakes.
    _, water = cv2.connectedComponents(1-dry)
    sea = water == water[0, 0]
    del water
    to_sea = cv2.distanceTransform((~sea).astype(np.uint8), cv2.DIST_L2, 5) * step
    isolated = cv2.distanceTransform((~mainland).astype(np.uint8), cv2.DIST_L2, 5) * step
    island_ids = np.unique(labels[dry.astype(bool) & (to_sea <= 2*step) & (isolated >= 64)])
    island_ids = island_ids[stats[island_ids, cv2.CC_STAT_AREA] >= 25]
    offshore = np.isin(labels, island_ids) & ~mainland & (isolated >= 64) & (z > 1)
    # Conservative clearance from the entire old footprint, including its diagonal corners.
    mask = np.ones(z.shape, np.uint8)
    n = WIDTH // step
    for x,y in original:
        i, j = (y*WIDTH-surface["y0"])//step, (x*WIDTH-surface["x0"])//step
        mask[i:i+n, j:j+n] = 0
    distance = cv2.distanceTransform(mask, cv2.DIST_L2, 5) * step
    usable = (distance > RADIUS + 3*step) & (z > .25) & (z < 1000)
    groups = dict(island=offshore, mountain=mainland & (z >= 400),
                  coastal=mainland & (z < 10) & (to_sea <= 24),
                  remote=mainland & (z < 400) & (distance >= 500) & (to_sea > 100))
    for name, group in groups.items():
        i,j = np.nonzero(group & usable)
        if len(i) == 0:
            raise ValueError(f"No samples in {name}")
        score = (z[i,j] if name in ("island", "mountain") else distance[i,j]).astype(float)
        nearest = np.full(len(i), np.inf)
        for count in range(1, per_group+1):
            k = score.argmax()
            if score[k] <= 0:
                break
            y, x = i[k], j[k]
            xyz = [surface["x0"]+(float(x)+.5)*step, surface["y0"]+(float(y)+.5)*step, float(z[y,x])+2.]
            if original.intersection(cells(xyz)):
                raise ValueError("Probe touches a station tile")
            yield dict(area=name, number=count, x_m=xyz[0], y_m=xyz[1], z_m=xyz[2],
                       scene=digest(xyz)[:32], nearest_station_tile_m=round(float(distance[y,x]), 1))
            nearest = np.minimum(nearest, (i-y)**2 + (j-x)**2)
            if name == "island":
                nearest[labels[i,j] == labels[y,x]] = 0
            score = nearest


def refine(root, checker, height, peak, positive):
    """Distinguish missed slivers from submerged geometry in the sampled cells."""
    x0, y0 = height["min"][:2]
    dx = (height["max"][0] - x0) / height["width"]
    dy = (height["max"][1] - y0) / height["height"]
    quads = read(root / "census/water.json")
    interior = cv2.erode(positive.astype(np.uint8), np.ones((3, 3), np.uint8))
    boxes, records = [], []
    for i, j in np.argwhere(positive & np.isfinite(peak) & (peak <= 0)):
        x, y = x0 + (float(j)+.5)*dx, y0 + (float(i)+.5)*dy
        boxes.append([x-dx/2, x+dx/2, y-dy/2, y+dy/2])
        level = max((z for a, b, c, d, z in quads if a <= x <= b and c <= y <= d), default=None)
        records.append(dict(x_m=x, y_m=y, water_quad_z=level, adjacent_zero=not bool(interior[i,j]),
                            sampled_peak_m=float(peak[i,j])))
    if records:
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            publish(folder / "bounds.json", boxes)
            subprocess.run([runtime(), checker, "refine", root / "world", folder / "bounds.json", folder],
                           check=True)
            for row, box, result in zip(records, boxes, read(folder / "peaks.json"), strict=True):
                if box != result["bounds"] or result["peak"] + .01 < row["sampled_peak_m"]:
                    raise ValueError(f"Clipped geometry disagrees with the surface survey at {box}")
                row.update(clipped_peak_m=result["peak"], asset=result["name"])
        table(root / "height-exceptions.csv", records)
    result = dict(inspected=len(records), adjacent_zero=sum(r["adjacent_zero"] for r in records),
                  water_quad_centers=Counter(str(r["water_quad_z"]) for r in records),
                  positive_after_clipping=sum(r["clipped_peak_m"] > 0 for r in records))
    if records:
        result["table_sha256"] = checksum(root / "height-exceptions.csv")
    publish(root / "height-exceptions.json", result)
    print(result, flush=True)


def measure(root, old, checker=None):
    structure = read(root / "audit/structure.json")
    census = read(root / "census/census.json")
    if census["known"] != structure["placements"] + structure["unavailable_placements"]:
        raise ValueError("Source placement inventory differs")
    members = read(root / "audit/membership.json")
    original = {tuple(map(int,p.stem.split("_"))) for p in (old / "world/tiles").glob("*.json")}
    if len(original) != 657 or not all(f"{x}_{y}" in members for x,y in original):
        raise ValueError("Station footprint missing")
    surface = structure["surface"]
    z = np.fromfile(root / "audit/surface.f32", "<f4").reshape(surface["height"],surface["width"])
    tiles = list(tile_rows(z, surface, members, original))
    if len(tiles) != structure["tiles"]:
        raise ValueError("Incorrect tile extent")
    table(root / "tile-coverage.csv", tiles)
    height = census["height"]
    h = np.fromfile(root / "census/height.u8", np.uint8).reshape(height["height"],height["width"])
    peak = sample_heights(z, surface, height)
    positive = h > 0
    seen = np.isfinite(peak)
    summary = dict(tiles=len(tiles), original_tiles=len(original), extra_tiles=len(tiles)-len(original),
                   cells_with_placements=structure["nonempty"],
                   cells_with_samples=sum(r["samples"] > 0 for r in tiles),
                   cells_above_zero=sum(r["positive"] > 0 for r in tiles),
                   extra_cells_above_zero=sum(r["positive"] > 0 and not r["street_view"] for r in tiles),
                   sample_step_m=surface["step"], nonzero_height_cells=int(positive.sum()),
                   supported=int((positive & seen).sum()), supported_above_zero=int((positive & (peak > 0)).sum()),
                   no_geometry_yx=np.argwhere(positive & ~seen).tolist(),
                   covered_bounds=[surface["x0"],surface["y0"], surface["x0"]+surface["width"]*surface["step"],
                                   surface["y0"]+surface["height"]*surface["step"]])
    publish(root / "land-coverage.json", summary)
    print(summary, flush=True)
    if checker:
        refine(root, checker, height, peak, positive)
    selected = list(probes(z, surface, original))
    if len({p["scene"] for p in selected}) != len(selected):
        raise ValueError("Repeated probe")
    publish(root / "probes.json", selected)
    print("Off-route probes", Counter(p["area"] for p in selected), flush=True)


def compare_probes(args):
    root = args.output
    tile = TileReader(root / "world", args.tool)
    direct = Extractor(runtime(), args.reader, args.game, shader_table())
    # Replay with the historic Python visibility rules, independent of later proxy exclusions.
    check_file(Path(mesh.__file__), "d143bb23048569d806c66ff02e03708fad337d28a75456ec9c9623ef0c2290ed")
    if tile.receipt["profile"]["extractor"] != direct.provenance():
        raise ValueError("Direct and tiled extractors differ")
    selected = read(root / "probes.json")
    coords = [[r[k] for k in ("x_m","y_m","z_m")] for r in selected]
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        ready(args, "querying off-route probes")
        tile.ply(folder/"replay", coords, RADIUS)
        for i, batch in enumerate(batched(selected, 8)):
            ready(args, "extracting independent reference", batch=i)
            with tempfile.TemporaryDirectory(dir=folder) as work:
                stage = Path(work)
                direct.extract(stage, {r["scene"]: [r[k] for k in ("x_m","y_m","z_m")] for r in batch}, RADIUS)
                for row in batch:
                    key = row["scene"]
                    path = stage/"scenes"/key
                    vertices, faces, ids = mesh.read_geometry(path, read(path/"scene.json"), visible=True)
                    mesh.write_ply(path/"high.ply", vertices, faces, ids)
                    ref = checksum(path/"high.ply")
                    got = checksum(folder/"replay"/(key+".ply"))
                    row.update(triangles=len(faces), direct_sha256=ref, tile_sha256=got, exact=ref==got)
    table(root/"off-route.csv", selected)
    result = dict(checked=now(), probes=len(selected), exact=sum(r["exact"] for r in selected),
                  areas=Counter(r["area"] for r in selected), triangles=sum(r["triangles"] for r in selected),
                  table_sha256=checksum(root/"off-route.csv"))
    publish(root/"off-route.json", result)
    print(result)
    if result["exact"] != result["probes"]:
        raise ValueError("Inspect off-route mismatches")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Landmass directory")
    parser.add_argument("--station-tiles", type=Path, required=True)
    for name in ("archive", "reader", "game", "tool", "controllers", "checker"):
        parser.add_argument("--" + name, type=Path)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    if os.name == "nt":
        pin_worker()
        os.environ["DOTNET_GCHeapHardLimit"] = "70000000"
    measure(args.output, args.station_tiles, args.checker)
    if args.reader:
        compare_probes(args)
