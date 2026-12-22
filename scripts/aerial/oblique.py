"""Find measured oblique samples for gaps in the nadir mosaic. Never overwrite valid nadir data."""

import argparse
import hashlib
import math
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from numba import njit

from . import mosaic as m
from . import run
from .views import cv2, np

BEARINGS = {"N": (0, 1), "E": (1, 0), "S": (0, -1), "W": (-1, 0)}
C = math.cos(math.radians(35))
S = math.sin(math.radians(35))
RADIUS = 2
EXTENT = (2 * RADIUS + 1) * m.SIDE
BLOCK = 8


@njit(nogil=True, cache=True)
def recover(
    depth,
    bgr,
    alt,
    focal,
    far,
    pitch,
    hx,
    hy,
    code,
    lookup,
    active,
    ref,
    zout,
    weight,
    color,
    src,
):
    """Forward project rays near a query, then check the inverse at its cell center.

    hx,hy is the horizontal heading in the east/north world frame.
    Input pixel axes are right and down. Image and raster rows increase south.
    """
    n = depth.shape[0]
    c = (n - 1) * 0.5
    width = lookup.shape[0]
    mid = (width - 1) * 0.5
    for v in range(n):
        b = (v - c) / focal
        fwd = S - b * C
        drop = C + b * S
        for u in range(n):
            a = (u - c) / focal
            # Exclude grazing observations beyond about 50 degrees from vertical.
            if a * a + fwd * fwd > 1.44 * drop * drop:
                continue
            d = depth[v, u]
            if not 0 < d <= far:
                continue
            x = mid + (hx * fwd + hy * a) * d / pitch
            y = mid + (-hy * fwd + hx * a) * d / pitch
            if (
                x < 0
                or y < 0
                or x >= width
                or y >= width
                or not active[int(y) // BLOCK, int(x) // BLOCK]
            ):
                continue
            z = alt - d * drop
            foot = d / (focal * pitch)
            along = min(2.5, 0.5 * foot / drop + 0.2)
            across = min(2.5, 0.5 * foot * (1.0 + abs(a) * S / drop) + 0.2)
            rx, ry = (along, across) if hx else (across, along)
            for j in range(
                max(0, math.ceil(y - ry)), min(width, math.floor(y + ry) + 1)
            ):
                for i in range(
                    max(0, math.ceil(x - rx)), min(width, math.floor(x + rx) + 1)
                ):
                    k = lookup[j, i] - 1
                    if k < 0:
                        continue
                    known = np.isfinite(ref[k])
                    if known and abs(z - ref[k]) > m.Z_TOLERANCE:
                        continue
                    dz = alt - (ref[k] if known else z)
                    forward = ((i - mid) * hx - (j - mid) * hy) * pitch
                    right = ((i - mid) * hy + (j - mid) * hx) * pitch
                    axial = forward * S + dz * C
                    if axial <= 0:
                        continue
                    pu = right * focal / axial
                    pv = (dz * S - forward * C) * focal / axial
                    if abs(pu + c - u) > 0.75 or abs(pv + c - v) > 0.75:
                        continue
                    r2 = (pu * pu + pv * pv) * (2.0 / n) ** 2
                    radial = 1.0 + r2 * (m.K1 + m.K2 * r2)
                    uu = c + pu * radial
                    vv = c + pv * radial
                    if not (0 <= uu < n - 1 and 0 <= vv < n - 1):
                        continue
                    # Use the upper measured return for missing Z. Quantize
                    # comparison only so tie breaking is order independent.
                    score = 1.0 / (
                        1.0 + foot + (forward * forward + right * right) / (dz * dz)
                    )
                    if known:
                        score /= 1.0 + abs(z - ref[k]) * 4
                    else:
                        score += math.floor(z / m.Z_TOLERANCE)
                    if src[k] and weight[k] >= score:
                        continue
                    ix, iy = int(uu), int(vv)
                    fx, fy = uu - ix, vv - iy
                    for channel in range(3):
                        t = 2 - channel
                        p0 = (1.0 - fx) * bgr[iy, ix, t] + fx * bgr[iy, ix + 1, t]
                        p1 = (1.0 - fx) * bgr[iy + 1, ix, t] + fx * bgr[
                            iy + 1, ix + 1, t
                        ]
                        color[k, channel] = round((1.0 - fy) * p0 + fy * p1)
                    src[k] = code
                    zout[k] = ref[k] if known else z
                    weight[k] = score


def targets(work, cells, selected=None):
    """Stable sparse index, including pixels with depth but no visible color."""

    def read_gaps(item):
        xy, row = item
        with np.load(work / "nadir" / m.tile_name(row), allow_pickle=False) as f:
            idx = np.flatnonzero(f["source"] == 0).astype(np.int32)
            height = f["z"].ravel()[idx]
        return xy, idx, height

    gaps = {}
    h = hashlib.sha256()
    total = 0
    todo = [
        (xy, row)
        for xy, row in cells.items()
        if not selected or int(row["seq"]) in selected
    ]
    with ThreadPoolExecutor(max_workers=3) as pool:
        for xy, idx, z in pool.map(read_gaps, todo):
            h.update(np.asarray([*xy, len(idx)], dtype="<i4").tobytes())
            h.update(idx.tobytes())
            h.update(z.tobytes())
            if len(idx):
                gaps[xy] = (total, idx, z)
                total += len(idx)
    return gaps, total, h.hexdigest()


def nearby(xy, gaps):
    x, y = xy
    for dy in range(-RADIUS, RADIUS + 1):
        for dx in range(-RADIUS, RADIUS + 1):
            if (x + dx, y + dy) in gaps:
                yield dx, dy, gaps[x + dx, y + dy]


def donate(root, plan, hashes, xy, row, gaps, dest):
    group = list(nearby(xy, gaps))
    n = sum(len(ix) for _, _, (_, ix, _) in group)
    lookup = np.zeros((EXTENT, EXTENT), np.int32)
    active = np.zeros((EXTENT // BLOCK, EXTENT // BLOCK), np.uint8)
    ids = np.empty(n, np.int32)
    ref = np.empty(n, np.float32)
    offset = 0
    for dx, dy, (base, idx, z) in group:
        x = idx % m.SIDE + (RADIUS + dx) * m.SIDE
        y = idx // m.SIDE + (RADIUS - dy) * m.SIDE
        active[y // BLOCK, x // BLOCK] = 1
        sl = slice(offset, offset + len(idx))
        ids[sl] = np.arange(base, base + len(idx))
        ref[sl] = z
        lookup[y, x] = np.arange(offset + 1, offset + len(idx) + 1)
        offset += len(idx)
    active = cv2.dilate(active, np.ones((3, 3), np.uint8))
    out_z = np.empty(n, np.float32)
    rank = np.empty(n, np.float32)
    out_rgb = np.empty((n, 3), np.uint8)
    source = np.zeros(n, np.uint16)
    exposures = 0
    for face, (hx, hy) in BEARINGS.items():
        if not any(dx * hx + dy * hy >= 0 for dx, dy, _ in group):
            continue
        bgr, depth, camera = m.read_camera(root, plan, hashes, row, face)
        exposures += 1
        recover(
            depth,
            bgr,
            float(camera["camera_to_world"][2][3]),
            float(camera["K"][0][0]),
            float(camera["far_clip"]),
            m.PITCH,
            hx,
            hy,
            m.view_code(int(row["seq"]), face),
            lookup,
            active,
            ref,
            out_z,
            rank,
            out_rgb,
            source,
        )
    valid = source != 0
    m.write_tile(
        dest,
        {
            "ids": ids[valid],
            "z": out_z[valid],
            "rgb": out_rgb[valid],
            "rank": rank[valid],
            "source": source[valid],
            "exposures": np.int32(exposures),
        },
    )
    return exposures


def process(root, work, workers=3, selected=None):
    plan, cells, hashes, sha = m.catalog(root)
    if run.read(work / "model.json")["frames_sha256"] != sha:
        raise ValueError("Incorrect nadir inputs")
    patches = work / "oblique"
    patches.mkdir(exist_ok=True)
    print(time.ctime(), "Locating gaps", flush=True)
    gaps, size, digest = targets(work, cells, selected)
    model = {
        "stage": "oblique-v1",
        "gaps": size,
        "digest": digest,
        "frames_sha256": sha,
    }
    if (work / "gaps.json").exists() and run.read(work / "gaps.json") != model:
        raise ValueError("Nadir coverage changed")
    run.save(work / "gaps.json", model)
    todo = [
        (xy, row)
        for xy, row in cells.items()
        if any(nearby(xy, gaps)) and not (patches / m.tile_name(row)).exists()
    ]
    print(time.ctime(), size, "targets", len(todo), "donor stations", flush=True)

    def work_one(x):
        xy, row = x
        return donate(root, plan, hashes, xy, row, gaps, patches / m.tile_name(row))

    start = time.monotonic()
    exposures = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, n in enumerate(pool.map(work_one, todo), 1):
            exposures += n
            if i == 1 or i % 20 == 0 or i == len(todo):
                print(
                    time.ctime(),
                    i,
                    "/",
                    len(todo),
                    "views",
                    exposures,
                    "s",
                    round(time.monotonic() - start, 1),
                    flush=True,
                )
    return combine(work, cells, gaps, size)


def combine(work, cells, gaps, size):
    z = np.zeros(size, np.float32)
    rank = np.full(size, -np.inf, np.float32)
    rgb = np.zeros((size, 3), np.uint8)
    src = np.zeros(size, np.uint16)
    exposures = 0
    for xy, row in cells.items():
        if not any(nearby(xy, gaps)):
            continue
        data = m.read_tile(work / "oblique" / m.tile_name(row))
        exposures += int(data["exposures"])
        idx = data["ids"]
        valid = data["rank"] > rank[idx]
        keep = idx[valid]
        rank[keep] = data["rank"][valid]
        src[keep] = data["source"][valid]
        z[keep] = data["z"][valid]
        rgb[keep] = data["rgb"][valid]
    out = work / "fill"
    out.mkdir(exist_ok=True)
    for xy, (base, idx, _) in gaps.items():
        r = slice(base, base + len(idx))
        ok = src[r] != 0
        m.write_tile(
            out / m.tile_name(cells[xy]),
            {"idx": idx[ok], "z": z[r][ok], "rgb": rgb[r][ok], "source": src[r][ok]},
        )
    report = {
        "targets": size,
        "views": exposures,
        "recovered": int(np.count_nonzero(src)),
        "digest": run.read(work / "gaps.json")["digest"],
    }
    print(time.ctime(), report, flush=True)
    run.save(work / "fill.json", report)
    return report


def merged(work, row):
    fname = m.tile_name(row)
    tile = m.read_tile(work / "nadir" / fname)
    if (work / "fill" / fname).is_file():
        fill = m.read_tile(work / "fill" / fname)
        yy, xx = np.divmod(fill["idx"], m.SIDE)
        if np.any(tile["source"][yy, xx] != 0):
            raise ValueError("Overwriting a measured nadir sample")
        original = tile["z"][yy, xx]
        if np.any(np.isfinite(original) & (original != fill["z"])):
            raise ValueError("Overwriting a measured height")
        for name in ("z", "rgb", "source"):
            tile[name][yy, xx] = fill[name]
    return tile


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("root", type=Path)
    p.add_argument("work", type=Path)
    p.add_argument("--cells", type=int, nargs="+")
    p.add_argument("--workers", type=int, choices=range(1, 9), default=3)
    args = p.parse_args()
    cv2.setNumThreads(1)
    process(args.root, args.work, args.workers, args.cells)
