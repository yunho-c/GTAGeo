"""Validate synchronized camera samples and publish metric aerial frames atomically."""

import argparse
import csv
import math
import os
import shutil
import tempfile
from pathlib import Path

os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
import cv2
import numpy as np

if __package__:
    from .run import digest, read, save
else:
    from run import digest, read, save


def axial_depth(raw, projection):
    """Use the frame's GPU projection. Zero denotes missing depth."""
    b, a = projection["device_depth_offset"], projection["device_depth_scale"]
    if not (math.isfinite(a) and math.isfinite(b) and a > 0 and b <= 1e-8):
        raise ValueError("Invalid depth coefficients")
    if (
        raw.dtype != np.float32
        or not np.isfinite(raw).all()
        or raw.min() < 0
        or raw.max() > 1
    ):
        raise ValueError("Invalid device depth")
    z = np.divide(a, raw - b, out=np.zeros_like(raw), where=raw > 0)
    if not (np.isfinite(z).all() and np.any(z > 0)):
        raise ValueError("No valid surface")
    return z


BEARINGS = {"D": 0, "N": 0, "E": -90, "S": 180, "W": 90}


def rotation(face):
    """Columns are OpenCV right, down and forward in GTA world coordinates."""
    yaw = math.radians(BEARINGS[face])
    tilt = math.radians(0 if face == "D" else 35)
    c, s = math.cos(yaw), math.sin(yaw)
    right = np.array([c, s, 0.0])
    forward = np.array([-s * math.sin(tilt), c * math.sin(tilt), -math.cos(tilt)])
    return np.column_stack((right, np.cross(forward, right), forward))


def check_pose(camera, row, n, face="D"):
    f = 0.5 * n / math.tan(math.radians(float(row["fov_deg"])) / 2)
    c = (n - 1) / 2
    K = [[f, 0, c], [0, f, c], [0, 0, 1]]
    target = np.eye(4)
    target[:3, :3] = rotation(face)
    target[:3, 3] = [
        float(row[k]) for k in ("world_x_m", "world_y_m", "camera_world_z_m")
    ]
    if camera["resolution"] != [n, n] or camera["depth_encoding"] != "hardware_depth":
        raise ValueError("Unexpected camera or dimensions")
    np.testing.assert_allclose(camera["K"], K, rtol=0, atol=0.002)
    np.testing.assert_allclose(camera["camera_to_world"], target, rtol=0, atol=0.001)


def verify(directory):
    rec = read(directory / "capture.json")
    if set(rec["sha256"]) != {"rgb.jpg", "stencil.png", "z_m.exr"}:
        raise ValueError(f"Incomplete archive {directory}")
    for filename, expected in rec["sha256"].items():
        if digest(directory / filename) != expected:
            raise ValueError(f"Damaged archive {directory}/{filename}")
    return rec


def timing_ms(marker):
    values = [int(v) for v in marker.read_text().strip().split(",")]
    if len(values) != 4 or values != sorted(values) or values[0] < 0 or values[-1] <= 0:
        raise ValueError(f"Invalid checkpoint {marker}")
    return values


