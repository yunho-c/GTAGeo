# SPDX-License-Identifier: GPL-3.0-or-later
"""Audit a complete recovery landmass against v2 and the isolated 172-record study."""
import argparse
from collections import Counter
import json
import mmap
import os
from pathlib import Path
import re

from scripts.run_mesh_atlas import now, pin_worker, publish, table
from static_geometry.reference import check_file, checksum
from .land_report import asset_hashes, read, rows
from .recovery import placement


def placements(world):
    """Read the compact World.cs serialization without expanding two entire maps in RAM."""
    with (world / "world.json").open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        start = data.find(b'"placements":[')
        end = data.find(b'],"maps":[', start)
        if start < 0 or end < 0:
            raise ValueError("Missing placement or map arrays")
        yield json.loads(b"{" + data[end+2:])
        start += len(b'"placements":[')
        for separator in re.compile(rb',(?=\{"map":)').finditer(data, start, end):
            yield data[start:separator.start()]
            start = separator.end()
        yield data[start:end]


def placement_order(before, after, sites):
    """Remove only the known additions. Require all remaining placements in original order."""
    layout = next(before)
    if layout != next(after):
        raise ValueError("Different map bounds or tile layout")
    mapping, recovered = [], {}
    index = 0
    other = next(before, None)
    for i, data in enumerate(after):
        if data == other:
            mapping.append(index)
            index += 1
            other = next(before, None)
            continue
        item = json.loads(data)
        item["map"] = layout["maps"][item["map"]]["name"]
        key = placement(item)
        site = sites.get(key)
        if site is None or key in recovered or any(
                item["transform"][k] != site[k] for k in ("position", "scale")):
            raise ValueError(f"Unexpected placement or transform at {i}: {key}")
        recovered[key] = i
        mapping.append(None)
    if other is not None or recovered.keys() != sites.keys():
        raise ValueError("Missing original or recovered placement")
    return layout, mapping, recovered


def baseline(root, files):
    check_file(root / "summary.json", read(root / "complete.json")["summary_sha256"])
    summary = read(root / "summary.json")
    for name in (*files, "world/receipt.json", "agreement.csv"):
        check_file(root / name, summary["reports"][name])
    return summary


def inventory(root, previous, pilot, prior, study):
    old, new = previous / "world", root / "world"
    proof = read(root / "integrity.json")
    check_file(root / "plan.json", proof["plan_sha256"])
    check_file(new / "receipt.json", proof["receipt_sha256"])
    receipt = read(new / "receipt.json")
    if (receipt["profile"]["extractor"] != study["profile"]["extractor"] or
            receipt["profile"]["surface_policy"] != "hourly-lamps-tree-alpha-v3" or
            prior["profile"]["surface_policy"] != study["profile"]["surface_policy"]):
        raise ValueError("Expected a v2 baseline, matching recovery extractor and v3 visibility")

    audit = read(pilot / "inspection/placements.json")
    sites = {placement(s): s for s in audit if s["method"] in ("skin_bind", "start_model")}
    if Counter(s["method"] for s in sites.values()) != {"skin_bind": 121, "start_model": 31}:
        raise ValueError("Unexpected recovery inventory")
    layout, mapping, added = placement_order(placements(old), placements(new), sites)
    counts = Counter()
    for cell in layout["tiles"]:
        name = f"tiles/{cell}.json"
        ids = read(new / name)
        if [mapping[i] for i in ids if mapping[i] is not None] != read(old / name):
            raise ValueError(f"Retained placement membership differs in {cell}")
        counts.update(i for i in ids if mapping[i] is None)
    if set(counts) != set(added.values()) or len(layout["tiles"]) != 7800:
        raise ValueError("Incomplete coverage of recovered placements")
    table(root / "recovered-placements.csv", [
        dict(index=i, tiles=counts[i], **sites[key]) for key, i in added.items()])

    original = asset_hashes(old)
    expanded = asset_hashes(new)
    control = asset_hashes(pilot / "world")
    keys = {str(s["hash"]) for s in sites.values()}
    if (len(keys) != 33 or keys & original.keys() or expanded.keys() != original.keys() | keys or
            any(expanded[k] != v for k, v in original.items()) or
            any(expanded[k] != control[k] for k in keys)):
        raise ValueError("Asset buffers, material bindings or source descriptors differ")
    prior_files = read(old / "receipt.json")["files"]
    common = [p for p in prior_files if p.startswith(("textures/", "masks/"))]
    for name in [*common, "grass.bin", "grass.json"]:
        if receipt["files"].get(name) != prior_files[name]:
            raise ValueError(f"Changed or missing payload {name}")

    census = root / "census"
    unresolved = read(root / "audit/unavailable.json")
    tests = Counter(str(s["hash"]) for s in audit if s["method"] == "offshore_test")
    editor = Counter(str(s["hash"]) for s in audit if s["method"] == "editor_set")
    links = {(s["map"], s["entity"], s["hash"], s["start"], s["end"])
             for s in audit if s["method"] == "map_controller"}
    actual = {(s["map"], s["entity"], s["hash"], s["start"], s["end"])
              for s in read(census / "map-controllers.json")}
    missing = {r["type_hash"]: int(r["placements"]) for r in rows(census / "definition-audit.csv")}
    if (unresolved != tests or missing != editor or actual != links or len(links) != 16 or
            len(mapping) - len(added) != prior["structure"]["placements"]):
        raise ValueError("Unexplained source records")
    excluded = [r for r in rows(previous / "census/unavailable.csv") if r["hash"] in tests]
    if {r["hash"]: int(r["placements"]) for r in excluded} != tests:
        raise ValueError("Missing v2 test drawable records")
    table(census / "unavailable.csv", excluded)
    return dict(tiles=len(layout["tiles"]), retained_placements=len(mapping)-len(added),
                additions=len(added), added_tile_references=sum(counts.values()),
                retained_assets=len(original), new_assets=len(keys), retained_images=len(common),
                map_controllers=len(links), offshore_tests=sum(tests.values()), editor_sets=sum(editor.values()),
                previous_receipt=prior["integrity"]["receipt_sha256"], receipt=proof["receipt_sha256"],
                pilot_receipt=study["integrity"]["receipt_sha256"],
                placements_sha256=checksum(root / "recovered-placements.csv"))


