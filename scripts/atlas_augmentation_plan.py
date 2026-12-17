"""Pin the December station catalog, source associations and exact ground centers."""
from collections import Counter, defaultdict
import csv
import hashlib
import math
from pathlib import Path
import shutil

from augmentation_storage import RUN
from run_atlas_pilot import ATLAS, OUTPUT, digest, is_published, load, save

ROOT = ATLAS.parent / RUN
RUNTIME = ROOT / "runtime"
SPOOL = ROOT / "ready"
CATALOG = ROOT / "stations.json"
CONDITIONS = (("06:30", "FOGGY"), ("18:30", "RAIN"), ("22:00", "OVERCAST"))


def write_stations():
    ROOT.mkdir(parents=True, exist_ok=True)
    index = ATLAS / "atlas-index.csv"
    signoff = load(ATLAS / "unstarred-atlas-signoff.json")["planner_index"]
    if digest(index) != signoff["inventory_sha256"]:
        raise ValueError("Baseline index checksum mismatch")
    refs = defaultdict(list)
    with index.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            if row["status"] == "verified":
                refs[row["station_id"]].append(row)
    fingerprint = hashlib.sha256("\n".join(sorted(refs)).encode()).hexdigest()
    audit = load(ATLAS / "unstarred-final-storage-audit.json")
    if len(refs) != 4256 or fingerprint != audit["verified_eligible_station_ids_sha256"]:
        raise ValueError("Unexpected station selection")
    historical = load(ATLAS / "pose-review/historical-centers.json")
    catalog = load(ATLAS / "catalog.json")
    stations = []
    for i, (sid, sources) in enumerate(refs.items(), 1):
        source = sources[0]
        prefix = source["capture_prefix"]
        if len({(s["split"], s["path"], s["capture_prefix"]) for s in sources}) != 1:
            raise ValueError(f"Ambiguous station in atlas index: {sid}")
        if sid in historical:
            rec = historical[sid]
            if rec["prefix"] != prefix or rec["batch"] != Path(source["path"]).name + "-historical":
                raise ValueError(f"Unmatched historical record: {sid}")
            center = rec["xyz"]
        else:
            qc = load(ATLAS / "spool" / Path(source["path"]).parent.name / "qc" / (prefix + ".json"))
            if qc["planner_station"] != sid or qc["station"] != prefix:
                raise ValueError(f"QC record does not match {sid}")
            center = qc["camera_centers_ground_aerial"][0]
        if len(center) != 3 or not all(map(math.isfinite, center)):
            raise ValueError(f"Invalid center for {sid}")
        stations.append(dict(station_id=sid, station=f"station-{i:05d}", road=catalog[sid]["road"],
                             xyz=catalog[sid]["xyz"], baseline_center=center, split=source["split"], baseline=sources))
    if Counter(s["split"] for s in stations) != {"train":4021, "test":235}:
        raise ValueError("Invalid split totals")
    plan = dict(source_sha256=digest(index), conditions=[list(c) for c in CONDITIONS], stations=stations)
    if CATALOG.exists() and load(CATALOG) != plan:
        raise ValueError("Existing augmentation plan differs")
    save(CATALOG, plan)


def pairs():
    plan = load(CATALOG)
    if plan["conditions"] != [list(c) for c in CONDITIONS]:
        raise ValueError("Condition set has changed")
    result = {}
    for clock, weather in CONDITIONS:
        condition = clock.replace(":", "") + "-" + weather.lower()
        for row in plan["stations"]:
            key = row["station"] + "/" + condition
            result[key] = dict(row, key=key, clock=clock, weather=weather, condition=condition)
    if len(result) != 12768:
        raise ValueError("Invalid station-condition count")
    return result


def seed_pilot(plan):
    """Reuse accepted pilot pairs, with an independent copy in the publication queue."""
    import tempfile
    seeds = {}
    indexed = {(p["station_id"], p["condition"]): p for p in plan.values()}
    for p in load(OUTPUT / "manifest.json"):
        lookup = p["station_id"], p["condition"]
        if lookup not in indexed:
            continue
        row = indexed[lookup]
        if not is_published(p) or p["baseline_center"] != row["baseline_center"]:
            raise ValueError(f"Cannot reuse {lookup}")
        src = OUTPUT / p["station"] / p["condition"]
        meta = load(src / "capture.json")
        if len(meta["views"]) != 18 or (meta["requested_clock"], meta["requested_weather"]) != (row["clock"], row["weather"]):
            raise ValueError(f"Unexpected pilot metadata for {lookup}")
        key = row["key"]
        seeds[key] = digest(src / "capture.json")
        dest = SPOOL / key
        if dest.exists() or (ROOT / "receipts" / key / "receipt.json").exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            stage = Path(temp) / "pair"
            shutil.copytree(src, stage)
            stage.rename(dest)
    if len(seeds) != 24:
        raise ValueError("Expected 24 verified pilot pairs")
    save(ROOT / "pilot-seeds.json", seeds)


if __name__ == "__main__":
    write_stations()
    plan = pairs()
    seed_pilot(plan)
    print("Verified 4,256 stations and staged 24 pilot pairs for publication.")