def archive(flight, out, *, checkpoint=None, rejected=None):
    """Archive a closed flight, or one published marker while others are in flight.

    Only the closed-flight pass may publish a session manifest. A live call is
    restricted to the requested zero-based route index, after its atomic rename.
    """
    manifest = read(flight / "flight.json")
    n = manifest["size"]
    if checkpoint is None and not (flight / "closed.json").is_file():
        raise ValueError("Wait for the game worker to finish")
    records = manifest["records"]
    if checkpoint is not None:
        if checkpoint < 0 or checkpoint >= len(records):
            raise IndexError("Invalid flight index")
        records = [records[checkpoint]]
    with (flight / "metadata.csv").open(encoding="utf-8-sig") as f:
        metadata = {
            r["file"].replace(chr(92), "/").split("/")[-1]: r
            for r in csv.DictReader(f, delimiter=";")
        }
    source = flight / "aerial-view"
    dest = out / str(n)
    dest.mkdir(parents=True, exist_ok=True)

    def publish(row):
        name = f"aerial_{int(row['seq']):07}"
        marker = source / (name + ".ready")
        if not marker.exists():
            return None
        folder = dest / name
        prefix = source / name
        if folder.exists():
            rec = verify(folder)
            if (
                rec["plan_sha256"] != manifest["sha256"]
                or rec["session"] != flight.name
            ):
                raise ValueError(f"Conflicting prior capture in {folder}")
        else:
            camera = read(Path(str(prefix) + "_camera.json"))
            proj = read(Path(str(prefix) + "_projection.json"))
            check_pose(camera, row, n)
            rgb = cv2.imread(str(prefix) + "_rgb.jpg", cv2.IMREAD_COLOR)
            stencil = cv2.imread(str(prefix) + "_stencil.png", cv2.IMREAD_UNCHANGED)
            raw = cv2.imread(str(prefix) + "_depth.exr", cv2.IMREAD_UNCHANGED)
            if (
                rgb is None
                or rgb.shape != (n, n, 3)
                or raw is None
                or raw.shape != (n, n)
                or stencil is None
                or stencil.shape != (n, n)
            ):
                raise ValueError(f"Capture size mismatch for {prefix}")
            z = axial_depth(raw, proj)
            samples = (source / (name + "_static.csv")).read_text().strip().split(",")
            if (
                len(samples) != 8
                or int(samples[4]) != 1
                or int(samples[5]) < 1
                or float(samples[7]) > 0.01
            ):
                raise ValueError(f"Static scene check failed at {name}: {samples}")
            timing = timing_ms(marker)
            meta = metadata[name]
            if meta["time"] != "11:00:00" or meta["weather"].lower() != "extrasunny":
                raise ValueError(f"Lighting mismatch at {name}: {meta}")
            if abs(float(meta["FOV"]) - float(row["fov_deg"])) > 0.001:
                raise ValueError(f"FOV mismatch at {name}")
            rec = {
                "seq": int(row["seq"]),
                "plan_sha256": manifest["sha256"],
                "session": flight.name,
                "planned": row,
                "size": n,
                "camera": camera,
                "gpu_projection": proj,
                "observed": meta,
                "static": samples,
                "settle_ms": manifest["settle_ms"],
                "checkpoint": marker.stat().st_mtime,
                "move_ms": timing[0],
                "settled_ms": timing[1],
                "readback_ms": timing[2],
                "total_ms": timing[3],
                "valid_fraction": float(np.mean(z > 0)),
                "rgb_std": float(cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY).std()),
                "median_depth_m": float(np.median(z[z > 0])),
                "stencil_classes": int(np.count_nonzero(np.bincount(stencil.ravel()))),
            }
            if not rec["rgb_std"] > 0:
                raise ValueError(f"Flat RGB image at {name}")
            with tempfile.TemporaryDirectory(dir=dest) as temp:
                stage = Path(temp) / "publish"
                stage.mkdir()
                for suffix in ("rgb.jpg", "stencil.png"):
                    shutil.copyfile(source / (name + "_" + suffix), stage / suffix)
                depth = stage / "z_m.exr"
                if not cv2.imwrite(str(depth), z) or not np.array_equal(
                    z, cv2.imread(str(depth), -1)
                ):
                    raise OSError("Depth did not round-trip")
                rec["sha256"] = {p.name: digest(p) for p in sorted(stage.iterdir())}
                save(stage / "capture.json", rec)
                stage.rename(folder)
            verify(folder)
        return rec

    catalog = []
    for row in records:
        try:
            rec = publish(row)
        except (
            ValueError,
            KeyError,
            AssertionError,
            FileNotFoundError,
            cv2.error,
        ) as exc:
            # A previously published conflict or damaged output requires inspection.
            # A bad incoming measurement can be flown again independently.
            if rejected is None or (dest / f"aerial_{int(row['seq']):07}").exists():
                raise
            rejected[int(row["seq"])] = str(exc)
            continue
        if rec is not None:
            catalog.append(rec)
    if checkpoint is not None:
        if not catalog:
            raise ValueError("Frame has not been checkpointed")
        return catalog
    completed = flight / "captured.json"
    if completed.exists() and len(catalog) + len(rejected or {}) != len(
        manifest["records"]
    ):
        raise ValueError("Completed flight is missing checkpoints")
    save(
        dest / (flight.name + ".json"),
        {
            "source": manifest,
            "start": read(flight / "launch.json")["time"],
            "captured": read(completed)["time"] if completed.exists() else None,
            "closed": read(flight / "closed.json")["time"],
            "archive_depth": {"file": "z_m.exr", "encoding": "axial_m", "missing": 0},
            "rejected": rejected or {},
            "frames": catalog,
        },
    )
    print(f"{n}: archived and read back {len(catalog)} of {len(manifest['records'])}")
    return catalog


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("flight", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    archive(args.flight, args.output)
