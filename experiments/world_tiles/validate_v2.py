# SPDX-License-Identifier: GPL-3.0-or-later
"""Reconstruct all station PLYs from the current archives and separately from the v2 tiles."""
import argparse
from collections import Counter
import base64
from itertools import batched
import os
from pathlib import Path
import subprocess
import tempfile
import time

from scripts.run_mesh_atlas import STATIC, destination, guard, now, pin_worker, publish, table
from static_geometry import mesh
from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor
from static_geometry.inputs import digest
from static_geometry.reference import Reference, check_file, checksum
from .atlas import publish_progress, stations
from .benchmark import RADIUS, cells, read
from .query import TileReader


def accept_checkpoint(path, signature, keys):
    if not path.is_file():
        return None
    stored = read(path)
    data = stored["rows"]
    if ([r["scene"] for r in data] != keys or stored["binding"] != digest([signature, data])):
        raise ValueError(f"Checkpoint does not match the source or station sequence at {path}")
    return data


def checkpoint(path, signature, data):
    publish(path, dict(binding=digest([signature, data]), rows=data))


def gate(args, done):
    while True:
        reason = None
        if (args.output / "stop-after-batch").exists():
            reason = "stopped"
        elif args.controllers:
            reason = guard(destination(), args.output, args.controllers / STATIC)
        publish_progress(args.output / f"{args.phase}-status.json",
                         dict(updated=now(), pid=os.getpid(), state=reason or "running", stations=done))
        if not reason:
            return
        if reason == "stopped":
            raise SystemExit(0)
        time.sleep(20)


def check_source(args, plan):
    profile = plan["profile"]
    direct = Extractor(runtime(), args.reader, args.game, shader_table())
    if (direct.provenance() != profile["extractor"] or profile["format"] != "gtageo-world-tiles-v2"
            or sorted(mesh.PROXY_ASSETS) != profile["excluded_proxy_assets"]
            or mesh.SURFACE_POLICY != profile["surface_policy"] or profile["preview_hour"] != 11
            or profile["radius_m"] != RADIUS):
        raise ValueError("Direct reader, surface settings or archive inventory changed")
    return direct


def direct_stations(args, plan, jobs):
    """Scan original YMAPs and use the actual Python visibility and PLY routines."""
    checker = args.station_checker
    manifest = read(checker.with_name("checker.json"))
    for path in (checker, checker.with_name("CodeWalker.Core.dll"), Path(__file__).with_name("StationCheck.cs")):
        check_file(path, manifest[path.name])
    for key in ("Extract.cs", "CodeWalker.Core.dll"):
        if manifest[key] != plan["reader"][key]:
            raise ValueError("Station checker has a different extractor or dependency")
    binding = digest([plan, manifest, checksum(Path(mesh.__file__))])
    folder = args.output / "direct-batches"
    folder.mkdir(exist_ok=True)
    results, todo = [], []
    for index, batch in enumerate(batched(jobs, 32)):
        path = folder / f"{index:04d}.json"
        data = accept_checkpoint(path, binding, list(batch))
        if data is None:
            todo.append((path, batch))
        else:
            results.extend(data)
    if todo:
        gate(args, len(results))
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            pending = {k:jobs[k] for _, batch in todo for k in batch}
            publish(work / "centers.json", pending)
            cmd = [runtime(), checker, args.game, shader_table(), work / "centers.json", str(RADIUS), work]
            with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
                try:
                    if proc.stdout.readline().strip() != "ready":
                        raise RuntimeError("Independent archive scan failed")
                    for path, batch in todo:
                        gate(args, len(results))
                        data = []
                        for key in batch:
                            print(key, file=proc.stdin, flush=True)
                            if proc.stdout.readline().strip() != key:
                                raise RuntimeError(f"Direct geometry failed at {key}")
                            scene = read(work / "scene.json")
                            if scene["center"] != jobs[key] or scene["radius"] != RADIUS:
                                raise ValueError(f"Incorrect direct station at {key}")
                            v, f, g = mesh.read_geometry(work, scene, visible=True, hour=11)
                            ply = work / "high.ply"
                            mesh.write_ply(ply, v, f, g)
                            data.append(dict(scene=key, triangles=len(f), ply_bytes=ply.stat().st_size,
                                             direct_sha256=checksum(ply), x64c_placements=scene["supplemental"],
                                             cloth_groups=sum(r["cloth"] for r in scene["groups"]),
                                             timed_groups=sum(r["timeFlags"] is not None for r in scene["groups"])))
                        checkpoint(path, binding, data)
                        results.extend(data)
                        print(now(), "direct", len(results), flush=True)
                finally:
                    proc.stdin.close()
                if proc.wait() != 0:
                    raise RuntimeError("Independent archive check exited abnormally")
    check_source(args, plan)
    by_key = {row["scene"]:row for row in results}
    ordered = [by_key[key] for key in jobs]
    if len(ordered) != len(results) or any(row["triangles"] <= 0 for row in ordered):
        raise ValueError("Missing or empty direct mesh")
    publish(args.output / "direct.json", dict(checker=manifest, binding=binding, rows=ordered,
                                               checksum=digest(ordered)))
    return dict(direct_sha256=checksum(args.output / "direct.json"), stations=len(ordered),
                triangles=sum(row["triangles"] for row in ordered))


