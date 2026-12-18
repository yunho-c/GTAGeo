# SPDX-License-Identifier: GPL-3.0-or-later
"""Verify a complete v2 landmass and compare its retained geometry to the v1 build."""
import argparse
from collections import Counter
import hashlib
import os
from pathlib import Path

from scripts.run_mesh_atlas import now, pin_worker, publish
from static_geometry.inputs import digest
from static_geometry.reference import check_file, checksum
from .benchmark import cells, read, volume
from .land_report import check_extent, descriptors, rows


def primary(world):
    """Hash all original vertex/index bytes and geometry descriptors in source order.

    A v2 asset may also have a cloth sheet, new texture bindings and a schedule.
    These are deliberately excluded from the primary geometry comparison.
    """
    result = {}
    with (world / "world.json").open(encoding="utf-8") as meta, (world / "assets.bin").open("rb") as pack:
        for key, asset in descriptors(meta):
            h = hashlib.sha256()
            for group in asset["groups"]:
                if group.pop("offset") != pack.tell():
                    raise ValueError(f"Noncontiguous geometry for {key}")
                length = group["vertices"] * group["stride"] + group["indices"] * 2
                if group.pop("cloth", False):
                    pack.seek(length, 1)
                    continue
                data = pack.read(length)
                if len(data) != length:
                    raise ValueError(f"Truncated asset {key}")
                group.pop("material")
                h.update(digest(group).encode())
                h.update(data)
            if key in result:
                raise ValueError(f"Repeated asset {key}")
            result[key] = (asset["name"], h.hexdigest())
        if pack.tell() != os.fstat(pack.fileno()).st_size:
            raise ValueError("Unaccounted geometry")
    return result


def compare_primary(root, old):
    old_sha, new_sha = (checksum(p/"world/receipt.json") for p in (old,root))
    first = primary(old/"world")
    second = primary(root/"world")
    missing = sorted(set(first)-set(second))
    changed = {k:[first[k][0],second[k][0]] for k in first.keys() & second.keys() if first[k] != second[k]}
    result = dict(original_receipt=old_sha, receipt=new_sha, previous=len(first), current=len(second),
                  added=len(second.keys()-first.keys()), retained=len(first)-len(missing)-len(changed),
                  missing=missing, changed=changed)
    publish(root/"primary-check.json", result)
    print("Primary assets", len(first), len(second), "missing",len(missing),"changed",len(changed),flush=True)


def check_stations(root, archive, plan, status):
    direct = read(root/"direct-status.json")
    check_file(root/"direct.json", direct["direct_sha256"])
    check_file(root/"agreement.csv", status["table_sha256"])
    check_file(archive/"station-metrics.csv",plan["stations_sha256"])
    reference = rows(archive/"station-metrics.csv")
    measured = rows(root/"agreement.csv")
    control = read(root/"direct.json")
    if (direct["state"] != "complete" or direct["triangles"] != status["triangles"] or
            direct["stations"] != len(reference) or status["stations"] != len(reference) or
            control["checker"]["Extract.cs"] != plan["reader"]["Extract.cs"] or
            control["checker"]["CodeWalker.Core.dll"] != plan["reader"]["CodeWalker.Core.dll"] or
            len(reference) != 4256 or len({r["scene"] for r in measured}) != len(reference) or
            control["checksum"] != digest(control["rows"]) or status["exact"] != len(reference) or
            sum(int(r["triangles"]) for r in measured) != status["triangles"] or
            sum(int(r["ply_bytes"]) for r in measured) != status["total_ply_bytes"] or
            sum(r["tile_sha256"] != r["old_sha256"] for r in measured) != status["changed"] or
            Counter(r["split"] for r in measured) != {"train":4021, "test":235}):
        raise ValueError("Incomplete station comparison")
    for ref, source, tile in zip(reference, control["rows"], measured, strict=True):
        if (not Path(ref["mesh"]).parent.name == source["scene"] == tile["scene"] or
                ref["station"] != tile["station"] or ref["split"] != tile["split"] or
                ref["ply_sha256"] != tile["old_sha256"] or ref["triangles"] != tile["old_triangles"] or
                not source["direct_sha256"] == tile["direct_sha256"] == tile["tile_sha256"] or
                tile["changed"] != str(tile["old_sha256"] != tile["tile_sha256"]) or
                tile["exact"] != "True" or int(tile["triangles"]) != source["triangles"] or
                int(tile["ply_bytes"]) != source["ply_bytes"]):
            raise ValueError(f"Mismatch at {ref['station']}")
    return {r["scene"]:r["direct_sha256"] for r in measured}


