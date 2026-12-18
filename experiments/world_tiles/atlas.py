# SPDX-License-Identifier: GPL-3.0-or-later
"""Build an instanced O16W store and compare every station PLY with the repaired atlas."""
import argparse
from collections import Counter
import csv
from itertools import batched
import os
from pathlib import Path
import subprocess
import tempfile
import time

from scripts.run_mesh_atlas import STATIC, destination, guard, now, pin_worker, publish, table
from static_geometry.__main__ import runtime, shader_table
from static_geometry.inputs import center, digest
from static_geometry.reference import Reference, check_file, checksum
from .benchmark import RADIUS, WIDTH, cells, read, seal, volume
from .build_reader import V1_WORLD
from .query import TileReader


def stations(root, index, coverage):
    """Use only the verified station catalogue. Static photography can still be in progress."""
    for name in ("stations.csv", "station-metrics.csv"):
        check_file(root / name, coverage["tables"][name])
    with (root / "station-metrics.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (len(rows) != 4256 or len(rows) != coverage["centres"] or
            Counter(r["split"] for r in rows) != {"train": 4021, "test": 235}):
        raise ValueError("Expected the complete repaired O16W station plan")
    jobs = {}
    for i, row in enumerate(rows, 1):
        xyz = center([float(row[k]) for k in ("x_m", "y_m", "z_m")])
        key = digest(xyz)[:32]
        scene = index["scenes"][key]
        if (key in jobs or row["station"] != f"station-{i:05d}" or row["mesh"] != f"scenes/{key}/high.ply"
                or scene["center"] != xyz or scene["triangles"] != int(row["triangles"])):
            raise ValueError(f"Invalid association at {row['station']}")
        jobs[key] = xyz
    return rows, jobs


def check_profile(root, game, tool, profile):
    """A newer checkout may use different archives and different visibility rules."""
    build = read(root / "build-info.json")
    reader = read(tool.with_name("reader.json"))
    source = profile["extractor"]
    if (not build["revision"].startswith("0913ecc") or build["source"] != reader["Extract.cs"] or
            build["reader"] != source["extractor"] or reader["CodeWalker.Core.dll"] != source["codewalker"]
            or profile["radius_m"] != RADIUS or profile["glb"] or profile["ranges"]):
        raise ValueError("Expected the 0913ecc reference and its matching tiled reader")
    check_file(tool, reader["TileTool.dll"])
    check_file(tool.with_name("CodeWalker.Core.dll"), source["codewalker"])
    if reader["World.cs"] != V1_WORLD:
        raise ValueError("The repaired reference needs the pinned v1 reader")
    check_file(shader_table(), source["shaders"])
    for name, expected in source["legacy_inventory"].items():
        info = (game / name).stat()
        if [info.st_size, info.st_mtime_ns] != expected:
            raise ValueError(f"Game archive changed at {name}")
    return reader


def publish_progress(path, data):
    """A Windows status reader can temporarily prevent the atomic rename."""
    for attempt in range(21):
        try:
            publish(path, data)
            return
        except PermissionError:
            if attempt == 20:
                raise
            time.sleep(.1)


def ready(args, state, **progress):
    while True:
        reason = None
        if (args.output / "stop-after-batch").exists():
            reason = "stopped"
        elif args.controllers:
            base = destination()
            if not args.archive.parent.samefile(base) or not args.output.parent.samefile(base):
                raise ValueError("Expected the O16W atlas directories on the verified volume")
            reason = guard(base, args.output, args.controllers / STATIC)
        publish_progress(args.output / "status.json", dict(state=reason or state, updated=now(),
                                                          pid=os.getpid(), **progress))
        if not reason:
            return
        if reason == "stopped":
            raise SystemExit(0)
        time.sleep(30)