def tile_stations(args, plan, jobs, archive_rows):
    """Compare actual tile PLY bytes to the new direct reference, retaining old hashes as deltas."""
    root = args.output
    receipt = read(root / "integrity.json")
    check_file(root / "plan.json", receipt["plan_sha256"])
    check_file(root / "world/receipt.json", receipt["receipt_sha256"])
    reader = TileReader(root / "world", root / "reader/TileTool.dll")
    if reader.receipt["profile"] != plan["profile"]:
        raise ValueError("Incorrect world profile")
    status = read(root / "direct-status.json")
    check_file(root / "direct.json", status["direct_sha256"])
    direct = read(root / "direct.json")
    if (status["state"] != "complete" or direct["checksum"] != digest(direct["rows"]) or
            direct["binding"] != digest([plan, direct["checker"], checksum(Path(mesh.__file__))])):
        raise ValueError("Invalid direct geometry check")
    by_key = {r["scene"]:r for r in direct["rows"]}
    if list(by_key) != list(jobs):
        raise ValueError("Different sets of station centres")
    baseline = dict(zip(jobs, archive_rows, strict=True))
    binding = digest([reader.manifest, status["direct_sha256"], plan])
    folder = root / "tile-batches"
    folder.mkdir(exist_ok=True)
    results = []
    for index, batch in enumerate(batched(jobs, 96)):
        path = folder / f"{index:04d}.json"
        data = accept_checkpoint(path, binding, list(batch))
        if data is None:
            gate(args, len(results))
            data = []
            with tempfile.TemporaryDirectory() as tmp:
                paths = reader.ply(Path(tmp)/"ply", [jobs[k] for k in batch], RADIUS, hour=11)
                for key, ply in zip(batch, paths, strict=True):
                    old, new = baseline[key], by_key[key]
                    sha = checksum(ply)
                    xyz = jobs[key]
                    if ply.stem != key:
                        raise ValueError("Incorrect replay key")
                    data.append(dict(station=old["station"], split=old["split"], x_m=xyz[0], y_m=xyz[1],
                                     z_m=xyz[2], tiles=len(list(cells(xyz))), **new, tile_sha256=sha,
                                     exact=sha == new["direct_sha256"] and ply.stat().st_size == new["ply_bytes"],
                                     old_sha256=old["ply_sha256"], old_triangles=int(old["triangles"]),
                                     changed=sha != old["ply_sha256"]))
            checkpoint(path, binding, data)
        results.extend(data)
        print(now(), "replay", len(results), "differences", sum(not r["exact"] for r in results), flush=True)
    table(root / "agreement.csv", results)
    if len(results) != 4256 or any(not r["exact"] for r in results):
        raise ValueError("Inspect station differences in agreement.csv")
    return dict(stations=len(results), exact=sum(r["exact"] for r in results),
                changed=sum(r["changed"] for r in results), splits=Counter(r["split"] for r in results),
                triangles=sum(r["triangles"] for r in results), previous_triangles=sum(r["old_triangles"] for r in results),
                total_ply_bytes=sum(r["ply_bytes"] for r in results), cross_tile=sum(r["tiles"]>1 for r in results),
                with_x64c=sum(r["x64c_placements"]>0 for r in results),
                with_cloth=sum(r["cloth_groups"]>0 for r in results), with_timed=sum(r["timed_groups"]>0 for r in results),
                receipt=reader.manifest, table_sha256=checksum(root / "agreement.csv"))


def compare_rich(folder, replay, scene):
    """Compare all original attributes, masks, materials and procedural placement bytes."""
    expected = read(folder / "scene.json")
    actual = read(replay / "scene.json")
    for key in ("center", "radius", "fragmentPose", "groups", "grassBatches"):
        if expected[key] != actual[key]:
            raise ValueError(f"Rich replay differs in {key} at {scene}")
    names = {p.name for p in folder.iterdir()} - {"scene.json"}
    if names != {p.name for p in replay.iterdir()} - {"scene.json"}:
        raise ValueError(f"Different set of streams or masks at {scene}")
    for name in names:
        check_file(replay / name, checksum(folder / name))
    groups = expected["groups"]
    if any("timeFlags" not in g or "cloth" not in g for g in groups):
        raise ValueError("Missing v2 metadata")
    return dict(groups=len(groups), files=len(names), x64c=expected["counts"].get("x64c_placement",0),
                cloth_groups=sum(g["cloth"] for g in groups),
                timed_groups=sum(g["timeFlags"] is not None for g in groups),
                grass_instances=sum(len(base64.b64decode(b["instances"],validate=True))//16
                                    for b in expected["grassBatches"]))


