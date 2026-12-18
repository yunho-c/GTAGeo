# SPDX-License-Identifier: GPL-3.0-or-later
"""Paired archive extraction, on-demand PLY and rich replay benchmarks. No image inputs."""
import argparse
import csv
from datetime import datetime
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor, prepare_scene, write_json
from static_geometry.inputs import digest
from static_geometry.reference import checksum, check_file, verify_scene

RADIUS = 45.
WIDTH = 128
CASES = ("dense", "hills", "corridor", "urban")


def read(path):
    return json.loads(path.read_bytes())


def cells(xyz):
    x, y = xyz[:2]
    for i in range(math.floor((x - RADIUS) / WIDTH), math.floor((x + RADIUS) / WIDTH) + 1):
        for j in range(math.floor((y - RADIUS) / WIDTH), math.floor((y + RADIUS) / WIDTH) + 1):
            dx = max(0., i * WIDTH - x, x - (i + 1) * WIDTH)
            dy = max(0., j * WIDTH - y, y - (j + 1) * WIDTH)
            if dx*dx + dy*dy <= RADIUS**2:
                yield i, j


def samples(archive, case):
    with (archive / "stations.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = {int(r["station"][-5:]): r for r in csv.DictReader(stream)
                if r["split"] == "train" and not 664 <= int(r["station"][-5:]) <= 807}
    centers = {n: [float(r[k]) for k in ("x_m", "y_m", "z_m")] for n, r in rows.items()}
    if case == "dense":
        # Inside four adjacent freeway tiles. Reserve other cameras for new queries.
        grid = {(3,-5), (4,-5), (3,-4), (4,-4)}
        selected = [n for n in sorted(rows) if set(cells(centers[n])) <= grid][:32]
    else:
        start = {"hills": 1, "corridor": 849, "urban": 2177}[case]
        selected = list(range(start, start + 32))
    covered = set().union(*(cells(centers[n]) for n in selected))
    extra = [n for n in sorted(rows) if n not in selected and set(cells(centers[n])) <= covered
             and (archive / rows[n]["mesh"]).with_name("receipt.json").is_file()][:4]

    def entries(numbers):
        result = {}
        for n in numbers:
            xyz = centers[n]
            key = digest(xyz)[:32]
            if rows[n]["mesh"] != f"scenes/{key}/high.ply":
                raise ValueError("Wrong centre in station table")
            result[key] = (rows[n]["station"], xyz)
        return result

    if len(selected) != 32 or len(extra) != 4:
        raise ValueError("Need 32 completed training stations plus four extra query centres")
    return entries(selected), entries(extra)


def guard(out, controllers, *, heavy=False):
    """Pause between phases when the shared machine needs its memory or the game is restarting."""
    if shutil.disk_usage(out).free < 14 * 2**30:
        raise OSError("Keep at least 14 GiB available on the scratch disk")
    if not controllers:
        return
    from scripts.run_mesh_atlas import free_memory, RUN, STATIC
    while True:
        capture = read(controllers / STATIC / "status.json")
        mesh = read(controllers / RUN / "status.json")
        floor = 3.75 if heavy else 3.3
        if (free_memory() >= floor and capture["state"] in ("capturing", "complete")
                and mesh["state"] in ("building meshes", "batch verified", "complete",
                                      "meshes complete, following static captures", "linking static captures")):
            break
        time.sleep(10)


def volume(root):
    sizes = {}
    for file in root.rglob("*"):
        if file.is_file():
            name = file.name
            key = ("grass" if name == "grass.bin" else
                   "textures" if file.suffix == ".dds" else "masks" if file.suffix == ".u8" else
                   "ply" if file.suffix == ".ply" else "geometry" if name in
                   ("vertices.f32", "faces.i32", "source.bin", "assets.bin") else "metadata")
            sizes[key] = sizes.get(key, 0) + file.stat().st_size
    return dict(total=sum(sizes.values()), **sizes)