def check_examples(root, rich, original, stations):
    check_file(root/"rich-checks.csv", rich["rich_sha256"])
    check_file(root/"off-route.csv", rich["off_route_sha256"])
    data = rows(root/"rich-checks.csv")
    if (len({r["scene"] for r in data}) != 64 or rich["exact"] != 64 or
            Counter(r["area"] for r in data) != dict(station=16,mountain=12,island=12,coastal=12,remote=12) or
            [r for r in data if r["area"] != "station"] != rows(root/"off-route.csv")):
        raise ValueError("Incomplete rich checks")
    for r in data:
        key = r["scene"]
        xyz = [float(r[k]) for k in ("x_m","y_m","z_m")]
        if (key != digest(xyz)[:32] or r["direct_sha256"] != r["tile_sha256"] or
                r["night_direct_sha256"] != r["night_tile_sha256"] or r["exact"] != "True"):
            raise ValueError(f"Hourly mesh mismatch at {key}")
        if r["area"] == "station":
            if stations[key] != r["direct_sha256"]:
                raise ValueError(f"Full and geometry-only extractors disagree at {key}")
        elif original.intersection(cells(xyz)):
            raise ValueError(f"Off-route probe touches the original footprint at {key}")


def check_previous_sites(root, old, former):
    """Account for sites that moved when terrain probes were selected again."""
    check_file(old/"off-route.csv", former["reports"]["off-route.csv"])
    before = rows(old/"off-route.csv")
    after = {r["scene"]:r["direct_sha256"] for r in rows(root/"off-route.csv")}
    repeated = rows(root/"previous-sites.csv")
    if len(before) != 48 or len({r["scene"] for r in repeated}) != len(before):
        raise ValueError("Missing original off-route sites")
    for ref, row in zip(before, repeated, strict=True):
        key = row["scene"]
        if (ref["scene"] != key or ref["direct_sha256"] != row["v1_sha256"] or
                row["exact"] != "True" or row["v2_direct_sha256"] != row["v2_tile_sha256"] or
                (key in after and after[key] != row["v2_direct_sha256"]) or
                row["changed"] != str(row["v1_sha256"] != row["v2_direct_sha256"])):
            raise ValueError(f"Original off-route site comparison failed at {key}")
    return dict(exact=len(repeated), changed=sum(r["changed"]=="True" for r in repeated),
                distinct_sites=len(set(after).union(r["scene"] for r in repeated)))


