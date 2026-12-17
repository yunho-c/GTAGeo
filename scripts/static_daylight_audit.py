"""Read the original daylight stencils into memory and retain only comparison counts."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import subprocess

import cv2
import numpy as np

import atlas_media
from run_atlas_pilot import ATLAS, load, save
from run_static_pilot import OUTPUT, SOURCE, WORK, directory

HEADINGS = ("N", "S", "E", "W", "U", "D")
REMOTE = """
import base64, json, sys, zipfile
from pathlib import Path
root = Path('E:/GTAGeo-data/road-runs/20m').resolve()
requests = json.loads(sys.stdin.readline())
for key, (relative, prefix, suffixes) in requests.items():
    path = (root / relative).resolve()
    if not path.is_relative_to(root):
        raise ValueError(relative)
    names = ['ground-view-pano/' + prefix + suffix for suffix in suffixes]
    if path.suffix == '.zip':
        with zipfile.ZipFile(path) as z:
            data = [z.read(name) for name in names]
    else:
        data = [(path / name).read_bytes() for name in names]
    print(json.dumps([key, [base64.b64encode(d).decode() for d in data]]), flush=True)
"""


def masks(rows):
    records = load(SOURCE / "catalog/daylight.json")
    archives = load(SOURCE / "source-retirement/daylight-archives.json")["G14W-E"]
    suffixes = [f"_{h}_stencil.png" for h in HEADINGS] + ["_stencil.png"]
    requests = {}
    for pair in rows:
        k = pair["station"]
        rec = records[k]
        if rec["station_id"] != pair["station_id"]:
            raise ValueError(k)
        prefix = rec["prefix"]
        if k == "station-00011":
            folder = ATLAS.parent / "road-runs/whispymound-02/capture/ground-view-pano"
            yield k, [(folder / (prefix + suffix)).read_bytes() for suffix in suffixes]
            continue
        if k in archives:
            if archives[k]["station_id"] != rec["station_id"]:
                raise ValueError(k)
            relative = archives[k]["archive"]
        else:
            relative = Path(rec["source"]).relative_to(SOURCE.parent).as_posix()
        requests[k] = [relative, prefix, suffixes]
    remote = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                             "G14@g14w", "python -c \"import sys;exec(sys.stdin.readline())\""],
                            input=("exec(" + repr(REMOTE) + ")\n" + json.dumps(requests) + "\n").encode(),
                            capture_output=True, timeout=240, check=True)
    for line in remote.stdout.splitlines():
        k, values = json.loads(line)
        if not requests.pop(k, None) or len(values) != 7:
            raise ValueError(k)
        yield k, [base64.b64decode(d, validate=True) for d in values]
    if requests:
        raise ValueError(f"Missing original daylight stencils: {list(requests)}")


def decode(data, shape):
    a = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
    if a.ndim == 3 and np.array_equal(a[:,:,0], a[:,:,1]) and np.array_equal(a[:,:,0], a[:,:,2]):
        a = a[:,:,0]
    if a.shape != shape or a.dtype != np.uint8:
        raise ValueError("Unexpected original stencil dimensions or type")
    return a


def audit(counts_only=False):
    rows = {p["station"]:p for p in load(OUTPUT / "manifest.json") if p["condition"] == "daylight"}
    results = {}
    for k, images in masks(rows.values()):
        pair = rows[k]
        hist = sum(np.bincount(decode(buf, (1024, 1024)).ravel(), minlength=256) for buf in images[:6])
        pano = decode(images[6], (2048, 4096))
        mask = (pano == 1) | (pano == 2)
        stats = dict(samples=int(hist.sum()), pedestrians=int(hist[1]), vehicles=int(hist[2]),
                     actor_pixels=int(hist[1]+hist[2]), panorama_actor_pixels=int(mask.sum()),
                     histogram={str(i):int(hist[i]) for i in np.flatnonzero(hist)},
                     source_sha256=[hashlib.sha256(buf).hexdigest() for buf in images])
        if not counts_only:
            original = atlas_media.read_range_mm(SOURCE / pair["original"])[mask]
            new = atlas_media.read_range_mm(directory(pair))[mask]
            common = (original > 0) & (new > 0)
            change = new[common] - original[common]
            stats.update(common=int(common.sum()), farther_25cm=int((change > 250).sum()),
                         farther_1m=int((change > 1000).sum()), closer_25cm=int((change < -250).sum()),
                         original_only=int(((original > 0) & (new == 0)).sum()),
                         static_only=int(((new > 0) & (original == 0)).sum()))
        results[k] = stats
    if set(results) != set(rows) or len(results) != 32:
        raise ValueError("Incomplete daylight audit")
    dest = WORK / "original-stencils.json" if counts_only else OUTPUT / "daylight-comparison.json"
    save(dest, results)
    print(dest, {k:sum(r[k] for r in results.values()) for k in next(iter(results.values()))
                 if k not in ("histogram", "source_sha256")})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--counts-only", action="store_true")
    audit(parser.parse_args().counts_only)