def seal(world, profile, tool):
    hashes = {}
    for p in sorted(world.rglob("*")):
        if p.is_file():
            h = checksum(p)
            if p.suffix == ".dds" and h != p.stem:
                raise ValueError(f"Wrong texture ID {p}")
            hashes[p.relative_to(world).as_posix()] = h
    write_json(world / "receipt.json", dict(files=hashes, profile=profile, reader_sha256=checksum(tool)))
    for name, sha in read(world / "receipt.json")["files"].items():
        check_file(world / name, sha)


def prepare(folder, centers, profile):
    start = time.perf_counter()
    scenes = {key: prepare_scene(folder / "scenes" / key, xyz, profile) for key, (_, xyz) in centers.items()}
    elapsed = time.perf_counter() - start
    checked = set()
    start = time.perf_counter()
    for key, scene in scenes.items():
        verify_scene(folder, key, scene, checked, profile)
    return dict(prepare_s=elapsed, verify_s=time.perf_counter() - start, bytes=volume(folder))


def equivalent(archive, key, folder, profile):
    """Compare rich groups including masks, transforms, bone metadata and texture IDs."""
    original = archive / "scenes" / key
    receipt = read(original / "receipt.json")
    if receipt["profile"] != digest(profile):
        raise ValueError(f"Reference profile changed at {key}")
    check_file(original / "scene.json", receipt["files"]["scene.json"])
    a, b = read(original / "scene.json"), read(folder / "scene.json")
    if a.get("fragmentPose") != "intact-bind-v1":
        raise ValueError("Expected a repaired archive")
    # Only extractor diagnostic counts differ. All group metadata is compared in order.
    for scene in (a, b):
        scene.pop("counts", None)
    actual = read(folder / "receipt.json")
    if a != b or receipt["textures"] != actual["textures"]:
        raise ValueError(f"Material/placement mismatch for {key} ({len(a['groups'])} vs {len(b['groups'])})")
    for name in set(receipt["files"]) | set(actual["files"]):
        if name != "scene.json" and receipt["files"].get(name) != actual["files"].get(name):
            raise ValueError(f"File mismatch for {key}/{name}")