def finish(root, old, archive):
    integrity = read(root/"integrity.json")
    check_file(root/"plan.json",integrity["plan_sha256"])
    check_file(root/"world/receipt.json",integrity["receipt_sha256"])
    check_file(old/"summary.json", read(old/"complete.json")["summary_sha256"])
    former = read(old/"summary.json")
    check_file(old/"world/receipt.json",former["integrity"]["receipt_sha256"])
    check_file(old/"tile-coverage.csv",former["reports"]["tile-coverage.csv"])
    original = {(int(r["x"]),int(r["y"])) for r in rows(old/"tile-coverage.csv") if r["street_view"]=="True"}
    receipt = read(root/"world/receipt.json")
    plan = read(root/"plan.json")
    policy = read(root/"world/policy.json")
    if policy != {k:plan["profile"][k] for k in
                  ("surface_policy","preview_hour","excluded_proxy_assets","time_flags_source","format")}:
        raise ValueError("Tile visibility policy differs from the build plan")
    for key in ("TileTool.dll","CodeWalker.Core.dll"):
        check_file(root/"reader"/key,plan["reader"][key])
    station = read(root/"tiles-status.json")
    rich = read(root/"rich-status.json")
    comparison = read(root/"primary-check.json")
    if (not rich["receipt"] == station["receipt"] == integrity["receipt_sha256"] == comparison["receipt"] or
            comparison["original_receipt"] != former["integrity"]["receipt_sha256"] or
            comparison["previous"] != former["structure"]["assets"] or
            comparison["missing"] or comparison["changed"] or comparison["retained"] != comparison["previous"] or
            rich["state"] != "complete" or station["state"] != "complete" or
            receipt["profile"] != plan["profile"] or "x64c.rpf" not in plan["profile"]["extractor"]["legacy_inventory"] or
            receipt["reader_sha256"] != plan["reader"]["TileTool.dll"] or len(receipt["files"]) != integrity["files"]):
        raise ValueError("Mismatched profiles or verification receipts")
    census = read(root/"census/census.json")
    structure = read(root/"audit/structure.json")
    coverage = read(root/"land-coverage.json")
    exceptions = read(root/"height-exceptions.json")
    check_file(root/"height-exceptions.csv",exceptions["table_sha256"])
    check_extent(plan,census,coverage)
    grid = rows(root/"tile-coverage.csv")
    covered = {f'tiles/{r["x"]}_{r["y"]}.json' for r in grid}
    old_members = {(int(r["x"]),int(r["y"])) for r in grid if r["street_view"]=="True"}
    unavailable = read(root/"audit/unavailable.json")
    supplemental = set(read(root/"census/supplemental.json"))
    controllers = read(root/"census/map-controllers.json") if "map_controllers" in census else []
    if (len(controllers) != census.get("map_controllers", 0) or
            len({(c["map"], c["entity"], c["hash"]) for c in controllers}) != len(controllers) or
            any(not c["start"] or not c["end"] for c in controllers)):
        raise ValueError("Incomplete or duplicate composite map links")
    if (not len(covered)==len(grid)==structure["tiles"]==coverage["tiles"]==plan["tiles"]==7800 or
            covered != {k for k in receipt["files"] if k.startswith("tiles/")} or
            old_members != original or len(original) != 657 or
            coverage["supported"] != coverage["nonzero_height_cells"] or
            exceptions["inspected"] != coverage["supported"] - coverage["supported_above_zero"] or
            census["candidates"] != census["known"]+census["invalid"]+census["unknown"]+len(controllers) or
            census["known"] != structure["placements"]+structure["unavailable_placements"] or
            sum(unavailable.values()) != structure["unavailable_placements"] or
            sum(v for k,v in unavailable.items() if int(k) in supplemental) + structure["supplemental_placements"]
            != census["supplemental"] or comparison["current"] != structure["assets"] or
            (root/"world/grass.bin").stat().st_size != 16*census["instances"]):
        raise ValueError("Full grid, source inventory or placement checks failed")
    stations = check_stations(root,archive,plan,station)
    check_examples(root,rich,original,stations)
    previous_sites = check_previous_sites(root,old,former) if (root/"previous-sites.csv").is_file() else None
    sizes = volume(root/"world")
    reports = [p for p in root.iterdir() if p.suffix in (".json",".csv")
               and p.name not in ("summary.json","complete.json","status.json")]
    reports.append(root/"world/receipt.json")
    for folder in ("reader","audit","census"):
        reports.extend(p for p in (root/folder).iterdir() if p.is_file())
    summary = dict(finished=now(),profile=plan["profile"],integrity=integrity,
                   structure=structure,census=census,coverage=coverage,exceptions=exceptions,station_check=station,
                   examples=rich,previous_sites=previous_sites,primary=comparison,
                   previous_store_bytes=former["station_check"]["tile_bytes"]["total"],
                   tile_bytes=sizes,build_seconds=read(root/"extraction.json")["seconds"],
                   reports={p.relative_to(root).as_posix():checksum(p) for p in sorted(reports)})
    publish(root/"summary.json",summary)
    for path, sha in read(root/"summary.json")["reports"].items():
        check_file(root/path,sha)
    publish(root/"complete.json",dict(verified=now(),summary_sha256=checksum(root/"summary.json")))
    publish(root/"status.json",dict(state="complete",updated=now(),tiles=len(grid),compared=len(stations),
                                    mismatches=0,rich=rich["exact"],off_route=48))
    print(read(root/"status.json"),sizes,flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("archive","output","previous"):
        parser.add_argument("--"+name, type=Path, required=True)
    parser.add_argument("--primary",action="store_true",help="Compare all original primary buffers before finalizing")
    args = parser.parse_args()
    if os.name == "nt":
        pin_worker()
    if args.primary:
        compare_primary(args.output, args.previous)
    else:
        finish(args.output, args.previous, args.archive)
