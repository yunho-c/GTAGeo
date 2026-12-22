"""Encode signed surface elevations as independently readable millimetre JPEG XL tiles."""

import argparse
import math
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import numpy as np

from .. import atlas_media as media
from . import run

BIAS = 1 << 23
ENCODING = {
    "codec": "jxl-height-mm24-v1",
    "units": "mm",
    "geometry": "absolute GTA world Z",
    "bias_mm": BIAS,
    "invalid_code": 0,
    "quantization": "nearest millimetre, ties to even",
    "planes": ["low16", "high8"],
    "layout": "vertical",
    "modular_lossless": True,
    "decode": "code = low16 + high8 * 65536. For code > 0, metres = (code - bias_mm) / 1000. Otherwise NaN.",
}


def pack_height(z):
    """Offset signed millimetres before splitting. Code 0 alone means missing."""
    if z.ndim != 2 or not z.size or z.dtype != np.float32 or np.isinf(z).any():
        raise ValueError("Expected a float32 heightmap with NaN for missing samples")
    missing = np.isnan(z)
    mm = z.astype(np.float64)
    mm[missing] = 0
    mm *= 1000
    np.rint(mm, out=mm)
    if mm.min() <= -BIAS or mm.max() >= BIAS:
        raise ValueError("Height outside signed millimetre range")
    code = mm.astype(np.int32) + BIAS
    code[missing] = 0
    return np.vstack(((code & 65535).astype(np.uint16), (code >> 16).astype(np.uint16)))


def unpack_height(planes):
    """Return float64 world Z in metres, preserving missing samples as NaNs."""
    code = media.unpack_range_mm(planes)
    z = (code - BIAS).astype(np.float64) / 1000
    z[code == 0] = np.nan
    return z


def decode(data):
    """Decode a jxl-height-mm24-v1 tile. Use the height manifest to identify this format."""
    return unpack_height(media._decode(data, "pgm"))


def encode(z):
    return media._encode(pack_height(z), ".pgm", "-m", "1", "-d", "0")


def measure(z, data):
    """Check every integer and report quantization error against the source floats."""
    planes = media._decode(data, "pgm")
    code = media.unpack_range_mm(planes)
    valid = np.isfinite(z)
    if not np.array_equal(code > 0, valid):
        raise ValueError("Height mask or dimensions changed")
    # Compare at the integer scale to avoid a second float32 rounding step.
    error = z.astype(np.float64) * 1000
    error[~valid] = 0
    mm = code - BIAS
    mm[~valid] = 0
    if not np.array_equal(np.rint(error), mm):
        raise ValueError("JPEG XL changed quantized heights")
    error -= mm
    worst = float(np.abs(error).max())
    if worst > 0.5:
        raise ValueError("Height residual exceeds half a millimetre")
    return {
        "valid_pixels": int(valid.sum()),
        "negative_source_pixels": int(np.count_nonzero(z < 0)),
        "zero_source_pixels": int(np.count_nonzero(z == 0)),
        "valid_zero_mm_pixels": int(np.count_nonzero(code == BIAS)),
        "max_abs_mm": worst,
        "sse_mm2": float(np.square(error).sum()),
    }


def publish(folder, record, z):
    from .jxl_tiles import write_verified

    data = encode(z)
    scores = measure(z, data)
    return {**record, **scores, **write_verified(folder / record["file"], data)}


def finish(folder, plan, records):
    from .jxl_tiles import write_index

    report = write_index(folder, plan, records)
    report.update(
        max_abs_mm=max(a["max_abs_mm"] for a in records),
        rmse_mm=math.sqrt(
            math.fsum(a["sse_mm2"] for a in records) / report["valid_pixels"]
        ),
    )
    for key in ("negative_source_pixels", "zero_source_pixels", "valid_zero_mm_pixels"):
        report[key] = sum(a[key] for a in records)
    run.save(folder / "manifest.json", report)
    print(folder, report["bytes"], "bytes, RMSE mm", report["rmse_mm"], flush=True)


def export(root, out, workers):
    from . import jxl_tiles as tiles
    from . import rasters as r

    if workers < 1:
        raise ValueError("Expected at least one worker")
    started = time.monotonic()
    layers = {r.DSM: out / "12.5cm", r.SMALL_Z: out / "1m"}
    plans, sources = {}, {}
    results = {name: [] for name in layers}
    with ExitStack() as stack:
        cells = None
        for name, dest in layers.items():
            ds = sources[name] = stack.enter_context(r.rio.open(root / name))
            plan, rows = tiles.grid(root, ds, name)
            if cells is not None and rows != cells:
                raise ValueError("Mismatched surface grids")
            cells = rows
            plan.update(source=name, band=ds.descriptions[0], encoding=ENCODING)
            plans[name] = plan
            tiles.prepare(dest, plan)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            pending = deque()

            def collect():
                pair = pending.popleft()
                for name, task in pair.items():
                    results[name].append(task.result())
                n = len(results[r.DSM])
                if n == 1 or n % 64 == 0 or n == len(cells):
                    print(
                        time.ctime(),
                        n,
                        "/",
                        len(cells),
                        f"{time.monotonic() - started:.1f}s",
                        flush=True,
                    )

            for row in cells:
                if len(pending) >= workers * 2:
                    collect()
                pair = {}
                for name, folder in layers.items():
                    record, height = tiles.read_cell(
                        sources[name], row, plans[name]["bounds_m"], name
                    )
                    pair[name] = pool.submit(publish, folder, record, height)
                pending.append(pair)
            while pending:
                collect()
    for name, folder in layers.items():
        finish(folder, plans[name], results[name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("orthomap", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    media.cv2.setNumThreads(1)
    export(args.orthomap, args.out, args.workers)


if __name__ == "__main__":
    main()
