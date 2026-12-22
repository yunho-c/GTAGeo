"""Project calibrated nadir views onto the 128 m grid and compose its overlapping images.

Run with python -m scripts.aerial.mosaic SURVEY WORK. Process bounded stripes,
reuse decoded neighbors, and checkpoint each independent 1024-square cell.
"""

import argparse
import csv
import json
import math
import time
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from numba import njit

from . import run, views
from .ortho import K1, K2
from .production import SIZE, STEP, frame_name
from .views import cv2, np

SIDE = SIZE // 2
PITCH = STEP / SIDE
Z_TOLERANCE = 0.20
NODATA = -np.inf


@njit(nogil=True, cache=True)
def project(depth, altitude, focal, pitch, far, side):
    """Z-buffer one nadir into the camera's cell and its eight neighbors.

    Depth is axial. A pixel is a small, horizontal footprint. A narrow
    conservative margin avoids cracks on slopes without joining roof edges
    to the street. No triangulation across disconnected surfaces.
    """
    n = depth.shape[0]
    center = (n - 1) * 0.5
    extent = side * 3
    half = (extent - 1) * 0.5
    height = np.full((extent, extent), -np.inf, np.float32)
    scale = 1.0 / (focal * pitch)
    for v in range(n):
        for u in range(n):
            d = depth[v, u]
            if not 0 < d <= far:
                continue
            ratio = d * scale
            x = half + (u - center) * ratio
            y = half + (v - center) * ratio
            radius = min(2.0, max(0.5, 0.5 * ratio + 0.15))
            x0 = max(0, math.ceil(x - radius))
            y0 = max(0, math.ceil(y - radius))
            x1 = min(extent, math.ceil(x + radius))
            y1 = min(extent, math.ceil(y + radius))
            z = np.float32(altitude - d)
            for j in range(y0, y1):
                for i in range(x0, x1):
                    height[j, i] = max(height[j, i], z)
    return height


@njit(nogil=True, cache=True)
def shade(rgb, layer, top, dx, dy, altitude, focal, pitch, code, accum, source):
    """Blend colors only on the visible layer, favoring near-vertical rays."""
    n = rgb.shape[0]
    c = (n - 1) * 0.5
    mid = (top.shape[0] - 1) * 0.5
    for j in range(top.shape[0]):
        for i in range(top.shape[1]):
            z = layer[j, i]
            if not np.isfinite(z) or z < top[j, i] - Z_TOLERANCE:
                continue
            d = altitude - z
            a = (i - mid + dx) * pitch / d
            b = (j - mid + dy) * pitch / d
            angle2 = a * a + b * b
            r2 = angle2 * (2.0 * focal / n) ** 2
            lens = focal * (1.0 + r2 * (K1 + K2 * r2))
            u = c + a * lens
            v = c + b * lens
            if not (0 <= u < n - 1 and 0 <= v < n - 1):
                continue
            edge = min(u + 1, v + 1, n - u, n - v)
            # The falloff gives an approximately 20 m transition between
            # equally high neighboring cameras on level ground.
            w = (
                min(1.0, edge / 32.0)
                * math.exp(-20.0 * angle2)
                * (focal * pitch / d) ** 2
            )
            x, y = int(u), int(v)
            fx, fy = u - x, v - y
            for k in range(3):
                upper = (1.0 - fx) * rgb[y, x, 2 - k] + fx * rgb[y, x + 1, 2 - k]
                lower = (1.0 - fx) * rgb[y + 1, x, 2 - k] + fx * rgb[
                    y + 1, x + 1, 2 - k
                ]
                accum[j, i, k] += w * ((1.0 - fy) * upper + fy * lower)
            accum[j, i, 3] += w
            if w > accum[j, i, 4]:
                accum[j, i, 4] = w
                source[j, i] = code


@njit(nogil=True, cache=True)
def finish(top, accum):
    rgb = np.zeros((top.shape[0], top.shape[1], 3), np.uint8)
    for j in range(top.shape[0]):
        for i in range(top.shape[1]):
            if not np.isfinite(top[j, i]):
                top[j, i] = np.nan
            w = accum[j, i, 3]
            if w > 0:
                for k in range(3):
                    rgb[j, i, k] = min(255, max(0, round(accum[j, i, k] / w)))
    return rgb


def catalog(root):
    plan = run.read(root / "catalog/five-plan.json")
    receipt = run.read(root / "catalog/complete.json")
    route = root / "catalog" / plan["route"]
    index = root / "catalog/frames.csv"
    if (
        run.digest(route) != plan["sha256"]
        or plan["sha256"] != receipt["route_sha256"]
        or run.digest(index) != receipt["frames_sha256"]
    ):
        raise ValueError("Incomplete or changed survey")
    rows = run.rows(route)
    cells = {(int(row["grid_x"]), int(row["grid_y"])): row for row in rows}
    with index.open(encoding="utf-8", newline="") as stream:
        hashes = {
            (int(row["seq"]), row["face"]): row["capture_sha256"]
            for row in csv.DictReader(stream)
        }
    if (
        plan["spacing_m"] != STEP
        or plan["size"] != SIZE
        or len(rows) != len(cells)
        or len(rows) * len(views.FACES) != len(hashes)
        or len(hashes) != receipt["verified"]
        or len(hashes) > 65535
    ):
        raise ValueError("Unexpected grid profile or missing views")
    for (x, y), r in cells.items():
        if (
            float(r["world_x_m"]) != (x + 0.5) * STEP
            or float(r["world_y_m"]) != (y + 0.5) * STEP
        ):
            raise ValueError("Grid coordinate error")
    return plan, cells, hashes, receipt["frames_sha256"]


