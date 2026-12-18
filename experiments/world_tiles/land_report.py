# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the full-landmass deliverables against the repaired O16W reference and station tiles."""
import argparse
from collections import Counter
import csv
import hashlib
import json
import os
from pathlib import Path

from scripts.run_mesh_atlas import now, pin_worker, publish
from static_geometry.inputs import digest
from static_geometry.reference import check_file, checksum
from .benchmark import cells, read, volume


def descriptors(stream):
    """Stream the v1 asset dictionary without expanding the entire world in RAM."""
    decoder = json.JSONDecoder()
    data = stream.read(1 << 20)
    pos = data.index('"assets":{') + len('"assets":{')
    while True:
        try:
            key, end = decoder.raw_decode(data, pos)
            if data[end] != ":":
                raise RuntimeError("Expected an asset key")
            asset, end = decoder.raw_decode(data, end+1)
            sep = data[end]
        except (json.JSONDecodeError, IndexError):
            more = stream.read(1 << 20)
            if not more:
                raise ValueError("Invalid or truncated v1 metadata")
            data = data[pos:] + more
            pos = 0
            continue
        yield key, asset
        if sep == "}":
            return
        if sep != ",":
            raise ValueError("Invalid asset dictionary")
        pos = end + 1


def asset_hashes(world):
    """Hash every local vertex and face byte together with normalized descriptors, in file order."""
    result = {}
    with (world / "world.json").open(encoding="utf-8") as meta, (world / "assets.bin").open("rb") as pack:
        for key, asset in descriptors(meta):
            h = hashlib.sha256()
            for group in asset["groups"]:
                if group.pop("offset") != pack.tell():
                    raise ValueError(f"Noncontiguous buffer for asset {key}")
                size = group["vertices"] * group["stride"] + 2 * group["indices"]
                buf = pack.read(size)
                if len(buf) != size:
                    raise ValueError(f"Truncated geometry for asset {key}")
                h.update(buf)
            if key in result:
                raise ValueError(f"Duplicate archetype {key}")
            result[key] = (h.hexdigest(), digest(asset))
        if pack.read(1):
            raise ValueError("Unaccounted geometry bytes")
    return result


def compare_assets(root, old):
    original = asset_hashes(old / "world")
    expanded = asset_hashes(root / "world")
    if len(original) != 25475 or len(expanded) != read(root / "audit/structure.json")["assets"]:
        raise ValueError("Unexpected store inventory")
    differences = [k for k in original if original[k] != expanded.get(k)]
    result = dict(checked=now(), old_receipt=checksum(old / "world/receipt.json"),
                  new_receipt=checksum(root / "world/receipt.json"), original=len(original),
                  expanded=len(expanded), original_digest=digest(original), differences=differences)
    publish(root / "asset-check.json", result)
    if differences:
        raise ValueError(f"{len(differences)} asset differences, see asset-check.json")
    print(result, flush=True)


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def check_extent(plan, census, coverage):
    """Every edge query must fit, including the tile beyond the last placement."""
    height = census["height"]
    bounds = height["min"][:2] + height["max"][:2]
    instances = census["min"][:2] + census["max"][:2]
    width = plan["width_m"]
    extent = [n * width for n in plan["first"]] + [(n+1) * width for n in plan["last"]]
    if (bounds != plan["height_bounds"] or instances != plan["placement_bounds"] or
            coverage["covered_bounds"] != extent or
            any(extent[i] + width > min(bounds[i], instances[i]) or
                extent[i+2] - width < max(bounds[i+2], instances[i+2]) for i in range(2))):
        raise ValueError("The grid does not match the surveyed bounds and margin")


def check_queries(root, archive, overlap, plan, stats, probes):
    check_file(archive / "station-metrics.csv", plan["stations_sha256"])
    check_file(root / "agreement.csv", stats["agreement_sha256"])
    ref = rows(archive / "station-metrics.csv")
    replay = rows(root / "agreement.csv")
    if (len(ref) != 4256 or len({r["scene"] for r in replay}) != len(ref) or
            stats["exact"] != len(ref) or stats["mismatches"] or
            Counter(r["split"] for r in ref) != {"train": 4021, "test": 235}):
        raise ValueError("Incomplete station replay")
    for r, s in zip(ref, replay, strict=True):
        if (any(r[k] != s[k] for k in ("station", "station_id", "split", "triangles")) or
                s["scene"] != Path(r["mesh"]).parent.name or s["exact"] != "True" or
                not r["ply_sha256"] == s["reference_sha256"] == s["reconstructed_sha256"] or
                s["bytes"] != r["ply_bytes"]):
            raise ValueError(f"Station mismatch at {r['station']}")
    check_file(root / "off-route.csv", probes["table_sha256"])
    results = rows(root / "off-route.csv")
    if (Counter(r["area"] for r in results) != dict(coastal=12, remote=12, mountain=12, island=12)
            or len({r["scene"] for r in results}) != 48 or probes["exact"] != len(results)):
        raise ValueError("Incomplete direct comparison")
    for r, seed in zip(results, read(root / "probes.json"), strict=True):
        xyz = [float(r[k]) for k in ("x_m","y_m","z_m")]
        if (not r["scene"] == digest(xyz)[:32] == seed["scene"] or overlap.intersection(cells(xyz)) or
                int(r["triangles"]) <= 0 or r["direct_sha256"] != r["tile_sha256"] or r["exact"] != "True"):
            raise ValueError(f"Invalid off-route comparison at {xyz}")


