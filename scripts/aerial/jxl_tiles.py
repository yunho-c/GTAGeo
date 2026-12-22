"""Export independently readable RGBA JPEG XL cells from a verified orthomosaic."""

import argparse
import csv
import hashlib
import math
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .. import atlas_media as media
from . import rasters as r
from . import run
from .jxl_map import decode_rgba as decode
from .jxl_map import pam_header
from .mosaic import PITCH, SIDE, STEP
from .production import frame_name
from .views import RGB_QUALITY, cv2, np


def encode(pam, quality):
    if not 1 <= quality <= 99:
        raise ValueError("Expected a lossy JPEG XL quality between 1 and 99")
    return media._run(
        "cjxl",
        pam,
        "-q",
        str(quality),
        "-e",
        str(media.EFFORT),
        "--alpha_distance=0",
        "--strip_alpha=0",
    )


def metrics(original, decoded):
    if original.shape != decoded.shape or not np.array_equal(
        original[..., 3], decoded[..., 3]
    ):
        raise ValueError("JPEG XL changed the image dimensions or alpha mask")
    mask = original[..., 3].copy()
    count = cv2.countNonZero(mask)
    if not count:
        raise ValueError("Empty survey mask")
    # Alpha is identical, so its residual contributes zero to the numerator.
    sse = round(cv2.norm(original, decoded, cv2.NORM_L2SQR, mask))
    return {"valid_pixels": count, "rgb_sse": sse, "rmse": math.sqrt(sse / (3 * count))}


def grid(root, ds, name=r.FULL):
    """Validate the same cell catalog for color and both surface resolutions."""
    if name not in (r.FULL, r.DSM, r.SMALL_Z):
        raise ValueError(f"Unsupported layer {name}")
    _, scale, dtype, bands = next(p for p in r.PRODUCTS if p[0] == name)
    state = run.read(root / "verified.json")
    written = run.read(root / "written.json")
    index = root / "cells.csv"
    with index.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    xy = [(int(a["grid_x"]), int(a["grid_y"])) for a in rows]
    box = r.bounds(xy)
    expected = r.profile(box, scale, dtype, len(bands))
    if (
        run.digest(index) != written["cells_sha256"]
        or written["frames_sha256"] != state["frames_sha256"]
        or ds.tags().get("frames_sha256") != state["frames_sha256"]
        or len(rows) != state["cells"]
        or len(set(xy)) != len(rows)
        or len({int(a["seq"]) for a in rows}) != len(rows)
        or tuple(ds.bounds) != box
        or list(box) != state["bounds_m"]
        or ds.transform != expected["transform"]
        or ds.dtypes != (dtype,) * len(bands)
        or ds.descriptions != bands
        or (name == r.FULL and ds.colorinterp[-1] != r.ColorInterp.alpha)
        or (
            name != r.FULL
            and (ds.units != ("m",) or ds.nodata is None or not np.isnan(ds.nodata))
        )
        or not ds.crs
        or not ds.crs.to_wkt().startswith('LOCAL_CS["GTA V local XY"')
    ):
        raise ValueError("Mismatched or unverified orthomosaic grid")
    plan = {
        "frames_sha256": state["frames_sha256"],
        "cells_sha256": written["cells_sha256"],
        "bounds_m": list(box),
        "tile_pixels": SIDE // scale,
        "tile_m": STEP,
        "pixel_m": PITCH * scale,
        "crs_wkt": ds.crs.to_wkt(),
        "pixel_centers": "x = west_m + (col + 0.5) * pixel_m, y = north_m - (row + 0.5) * pixel_m",
        "effort": media.EFFORT,
        "encoder_sha256": run.digest(Path(media.tool("cjxl"))),
        "cells": len(rows),
    }
    if name == r.FULL:
        plan.update(
            channels="uint8 RGBA, straight alpha, 0 missing and 255 valid. Ignore RGB at alpha 0.",
            alpha_distance=0,
            valid_pixels=state["rgb_valid"],
        )
    elif name == r.DSM:
        plan["valid_pixels"] = state["height_valid"]
    return plan, rows