def example_checks(args, plan, archive_rows):
    """Full extractor checks off the surveyed grid and at 16 training controls."""
    root = args.output
    direct = check_source(args, plan)
    reader = TileReader(root / "world", root / "reader/TileTool.dll")
    if reader.receipt["profile"] != plan["profile"] or reader.manifest != read(root/"integrity.json")["receipt_sha256"]:
        raise ValueError("Different store for the rich checks")
    controls = {1, 2, 50, 288, 331, 400, 1000, 1133, 1244, 1420, 1630, 2208, 2800, 3118, 3574, 3999}
    selected = read(root / "probes.json")
    if Counter(r["area"] for r in selected) != dict(mountain=12, island=12, coastal=12, remote=12):
        raise ValueError("Incomplete off-route plan")
    for r in archive_rows:
        n = int(r["station"].split("-")[1])
        if n in controls and r["split"] == "train":
            selected.append(dict(area="station", number=n, scene=Path(r["mesh"]).parent.name,
                                 x_m=float(r["x_m"]), y_m=float(r["y_m"]), z_m=float(r["z_m"]),
                                 nearest_station_tile_m=0.))
    if len({r["scene"] for r in selected}) != 64:
        raise ValueError("Missing control stations or duplicate centres")
    folder = root/"rich-batches"
    folder.mkdir(exist_ok=True)
    binding = digest([plan, reader.manifest, selected, checksum(Path(mesh.__file__))])
    results = []
    for i, batch in enumerate(batched(selected, 8)):
        path = folder/f"{i:04d}.json"
        coords = {r["scene"]:[r[k] for k in ("x_m","y_m","z_m")] for r in batch}
        data = accept_checkpoint(path, binding, list(coords))
        if data is None:
            gate(args, len(results))
            with tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                raw, rich = work/"direct", work/"rich"
                raw.mkdir()
                rich.mkdir()
                direct.extract(raw, coords, RADIUS)
                reader.extract(rich, coords, RADIUS)
                textures = {p.name for p in (raw/"textures").glob("*.dds")}
                if textures != {p.name for p in (rich/"textures").glob("*.dds")}:
                    raise ValueError("Direct and tiled DDS sets differ")
                for name in textures:
                    check_file(raw/"textures"/name, Path(name).stem)
                    check_file(rich/"textures"/name, Path(name).stem)
                for h in (11,3):
                    reader.ply(work/str(h), coords.values(), RADIUS, hour=h)
                data = []
                for item in batch:
                    key = item["scene"]
                    source = raw/"scenes"/key
                    stats = compare_rich(source, rich/"scenes"/key, key)
                    info = read(source/"scene.json")
                    for h, prefix in ((11,""),(3,"night_")):
                        vertices, faces, ids = mesh.read_geometry(source, info, visible=True, hour=h)
                        mesh.write_ply(work/"reference.ply",vertices,faces,ids)
                        ref, got = checksum(work/"reference.ply"), checksum(work/str(h)/(key+".ply"))
                        if ref != got or not len(faces):
                            raise ValueError(f"Direct PLY mismatch for {key} at hour {h}")
                        stats.update({prefix+"triangles":len(faces), prefix+"direct_sha256":ref,
                                      prefix+"tile_sha256":got})
                    data.append(dict(**item, **stats, exact=True))
            checkpoint(path,binding,data)
        results.extend(data)
        print(now(),"rich",len(results),flush=True)
    check_source(args, plan)
    table(root/"off-route.csv", [r for r in results if r["area"] != "station"])
    table(root/"rich-checks.csv", results)
    return dict(checked=len(results), areas=Counter(r["area"] for r in results),
                hours=[11,3], exact=len(results), changed_by_hour=sum(r["direct_sha256"]!=r["night_direct_sha256"]
                                                                      for r in results),
                totals={k:sum(r[k] for r in results) for k in ("groups","files","x64c","cloth_groups",
                                                                "timed_groups","grass_instances")},
                receipt=reader.manifest, rich_sha256=checksum(root/"rich-checks.csv"),
                off_route_sha256=checksum(root/"off-route.csv"))


def run(args):
    plan = read(args.output / "plan.json")
    check_source(args, plan)
    catalog = read(args.archive / "coverage.json")
    if catalog["tables"]["station-metrics.csv"] != plan["stations_sha256"]:
        raise ValueError("Station inventory changed")
    archive_rows, jobs = stations(args.archive, Reference(args.archive).index, catalog)
    start = time.perf_counter()
    if args.phase == "direct":
        result = direct_stations(args, plan, jobs)
    elif args.phase == "rich":
        result = example_checks(args, plan, archive_rows)
    else:
        result = tile_stations(args, plan, jobs, archive_rows)
    publish(args.output / f"{args.phase}-status.json",
            dict(state="complete", updated=now(), elapsed_s=time.perf_counter()-start, **result))
    print(result, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("direct","tiles","rich"))
    for name in ("archive", "output", "game", "reader", "controllers", "station-checker"):
        parser.add_argument("--"+name, type=Path, required=name not in ("controllers","station-checker"))
    args = parser.parse_args()
    if args.phase == "direct" and not args.station_checker:
        parser.error("Provide the independent --station-checker")
    if os.name == "nt":
        pin_worker()
        os.environ["DOTNET_GCHeapHardLimit"] = "48000000" if args.phase == "direct" else "80000000"
    run(args)
