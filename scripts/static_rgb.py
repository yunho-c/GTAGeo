"""Screen archived static training panoramas without changing captures or receipts."""
import argparse
from collections import defaultdict
import csv
import hashlib
import json
from pathlib import Path
import re

import cv2
import numpy as np

if __package__:
    from . import atlas_media
else:
    import atlas_media


def menu_repetition(bgr):
    """A stitched menu repeats bright lettering on black in the eight equatorial views."""
    if bgr.shape != (2048, 4096, 3):
        raise ValueError("Expected a 4096 x 2048 static panorama")
    band = cv2.cvtColor(bgr[880:1168], cv2.COLOR_BGR2GRAY)
    dark, bright = float(np.mean(band < 10)), float(np.mean(band > 100))
    sectors = band.reshape(len(band), 8, 512).transpose(1, 0, 2).reshape(8, -1).astype(np.float32)
    sectors -= sectors.mean(axis=1, keepdims=True)
    sectors /= np.maximum(np.linalg.norm(sectors, axis=1, keepdims=True), 1e-6)
    repeat = float(np.median((sectors @ sectors.T)[np.tril_indices(8, -1)]))
    return dict(dark=dark, bright=bright, correlation=repeat,
                suspect=dark > .50 and bright > .025 and repeat > .80)


class RGBIndex:
    """Track collisions as pairs arrive, without decoding or retaining RGB images."""

    def __init__(self):
        self.by_hash = defaultdict(dict)

    def matches_other_station(self, record):
        bucket = self.by_hash.get(record["sha256"][atlas_media.JXL[0]], {})
        return any(station != record["station_id"] for station in bucket.values())

    def add(self, key, record):
        bucket = self.by_hash[record["sha256"][atlas_media.JXL[0]]]
        bucket[key] = record["station_id"]
        return set(bucket) if len(set(bucket.values())) > 1 else set()


def duplicate_keys(records):
    """Return every member, including the first, of each cross-station RGB collision."""
    index, duplicates = RGBIndex(), set()
    for key, record in records.items():
        duplicates.update(index.add(key, record))
    return duplicates


def training_records(root):
    plan = json.loads((root / "catalog/plan/stations.json").read_bytes())
    records = {}
    for row in plan["stations"]:
        if row["split"] != "train":
            continue
        station = row["station"]
        if not re.fullmatch(r"station-[0-9]{5}", station):
            raise ValueError("Invalid station path")
        for condition, *_ in plan["conditions"]:
            if not re.fullmatch("[a-z0-9-]+", condition):
                raise ValueError("Invalid condition path")
            key = station + "/" + condition
            path = root / key / "capture.json"
            if not path.is_file():
                continue
            record = json.loads(path.read_bytes())
            if (record["station_id"] != row["station_id"] or record["condition"] != condition
                    or record.get("split", "train") != "train" or key in records
                    or atlas_media.media_names(record) != atlas_media.JXL):
                raise ValueError(f"Unexpected capture identity or media at {path}")
            records[key] = dict(station_id=row["station_id"], sha256=record["sha256"])
    return records


def audit(root, output, *, decode_all=False):
    """Index a snapshot first. Always verify files in duplicate clusters, decoding each hash once."""
    root, output = Path(root).resolve(), Path(output).resolve()
    if root == output or root in output.parents:
        raise ValueError("Choose an output outside the archive")
    records = training_records(root)
    if not records:
        raise ValueError("No completed training pairs")
    duplicates = duplicate_keys(records)
    print(f"{len(records)} training pairs, {len(duplicates)} cross-station duplicates", flush=True)
    menus, rejects = {}, []
    rgb, depth = atlas_media.JXL
    for i, (key, record) in enumerate(records.items(), 1):
        hashes = record["sha256"]
        if not decode_all and key not in duplicates:
            continue
        path = root / key / rgb
        if hashlib.sha256(path.read_bytes()).hexdigest() != hashes[rgb]:
            raise ValueError(f"RGB checksum mismatch at {path}")
        if hashes[rgb] not in menus:
            menus[hashes[rgb]] = menu_repetition(atlas_media.read_rgb(path))
        suspect = menus[hashes[rgb]]["suspect"]
        if key in duplicates or suspect:
            if hashlib.sha256((path.parent / depth).read_bytes()).hexdigest() != hashes[depth]:
                raise ValueError(f"Depth checksum mismatch at {key}")
            station, condition = key.split("/")
            rejects.append(dict(station=station, condition=condition, station_id=record["station_id"],
                                duplicate_rgb=key in duplicates, menu=suspect, rgb_sha256=hashes[rgb],
                                depth_sha256=hashes[depth]))
        if i % 250 == 0:
            print(f"Checked {i} / {len(records)}", flush=True)
    summary = dict(training_records=len(records), decode_all=decode_all, distinct_rgb_decoded=len(menus),
                   cross_station_duplicates=len(duplicates), suspect_menus=sum(r["menu"] for r in rejects),
                   excluded=len(rejects), distinct_excluded_depths=len({r["depth_sha256"] for r in rejects}))
    output.mkdir(parents=True, exist_ok=False)
    with (output / "exclude-and-recapture.csv").open("w", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=["station", "condition", "station_id", "duplicate_rgb",
                                                   "menu", "rgb_sha256", "depth_sha256"])
        writer.writeheader()
        writer.writerows(rejects)
    (output / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--decode-all", action="store_true", help="Also screen unique RGB images for menus")
    args = parser.parse_args()
    print(json.dumps(audit(args.root, args.output, decode_all=args.decode_all)))
