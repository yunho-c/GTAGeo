"""Build an offline inspection pyramid and world-coordinate height probe from the exported rasters."""

import argparse
import base64
import csv
import json
import math
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

from . import mosaic as m
from . import rasters as r
from . import run
from .views import cv2 as cv
from .views import np

# RGB. Unobserved cells use the viewer's background, never a terrain color.
EMPTY = (16, 39, 49)
BREAKS = [-40, -1, 0, 12, 45, 110, 200, 330, 480, 650, 810]
COLORS = [
    (28, 67, 102),
    (43, 130, 156),
    (77, 155, 160),
    (108, 169, 141),
    (142, 186, 124),
    (171, 193, 117),
    (215, 203, 137),
    (220, 168, 106),
    (189, 122, 89),
    (174, 148, 141),
    (254, 251, 240),
]
LUT = np.stack(
    [np.interp(np.arange(-800, 16401) / 20, BREAKS, c) for c in zip(*COLORS)], axis=-1
).astype(np.uint8)


def relief(z):
    valid = np.isfinite(z)
    elevation = np.where(valid, z, 0)
    index = np.clip(np.rint(elevation * 20) + 800, 0, len(LUT) - 1).astype(np.int32)
    dx = cv.Sobel(elevation, cv.CV_32F, 1, 0, scale=1 / (8 * m.PITCH))
    dy = cv.Sobel(elevation, cv.CV_32F, 0, 1, scale=1 / (8 * m.PITCH))
    dot = (0.5 * (dx + dy) + 0.70710678) / np.sqrt(1 + dx * dx + dy * dy)
    light = np.clip(0.49 + 0.72 * dot, 0.42, 1.21)
    light[cv.erode(valid.astype(np.uint8), np.ones((3, 3), np.uint8)) == 0] = 1
    image = np.minimum(LUT[index] * light[:, :, None], 255).astype(np.uint8)
    image[~valid] = EMPTY
    return image


def tile_path(base, x, y, level, layer):
    return base / f"{level}/{layer}-{x}-{y}.jpg"


def jpeg(path, rgb):
    ok = cv.imwrite(
        str(path), np.ascontiguousarray(rgb[:, :, ::-1]), [cv.IMWRITE_JPEG_QUALITY, 92]
    )
    if not ok:
        raise OSError(path)


def write_base(folder, x, y, rgba, z, coarse):
    color = rgba[:3].transpose(1, 2, 0).copy()
    color[rgba[3] == 0] = EMPTY
    jpeg(tile_path(folder, x, y, 0, "rgb"), color)
    jpeg(tile_path(folder, x, y, 0, "z"), relief(z))
    # Data scripts, instead of fetch, allow a local file viewer without a server.
    meters = np.where(np.isfinite(coarse), np.rint(coarse * 10), -32768).astype("<i2")
    encoded = base64.b64encode(meters.tobytes()).decode("ascii")
    (folder / f"0/h-{x}-{y}.js").write_text(
        f'probe({x},{y},"{encoded}");\n', encoding="ascii"
    )


def reduce_tile(folder, coords, level, present):
    x, y = coords
    for layer in ("rgb", "z"):
        tile = np.full((m.SIDE, m.SIDE, 3), EMPTY, np.uint8)
        half = m.SIDE // 2
        for i in range(2):
            for j in range(2):
                key = (x * 2 + i, y * 2 + j)
                if key in present:
                    p = tile_path(folder, *key, level - 1, layer)
                    raw = cv.imread(str(p), cv.IMREAD_COLOR)
                    if raw is None or raw.shape != tile.shape:
                        raise ValueError(p)
                    tile[j * half : (j + 1) * half, i * half : (i + 1) * half] = (
                        cv.resize(raw, (half, half), interpolation=cv.INTER_AREA)[
                            :, :, ::-1
                        ]
                    )
        jpeg(tile_path(folder, x, y, level, layer), tile)


def build(out, workers=3):
    manifest = run.read(out / "verified.json")
    box = manifest["bounds_m"]
    with (out / "cells.csv").open(encoding="utf-8") as f:
        coords = [(int(row["grid_x"]), int(row["grid_y"])) for row in csv.DictReader(f)]
    folder = out / "tiles"
    (folder / "0").mkdir(parents=True, exist_ok=True)
    present = set()
    levels = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        with ExitStack() as stack:
            rgb, height, small = (
                stack.enter_context(r.rio.open(out / f))
                for f in (r.FULL, r.DSM, r.SMALL_Z)
            )
            tasks = deque()
            for i, xy in enumerate(coords, 1):
                window = r.window(xy, box)
                x, y = window.col_off // m.SIDE, window.row_off // m.SIDE
                present.add((x, y))
                tasks.append(
                    pool.submit(
                        write_base,
                        folder,
                        x,
                        y,
                        rgb.read(window=window),
                        height.read(1, window=window),
                        small.read(1, window=r.window(xy, box, 8)),
                    )
                )
                if len(tasks) >= 2 * workers:
                    tasks.popleft().result()
                if i % 200 == 0 or i == len(coords):
                    print(time.ctime(), i, "of", len(coords), "base tiles", flush=True)
            for task in tasks:
                task.result()
        levels.append(sorted(present))
        nlevels = math.ceil(
            math.log2(max(manifest["width"], manifest["height"]) / m.SIDE)
        )
        for level in range(1, nlevels + 1):
            (folder / str(level)).mkdir(exist_ok=True)
            parents = {(x // 2, y // 2) for x, y in present}
            futures = [
                pool.submit(reduce_tile, folder, xy, level, present)
                for xy in sorted(parents)
            ]
            for job in futures:
                job.result()
            present = parents
            levels.append(sorted(present))
            print(time.ctime(), "level", level, len(present), "tiles", flush=True)
    data = {
        "width": manifest["width"],
        "height": manifest["height"],
        "left": box[0],
        "north": box[3],
        "pitch": m.PITCH,
        "size": m.SIDE,
        "layers": levels,
        "colors": COLORS,
        "breaks": BREAKS,
    }
    run.save(out / "pyramid.json", data)
    page(out)


def page(out):
    template = Path(__file__).with_name("map.html").read_text(encoding="utf-8")
    content = json.dumps(run.read(out / "pyramid.json"), separators=(",", ":"))
    (out / "index.html").write_text(
        template.replace("/*PYRAMID*/null", content), encoding="utf-8"
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("out", type=Path)
    p.add_argument("--page-only", action="store_true")
    args = p.parse_args()
    cv.setNumThreads(1)
    if args.page_only:
        page(args.out)
    else:
        build(args.out)