def run(args, case, reverse, out):
    archive, tool = args.archive, args.tool
    reader = Extractor(runtime(), args.reader, args.game, shader_table())
    profile = dict(radius_m=RADIUS, ranges=False, stride=1, glb=False, trace_fences=True,
                   extractor=reader.provenance())
    centers, extra = samples(archive, case)
    out.mkdir(exist_ok=False)
    jobs = out / "jobs.json"
    query = out / "extra.json"
    rows = []
    for path, items in [(jobs, centers), (query, extra)]:
        write_json(path, {k: xyz for k, (_, xyz) in items.items()})
        for key, (station, xyz) in items.items():
            folder = archive / "scenes" / key
            receipt = read(folder / "receipt.json")
            if receipt["profile"] != digest(profile) or receipt["center"] != xyz:
                raise ValueError(f"Reader, inventory or centre differs at {station}")
            sha = receipt["files"]["high.ply"]
            check_file(folder / "high.ply", sha)
            rows.append(dict(station=station, scene=key, extra=path == query, triangles=receipt["triangles"],
                             tiles=len(list(cells(xyz))), ply_sha256=sha))
    result = dict(case=case, order="tiles-first" if reverse else "stations-first",
                  started=datetime.now().astimezone().isoformat(), profile_sha256=digest(profile),
                  stations=len(centers), extra_stations=len(extra), width_m=WIDTH, radius_m=RADIUS,
                  triangles=sum(r["triangles"] for r in rows if not r["extra"]),
                  extra_triangles=sum(r["triangles"] for r in rows if r["extra"]))
    world = out / "world"

    def ready(heavy=False):
        guard(out, args.controllers, heavy=heavy)

    def invoke(label, command, *, heavy=False):
        ready(heavy)
        print(case, label, "starting", datetime.now().isoformat(timespec="seconds"), flush=True)
        with (out / "reader.log").open("a", encoding="utf8") as log:
            t = time.perf_counter()
            subprocess.run([reader.dotnet, *command], stdout=log, stderr=subprocess.STDOUT, check=True)
            elapsed = time.perf_counter() - t
        print(case, label, round(elapsed, 3), "seconds", flush=True)
        return elapsed

    def baseline():
        with tempfile.TemporaryDirectory(dir=out) as temp:
            folder = Path(temp)
            wall = invoke("baseline", [reader.dll, reader.game, reader.shaders, folder, str(RADIUS),
                                       "--rich", "--fragments", "--interiors", f"--centers={jobs}"], heavy=True)
            ready()
            result["baseline"] = dict(extract_s=wall, **prepare(folder, centers, profile))
            for key in centers:
                equivalent(archive, key, folder / "scenes" / key, profile)
            print(case, "baseline verified", flush=True)

    def build():
        wall = invoke("tiles", [tool, "build", world, jobs, str(RADIUS), str(WIDTH),
                                reader.game, reader.shaders], heavy=True)
        ready()
        t = time.perf_counter()
        seal(world, profile, tool)
        elapsed = time.perf_counter() - t
        meta = read(world / "world.json")
        if set(meta["tiles"]) != {f"{i}_{j}" for _, c in centers.values() for i, j in cells(c)}:
            raise ValueError("Tile inventory differs from the independent footprint calculation")
        result["world"] = dict(extract_s=wall, verify_s=elapsed, bytes=volume(world),
                               tiles=len(meta["tiles"]), placements=len(meta["placements"]),
                               assets=len(meta["assets"]))
        print(case, "world verified", flush=True)

    for operation in ([build, baseline] if reverse else [baseline, build]):
        operation()
        write_json(out / "timings.json", result)
    with tempfile.TemporaryDirectory(dir=out) as temp:
        folder = Path(temp)
        for name, path in [("fast", jobs), ("extra", query)]:
            wall = invoke(name, [tool, "ply", folder / name, path, str(RADIUS), world])
            result[name] = dict(seconds=wall, bytes=volume(folder / name)["total"])
            for row in rows:
                if row["extra"] == (name == "extra"):
                    check_file(folder / name / (row["scene"] + ".ply"), row["ply_sha256"])
                    row["exact_ply"] = True
        wall = invoke("replay", [tool, "replay", folder / "rich", jobs, str(RADIUS), world])
        ready()
        result["replay"] = dict(extract_s=wall, **prepare(folder / "rich", centers, profile))
        for row in rows:
            if not row["extra"]:
                equivalent(archive, row["scene"], folder / "rich/scenes" / row["scene"], profile)
                row["exact_rich"] = True
    with (out / "agreement.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    result["finished"] = datetime.now().astimezone().isoformat()
    write_json(out / "result.json", result)
    print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("game", "reader", "tool", "archive", "output", "controllers"):
        parser.add_argument("--" + name, type=Path, required=name != "controllers")
    parser.add_argument("--cases", choices=CASES, nargs="+", default=CASES)
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--reverse", action="store_true")
    args = parser.parse_args()
    if args.rounds < 1 or any(args.output.resolve().is_relative_to(d.resolve())
                             for d in (args.game, args.archive, args.controllers) if d):
        parser.error("Use a separate scratch directory and at least one round")
    if os.name == "nt":
        from scripts.run_mesh_atlas import pin_worker
        pin_worker()
        os.environ.update(DOTNET_PROCESSOR_COUNT="1", DOTNET_GCHeapHardLimit="30000000")
    args.output.mkdir(exist_ok=False, parents=True)
    for i in range(args.rounds):
        for j, case in enumerate(args.cases):
            run(args, case, bool((i+j) % 2) ^ args.reverse, args.output / f"{case}-{i+1}")


if __name__ == "__main__":
    main()