def read_cell(ds, row, box, name=r.FULL):
    _, scale, _, bands = next(p for p in r.PRODUCTS if p[0] == name)
    x, y, seq = (int(row[k]) for k in ("grid_x", "grid_y", "seq"))
    window = r.window((x, y), box, scale)
    tiled = ds.read(window=window)
    if (
        tiled.shape != (len(bands), SIDE // scale, SIDE // scale)
        or r.checksum(tiled) != row[name + "_sha256"]
        or (name == r.FULL and int(row["rgb_valid"]) != cv2.countNonZero(tiled[3]))
        or (name == r.DSM and int(row["height_valid"]) != np.isfinite(tiled[0]).sum())
    ):
        raise ValueError(f"Source pixels changed at station {seq}")
    west, south, east, north = ds.window_bounds(window)
    if (west, south, east, north) != (
        x * STEP,
        y * STEP,
        (x + 1) * STEP,
        (y + 1) * STEP,
    ):
        raise ValueError(f"Source grid mismatch at station {seq}")
    record = {
        "seq": seq,
        "grid_x": x,
        "grid_y": y,
        "west_m": int(west),
        "south_m": int(south),
        "east_m": int(east),
        "north_m": int(north),
        "pixel_m": PITCH * scale,
        "source_sha256": row[name + "_sha256"],
        "file": frame_name(seq) + ".jxl",
    }
    if name == r.FULL:
        return record, np.ascontiguousarray(np.moveaxis(tiled, 0, -1))
    return record, tiled[0]


def write_verified(path, data):
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(f"Existing tile differs at {path}")
    else:
        tmp = path.with_suffix(".partial")
        tmp.write_bytes(data)
        if tmp.read_bytes() != data:
            raise OSError(f"Tile readback failure at {tmp}")
        # Only the newly encoded tile can move into the published set.
        tmp.rename(path)
    return {
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def publish(dest, quality, record, rgba, pam):
    data = encode(pam, quality)
    scores = metrics(rgba, decode(data))
    return {
        **record,
        "quality": quality,
        **write_verified(dest / record["file"], data),
        **scores,
    }


def encode_cell(destinations, record, rgba):
    pam = pam_header(SIDE, SIDE) + rgba.tobytes()
    return [publish(folder, q, record, rgba, pam) for q, folder in destinations.items()]


def write_index(folder, plan, rows):
    rows = sorted(rows, key=lambda row: row["seq"])
    count = sum(row["valid_pixels"] for row in rows)
    if (
        len(rows) != plan["cells"]
        or not count
        or count != plan.get("valid_pixels", count)
    ):
        raise ValueError("Incomplete coverage")
    if {p.name for p in folder.glob("*.jxl")} != {row["file"] for row in rows}:
        raise ValueError("Unexpected tile inventory")
    for row in rows:
        if run.digest(folder / row["file"]) != row["sha256"]:
            raise ValueError(f"Damaged tile {row['file']}")
    index = folder / "tiles.csv"
    tmp = index.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(index)
    return {
        **plan,
        "valid_pixels": count,
        "index_sha256": run.digest(index),
        "bytes": sum(row["bytes"] for row in rows),
    }


def finish(folder, plan, rows):
    summary = write_index(folder, plan, rows)
    count = summary["valid_pixels"]
    rmse = math.sqrt(sum(row["rgb_sse"] for row in rows) / (3 * count))
    result = {
        **summary,
        "quality": rows[0]["quality"],
        "rgb_rmse": rmse,
        "rgb_psnr_db": 20 * math.log10(255 / rmse) if rmse else None,
    }
    run.save(folder / "manifest.json", result)
    print(folder, result["bytes"], "bytes, RGB RMSE", rmse, flush=True)


def prepare(folder, plan):
    stamp = folder / "plan.json"
    if folder.exists():
        if run.read(stamp) != plan:
            raise ValueError(f"Different source or encoder in {folder}")
    else:
        folder.mkdir(parents=True)
        run.save(stamp, plan)


def export(root, out, qualities, workers):
    if (
        not qualities
        or len(set(qualities)) != len(qualities)
        or any(not 1 <= q < 100 for q in qualities)
        or workers < 1
    ):
        raise ValueError("Use unique lossy qualities and at least one worker")
    destinations = {q: out / f"q{q}" for q in qualities}
    results = {q: [] for q in qualities}
    started = time.monotonic()
    with (
        r.rio.open(root / r.FULL) as ds,
        ThreadPoolExecutor(max_workers=workers) as pool,
    ):
        plan, rows = grid(root, ds)
        for q, folder in destinations.items():
            prepare(folder, {**plan, "quality": q})
        # Bounded queue. All GDAL reads happen on the caller thread.
        pending = deque()

        def collect():
            for item in pending.popleft().result():
                results[item["quality"]].append(item)
            n = len(results[qualities[0]])
            if n == 1 or n % 32 == 0 or n == len(rows):
                print(
                    time.ctime(),
                    n,
                    "/",
                    len(rows),
                    f"{time.monotonic() - started:.1f}s",
                    flush=True,
                )

        for row in rows:
            if len(pending) >= workers * 2:
                collect()
            record, rgba = read_cell(ds, row, plan["bounds_m"])
            pending.append(pool.submit(encode_cell, destinations, record, rgba))
        while pending:
            collect()
    for q, folder in destinations.items():
        finish(folder, plan, results[q])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("orthomap", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--quality", nargs="+", type=int, default=[RGB_QUALITY])
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    export(args.orthomap, args.out, args.quality, args.workers)


if __name__ == "__main__":
    main()