def build_world(args, jobs, profile):
    out = args.output
    world = out / "world"
    if not world.exists():
        ready(args, "building tiles", stations=len(jobs))
        with tempfile.TemporaryDirectory(dir=out, prefix=".building-") as folder:
            stage = Path(folder) / "world"
            t = time.perf_counter()
            run = subprocess.run([runtime(), args.tool, "build", stage, out / "centers.json",
                                  str(RADIUS), str(WIDTH), args.game, shader_table()],
                                 check=True, text=True, stdout=subprocess.PIPE)
            elapsed = time.perf_counter() - t
            print(now(), run.stdout.strip(), round(elapsed, 2), "s", flush=True)
            check_profile(args.archive, args.game, args.tool, profile)
            ready(args, "verifying tile files")
            t = time.perf_counter()
            seal(stage, profile, args.tool)
            publish(out / "timings.json", dict(build_s=elapsed, verify_s=time.perf_counter()-t,
                                              inventory=run.stdout.strip()))
            stage.rename(world)
    else:
        ready(args, "rechecking tiles")
        TileReader(world, args.tool).verify()
    reader = TileReader(world, args.tool)
    if reader.receipt["profile"] != profile:
        raise ValueError("Reference and tile profiles differ")
    expected = {f"{x}_{y}" for xyz in jobs.values() for x, y in cells(xyz)}
    actual = {p.stem for p in (world / "tiles").glob("*.json")}
    if actual != expected:
        raise ValueError(f"Unexpected tile inventory: missing {expected-actual}, extra {actual-expected}")
    return reader, len(actual)


def compare(archive, rows, reader, xyz):
    """Hash real bytes on both sides. Retain both digests even if a reconstruction differs."""
    results = []
    with tempfile.TemporaryDirectory() as temp:
        start = time.perf_counter()
        paths = reader.ply(Path(temp) / "ply", xyz, RADIUS)
        seconds = time.perf_counter() - start
        for row, path, pos in zip(rows, paths, xyz, strict=True):
            key = digest(pos)[:32]
            if path.stem != key or row["mesh"] != f"scenes/{key}/high.ply":
                raise ValueError("PLY order or camera centre changed")
            original = archive / row["mesh"]
            reference = checksum(original)
            if reference != row["ply_sha256"] or original.stat().st_size != int(row["ply_bytes"]):
                raise ValueError(f"Repaired PLY changed at {original}")
            actual = checksum(path)
            results.append(dict(station=row["station"], station_id=row["station_id"], split=row["split"],
                                scene=key, x_m=pos[0], y_m=pos[1], z_m=pos[2],
                                tiles=len(list(cells(pos))), triangles=int(row["triangles"]),
                                reference_sha256=reference, reconstructed_sha256=actual,
                                exact=actual == reference, bytes=path.stat().st_size))
    return dict(seconds=seconds, rows=results)


def summarize(results, coverage, stored):
    baseline = sum(coverage["bytes"].values())
    expanded = sum(r["bytes"] for r in results)
    matched = sum(r["exact"] for r in results)
    if (len(results) != coverage["centres"] or len({r["scene"] for r in results}) != len(results)
            or sum(r["triangles"] for r in results) != coverage["triangles"]):
        raise ValueError("Incomplete station coverage")
    if matched == len(results) and expanded != coverage["ply_bytes"]:
        raise ValueError("Unexpected total PLY bytes")
    return dict(stations=len(results), splits=Counter(r["split"] for r in results),
                cross_tile=sum(r["tiles"] > 1 for r in results), triangles=coverage["triangles"],
                exact=matched, mismatches=len(results) - matched, reference_bytes=baseline,
                tile_bytes=stored, reconstructed_ply_bytes=expanded,
                savings_fraction=1 - stored["total"] / baseline,
                savings_with_all_ply_fraction=1 - (stored["total"] + expanded) / baseline)


