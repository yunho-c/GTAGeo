"""Build the aerial grid and the repeatable 32-site field-of-view experiment."""

import argparse
import csv
import math
from pathlib import Path

import numpy as np

if __package__:
    from .run import BASE, DAY, SYNC, read
else:
    from run import BASE, DAY, SYNC, read

ROOT = SYNC.parents[2]
BLOCKS = (
    ("coast", -14, -10),
    ("downtown", -2, -8),
    ("hillside", -3, 3),
    ("mountain", 2, 42),
)


def samples(audit):
    raster = read(audit / "structure.json")["surface"]
    z = np.fromfile(audit / "surface.f32", dtype="<f4").reshape(
        raster["height"], raster["width"]
    )
    row, col = np.nonzero((z > 0) & (z < 1000))
    x = raster["x0"] + (col + 0.5) * raster["step"]
    y = raster["y0"] + (row + 0.5) * raster["step"]
    height = z[row, col].astype("f8")
    # V4 contains a suspended interior at (42, -780) and offshore props above 1000 m.
    keep = ~((np.abs(x - 42) < 16) & (np.abs(y + 780) < 16) & (height > 800))
    return x[keep], y[keep], height[keep]


def stations():
    atlas = BASE / "atlas-20m"
    catalog = read(atlas / "catalog.json")
    extras = read(atlas / "unstarred-cutover.json")["previously_captured_outside_scope"]
    legacy = read(ROOT / "jxl-d05-mm-v1/catalog/stations.json")["stations"]
    return [
        np.array([s["xyz"][:2] for s in rows])
        for rows in (
            read(DAY / "stations.json")["stations"],
            legacy + [catalog[k] for k in extras],
        )
    ]


def grid(surface, pitch, fov, sites=()):
    x, y, z = surface

    # Keys are row-major so the route can alternate eastbound and westbound.
    def key(x, y):
        return (x // pitch).astype(int) + 250 + 512 * ((y // pitch).astype(int) + 250)

    keys, idx, counts = np.unique(key(x, y), return_inverse=True, return_counts=True)
    u, v = keys % 512 - 250, keys // 512 - 250
    cx, cy = (u + 0.5) * pitch, (v + 0.5) * pitch
    heights = z[np.lexsort((z, idx))]
    end = counts.cumsum()
    start = end - counts
    peak = heights[end - 1]
    median = 0.5 * (heights[start + counts // 2] + heights[start + (counts - 1) // 2])
    nominal = pitch / math.tan(math.radians(fov / 2))
    camera = np.maximum(median + nominal, peak + 0.625 * nominal)
    distance = camera[idx] - z
    offset = np.hypot(cx[idx] - x, cy[idx] - y)
    coarse = np.bincount(idx, weights=distance > 1.2 * nominal) / counts
    angled = (
        np.bincount(idx, weights=offset > distance * math.tan(math.radians(25)))
        / counts
    )
    coverage = np.zeros((len(keys), 2), dtype=int)
    for j, xy in enumerate(sites):
        ids = key(*xy.T)
        if not np.isin(ids, keys).all():
            raise ValueError("Some road stations fall outside the land mask")
        coverage[:, j] = np.bincount(np.searchsorted(keys, ids), minlength=len(keys))
    cells = {}
    for row, iy in enumerate(np.unique(v)):
        for k in np.flatnonzero(v == iy)[:: 1 if row % 2 == 0 else -1]:
            cells[u[k], iy] = {
                "zone": "main",
                "grid_m": pitch,
                "grid_x": u[k],
                "grid_y": iy,
                "world_x_m": int(cx[k]),
                "world_y_m": int(cy[k]),
                "camera_world_z_m": math.ceil(camera[k] * 100) / 100,
                "pitch_deg": -90,
                "roll_deg": 0,
                "yaw_deg": 0,
                "fov_deg": fov,
                "square_px": 1024,
                "median_surface_z_m": round(median[k], 3),
                "max_surface_z_m": round(peak[k], 3),
                "raised_for_clearance": int(camera[k] > median[k] + nominal + 1e-5),
                "valid_samples": counts[k],
                "pct_coarser_than_120pct_nominal": round(coarse[k] * 100, 2),
                "pct_over_25deg": round(angled[k] * 100, 2),
                "review": int(coarse[k] > 0.1 or angled[k] > 0.1),
                "expansion_positions": coverage[k, 0],
                "legacy_positions": coverage[k, 1],
            }
    return cells


def pilot(narrow, wide):
    for i, (name, x, y) in enumerate(BLOCKS):
        cells = [(x + j, y) for j in range(4)] + [
            (x + j, y + 1) for j in reversed(range(4))
        ]
        first, second = (wide, narrow) if i % 2 else (narrow, wide)
        for cameras, route in ((first, cells), (second, reversed(cells))):
            for cell in route:
                yield dict(cameras[cell], zone=name)


def write(path, route):
    records = list(route)
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["seq", *records[0]])
        writer.writeheader()
        for i, row in enumerate(records, 1):
            writer.writerow(dict(seq=i, **row))
    print(len(records), path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument(
        "--audit",
        type=Path,
        default=ROOT / "world-landmass-20261218-placement-v4/audit",
    )
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    data = samples(args.audit)
    sites = stations()
    main = grid(data, 128, 60, sites)
    write(args.output / "pilot-64.csv", pilot(main, grid(data, 128, 90, sites)))
    write(args.output / "grid-128m.csv", main.values())
    for pitch in (96, 64):
        write(args.output / f"grid-{pitch}m.csv", grid(data, pitch, 60, sites).values())
