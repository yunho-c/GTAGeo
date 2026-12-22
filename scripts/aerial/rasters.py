"""Export aligned north-up orthophotos, surface models and per-pixel provenance."""

import argparse
import csv
import hashlib
import json
import time
from contextlib import ExitStack
from pathlib import Path

import rasterio as rio
from rasterio.enums import ColorInterp, Resampling
from rasterio.windows import Window

from . import mosaic as m
from . import oblique, run
from .views import FACES, cv2, np

CRS = rio.crs.CRS.from_wkt(
    'LOCAL_CS["GTA V local XY",LOCAL_DATUM["GTA V local origin",0],UNIT["metre",1],'
    'AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
)
FULL = "orthomosaic.tif"
DSM = "surface_z_m.tif"
SUPPORT = "support.tif"
SMALL = "orthomosaic_1m.tif"
SMALL_Z = "surface_z_m_1m.tif"
# name, downsample, dtype, band descriptions
PRODUCTS = (
    (FULL, 1, "uint8", ("red", "green", "blue", "valid")),
    (DSM, 1, "float32", ("surface_z_m",)),
    (SUPPORT, 1, "uint16", ("dominant_rgb_view", "nadir_depth_count")),
    (SMALL, 8, "uint8", ("red", "green", "blue", "valid")),
    (SMALL_Z, 8, "float32", ("mean_surface_z_m",)),
)


def bounds(cells):
    x, y = zip(*cells)
    return (
        min(x) * m.STEP,
        min(y) * m.STEP,
        (max(x) + 1) * m.STEP,
        (max(y) + 1) * m.STEP,
    )


