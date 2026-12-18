# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the full Legacy grid with a pinned station or current shared-library reader."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from itertools import batched
import math
import os
from pathlib import Path
import shutil
import subprocess
import time

from scripts.run_mesh_atlas import pin_worker, now, publish
from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor
from static_geometry.inputs import digest
from static_geometry.reference import Reference, check_file, checksum
from .atlas import check_profile, publish_progress, ready, stations, validate_stations
from .benchmark import RADIUS, WIDTH, read
from .query import TileReader


# common.rpf heightmap.dat's full XY bounds and the union of the transformed
# HD entity bounds across the 0913ecc YMAPs, including underwater geometry.
HEIGHTMAP = (-4050., -4050., 5100., 8400.)
PLACEMENTS = (-4004.0454, -4542.119, 5145.961, 8360.45)


def grid(*bounds):
    """Include both complete edge cells and one extra ring for 45 m queries."""
    x0, y0 = (math.floor(min(b[i] for b in bounds) / WIDTH) - 1 for i in (0, 1))
    x1, y1 = (math.floor(max(b[i] for b in bounds) / WIDTH) + 1 for i in (2, 3))
    return [(x, y) for x in range(x0, x1+1) for y in range(y0, y1+1)]


def bundle_reader(source, dest):
    """Keep the matching offline reader with the store, without replacing existing files."""
    dest.mkdir(exist_ok=True)
    for name in ("TileTool.dll", "TileTool.runtimeconfig.json", "CodeWalker.Core.dll",
                 "SharpDX.dll", "SharpDX.Mathematics.dll", "reader.json", "TileTool.deps.json"):
        if name == "TileTool.deps.json" and not (source / name).exists():
            continue
        if not (dest / name).exists():
            shutil.copy2(source / name, dest / name)
        check_file(dest / name, checksum(source / name))


def verify_and_seal(world, profile, tool, status):
    """Read each file twice, or compare the full inventory to its existing receipt."""
    path = world / "receipt.json"
    expected = dict(profile=profile, reader_sha256=checksum(tool))
    files = sorted(p for p in world.rglob("*") if p.is_file() and p != path)
    names = [p.relative_to(world).as_posix() for p in files]
    known = None
    if path.exists():
        receipt = read(path)
        known = receipt.pop("files")
        if set(known) != set(names) or receipt != expected:
            raise ValueError("Reader, profile or file inventory changed")
    with ThreadPoolExecutor(max_workers=4) as pool:
        for operation in (["checking"] if known else ["hashing", "checking"]):
            hashes = {}
            for batch in batched(files, 1024):
                status(operation, files=len(files), processed=len(hashes))
                for file, value in zip(batch, pool.map(checksum, batch), strict=True):
                    name = names[len(hashes)]
                    if file.suffix == ".dds" and file.stem != value:
                        raise ValueError(f"Invalid DDS content hash at {name}")
                    if known is not None and known[name] != value:
                        raise ValueError(f"Readback mismatch at {name}")
                    hashes[name] = value
            known = hashes
    if not path.exists():
        publish(path, dict(**expected, files=known))
    if read(path) != dict(**expected, files=known):
        raise ValueError("Receipt error")
    return len(files)


def current_profile(args):
    from static_geometry.inputs import DEFAULT_HOUR
    from static_geometry.mesh import PROXY_ASSETS, SURFACE_POLICY
    reader = read(args.tool.with_name("reader.json"))
    direct = Extractor(runtime(), args.direct, args.game, shader_table())
    source = direct.provenance()
    if "x64c.rpf" not in source["legacy_inventory"] or reader["CodeWalker.Core.dll"] != source["codewalker"]:
        raise ValueError("Expected the shared-library extractor and matching dependencies")
    check_file(args.tool, reader["TileTool.dll"])
    check_file(args.tool.with_name("CodeWalker.Core.dll"), source["codewalker"])
    check_file(Path(__file__).with_name("World.cs"), reader["World.cs"])
    check_file(Path(__file__).parents[2] / "static_geometry/extractor/Extract.cs", reader["Extract.cs"])
    return dict(extractor=source, radius_m=RADIUS, glb=False, trace_fences=True, ranges=False, stride=1,
                surface_policy=SURFACE_POLICY, excluded_proxy_assets=sorted(PROXY_ASSETS),
                preview_hour=DEFAULT_HOUR, time_flags_source="embedded", format="gtageo-world-tiles-v2"), reader


