"""Paired aerial resolution test. Both frames must have identical rays at matching UVs."""

import argparse
import csv
import itertools
import json
from pathlib import Path

if __package__:
    from .archive import verify
    from .ortho import rgb_coordinates
    from .run import read, save
else:
    from archive import verify
    from ortho import rgb_coordinates
    from run import read, save

import cv2
import numpy as np


def profiles(image, x, y, nx, ny, scale):
    # Common coordinates are pixel centres on the 1024 grid. Bilinear sampling is
    # deliberate: the result describes visible edge width under the same viewer.
    along = np.linspace(-4, 4, 81, dtype=np.float32)
    u = (x[:, None] + 0.5 + nx[:, None] * along) * scale - 0.5
    v = (y[:, None] + 0.5 + ny[:, None] * along) * scale - 0.5
    return cv2.remap(image, u.astype("f"), v.astype("f"), cv2.INTER_LINEAR)


def edge_widths(samples):
    left = samples[:, :11].mean(axis=1)
    right = samples[:, -11:].mean(axis=1)
    contrast = right - left
    rel = (samples - left[:, None]) / np.maximum(contrast[:, None], 1.0)
    keep = (
        (contrast >= 50)
        & (np.ptp(samples[:, :11], axis=1) < 15)
        & (np.ptp(samples[:, -11:], axis=1) < 15)
        & (np.abs(np.diff(rel, axis=1)).sum(axis=1) < 1.65)
    )
    crossings = []
    for level in (0.1, 0.5, 0.9):
        at = np.argmax(rel >= level, axis=1)
        before = rel[np.arange(len(rel)), np.maximum(0, at - 1)]
        after = rel[np.arange(len(rel)), at]
        crossings.append(
            (at - 1 + (level - before) / np.maximum(after - before, 1.0e-5)) * 0.1 - 4
        )
        keep &= at > 0
    width = crossings[2] - crossings[0]
    return (
        width,
        crossings[1],
        contrast,
        keep & (np.abs(crossings[1]) <= 1.0) & (width > 0),
    )


def paired_edges(low, high, *, locations=False):
    """Compare matched, isolated step edges with similar contrast at both resolutions."""
    average = (
        low + cv2.resize(high, low.shape[::-1], interpolation=cv2.INTER_AREA)
    ) * 0.5
    blur = cv2.GaussianBlur(average, (7, 7), 1)
    dx, dy = [
        cv2.Sobel(blur, cv2.CV_32F, i, 1 - i, ksize=3, scale=0.125) for i in (1, 0)
    ]
    strength = np.hypot(dx, dy)
    mask = (strength >= 13) & (strength == cv2.dilate(strength, np.ones((5, 5), "u1")))
    y, x = np.nonzero(mask[6:-6, 6:-6])
    y += 6
    x += 6
    if not len(x):
        return np.empty((0, 6 if locations else 2))
    nx, ny = dx[y, x] / strength[y, x], dy[y, x] / strength[y, x]
    a, ca, da, ka = edge_widths(profiles(low, x, y, nx, ny, 1))
    b, cb, db, kb = edge_widths(profiles(high, x, y, nx, ny, 2))
    valid = (
        ka
        & kb
        & (np.abs(ca - cb) < 0.45)
        & (np.abs(da - db) < 0.2 * np.maximum(da, db))
    )
    columns = (a, b, x, y, nx, ny) if locations else (a, b)
    return np.column_stack([col[valid] for col in columns])


def depth_steps(depth, locations):
    """Signed depth differences either side of each RGB edge, in metres."""
    x, y, nx, ny = locations.T
    scale = len(depth) / 1024
    samples = []
    for offset in (-3, 3):
        su = (x + offset * nx + 0.5) * scale - 0.5
        sv = (y + offset * ny + 0.5) * scale - 0.5
        u, v = su, sv
        # Invert the forward RGB map at the two profile endpoints.
        for _ in range(5):
            ru, rv = rgb_coordinates(u, v, len(depth))
            u, v = u + (su - ru), v + (sv - rv)
        z = depth[np.rint(v).astype(int), np.rint(u).astype(int)]
        samples.append(np.where(z > 0, z, np.nan))
    return samples[1] - samples[0]