def window(xy, box, factor=1):
    x, y = xy
    west, _, _, north = box
    side = m.SIDE // factor
    return Window(
        (x - west // m.STEP) * side, (north // m.STEP - 1 - y) * side, side, side
    )


def profile(box, factor, dtype, nbands):
    w, s, e, n = box
    pitch = factor * m.PITCH
    return dict(
        driver="GTiff",
        width=int((e - w) / pitch),
        height=int((n - s) / pitch),
        count=nbands,
        transform=rio.Affine(pitch, 0, w, 0, -pitch, n),
        crs=CRS,
        tiled=True,
        blockxsize=512,
        blockysize=512,
        dtype=dtype,
        bigtiff="YES" if factor == 1 else "IF_SAFER",
        compress="ZSTD",
        zstd_level=3,
        num_threads="2",
        predictor=3 if dtype == "float32" else 2,
        **({"nodata": np.nan} if dtype == "float32" else {}),
        **({"photometric": "RGB", "alpha": "YES"} if nbands == 4 else {}),
    )


def area_mean(data, valid, factor=8):
    """Use the original samples directly. Missing values have zero weight."""
    shape = (data.shape[1] // factor, data.shape[0] // factor)
    mask = cv2.resize(valid.astype(np.float32), shape, interpolation=cv2.INTER_AREA)
    if data.ndim == 3:
        data = np.where(valid[:, :, None], data, 0)
        mask = mask[:, :, None]
    else:
        data = np.where(valid, data, 0)
    mean = cv2.resize(data.astype(np.float32), shape, interpolation=cv2.INTER_AREA)
    return np.divide(mean, mask, out=np.full_like(mean, np.nan), where=mask > 0)


def rgba(rgb, known):
    result = np.empty((4, *known.shape), np.uint8)
    result[:3] = rgb.transpose(2, 0, 1)
    result[3] = known * 255
    return result


def products(tile):
    rgb, z, source, count = (tile[k] for k in ("rgb", "z", "source", "count"))
    valid = source > 0
    if np.any(valid & ~np.isfinite(z)) or np.any((count > 0) & ~np.isfinite(z)):
        raise ValueError("Missing depth for an observed pixel")
    avg = area_mean(rgb, valid)
    avg_z = area_mean(z, np.isfinite(z))
    reduced = rgba(
        np.clip(np.rint(np.nan_to_num(avg)), 0, 255).astype(np.uint8),
        np.isfinite(avg[:, :, 0]),
    )
    return {
        FULL: rgba(rgb, valid),
        DSM: z[None],
        SUPPORT: np.stack([source, count]),
        SMALL: reduced,
        SMALL_Z: avg_z[None],
    }


def summarize(tile):
    z, source, count = tile["z"], tile["source"], tile["count"]
    measured = np.isfinite(z)
    valid = source > 0
    recovered = valid & ((source - 1) % len(FACES) != 0)
    if not valid.any() or not measured.any():
        raise ValueError("Empty survey cell")
    return {
        "pixels": int(z.size),
        "rgb_valid": int(valid.sum()),
        "height_valid": int(measured.sum()),
        "multi_nadir": int(np.count_nonzero(count > 1)),
        "oblique_rgb": int(recovered.sum()),
        "oblique_height": int(np.count_nonzero(measured & (count == 0))),
        "min_z_m": float(np.nanmin(z)),
        "max_z_m": float(np.nanmax(z)),
    }


def checksum(arr):
    return hashlib.sha256(np.ascontiguousarray(arr)).hexdigest()


def make_files(root, work, out, cells, sha):
    box = bounds(cells)
    receipt = run.read(work / "fill.json")
    if (
        receipt["digest"] != run.read(work / "gaps.json")["digest"]
        or sha != run.read(work / "model.json")["frames_sha256"]
    ):
        raise ValueError("Mismatched work products")
    records = []
    with ExitStack() as stack:
        files = {}
        for name, scale, dtype, bands in PRODUCTS:
            ds = stack.enter_context(
                rio.open(out / name, "w", **profile(box, scale, dtype, len(bands)))
            )
            ds.descriptions = bands
            ds.update_tags(
                AREA_OR_POINT="Area",
                frames_sha256=sha,
                axes="X east, Y north, Z up, metres in GTA V local coordinates",
                source_index="catalog/frames.csv",
            )
            if name in (DSM, SMALL_Z):
                ds.set_band_unit(1, "m")
            if name == SUPPORT:
                ds.update_tags(
                    band1="One-based row in frames.csv, zero if no RGB",
                    band2="Distinct nadir height observations before oblique gap recovery",
                )
            files[name] = ds

        for xy in sorted(cells, key=lambda xy: (-xy[1], xy[0])):
            row = cells[xy]
            tile = oblique.merged(work, row)
            meta = dict(
                seq=int(row["seq"]), grid_x=xy[0], grid_y=xy[1], **summarize(tile)
            )
            arrays = products(tile)
            for name, scale, _, _ in PRODUCTS:
                a = arrays[name]
                files[name].write(a, window=window(xy, box, scale))
                meta[name + "_sha256"] = checksum(a)
            records.append(meta)
            if len(records) % 100 == 0 or len(records) == len(cells):
                print(time.ctime(), "wrote", len(records), "of", len(cells), flush=True)
    if sum(r["oblique_rgb"] for r in records) != receipt["recovered"]:
        raise ValueError("Incomplete oblique integration")
    with (out / "cells.csv").open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)
    run.save(
        out / "written.json",
        {
            "frames_sha256": sha,
            "cells_sha256": run.digest(out / "cells.csv"),
            "fill": receipt,
            "source": str(root.resolve()),
        },
    )


def overviews(out):
    for name, scale, _, _ in PRODUCTS:
        method = Resampling.nearest if name == SUPPORT else Resampling.average
        with rio.open(out / name, "r+") as ds:
            levels = [
                i
                for i in [2, 4, 8, 16, 32, 64, 128, 256]
                if min(ds.width, ds.height) // i >= 256
            ]
            if not levels:
                continue
            if (
                ds.overviews(1) != levels
                or ds.tags(ns="rio_overview").get("resampling") != method.name
            ):
                print(time.ctime(), "building overviews", name, levels, flush=True)
                ds.build_overviews(levels, method)
                ds.update_tags(ns="rio_overview", resampling=method.name)


def verify(out, cells, sha):
    """Read back every surveyed window at both resolutions. Check masks and grid registration."""
    state = run.read(out / "written.json")
    if (
        state["frames_sha256"] != sha
        or run.digest(out / "cells.csv") != state["cells_sha256"]
    ):
        raise ValueError("Source changed during export")
    with (out / "cells.csv").open(encoding="utf-8", newline="") as f:
        records = list(csv.DictReader(f))
    if len(records) != len(cells) or {int(r["seq"]) for r in records} != {
        int(r["seq"]) for r in cells.values()
    }:
        raise ValueError("Incomplete cell table")
    box = bounds(cells)
    with ExitStack() as stack:
        files = {}
        for name, scale, dtype, bands in PRODUCTS:
            ds = stack.enter_context(rio.open(out / name))
            files[name] = ds
            expected = profile(box, scale, dtype, len(bands))
            if (
                ds.transform != expected["transform"]
                or tuple(ds.bounds) != box
                or ds.width != expected["width"]
                or ds.height != expected["height"]
                or ds.count != len(bands)
                or ds.dtypes[0] != dtype
                or ds.crs is None
                or not ds.crs.to_wkt().startswith('LOCAL_CS["GTA V local XY"')
                or ds.descriptions != bands
                or (min(ds.width, ds.height) >= 512 and not ds.overviews(1))
            ):
                raise ValueError(f"Georeferencing or band error in {name}")
            if len(bands) == 4 and ds.colorinterp[-1] != ColorInterp.alpha:
                raise ValueError("Missing transparency")
            if dtype == "float32" and not np.isnan(ds.nodata):
                raise ValueError("Missing nodata value")
        for i, record in enumerate(records, 1):
            xy = int(record["grid_x"]), int(record["grid_y"])
            if int(record["seq"]) != int(cells[xy]["seq"]):
                raise ValueError("Cell order changed")
            for name, scale, _, _ in PRODUCTS:
                actual = files[name].read(window=window(xy, box, scale))
                if checksum(actual) != record[name + "_sha256"]:
                    raise ValueError(f"Readback failure for {name} at {xy}")
            if i % 200 == 0 or i == len(records):
                print(time.ctime(), "verified", i, "of", len(records), flush=True)
        full = files[FULL]
        width, height = full.width, full.height
        # Check the coarse footprint of every cell outside the survey.
        for name in (FULL, DSM):
            band = 4 if name == FULL else 1
            a = files[name].read(
                band,
                out_shape=(height // m.SIDE * 8, width // m.SIDE * 8),
                resampling=Resampling.nearest,
            )
            for y in range(height // m.SIDE):
                for x in range(width // m.SIDE):
                    if (box[0] // m.STEP + x, box[-1] // m.STEP - y - 1) not in cells:
                        region = a[8 * y : 8 * y + 8, 8 * x : 8 * x + 8]
                        if np.any(region if name == FULL else np.isfinite(region)):
                            raise ValueError(f"Missing area exported as valid {name}")
    summary = {
        key: sum(int(r[key]) for r in records)
        for key in (
            "pixels",
            "rgb_valid",
            "height_valid",
            "multi_nadir",
            "oblique_rgb",
            "oblique_height",
        )
    }
    summary.update(
        cells=len(cells),
        bounds_m=box,
        pixel_m=m.PITCH,
        width=width,
        height=height,
        lowest_z_m=min(float(r["min_z_m"]) for r in records),
        highest_z_m=max(float(r["max_z_m"]) for r in records),
        frames_sha256=sha,
        oblique_views=state["fill"]["views"],
        files={
            name: {
                "bytes": (out / name).stat().st_size,
                "pixel_m": scale * m.PITCH,
                "bands": bands,
            }
            for name, scale, _, bands in PRODUCTS
        },
    )
    run.save(out / "verified.json", summary)
    print(time.ctime(), json.dumps(summary), flush=True)
    return summary


def export(root, work, out, selected=None, *, tiff_only=False):
    _, cells, _, sha = m.catalog(root)
    if selected:
        cells = {xy: row for xy, row in cells.items() if int(row["seq"]) in selected}
    out.mkdir(parents=True, exist_ok=True)
    with rio.Env(
        GDAL_CACHEMAX=384 * 1024**2,
        GDAL_NUM_THREADS="3",
        COMPRESS_OVERVIEW="ZSTD",
        ZSTD_LEVEL_OVERVIEW="3",
        GDAL_TIFF_OVR_BLOCKSIZE="512",
    ):
        if not (out / "written.json").exists():
            if any((out / name).exists() for name, _, _, _ in PRODUCTS):
                raise FileExistsError("Select a fresh export directory")
            make_files(root, work, out, cells, sha)
        overviews(out)
        summary = verify(out, cells, sha)
    if not tiff_only:
        from . import jxl_map

        jxl_map.export(out)
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("work", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--cells", nargs="+", type=int)
    parser.add_argument(
        "--tiff-only", action="store_true", help="Skip the paired JPEG XL export"
    )
    args = parser.parse_args()
    cv2.setNumThreads(1)
    export(args.root, args.work, args.out, args.cells, tiff_only=args.tiff_only)