def read_camera(root, plan, hashes, row, face):
    seq = int(row["seq"])
    folder = root / "views" / frame_name(seq) / face
    if run.digest(folder / "capture.json") != hashes[seq, face]:
        raise ValueError(f"Changed record {folder}")
    rec = views.verify(
        folder,
        row,
        face,
        plan["sha256"],
        plan["settle_ms"],
        condition=plan.get("condition"),
        rgb_encoding=views.survey_encoding(plan),
    )
    bgr, depth, _, camera = views.read_view(folder)
    if (
        bgr.shape != (SIZE, SIZE, 3)
        or depth.shape != (SIZE, SIZE)
        or np.count_nonzero(depth) != round(rec["valid_fraction"] * depth.size)
    ):
        raise ValueError(f"Incomplete pixels at {folder}")
    return bgr, depth, camera


def load_nadir(root, plan, hashes, row):
    bgr, depth, camera = read_camera(root, plan, hashes, row, "D")
    z = camera["camera_to_world"][2][3]
    focal = float(camera["K"][0][0])
    layer = project(depth, float(z), focal, PITCH, float(camera["far_clip"]), SIDE)
    return bgr, layer, float(z), focal, view_code(int(row["seq"]), "D")


def view_code(seq, face):
    return (seq - 1) * len(views.FACES) + views.FACES.index(face) + 1


def compose(group):
    top = np.full((SIDE, SIDE), NODATA, np.float32)
    count = np.zeros(top.shape, np.uint8)
    source = np.zeros(top.shape, np.uint16)
    accum = np.zeros((*top.shape, 5), np.float32)
    layers = []
    for dx, dy, frame in group:
        bgr, z, altitude, focal, code = frame
        layer = z[(1 + dy) * SIDE : (2 + dy) * SIDE, (1 + dx) * SIDE : (2 + dx) * SIDE]
        np.maximum(top, layer, out=top)
        count += np.isfinite(layer)
        layers.append((bgr, layer, dx * SIDE, dy * SIDE, altitude, focal, code))
    for bgr, layer, dx, dy, altitude, focal, code in layers:
        shade(bgr, layer, top, dx, dy, altitude, focal, PITCH, code, accum, source)
    rgb = finish(top, accum)
    return {"rgb": rgb, "z": top, "source": source, "count": count}


def tile_name(row):
    return frame_name(int(row["seq"])) + ".npz"


def write_tile(dest, arrays):
    path = dest.with_suffix(".writing")
    with path.open("wb") as f:
        np.savez(f, **arrays)
    path.replace(dest)


def read_tile(path):
    with np.load(path, allow_pickle=False) as f:
        return {k: f[k] for k in f.files}


def neighbors(target, cells):
    x, y = target
    return [
        (x + i, y + j)
        for j in range(-1, 2)
        for i in range(-1, 2)
        if (x + i, y + j) in cells
    ]


def schedule(todo, cells, width):
    left = min(x for x, _ in cells)
    return sorted(todo, key=lambda xy: ((xy[0] - left) // width, -xy[1], xy[0]))


def process(root, work, selected=None, workers=3, width=14):
    plan, cells, hashes, sha = catalog(root)
    directory = work / "nadir"
    directory.mkdir(exist_ok=True, parents=True)
    model = {
        "frames_sha256": sha,
        "stage": "nadir-v1",
        "pixel_m": PITCH,
        "side": SIDE,
        "tolerance_m": Z_TOLERANCE,
        "color_radial": [K1, K2],
    }
    if (work / "model.json").exists():
        if run.read(work / "model.json") != model:
            raise ValueError("Different source or model in work directory")
    else:
        run.save(work / "model.json", model)
    todo = schedule(
        [
            xy
            for xy, r in cells.items()
            if (not selected or int(r["seq"]) in selected)
            and not (directory / tile_name(r)).exists()
        ],
        cells,
        width,
    )
    uses = defaultdict(deque)
    for idx, cell in enumerate(todo):
        for p in neighbors(cell, cells):
            uses[p].append(idx)
    print(time.ctime(), len(todo), "cells", len(uses), "input stations", flush=True)
    opened = {}
    loads = 0
    start = time.monotonic()
    ncolor = nheight = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for index, xy in enumerate(todo):
            for nxt in todo[index : index + workers + 1]:
                for p in neighbors(nxt, cells):
                    if p not in opened:
                        opened[p] = pool.submit(
                            load_nadir, root, plan, hashes, cells[p]
                        )
                        loads += 1
            x, y = xy
            inputs = neighbors(xy, cells)
            arrays = compose([(x - u, v - y, opened[u, v].result()) for u, v in inputs])
            ncolor += int(np.count_nonzero(arrays["source"]))
            nheight += int(np.isfinite(arrays["z"]).sum())
            write_tile(directory / tile_name(cells[xy]), arrays)
            for p in inputs:
                uses[p].popleft()
                if not uses[p] or uses[p][0] > index + width + 3:
                    del opened[p]
            i = index + 1
            if i == 1 or i % 10 == 0 or i == len(todo):
                elapsed = time.monotonic() - start
                stats = {
                    "done": i,
                    "total": len(todo),
                    "loads": loads,
                    "cached": len(opened),
                    "elapsed_s": round(elapsed, 1),
                    "views_per_s": round(loads / elapsed, 3),
                    "rgb": ncolor / (i * SIDE**2),
                    "height": nheight / (i * SIDE**2),
                }
                print(time.ctime(), json.dumps(stats), flush=True)
                run.save(work / "progress.json", stats)
    return len(todo)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("--cells", type=int, nargs="+")
    p.add_argument("--workers", type=int, choices=range(1, 9), default=3)
    p.add_argument("--width", type=int, choices=range(2, 61), default=14)
    args = p.parse_args()
    cv2.setNumThreads(1)
    process(args.root, args.work, args.cells, args.workers, args.width)
