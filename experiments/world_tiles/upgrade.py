# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a separate placement-corrected world and daytime station meshes from v3."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

from scripts.check_mesh_atlas import ply_size
from scripts.run_mesh_atlas import pin_worker, publish
from static_geometry.__main__ import runtime, shader_table
from static_geometry.inputs import digest
from static_geometry.placements import POLICY
from static_geometry.reference import check_file, checksum
from .benchmark import read
from .landmass import bundle_reader, current_profile


def centers(previous):
    check_file(previous / "agreement.csv", read(previous / "tiles-status.json")["table_sha256"])
    with (previous / "agreement.csv").open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    jobs = {}
    for r in rows:
        xyz = [float(r[k]) for k in ("x_m", "y_m", "z_m")]
        if r["scene"] != digest(xyz)[:32] or r["scene"] in jobs or r["split"] not in ("train", "test"):
            raise ValueError(f"Invalid station at {r['station']}")
        jobs[r["scene"]] = xyz
    if len(jobs) != read(previous / "tiles-status.json")["stations"]:
        raise ValueError("Incomplete station inventory")
    return rows, jobs


def audit_stations(previous, output):
    rows, jobs = centers(previous)
    if read(output / "centers.json") != jobs:
        raise ValueError("Station coordinates changed")
    if set(p.stem for p in (output / "high").glob("*.ply")) != set(jobs):
        raise ValueError("Station set changed")
    table = output / "stations.csv"
    total = changed = size = 0
    with table.open("x", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["station", "split", "scene", "x_m", "y_m", "z_m", "mesh",
                         "triangles", "vertices", "bytes", "sha256", "changed_from_v3"])
        for row in rows:
            key = row["scene"]
            name = f"high/{key}.ply"
            path = output / name
            with path.open("rb") as src:
                triangles = int(re.search(rb"\nelement face (\d+)\n", src.read(512))[1])
            vertices, length = ply_size(path, triangles)
            sha = checksum(path)
            different = sha != row["tile_sha256"]
            writer.writerow([row["station"], row["split"], key, *jobs[key], name, triangles,
                             vertices, length, sha, different])
            total += triangles
            size += length
            changed += different
    return dict(stations=len(rows), changed=changed, triangles=total, bytes=size, table_sha256=checksum(table))


def inherited(files):
    return {k: v for k, v in files.items() if k in {"assets.bin", "grass.bin", "grass.json"}
            or k.startswith(("masks/", "textures/"))}


def check_source(previous, profile):
    path = previous / "world/receipt.json"
    check_file(path, read(previous / "integrity.json")["receipt_sha256"])
    old = read(path)
    check_file(previous / "world/world.json", old["files"]["world.json"])
    for k in ("legacy_inventory", "codewalker", "shaders"):
        if old["profile"]["extractor"][k] != profile["extractor"][k]:
            raise ValueError(f"Source differs from previous build at {k}")
    return old


def seal(previous, output, profile, tool):
    old = check_source(previous, profile)
    dest = output / "world"
    profile = dict(profile, placement_policy=POLICY, placement_sha256=checksum(output / "placements.json"),
                   parent_receipt=checksum(previous / "world/receipt.json"))
    if read(dest / "policy.json")["placement_policy"] != POLICY:
        raise ValueError("Incorrect placement policy")
    files = inherited(old["files"])
    names = {p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()}
    if names != set(old["files"]):
        raise ValueError("World file inventory changed")
    for name in sorted(names - files.keys()):
        files[name] = checksum(dest / name)
    publish(dest / "receipt.json", dict(profile=profile, reader_sha256=checksum(tool), files=files))
    return checksum(dest / "receipt.json")


def upgrade(args):
    profile, _ = current_profile(args)
    previous, dest = args.previous, args.output
    old = check_source(previous, profile)
    _, jobs = centers(previous)
    dest.mkdir(parents=True)
    bundle_reader(args.tool.parent, dest / "reader")
    tool = dest / "reader/TileTool.dll"
    catalog = dest / "placements.json"
    world = dest / "world"
    subprocess.run([runtime(), args.direct, args.game, shader_table(), "--placement-catalog", catalog], check=True)
    subprocess.run([runtime(), tool, "upgrade", previous / "world", catalog, world], check=True)

    def transfer(item):
        name, sha = item
        target = (world / name).resolve()
        if not target.is_relative_to(world.resolve()):
            raise ValueError("Unexpected path in previous receipt")
        target.parent.mkdir(exist_ok=True)
        with (previous / "world" / name).open("rb") as src, target.open("xb") as out:
            shutil.copyfileobj(src, out, length=2**20)
        check_file(target, sha)

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(transfer, inherited(old["files"]).items()))
    receipt = seal(previous, dest, profile, tool)
    publish(dest / "centers.json", jobs)
    subprocess.run([runtime(), tool, "ply", dest / "high", dest / "centers.json", "45", world, "11"],
                   check=True)
    stats = audit_stations(previous, dest)
    publish(dest / "complete.json", dict(receipt=receipt, **stats))
    print(json.dumps(stats))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("previous", "output", "game", "tool", "direct"):
        parser.add_argument(name, type=Path)
    if os.name == "nt":
        pin_worker()
        os.environ.setdefault("DOTNET_GCHeapHardLimit", "70000000")
    upgrade(parser.parse_args())
