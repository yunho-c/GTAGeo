"""North-up pilot rasters from the measured, nadir-only camera model.

No triangulation between source pixels. Keep the highest measured layer and
preserve holes, the number of contributing cameras, and inter-view height range.
"""

import argparse
from collections import defaultdict
from pathlib import Path

if __package__:
    from .archive import check_pose, verify
    from .run import save
else:
    from archive import check_pose, verify
    from run import save
import cv2
import numpy as np

# Same screen-space distortion as scripts/restitch_atlas_rgb.py. For the 60°
# view, radius is still measured relative to half of the rendered screen.
K1, K2 = 0.01034, 0.00214


def rgb_coordinates(u, v, side):
    center = (side - 1) / 2
    dx, dy = u - center, v - center
    r2 = (dx * dx + dy * dy) / (side / 2) ** 2
    factor = 1 + r2 * (K1 + K2 * r2)
    return center + dx * factor, center + dy * factor


def camera_params(camera):
    x, y, z = np.asarray(camera["camera_to_world"])[:3, 3]
    return tuple(map(float, (x, y, z, camera["K"][0][0], camera["K"][0][2])))


def splat(height, depth, camera, west, north, pitch):
    """Unproject axial depth onto a horizontal grid, with a local z-buffer.

    Approximate each sample as a horizontal pixel footprint. Bound support
    to two cells either side and never interpolate across a depth boundary.
    """
    x, y, z, focal, center = camera_params(camera)
    h, w = height.shape
    x0, y0 = (x - west) / pitch, (north - y) / pitch
    u = np.arange(depth.shape[1], dtype="f")[None, :] - center
    for start in range(0, depth.shape[0], 128):
        d = depth[start : start + 128]
        v = np.arange(start, start + len(d), dtype="f")[:, None] - center
        scale = d / (focal * pitch)
        # Pixel coordinates use the upper left corner as (0,0).
        gx, gy = x0 + u * scale, y0 + v * scale
        radius = np.clip(0.5 * scale, 0.5, 2.0)
        ix = np.ceil(gx - 0.5 - radius).astype("i")
        iy = np.ceil(gy - 0.5 - radius).astype("i")
        valid = (d > 0) & (d <= camera["far_clip"])
        steps = int(np.ceil(radius.max() * 2))
        for j in range(steps):
            jj = iy + j
            keep = valid & (jj >= 0) & (jj < h) & (jj + 0.5 < gy + radius)
            if not keep.any():
                continue
            for i in range(steps):
                ii = ix + i
                inside = keep & (ii >= 0) & (ii < w) & (ii + 0.5 < gx + radius)
                if inside.any():
                    np.maximum.at(height, (jj[inside], ii[inside]), z - d[inside])


def sample_rgb(result, source, best, top, layer, folder, rec, west, north, pitch):
    """Prefer central, well-sampled color among views of the upper surface."""
    side = rec["size"]
    x, y, z, focal, center = camera_params(rec["camera"])
    image = cv2.imread(str(folder / "rgb.jpg"))
    for start in range(0, len(source), 128):
        rows = slice(start, start + 128)
        j, i = np.nonzero(np.isfinite(layer[rows]) & (layer[rows] >= top[rows] - 0.20))
        if not len(i):
            continue
        j += start
        d = z - layer[j, i]
        u = center + ((i.astype("f") + 0.5) * pitch - (x - west)) * focal / d
        v = center + ((j.astype("f") + 0.5) * pitch - (north - y)) * focal / d
        u, v = rgb_coordinates(u, v, side)
        good = (u >= 0) & (u <= side - 1) & (v >= 0) & (v <= side - 1)
        # Angular distance from the principal ray, plus a penalty for coarse GSD.
        score = ((u - center) ** 2 + (v - center) ** 2) / focal**2 + 0.25 * d / (
            focal * pitch
        )
        keep = good & (score < best[j, i])
        if not keep.any():
            continue
        j, i, u, v = j[keep], i[keep], u[keep], v[keep]
        source[j, i] = rec["seq"]
        best[j, i] = score[keep]
        # remap's axes must be shorter than 32767.
        for batch in range(0, len(i), 30000):
            chunk = slice(batch, batch + 30000)
            values = cv2.remap(image, u[chunk, None], v[chunk, None], cv2.INTER_LINEAR)
            result[j[chunk], i[chunk], :3] = values[:, 0, :]
        result[j, i, 3] = 255


