# SPDX-License-Identifier: GPL-3.0-or-later
"""Resolve GTAGeo metadata rows and atlas records without writing into capture trees."""
import csv
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
import re


DEFAULT_HOUR = 11  # The daylight capture and the shared PLY/GLB preview.


def checked_hour(hour):
    if type(hour) is not int or not 0 <= hour < 24:
        raise ValueError(f"Expected a GTA hour in 0..23, got {hour!r}")
    return hour


def capture_hour(clock):
    if clock is None:
        return DEFAULT_HOUR
    if not isinstance(clock, str) or not re.fullmatch(r"[0-9]{2}:[0-5][0-9](?::[0-5][0-9])?", clock):
        raise ValueError(f"Expected a GTA clock in HH:MM or HH:MM:SS, got {clock!r}")
    return checked_hour(int(clock[:2]))


def digest(value):
    data = json.dumps(value, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def center(xyz):
    if not isinstance(xyz, list) or len(xyz) != 3 or not all(
            type(n) in (int, float) and math.isfinite(n) for n in xyz):
        raise ValueError("Expected three finite camera coordinates")
    return [float(x) if x else 0.0 for x in xyz]


def atlas_key(record):
    station, condition = record["station_id"], record["condition"]
    if not all(isinstance(s, str) and s.strip() for s in (station, condition)):
        raise ValueError("Missing atlas station or condition")
    return ["static" if record.get("static_scene") else "atlas", station, condition]


def view_key(run, name):
    if not name:
        raise ValueError("Expected a metadata file key")
    return ["metadata", run, name.replace("\\", "/")]


@dataclass
class Source:
    path: Path
    key: list
    xyz: list
    camera: dict
    fingerprint: str
    review: bool = False
    hour: int = DEFAULT_HOUR

    @property
    def is_atlas(self):
        return self.key[0] in ("atlas", "static")

    @property
    def uncalibrated(self):
        return self.is_atlas and self.camera["samples"] in ([], [None] * 6)

    @property
    def scene_id(self):
        return digest(self.xyz)[:32]

    @property
    def view_id(self):
        return digest(self.key)[:32]

    @property
    def projection_id(self):
        # Time archetypes change on the hour. Weather, RGB and depth do not affect this key.
        return digest([self.xyz, self.camera, self.hour])[:32]


def atlas_source(path):
    record = json.loads(path.read_text(encoding="utf-8-sig"))
    key = atlas_key(record)
    xyz = center(record["ground_center"])
    # Retain only fields used for ray generation. Load large metadata again only for scoring.
    camera = dict(ground_center=xyz, views=[
        dict(heading=v["heading"], camera={k: v["camera"][k] for k in ("K", "resolution", "camera_to_world")})
        for v in record.get("views", [])[:6]],
        samples=[d.get("samples") for d in record.get("depth_projections", [])])
    return Source(path, key, xyz, camera, digest(record),
                  bool(record.get("pose_review") or record.get("needs_review")),
                  capture_hour(record.get("requested_clock")))


def metadata_sources(path, folders):
    rows = {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=";")
        if not {"file", "position"}.issubset(reader.fieldnames or ()):
            raise ValueError(f"Missing file or position column in {path}")
        for row in reader:
            key = view_key(path.parent.name, row["file"])
            if not folders or key[-1].partition("/")[0] in folders:
                rows[key[-1]] = row  # Same latest-record rule as process_metadata.py.
    for name, row in sorted(rows.items()):
        xyz = center(json.loads(row["position"]))
        camera = {k: json.loads(row[k]) for k in ("K", "rotation") if row.get(k)}
        yield Source(path, view_key(path.parent.name, name), xyz, camera, digest(row),
                     hour=capture_hour(row.get("time") or None))


def records(path):
    if path.is_file():
        if path.name == "capture.json" or path.suffix.lower() == ".csv":
            return [path]
    elif path.is_dir():
        for name in ("capture.json", "metadata.csv"):
            if (path / name).is_file():
                return [path / name]
        runs = path if path.name == "street-runs" else path / "street-runs"
        if runs.is_dir():
            complete = sorted(f.parent / "metadata.csv" for f in runs.glob("*/complete") if f.is_file())
            if complete:
                return complete
        if path.name.startswith("station-"):
            patterns = ("*/capture.json",)
        else:
            patterns = ("station-*/capture.json", "station-*/*/capture.json",
                        "daylight/station-*/capture.json", "augmentation-*/station-*/*/capture.json")
        found = sorted(f for pattern in patterns for f in path.glob(pattern))
        if found:
            return found
    raise ValueError(f"No metadata.csv or atlas captures at {path}")


def collect(paths, folders):
    unique = {}
    for path in paths:
        count = 0
        for file in records(Path(path).resolve()):
            entries = [atlas_source(file)] if file.name == "capture.json" else metadata_sources(file, folders)
            for item in entries:
                previous = unique.setdefault(item.view_id, item)
                if previous.fingerprint != item.fingerprint:
                    raise ValueError(f"Conflicting source records for {item.key}")
                count += 1
        if not count:
            raise ValueError(f"No selected cameras in {path}")
    return list(unique.values())