def build(args):
    root, out = args.archive, args.output
    if args.direct:
        profile, tool = current_profile(args)
    else:
        profile = Reference(root).index["profile"]
        tool = check_profile(root, args.game, args.tool, profile)
    catalog = read(root / "coverage.json")
    if not (root / "geometry-complete.json").is_file() or catalog["centres"] != 4256:
        raise ValueError("Expected a verified station reference")
    cells = grid(HEIGHTMAP, PLACEMENTS)
    # A seed at the centre of a 128 m square requests exactly that square. The
    # builder retains all overlapping HD instances at every altitude.
    coords = [[(x+.5)*WIDTH, (y+.5)*WIDTH, 0.] for x,y in cells]
    seeds = {digest(pos)[:32]: pos for pos in coords}
    plan = dict(profile=profile, reader=tool, seed_digest=digest(seeds), tiles=len(cells),
                first=list(cells[0]), last=list(cells[-1]), width_m=WIDTH, radius_m=RADIUS,
                height_bounds=list(HEIGHTMAP), placement_bounds=list(PLACEMENTS),
                stations_sha256=catalog["tables"]["station-metrics.csv"])
    if not out.exists():
        out.mkdir(parents=True)
        publish(out / "plan.json", plan)
    elif read(out / "plan.json") != plan:
        raise ValueError("Changed plan. Use a fresh output directory.")
    bundle_reader(args.tool.parent, out / "reader")
    publish(out / "grid.json", seeds)
    world = out / "world"
    stage = out / ".building"
    if not world.exists():
        if not (out / "extraction.json").exists():
            if stage.exists():
                raise ValueError("Incomplete extraction in .building. Preserve it separately before retrying.")
            ready(args, "building landmass", tiles=len(cells))
            start = time.perf_counter()
            result = subprocess.run([runtime(), args.tool, "build", stage, out / "grid.json",
                                     str(RADIUS), str(WIDTH), args.game, shader_table()],
                                    text=True, stdout=subprocess.PIPE, check=True)
            seconds = time.perf_counter() - start
            print(now(), result.stdout.strip(), round(seconds, 2), "s", flush=True)
            if args.direct:
                if current_profile(args) != (profile, tool):
                    raise ValueError("Source profile changed during extraction")
            else:
                check_profile(root, args.game, args.tool, profile)
            publish(out / "extraction.json", dict(seconds=seconds, inventory=result.stdout.strip()))
        source = stage
    else:
        source = world
    if {f"{x}_{y}" for x,y in cells} != {p.stem for p in (source / "tiles").glob("*.json")}:
        raise ValueError("Incomplete spatial coverage")
    for name in ("assets.bin", "world.json"):
        if (source / name).stat().st_size <= 0:
            raise ValueError(f"Empty {name}")
    if args.direct:
        policy = read(source / "policy.json")
        if policy != {k: profile[k] for k in ("surface_policy", "excluded_proxy_assets", "preview_hour",
                                              "time_flags_source", "format")}:
            raise ValueError("Tile visibility policy differs from the current reader")
        if not (source / "grass.json").is_file() or (source / "grass.bin").stat().st_size <= 0:
            raise ValueError("Missing procedural placement data")

    def report(state, **fields):
        publish_progress(out / "status.json", dict(state=state, updated=now(), pid=os.getpid(), **fields))

    start = time.perf_counter()
    count = verify_and_seal(source, profile, args.tool, report)
    if source != world:
        stage.rename(world)
    result = dict(verified=now(), files=count, seconds=time.perf_counter()-start,
                  receipt_sha256=checksum(world / "receipt.json"), plan_sha256=checksum(out / "plan.json"))
    publish(out / "integrity.json", result)
    report("store verified", files=count)
    print(result, flush=True)


def compare_stations(args):
    out = args.output
    integrity = read(out / "integrity.json")
    check_file(out / "plan.json", integrity["plan_sha256"])
    check_file(out / "world/receipt.json", integrity["receipt_sha256"])
    plan = read(out / "plan.json")
    reader = TileReader(out / "world", args.tool)
    index = Reference(args.archive).index
    if not plan["profile"] == reader.receipt["profile"] == index["profile"]:
        raise ValueError("Incompatible reference or tile store")
    coverage = read(args.archive / "coverage.json")
    if plan["stations_sha256"] != coverage["tables"]["station-metrics.csv"]:
        raise ValueError("Station catalogue changed")
    rows, jobs = stations(args.archive, index, coverage)
    stats = validate_stations(args, reader, rows, jobs, plan, coverage)
    publish(out / "station-check.json", dict(checked=now(), **stats))
    publish(out / "status.json", dict(state="stations checked", compared=len(rows),
                                     mismatches=stats["mismatches"], updated=now()))
    print(stats, flush=True)
    if stats["mismatches"]:
        raise ValueError("Inspect mismatches in agreement.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direct", type=Path, help="Matching MeshDetail.dll for a new v2 build")
    parser.add_argument("--compare", action="store_true", help="Replay the station PLYs from the verified store")
    parser.add_argument("--batch-size", type=int, default=96)
    for name in ("archive", "output", "game", "tool", "controllers"):
        parser.add_argument("--" + name, type=Path, required=name != "controllers")
    args = parser.parse_args()
    if args.batch_size < 1 or any(args.output.resolve().is_relative_to(p.resolve()) for p in (args.archive, args.game)):
        parser.error("Use a fresh output outside the reference and game")
    if os.name == "nt":
        pin_worker()
        os.environ["DOTNET_GCHeapHardLimit"] = "80000000" if args.direct else "70000000"
    if args.compare:
        compare_stations(args)
    else:
        build(args)
