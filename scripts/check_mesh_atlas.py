# SPDX-License-Identifier: GPL-3.0-or-later
"""Check O16W baseline visits and PLY coverage after the mesh worker's checksum pass."""
from collections import Counter, defaultdict
import csv
import os
from pathlib import Path
import re
import statistics

from scripts.run_mesh_atlas import (RUN, STATIC, catalog, destination, mapping, now, pin_worker,
                                    publish, read, station_id, table)
from static_geometry import Reference
from static_geometry.inputs import digest
from static_geometry.reference import check_file, checksum


def ply_size(path, triangles):
    with path.open("rb") as stream:
        header, sep, _ = stream.read(512).partition(b"end_header\n")
        size = os.fstat(stream.fileno()).st_size
    vertices = re.search(rb"\nelement vertex (\d+)\n", header)
    faces = re.search(rb"\nelement face (\d+)\n", header)
    if (not header.startswith(b"ply\nformat binary_little_endian 1.0\n") or not sep
            or not vertices or not faces or int(faces[1]) != triangles or triangles < 1):
        raise ValueError(f"Invalid triangle count or PLY header at {path}")
    count = int(vertices[1])
    if count < 3 or len(header) + len(sep) + 12 * count + 17 * triangles != size:
        raise ValueError(f"Invalid PLY length at {path}")
    return count, size


def check_table(path, expected):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if rows != [{k: str(v) for k, v in row.items()} for row in expected]:
        raise ValueError(f"Rows differ from the ordered source catalogue at {path}")


def inventory(root, rows, sources):
    verified = read(root / "geometry-complete.json")
    locations, visits = mapping(rows)
    for name, expected in (("stations.csv", locations), ("sequences.csv", visits)):
        check_file(root / name, verified["tables"][name])
        check_table(root / name, expected)
    index = Reference(root).index
    metrics = {}
    needed, views, sizes, files = set(), Counter(), Counter(), Counter()
    for i, (row, loc) in enumerate(zip(rows, locations, strict=True), 1):
        sid, key = row["station_id"], station_id(row)
        scene = index["scenes"][key]
        if scene["center"] != row["baseline_center"]:
            raise ValueError(f"Changed centre at {sid}")
        for condition in sources[row["station"]]:
            identity = ["atlas", sid, condition]
            entry = index["views"][digest(identity)[:32]]
            if entry["key"] != identity or entry["scene"] != key:
                raise ValueError(f"Unexpected view association for {identity}")
            views[condition] += 1
        path = root / loc["mesh"]
        vertices, size = ply_size(path, scene["triangles"])
        receipt = read(path.parent / "receipt.json")
        needed.update(receipt["textures"])
        meta = read(path.parent / "scene.json")
        if meta.get("fragmentPose") != "intact-bind-v1" or meta["center"] != scene["center"]:
            raise ValueError(f"Invalid fragment metadata at {sid}")
        parts = {k: meta["counts"].get(k, 0) for k in
                 ("fragment_rigid", "fragment_skin_bind", "unsupported_fragment_pose")}
        metrics[sid] = dict(**loc, vertices=vertices, triangles=scene["triangles"], groups=scene["groups"],
                            ply_bytes=size, ply_sha256=receipt["files"]["high.ply"],
                            textures=len(receipt["textures"]), traced_panels=len(scene["traced_panels"]),
                            wire_mesh=f"scenes/{key}/wire.ply" if scene["traced_panels"] else "", **parts)
        with os.scandir(path.parent) as entries:
            for item in entries:
                if item.is_file():
                    files["scenes"] += 1
                    sizes["scenes"] += item.stat().st_size
        if i % 500 == 0:
            print(now(), i, "centres", flush=True)
    with os.scandir(root / "textures") as entries:
        for item in entries:
            if item.is_file() and item.name.endswith(".dds"):
                needed.discard(item.name[:-4])
                files["textures"] += 1
                sizes["textures"] += item.stat().st_size
    if needed or views.total() != verified["original_views"] or len(metrics) != verified["stations"]:
        raise ValueError("Missing textures or incomplete station/view coverage")

    sequences = defaultdict(list)
    for visit in visits:
        sequences[visit["scene"]].append(visit)
    summaries = []
    for sequence, entries in sorted(sequences.items()):
        ids = {v["station_id"] for v in entries}
        splits = {v["split"] for v in entries}
        if len(splits) != 1:
            raise ValueError(f"Mixed splits for sequence {sequence}")
        summaries.append(dict(sequence=sequence, split=splits.pop(), parts=len({v["part"] for v in entries}),
                              runs=len({(v["part"], v["run"]) for v in entries}), visits=len(entries),
                              stations=len(ids), station_triangles=sum(metrics[k]["triangles"] for k in ids),
                              ply_bytes=sum(metrics[k]["ply_bytes"] for k in ids)))
    stations = list(metrics.values())
    totals = {k: sum(m[k] for m in stations) for k in
              ("triangles", "vertices", "ply_bytes", "traced_panels", "fragment_rigid",
               "fragment_skin_bind", "unsupported_fragment_pose")}
    report = dict(checked=now(), centres=len(stations), splits=Counter(m["split"] for m in stations),
                  visits=len(visits), runs=sum(r["runs"] for r in summaries), sequences=len(summaries),
                  sequences_by_split=Counter(r["split"] for r in summaries), original_views=views,
                  median_station_triangles=statistics.median(m["triangles"] for m in stations),
                  files=files, bytes=sizes, **totals)
    table(root / "station-metrics.csv", stations)
    table(root / "sequence-summary.csv", summaries)
    report["tables"] = {name: checksum(root / name) for name in
                        ("sequence-summary.csv", "sequences.csv", "stations.csv", "station-metrics.csv")}
    publish(root / "coverage.json", report)
    return report


if __name__ == "__main__":
    pin_worker()
    base = destination()
    live = Path(os.environ["LOCALAPPDATA"]) / "GTAGeo" / STATIC
    print(inventory(base / RUN, *catalog(base, live)))