def run(args):
    out, root = args.output, args.archive
    index = Reference(root).index
    coverage = read(root / "coverage.json")
    report = read(root / "geometry-complete.json")
    if (report["stations"] != coverage["centres"] or report["remaining"] or report.get("deferred")
            or report["sequences_complete"] != 144 or report["original_views"] != 17022):
        raise ValueError("Wait for the repaired reference to finish verification")
    profile = index["profile"]
    tool_info = check_profile(root, args.game, args.tool, profile)
    rows, jobs = stations(root, index, coverage)
    plan = dict(profile=profile, reader=tool_info, stations_sha256=coverage["tables"]["station-metrics.csv"],
                centers=digest(jobs), radius=RADIUS, width=WIDTH, batch_size=args.batch_size)
    if not out.exists():
        out.mkdir(parents=True)
        publish(out / "plan.json", plan)
    elif read(out / "plan.json") != plan:
        raise ValueError("Changed plan, use a new destination")
    if not (out / "centers.json").exists():
        publish(out / "centers.json", jobs)
    elif read(out / "centers.json") != jobs:
        raise ValueError("Saved station centre list differs from the reference")
    reader, count = build_world(args, jobs, profile)
    stats = validate_stations(args, reader, rows, jobs, plan, coverage)
    summary = dict(**stats, tiles=count, radius_m=RADIUS, width_m=WIDTH,
                   finished=now(), **read(out / "timings.json"))
    publish(out / "summary.json", summary)
    print(summary, flush=True)
    if stats["mismatches"]:
        publish(out / "status.json", dict(state="mismatches", compared=len(rows),
                                         mismatches=stats["mismatches"], updated=now()))
        raise ValueError("Inspect mismatches in agreement.csv")
    publish(out / "complete.json", dict(verified=now(), summary_sha256=checksum(out / "summary.json")))
    publish(out / "status.json", dict(state="complete", compared=len(rows), updated=now()))


def validate_stations(args, reader, rows, jobs, plan, coverage):
    """Run the same checkpointed, two-sided PLY checks on either tile footprint."""
    out, root = args.output, args.archive
    batches = out / "batches"
    batches.mkdir(exist_ok=True)
    results, query_seconds = [], 0.
    for i, batch in enumerate(batched(rows, args.batch_size)):
        path = batches / f"{i:04d}.json"
        keys = [Path(r["mesh"]).parent.name for r in batch]
        binding = digest([reader.manifest, plan, keys])
        if path.exists():
            record = read(path)
            if (record["binding"] != binding or [r["scene"] for r in record["rows"]] != keys
                    or record["checksum"] != digest(record["rows"])
                    or any(a["reference_sha256"] != b["ply_sha256"] or
                           a["exact"] != (a["reference_sha256"] == a["reconstructed_sha256"])
                           for a, b in zip(record["rows"], batch, strict=True))):
                raise ValueError(f"Invalid validation checkpoint at {path}")
        else:
            ready(args, "reconstructing PLYs", compared=len(results), stations=len(rows),
                  mismatches=sum(not r["exact"] for r in results))
            record = dict(binding=binding, **compare(root, batch, reader, [jobs[key] for key in keys]))
            record["checksum"] = digest(record["rows"])
            publish(path, record)
            print(now(), batch[0]["station"], batch[-1]["station"], round(record["seconds"], 2), "s",
                  [r["station"] for r in record["rows"] if not r["exact"]], flush=True)
        results.extend(record["rows"])
        query_seconds += record["seconds"]
    table(out / "agreement.csv", results)
    stats = summarize(results, coverage, volume(out / "world"))
    return dict(**stats, query_seconds=query_seconds, world_receipt=reader.manifest,
                agreement_sha256=checksum(out / "agreement.csv"), plan_sha256=checksum(out / "plan.json"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "output", "game", "tool", "controllers"):
        parser.add_argument("--" + name, type=Path, required=name != "controllers")
    parser.add_argument("--batch-size", type=int, default=96)
    args = parser.parse_args()
    if args.batch_size < 1 or any(args.output.resolve().is_relative_to(p.resolve())
                                  for p in (args.archive, args.game)):
        parser.error("Use a separate output and a positive batch size")
    if os.name == "nt":
        pin_worker()
    run(args)
