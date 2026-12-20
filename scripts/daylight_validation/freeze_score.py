"""Verify and compare archived matched 2s/1s freeze trials. Read-only except stdout."""
import argparse
from datetime import datetime
from pathlib import Path
import hashlib
import json
import os
import re
import statistics
import sys

import cv2
import numpy as np

DAY = Path(os.environ["LOCALAPPDATA"]) / "GTAGeo/static-daylight-20261219"
sys.path.insert(0, str(DAY / "controller/scripts"))
import atlas_media
from review_static_pilot import check_pose
from run_static_atlas import check

MATCH = [5212, 5213, 7306, 8122, 4877, 4760, 5405, 6400, 6401, 8305, 5212, 8122]
BASELINE = DAY / "match-settle-v2"
ARCH = Path("E:/GTAGeo-data/road-runs/20m")
cv2.setNumThreads(2)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def hashfile(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def timing(session, n, hold_ms):
    stamps = {}
    for line in (session / "logs/launcher.log").read_text(errors="replace").splitlines():
        m = re.search(r"urban_(\d{7})_(N|rgb)\b", line)
        if m and ("Decoded direct depth" in line or "Stitched calibrated" in line):
            stamps[int(m[1]), m[2]] = datetime.fromisoformat(line[:23].replace(",", ".")).timestamp()
    intervals = [stamps[i, "N"] - stamps[i - 1, "N"] for i in range(1, n)]
    require(all(stamps[i, "N"] > stamps[i-1, "rgb"] for i in range(1,n)), "Previous stitch incomplete")
    result = dict(median_interval_s=statistics.median(intervals),
                  mean_interval_s=statistics.mean(intervals), intervals_s=intervals)
    if hold_ms is None:
        return result
    records = []
    for i, line in enumerate((session / "freeze-timing.tsv").read_text(encoding="utf-8-sig").splitlines()):
        prefix, *fields = line.split("\t")
        hz, start, hold, drained, frozen, request = map(int, fields)
        require(prefix == f"urban_{i:07}" and hz > 0 and start < hold <= drained <= frozen <= request,
                f"Invalid timing row {line}")
        ms = lambda x: 1000 * x / hz
        require(abs(ms(hold-start) - hold_ms) < 250, f"Unexpected hold {prefix}")
        records.append(dict(hold_ms=ms(hold-start), drain_ms=ms(drained-hold),
                            freeze_ms=ms(frozen-start), request_ms=ms(request-start)))
    require(len(records) == n, "Missing timing rows")
    result["per_visit"] = records
    for field in records[0]:
        result["median_" + field] = statistics.median(x[field] for x in records)
    return result


class Arm:
    def __init__(self, work, archive, hold_ms=None):
        self.work = work
        self.archive = archive
        self.hold_ms = hold_ms
        summary = read(work / "trial.json")
        self.session = work / summary["session"]
        self.receipts = summary["receipts"]
        self.pairs = read(self.session / "pairs.json")
        require(len(self.receipts) == len(self.pairs) == len(MATCH), "Incomplete trial")
        require(set(self.receipts) == {row["key"] for row in self.pairs}, "Receipt mismatch")
        require([p["source_station"] for p in self.pairs] == [f"station-{i:05}" for i in MATCH],
                "Unexpected visit order")
        self.times = timing(self.session, len(self.pairs), hold_ms)
        times = [self.receipts[p["key"]]["archived"] for p in self.pairs]
        self.times["verified_per_hour"] = 3600*(len(times)-1)/(times[-1]-times[0])

    def load(self, i):
        row = self.pairs[i]
        receipt = self.receipts[row["key"]]
        folder = self.archive / row["key"]
        require(set(receipt["sha256"]) == {"capture.json", "panorama.jxl", "range_m.jxl"}
                and all(hashfile(folder / key) == h for key,h in receipt["sha256"].items()),
                f"Readback mismatch {folder}")
        record = check(row, folder)
        require(record["session"] == self.session.name and record["prefix"] == f"urban_{i:07}"
                and receipt["station_id"] == record["station_id"] == row["station_id"]
                and record["requested_weather"] == "EXTRASUNNY" and record["requested_clock"] == "11:00"
                and not receipt["needs_review"] and not receipt["hud"]["suspect"]
                and receipt["flagged_samples"] == 0 and receipt["wind"]["max_after_mps"] == 0
                and record["range_encoding"]["codec"] == "jxl-mm24-v1", f"Invalid scene {folder}")
        rgb, radial = atlas_media.read_pair(folder, record)
        require(rgb.shape == (2048,4096,3) and radial.shape == rgb.shape[:2] and
                np.isfinite(radial).all() and (radial>0).any(), "Invalid decoded pair")
        return row, record, rgb, radial


def compare(left, right):
    row, a, rgb, m = left
    other, b, other_rgb, n = right
    require(all(row[k] == other[k] for k in ("station_id","baseline_center","condition","xyz","clock","weather")),
            "Mismatched comparison")
    off, angle = check_pose(dict(row, original=row["source_station"]), a, b)
    g = cv2.cvtColor(rgb, cv2.COLOR_BGR2GRAY)
    h = cv2.cvtColor(other_rgb, cv2.COLOR_BGR2GRAY)
    color = cv2.absdiff(rgb, other_rgb)
    channel_delta = color.max(axis=2)
    color_mean = float(color.mean())
    del color
    valid = (m > 0) & (n > 0)
    delta = np.abs(m[valid] - n[valid])
    require(delta.size > 0, "No overlap")
    luma = cv2.absdiff(g,h)
    tiles = luma.reshape(32,64,64,64).mean(axis=(1,3))
    def texture(z):
        return float(np.mean(cv2.absdiff(z,cv2.GaussianBlur(z,(5,5),1.2)), where=valid))
    median,p95,p99 = np.percentile(luma[valid],[50,95,99])
    return dict(station=row["source_station"], offset_m=off, angle_deg=angle,
                shared=float(valid.sum()/max((m>0).sum(),(n>0).sum())),
                changed_validity_pct=float(np.mean((m>0)!=(n>0))*100),
                gt1m_pct=float(np.mean(delta>1)*100), gt10cm_pct=float(np.mean(delta>.1)*100),
                luma_median=float(median),luma_p95=float(p95),luma_p99=float(p99),
                texture=texture(h)/texture(g), luma_mae=float(luma.mean()), rgb_mae=color_mean,
                color_gt16_pct=float(100*np.mean(channel_delta>16)),
                peak_tile=float(tiles.max()), peak_xy=[int(k)*64 for k in np.unravel_index(tiles.argmax(),tiles.shape)[::-1]],
                tiles_gt10=int((tiles > 10).sum()))


def summarize(rows):
    return {key:dict(mean=float(np.mean(values)), maximum=float(max(values)), minimum=float(min(values)))
            for key in rows[0] if key not in ("station", "peak_xy")
            for values in [[r[key] for r in rows]]}


def evaluate(a, b, *, baseline_only=False):
    match = [compare(a.load(i), b.load(i)) for i in range(len(MATCH))]
    summary = summarize(match)
    result = dict(matched=match, summary=summary, control=a.times, candidate=b.times)
    if baseline_only:
        return result
    repeat = [compare(arm.load(i), arm.load(j)) for arm in [a,b] for i,j in ((0,10),(3,11))]
    ds = read(BASELINE / "design.json")
    extras = {k:summary[k]["mean"] - statistics.mean(row[k] for row in repeat)
              for k in ("gt1m_pct","changed_validity_pct")}
    passes = (all(r["shared"] >= ds["min_shared_valid"] and r["luma_median"] <= ds["max_median_luma"]
                  and ds["texture_ratio"][0] <= r["texture"] <= ds["texture_ratio"][1]
                  for r in match + repeat)
              and extras["gt1m_pct"] <= ds["max_extra_gt1m_pct_points"]
              and extras["changed_validity_pct"] <= ds["max_extra_invalid_pct_points"])
    paired_intervals = [x-y for x,y in zip(a.times["intervals_s"],b.times["intervals_s"])]
    freeze_advances = [x["freeze_ms"]-y["freeze_ms"] for x,y in zip(a.times["per_visit"],b.times["per_visit"])]
    result.update(repeats=repeat, extra_percentage_points=extras, standard_quality_pass=bool(passes),
                  paired_interval_reductions_s=paired_intervals, freeze_advances_ms=freeze_advances,
                  median_paired_interval_reduction_s=statistics.median(paired_intervals),
                  median_freeze_advance_ms=statistics.median(freeze_advances),
                  median_interval_reduction_pct=100*(1-b.times["median_interval_s"]/a.times["median_interval_s"]),
                  mean_interval_reduction_pct=100*(1-b.times["mean_interval_s"]/a.times["mean_interval_s"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prior", action="store_true", help="Score the two previous 2-second runs")
    parser.add_argument("--study", type=Path)
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--manifest", type=Path)
    args = parser.parse_args()
    if args.prior:
        a = Arm(BASELINE/"B", ARCH/"static-daylight-matched-settle-v2-20261219")
        b = Arm(DAY/"passive-settle-20261219/probe", ARCH/"static-passive-settle-20261219")
    else:
        if not all((args.study, args.archive, args.manifest)):
            parser.error("Set --study, --archive and --manifest for a live comparison")
        manifest = read(args.manifest)
        a,b = [Arm(args.study / arm, args.archive, manifest["arms"][arm]["hold_ms"]) for arm in "AB"]
        require((a.hold_ms, b.hold_ms) == (2000, 1000), "Unexpected experiment arms")
        for label, arm in zip("AB", (a,b)):
            for name, h in manifest["arms"][label]["files"].items():
                require(hashfile(arm.work / "runtime" / name) == h, "Wrong study binary")
            require(not (arm.session / "settle-probe.every").exists(), "Unexpected observer")
        for name in ("template.toml","generate_data.py","direct_depth.py","atlas_rgb.py",
                     "scripts/atlas_media.py","GTAGeoDirectRgb.asi","GTAGeoDirectDepth.addon64"):
            require(hashfile(a.work/"runtime"/name) == hashfile(b.work/"runtime"/name), f"Changed runtime {name}")
    print(json.dumps(evaluate(a,b,baseline_only=args.prior), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