def summarize(values):
    arr = np.array(values, dtype=float)
    return {
        label: round(float(v), 5)
        for label, v in zip(
            ("p10", "median", "p90", "mean"),
            [*np.percentile(arr, [10, 50, 90]), arr.mean()],
        )
    }


def camera_match(low, high):
    if (
        low["size"] != 1024
        or high["size"] != 2048
        or low["plan_sha256"] != high["plan_sha256"]
        or low["seq"] != high["seq"]
    ):
        raise ValueError("Unmatched resolution pair")
    a, b = low["camera"], high["camera"]
    np.testing.assert_allclose(
        a["camera_to_world"], b["camera_to_world"], rtol=0, atol=0.001
    )
    transform = np.array([[2, 0, 0.5], [0, 2, 0.5], [0, 0, 1]])
    np.testing.assert_allclose(transform @ a["K"], b["K"], rtol=0, atol=0.002)
    if low["settle_ms"] != high["settle_ms"]:
        raise ValueError("Settling intervals differ")


def pair(a, b):
    low, high = verify(a), verify(b)
    camera_match(low, high)
    left, right = [
        cv2.imread(str(p / "rgb.jpg"), cv2.IMREAD_GRAYSCALE).astype("f") for p in [a, b]
    ]
    area = cv2.resize(right, (1024, 1024), interpolation=cv2.INTER_AREA)
    (dx, dy), resp = cv2.phaseCorrelate(
        left.copy(), area.copy(), cv2.createHanningWindow((1024, 1024), cv2.CV_32F)
    )
    matched = paired_edges(left, right, locations=True)
    edges = matched[:, :2]
    # A resize of the original frame establishes how much our edge test rewards
    # a larger file when the renderer did no extra work.
    control = paired_edges(
        left, cv2.resize(left, (2048, 2048), interpolation=cv2.INTER_LINEAR)
    )
    z, z2 = [cv2.imread(str(p / "z_m.exr"), -1) for p in (a, b)]
    dz = depth_steps(z, matched[:, 2:])
    dz2 = depth_steps(z2, matched[:, 2:])
    steps = edges[(np.abs(dz) >= 3) & (np.abs(dz2) >= 3) & (dz * dz2 > 0)]
    complete = (
        cv2.resize((z2 > 0).astype("f"), (1024, 1024), interpolation=cv2.INTER_AREA)
        == 1
    )
    z2 = cv2.resize(z2, (1024, 1024), interpolation=cv2.INTER_AREA)
    ok = (z > 0) & complete
    row = low["planned"]
    rec = {
        "seq": low["seq"],
        "zone": row["zone"],
        "fov": int(row["fov_deg"]),
        "x_m": float(row["world_x_m"]),
        "y_m": float(row["world_y_m"]),
        "dx_px": round(dx, 3),
        "dy_px": round(dy, 3),
        "phase_response": round(resp, 3),
        "mean_gray_difference": round(float(np.mean(abs(left - area))), 3),
        "shared_z_fraction": round(float(ok.mean()), 5),
        "depth_within_1m": round(float(np.mean(abs(z2[ok] - z[ok]) <= 1)), 5)
        if ok.any()
        else None,
        "edges": len(edges),
        "depth_edges": len(steps),
        "depth_edge_ratio": None,
        "edge_1024_px": None,
        "edge_2048_in_1024_px": None,
        "edge_ratio": None,
        "upsample_ratio": None,
    }
    if len(steps) >= 5:
        u, v = np.median(steps, axis=0)
        rec["depth_edge_ratio"] = round(float(u / v), 4)
    if len(control) >= 5:
        u, v = np.median(control, axis=0)
        rec["upsample_ratio"] = round(float(u / v), 4)
    if len(edges) >= 5:
        u, v = np.median(edges, axis=0)
        rec.update(
            edge_1024_px=round(float(u), 4),
            edge_2048_in_1024_px=round(float(v), 4),
            edge_ratio=round(float(u / v), 4),
        )
    for cap in (low, high):
        size = cap["size"]
        rec[f"ms_{size}"] = cap["total_ms"]
        rec[f"checkpoint_{size}"] = cap["checkpoint"]
        rec[f"session_{size}"] = cap["session"]
        rec[f"valid_{size}"] = round(cap["valid_fraction"], 5)
        rec[f"median_cm_{size}"] = round(
            100 * cap["median_depth_m"] / cap["camera"]["K"][0][0], 3
        )
    return rec