def finish(root, old, archive):
    integrity = read(root / "integrity.json")
    check_file(root / "plan.json", integrity["plan_sha256"])
    check_file(root / "world/receipt.json", integrity["receipt_sha256"])
    plan = read(root / "plan.json")
    check_file(old / "summary.json", read(old / "complete.json")["summary_sha256"])
    station_store = read(old / "summary.json")
    check_file(old / "world/receipt.json", station_store["world_receipt"])
    baseline = read(old / "world/receipt.json")
    receipt = read(root / "world/receipt.json")
    stats = read(root / "station-check.json")
    shared = read(root / "asset-check.json")
    if (not receipt["profile"] == plan["profile"] == baseline["profile"] or
            not stats["world_receipt"] == integrity["receipt_sha256"] == shared["new_receipt"] or
            receipt["reader_sha256"] != plan["reader"]["TileTool.dll"] or
            stats["agreement_sha256"] != station_store["agreement_sha256"] or
            stats["plan_sha256"] != integrity["plan_sha256"] or shared["differences"] or
            shared["old_receipt"] != station_store["world_receipt"] or
            len(receipt["files"]) != integrity["files"]):
        raise ValueError("Inconsistent store receipts")
    for key, sha in plan["reader"].items():
        if key.endswith(".dll"):
            check_file(root / "reader" / key, sha)
    overlap, files = set(), Counter()
    for name, expected in baseline["files"].items():
        if name.startswith("tiles/"):
            overlap.add(tuple(map(int, Path(name).stem.split("_"))))
        elif name.startswith(("textures/", "masks/")):
            if receipt["files"].get(name) != expected:
                raise ValueError(f"Shared asset differs at {name}")
            files[name.split("/")[0]] += 1
    census = read(root / "census/census.json")
    audit = read(root / "audit/structure.json")
    coverage = read(root / "land-coverage.json")
    check_extent(plan, census, coverage)
    exceptions = read(root / "height-exceptions.json")
    check_file(root / "height-exceptions.csv", exceptions["table_sha256"])
    definitions = rows(root / "census/definition-audit.csv")
    tiles = rows(root / "tile-coverage.csv")
    footprint = {(int(r["x"]), int(r["y"])) for r in tiles if r["street_view"] == "True"}
    inventory = {f'tiles/{r["x"]}_{r["y"]}.json' for r in tiles}
    if (footprint != overlap or len(overlap) != 657 or
            not len(inventory) == len(tiles) == plan["tiles"] == coverage["tiles"] == audit["tiles"] or
            inventory != {k for k in receipt["files"] if k.startswith("tiles/")} or
            coverage["supported"] != coverage["nonzero_height_cells"] or
            exceptions["inspected"] != coverage["supported"] - coverage["supported_above_zero"] or
            sum(int(r["placements"]) for r in definitions) != census["unknown"] or
            census["known"] != audit["placements"] + audit["unavailable_placements"] or
            census["candidates"] != census["known"] + census["invalid"] + census["unknown"]):
        raise ValueError("Incomplete geographic or placement coverage")
    probes = read(root / "off-route.json")
    check_queries(root, archive, overlap, plan, stats, probes)
    if volume(root / "world") != stats["tile_bytes"]:
        raise ValueError("Store size changed after station checks")
    reports = ["plan.json", "integrity.json", "grid.json", "extraction.json", "world/receipt.json",
               "asset-check.json", "station-check.json", "agreement.csv", "off-route.json", "off-route.csv",
               "land-coverage.json", "tile-coverage.csv", "probes.json", "height-exceptions.json",
               "height-exceptions.csv"]
    for folder in ("audit", "census", "reader"):
        reports.extend(f"{folder}/{p.name}" for p in sorted((root / folder).iterdir()) if p.is_file())
    summary = dict(profile="0913ecc", finished=now(), integrity=integrity, coverage=coverage,
                   structure=audit, census=census, exceptions=exceptions, station_check=stats,
                   off_route=probes, asset_check=shared, shared_files=files,
                   x64c_definitions=sum(int(r["placements"]) for r in definitions if r["x64c_definition"]),
                   build_seconds=read(root / "extraction.json")["seconds"],
                   station_store_bytes=station_store["tile_bytes"]["total"],
                   reports={name: checksum(root / name) for name in reports})
    publish(root / "summary.json", summary)
    for name, sha in read(root / "summary.json")["reports"].items():
        check_file(root / name, sha)
    publish(root / "complete.json", dict(verified=now(), summary_sha256=checksum(root / "summary.json")))
    publish(root / "status.json", dict(state="complete", compared=stats["exact"], mismatches=0,
                                       off_route=probes["exact"], tiles=coverage["tiles"], updated=now()))
    print(read(root / "status.json"), stats["tile_bytes"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive", "output", "station-tiles"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    if os.name == "nt":
        pin_worker()
    compare_assets(args.output, args.station_tiles)
    finish(args.output, args.station_tiles, args.archive)