def delta(old, new, control):
    if (old["scene"], old["station"], old["split"]) != (new["scene"], new["station"], new["split"]):
        raise ValueError("Station order or split changed")
    before, after = int(old["triangles"]), int(new["triangles"])
    restored, reference = before, old["tile_sha256"]
    if control is not None:
        restored, reference = int(control["triangles"]), control["tile_sha256"]
        if (control["v2_sha256"] != old["tile_sha256"] or control["station"] != old["station"] or
                control["direct_sha256"] != reference or restored - before != int(control["delta"])):
            raise ValueError("Inconsistent regional station comparison")
    if (restored < before or after > restored or new["direct_sha256"] != new["tile_sha256"] or
            (reference == new["tile_sha256"]) != (after == restored)):
        raise ValueError(f"Unexplained geometry change at {old['station']}")
    return dict(station=old["station"], split=old["split"], scene=old["scene"],
                v2_triangles=before, recovered=restored-before, daylight_hidden=restored-after,
                v3_triangles=after, net=after-before, v2_sha256=old["tile_sha256"],
                recovery_before_lamp_filter_sha256=reference, v3_sha256=new["tile_sha256"])


def stations(root, previous, pilot, study):
    check_file(root / "agreement.csv", read(root / "tiles-status.json")["table_sha256"])
    controls = {r["scene"]: r for r in rows(pilot / "agreement.csv") if r["station"]}
    old, new = rows(previous / "agreement.csv"), rows(root / "agreement.csv")
    data = [delta(a, b, controls.get(a["scene"])) for a, b in zip(old, new, strict=True)]
    keys = {r["scene"] for r in data}
    if (len(data) != len(keys) or len(keys) != 4256 or not controls.keys() <= keys or
            len(controls) != study["station_checks"]["station_queries"] or
            len(keys - controls.keys()) != study["station_checks"]["other_stations_outside_bounds"] or
            sum(r["recovered"] for r in data) != study["station_checks"]["added"]):
        raise ValueError("Incomplete recovery station inventory")
    table(root / "station-deltas.csv", data)
    return dict(stations=len(data), changed=sum(r["v2_sha256"] != r["v3_sha256"] for r in data),
                with_recovery=sum(r["recovered"] > 0 for r in data),
                with_daylight_filter=sum(r["daylight_hidden"] > 0 for r in data),
                triangles={k: sum(r[k] for r in data) for k in
                           ("v2_triangles", "recovered", "daylight_hidden", "v3_triangles", "net")},
                table_sha256=checksum(root / "station-deltas.csv"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("output", "previous", "pilot"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("phase", choices=("inventory", "stations"))
    args = parser.parse_args()
    if os.name == "nt":
        pin_worker()
    if args.output.resolve() in {args.previous.resolve(), args.pilot.resolve()}:
        parser.error("Use a separate recovery landmass")
    prior = baseline(args.previous, ["census/unavailable.csv"])
    study = baseline(args.pilot, ["inspection/placements.json"])
    if study["original_receipt"] != prior["integrity"]["receipt_sha256"]:
        raise ValueError("Pilot baseline differs")
    if args.phase == "inventory":
        result = inventory(args.output, args.previous, args.pilot, prior, study)
    else:
        result = stations(args.output, args.previous, args.pilot, study)
    publish(args.output / f"recovery-{args.phase}.json", dict(checked=now(), **result))
    print(result)