def analyze(root):
    names = [
        {p.name for p in (root / size).glob("aerial_*") if p.is_dir()}
        for size in ("1024", "2048")
    ]
    if not names[0] or names[0] != names[1]:
        raise ValueError("Missing resolution pairs")
    # A common prefix of two interrupted passes is not a complete pilot.
    for size, found in zip(("1024", "2048"), names):
        expected = {
            f"aerial_{int(row['seq']):07}"
            for f in (root / size).glob("flight-*.json")
            for row in read(f)["source"]["records"]
        }
        if not expected or found != expected:
            raise ValueError(
                f"Missing or extra {size} views relative to the flight plans"
            )
    data = [pair(root / "1024" / n, root / "2048" / n) for n in sorted(names[0])]
    with (root / "comparison.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(data[0]))
        writer.writeheader()
        writer.writerows(data)
    output = {}
    for key in ["all", 60, 90, *sorted({r["zone"] for r in data})]:
        subset = [r for r in data if key in ("all", r["zone"], r["fov"])]
        if not subset:
            continue
        stats = {
            "frames": len(subset),
            "edges": sum(r["edges"] for r in subset),
            "depth_edges": sum(r["depth_edges"] for r in subset),
            "depth_edge_frames": sum(r["depth_edge_ratio"] is not None for r in subset),
            "edge_frames": sum(r["edge_ratio"] is not None for r in subset),
        }
        for k in (
            "ms_1024",
            "ms_2048",
            "edge_1024_px",
            "edge_2048_in_1024_px",
            "edge_ratio",
            "depth_edge_ratio",
            "upsample_ratio",
            "valid_1024",
            "valid_2048",
            "mean_gray_difference",
            "depth_within_1m",
            "median_cm_1024",
            "median_cm_2048",
        ):
            values = [r[k] for r in subset if r[k] is not None]
            if values:
                stats[k] = summarize(values)
        stats["max_abs_shift"] = max(
            max(abs(r["dx_px"]), abs(r["dy_px"])) for r in subset
        )
        output[str(key)] = stats
    for n in (1024, 2048):
        intervals = [
            b[f"checkpoint_{n}"] - a[f"checkpoint_{n}"]
            for a, b in itertools.pairwise(data)
            if a[f"session_{n}"] == b[f"session_{n}"]
        ]
        if intervals:
            output["all"][f"interval_s_{n}"] = summarize(intervals)
        output["all"][f"frame_bytes_{n}"] = sum(
            p.stat().st_size for p in (root / str(n)).glob("aerial_*/*") if p.is_file()
        )
        for flight in (root / str(n)).glob("flight-*.json"):
            f = read(flight)
            if f.get("captured"):
                output.setdefault("sessions", {})[flight.stem] = {
                    "first_frame_s": round(
                        min(r["checkpoint"] for r in f["frames"]) - f["start"], 3
                    ),
                    "last_frame_s": round(
                        max(r["checkpoint"] for r in f["frames"]) - f["start"], 3
                    ),
                    "closed_s": round(f["closed"] - f["start"], 3),
                }
    save(root / "comparison.json", output)
    template = Path(__file__).with_name("view.html").read_text(encoding="utf-8")
    embedded = json.dumps(data, allow_nan=False).replace("<", r"\u003c")
    (root / "index.html").write_text(
        template.replace("/*ROWS*/[]", embedded), encoding="utf-8"
    )
    print(json.dumps(output["all"], indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    analyze(parser.parse_args().root)