def block(frames, out):
    planned = [r["planned"] for _, r in frames]
    cells = {(int(r["grid_x"]), int(r["grid_y"])) for r in planned}
    nx, ny = len({x for x, y in cells}), len({y for x, y in cells})
    if len(cells) != 8 or len(frames) != 8 or nx != 4 or ny != 2:
        raise ValueError("Expected one complete 4-by-2 pilot block")
    xmin, ymax = min(x for x, y in cells), max(y for x, y in cells)
    if cells != {(xmin + i, ymax - j) for i in range(nx) for j in range(ny)}:
        raise ValueError("Pilot block is not contiguous")
    step = int(planned[0]["grid_m"])
    size = frames[0][1]["size"]
    pitch = 2 * step / size
    west, north = xmin * step, (ymax + 1) * step
    shape = (ny * size // 2, nx * size // 2)
    top = np.full(shape, -np.inf, dtype="f")
    bottom = np.full(shape, np.inf, dtype="f")
    source = np.zeros(shape, dtype="uint16")
    count = np.zeros(shape, dtype="uint8")
    layers = []
    for folder, rec in frames:
        if rec["size"] != size or not (0 < rec["seq"] <= 65535):
            raise ValueError("Incompatible frame")
        check_pose(rec["camera"], rec["planned"], size)
        d = cv2.imread(str(folder / "z_m.exr"), -1)
        layer = np.full_like(top, -np.inf)
        splat(layer, d, rec["camera"], west, north, pitch)
        valid = np.isfinite(layer)
        count += valid
        np.minimum(bottom, layer, out=bottom, where=valid)
        np.maximum(top, layer, out=top)
        layers.append(layer)
    del layer, d, valid
    top[count == 0] = np.nan
    span = top - bottom
    span[count < 2] = np.nan
    del bottom
    result = np.zeros((*shape, 4), dtype="uint8")
    best = np.full(shape, np.inf, dtype="f")
    for (folder, rec), layer in zip(frames, layers):
        sample_rgb(result, source, best, top, layer, folder, rec, west, north, pitch)
    del best, layers, layer
    out.mkdir(parents=True, exist_ok=True)
    transform = [pitch, 0, 0, -pitch, west + pitch / 2, north - pitch / 2]
    for name, a in (
        ("rgb.png", result),
        ("surface_z_m.exr", top),
        ("source.png", source),
        ("view_count.png", count),
        ("height_span_m.exr", span),
    ):
        p = out / name
        if not cv2.imwrite(str(p), a) or not np.array_equal(
            cv2.imread(str(p), -1), a, equal_nan=True
        ):
            raise OSError("Raster did not round-trip: " + name)
        if name.endswith(".png"):
            p.with_suffix(".pgw").write_text(
                "\n".join(map(str, transform)) + "\n", encoding="ascii"
            )
    info = {
        "crs": "GTA V local XYZ metres, +Y north",
        "width": shape[1],
        "height": shape[0],
        "pixel_m": pitch,
        "world_file": transform,
        "source_ids": [r["seq"] for _, r in frames],
        "color_radial": [K1, K2],
        "observed": float((count > 0).mean()),
        "rgb_valid": float((result[:, :, 3] > 0).mean()),
        "multi_view": float((count >= 2).mean()),
        "span_over_1m_in_overlap": float((span[count >= 2] > 1).mean())
        if (count >= 2).any()
        else None,
    }
    save(out / "model.json", info)
    return info


def render(root, size):
    groups = defaultdict(list)
    for folder in sorted((root / str(size)).glob("aerial_*")):
        rec = verify(folder)
        p = rec["planned"]
        groups[p["zone"], int(p["fov_deg"])].append((folder, rec))
    if not groups:
        raise ValueError("No archived views")
    for (zone, angle), frames in groups.items():
        if not zone.isalnum():
            raise ValueError("Invalid block name")
        out = root / "ortho" / str(size) / f"{zone}-{angle}"
        info = block(frames, out)
        print(
            out.name,
            f"RGB {info['rgb_valid']:.2%}, multiple views {info['multi_view']:.2%}",
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--size", type=int, choices=(1024, 2048), required=True)
    args = parser.parse_args()
    render(args.root, args.size)
