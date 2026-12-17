# SPDX-License-Identifier: GPL-3.0-or-later
"""Query every other covered training station and compare it to the repaired High PLY."""
import argparse
import csv
import os
from pathlib import Path
import tempfile
import time

from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor, prepare_scene
from static_geometry.inputs import digest
from static_geometry.reference import check_file, checksum
from .benchmark import RADIUS, WIDTH, cells, guard, read
from .query import TileReader


def check(trial, args):
    result = read(trial / "result.json")
    seed = read(trial / "jobs.json")
    reader = TileReader(trial / "world", args.tool)
    profile = reader.receipt["profile"]
    baseline = Extractor(runtime(), args.reader, args.game, shader_table())
    if (profile["extractor"] != baseline.provenance() or result["width_m"] != WIDTH
            or result["radius_m"] != RADIUS):
        raise ValueError("Wrong reference reader, world or grid")
    covered = set().union(*(set(cells(xyz)) for xyz in seed.values()))
    queries, fresh = {}, {}
    with (args.archive / "stations.csv").open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["split"] != "train":
                continue
            xyz = [float(row[k]) for k in ("x_m", "y_m", "z_m")]
            key = digest(xyz)[:32]
            hits = set(cells(xyz))
            if key in seed or not hits <= covered:
                continue
            if row["mesh"] != f"scenes/{key}/high.ply":
                raise ValueError("Station centre mismatch")
            queries[key] = (row["station"], xyz, len(hits))
            if not (args.archive / "scenes" / key / "receipt.json").is_file():
                fresh[key] = xyz
    guard(args.root, args.controllers)
    with tempfile.TemporaryDirectory(dir=args.root) as temp:
        working = Path(temp)
        start = time.perf_counter()
        reader.ply(working / "ply", [v[1] for v in queries.values()])
        print(trial.name, len(queries), "additional queries", round(time.perf_counter()-start, 3),
              "s,", len(fresh), "require fresh comparisons", flush=True)
        if fresh:
            guard(args.root, args.controllers, heavy=True)
            stage = working / "baseline"
            stage.mkdir()
            baseline.extract(stage, fresh, RADIUS)
            for key, xyz in fresh.items():
                prepare_scene(stage / "scenes" / key, xyz, profile)
        for key, (station, xyz, count) in queries.items():
            source = "direct" if key in fresh else "archive"
            folder = (working / "baseline" if key in fresh else args.archive) / "scenes" / key
            receipt = read(folder / "receipt.json")
            if receipt["profile"] != digest(profile) or receipt["center"] != xyz:
                raise ValueError(f"Baseline changed for {station}")
            expected = receipt["files"]["high.ply"]
            check_file(folder / "high.ply", expected)
            actual = checksum(working / "ply" / (key + ".ply"))
            yield dict(case=result["case"], station=station, scene=key, source=source,
                       tiles=count, triangles=receipt["triangles"], expected=expected,
                       actual=actual, exact=actual == expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    for name in ("game", "reader", "tool", "archive", "controllers"):
        parser.add_argument("--" + name, type=Path, required=name != "controllers")
    args = parser.parse_args()
    if os.name == "nt":
        from scripts.run_mesh_atlas import pin_worker
        pin_worker()
        os.environ.update(DOTNET_PROCESSOR_COUNT="1", DOTNET_GCHeapHardLimit="30000000")
    if any(args.root.resolve().is_relative_to(p.resolve()) for p in
           (args.game, args.archive, args.controllers) if p):
        parser.error("Expected the separate benchmark folder")
    rows = [row for path in sorted(args.root.glob("*/result.json")) for row in check(path.parent, args)]
    if not rows:
        raise ValueError("No additional centres")
    with (args.root / "additional-cameras.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    failures = [r["station"] for r in rows if not r["exact"]]
    if failures:
        raise ValueError(f"PLY mismatches at {failures}")
    print(len(rows), "exact PLYs across", len(set(r["station"] for r in rows)), "distinct stations")
