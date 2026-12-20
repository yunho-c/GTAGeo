"""Score the 128-site O16W freeze study from closed sessions and read-only media.

Run with --save for one exclusive comparison.json, otherwise print to stdout.
No imports or calls to a live controller are required.
"""
import hashlib
import json
import math
from pathlib import Path
from statistics import mean, median
import sys
import time

import cv2
import numpy as np

import freeze_score as score
from freeze_score import ARCH, DAY, hashfile, read, require

STUDY = DAY / "freeze-128-20261220"
DESIGN = "ec83bce0aaf16ceaf2768cdc17eab7de01638badad48e96d26bf19161acb3815"
SCORES = "135b6ac3e2c6af25a833610c4e9a6b938c21feca6947d5a99466c399861e13c2"
ORDER = ["A1", "B1", "B2", "A2"]
N = 64


def design_info():
    # Git may check out the verified helper with CRLF on Windows.
    source = Path(score.__file__).read_text(encoding="utf-8").encode("utf-8")
    require(hashfile(STUDY / "design.json") == DESIGN and hashlib.sha256(source).hexdigest() == SCORES,
            "Inputs have changed")
    ds = read(STUDY / "design.json")
    require(ds["order"] == ORDER and hashfile(STUDY / "manifest.json") == ds["manifest"]
            and hashfile(DAY / "stations.json") == ds["plan"]
            and hashfile(STUDY / "trial_speed.py") == ds["worker"], "Study design changed")
    site = {row["station"]:row for row in read(DAY / "stations.json")["stations"]}
    plan = {n:dict(site[f"station-{n:05}"], condition="daylight", weather="EXTRASUNNY", clock="11:00",
                   static_scene=True, source_station=f"station-{n:05}")
            for group in ds["groups"].values() for n in group}
    require(len(plan) == len(set(row["station_id"] for row in plan.values())) == 128 and
            set(map(str,plan)) == set(ds["references"]), "Incomplete or overlapping design")
    return ds, plan


def completed(base):
    return [STUDY / a for a in (base,base+"r") if (STUDY/a/"trial.json").exists()]


class Session(score.Arm):
    def __init__(self, base, ds, plan):
        require(len(completed(base)) == 1, f"Need exactly one completed session for {base}")
        self.work, = completed(base)
        self.archive = ARCH / ds["archive"]
        label = self.work.name
        trial = read(self.work / "trial.json")
        started = read(self.work / "started.json")
        self.session = self.work / trial["session"]
        self.pairs = read(self.session / "pairs.json")
        self.receipts = trial["receipts"]
        self.start, self.end = started["started"], trial["finished"]
        self.worker_ok = bool(trial["worker_running"] and "Observing daylight controller" in
                              (self.work / "worker.log").read_text(errors="replace"))
        require(started["design"] == DESIGN and started["arm"] == trial["arm"] == label
                and self.session.parent == self.work and (self.session / "closed.json").exists()
                and not (self.session / "settle-probe.every").exists()
                and not list(self.session.glob("*-retry.json")), "Wrong run or unfinished session")
        entry = read(STUDY / "manifest.json")["arms"][base[0]]
        profile = dict(entry, name=STUDY.name + "-" + label)
        self.hold_ms = 2000 if base[0] == "A" else 1000
        require(read(self.session / "timing-profile.json") == profile and entry["hold_ms"] == self.hold_ms
                and all(hashfile(self.work / "runtime" / f) == h for f,h in entry["files"].items())
                and hashfile(self.work / "runtime/mod/DataGenerator.cs") == entry["source"],
                "Wrong build or hold")
        route = ds["groups"][base[1]]
        require(N == len(route) == len(self.pairs) == len(self.receipts) == started["requested"], "Size mismatch")
        stamps = []
        for i,n in enumerate(route):
            p = plan[n]
            alias = f"{p['station']}-{label}{i:02}"
            k = alias + "/daylight"
            receipt = self.receipts[k]
            require(self.pairs[i] == dict(p, station=alias, key=k, attempt=1)
                    and receipt["session"] == self.session.name and receipt["timing_profile"] == profile["name"]
                    and receipt["volume"] == "O16W-E" and receipt["relative"] == k
                    and read(self.work / "receipts" / k / "receipt.json") == receipt,
                    f"Unexpected row or receipt {k}")
            stamps.append(receipt["archived"])
        require(all(y>x for x,y in zip(stamps,stamps[1:])), "Receipt order")
        self.times = score.timing(self.session, N, self.hold_ms)
        self.times.update(label=label,session=self.session.name,receipt_span_s=stamps[-1]-stamps[0],
                          verified_per_hour=3600*(N-1)/(stamps[-1]-stamps[0]),wall_s=self.end-self.start,
                          worker_ok=self.worker_ok,retried=(label != base))


def reference(ds, n, row):
    ref = ds["references"][str(n)]
    path = ARCH / ref["run"] / ref["key"]
    require(set(ref["sha256"]) == {"capture.json","panorama.jxl","range_m.jxl"} and
            all(hashfile(path/k)==h for k,h in ref["sha256"].items()), f"Reference changed at {n}")
    rec = score.check(row,path)
    require(rec["session"] == ref["session"] and not rec["needs_review"], f"Bad reference at {n}")
    rgb, depth = score.atlas_media.read_pair(path,rec)
    require(np.isfinite(depth).all() and (depth>0).any(), "Invalid reference depth")
    return row,rec,rgb,depth


def comparison(left, right):
    result = score.compare(left, right)
    valid = (left[3] > 0) & (right[3] > 0)
    raw = cv2.absdiff(left[2], right[2])
    result["surface_rgb_mae"] = float(raw[valid].mean())
    high = cv2.inRange(raw, (0,0,0), (16,16,16)) == 0
    result["surface_color_gt16_pct"] = float(100*high[valid].mean())
    result["no_depth_color_gt16_pct_image"] = float(100*(high & (left[3]==0) & (right[3]==0)).mean())
    return result


def compare_time(samples):
    control,candidate = ([sample[arm] for sample in samples] for arm in ("A","B"))
    return dict(count=len(samples),control_median_s=median(control),candidate_median_s=median(candidate),
                control_mean_s=mean(control),candidate_mean_s=mean(candidate),
                median_interval_reduction_pct=100*(1-median(candidate)/median(control)),
                mean_interval_reduction_pct=100*(1-mean(candidate)/mean(control)),
                paired_median_seconds_saved=median(a-b for a,b in zip(control,candidate)),
                faster_count=sum(b<a for a,b in zip(control,candidate)))


def timing(sessions, ds, plan):
    combined = {}
    for arm in "AB":
        both = [sessions[arm+g].times for g in "12"]
        visits = [row for t in both for row in t["per_visit"]]
        vals = {"median_"+key:median(v[key] for v in visits) for key in visits[0]}
        combined[arm] = dict(vals,verified_per_hour=2*(N-1)*3600/sum(t["receipt_span_s"] for t in both),
                             wall_s=sum(t["wall_s"] for t in both))
    moves = []
    for g,ns in ds["groups"].items():
        for i,(u,v) in enumerate(zip(ns,ns[1:])):
            moves.append(dict(group=g, station=v, metres=math.dist(plan[u]["xyz"], plan[v]["xyz"]),
                              **{a:sessions[a+g].times["intervals_s"][i] for a in "AB"}))
    require(len(moves) == 126, "Missing intervals")
    return dict(overall=compare_time(moves), group_1_control_first=compare_time(moves[:N-1]),
                group_2_candidate_first=compare_time(moves[N-1:]),
                short=compare_time([q for q in moves if q["metres"]<=35]),
                long=compare_time([q for q in moves if q["metres"]>1000]),
                settings=combined, sessions={k:s.times for k,s in sessions.items()}, moves=moves)


def quality(pairs, repeats, gates):
    new, baseline = (score.summarize(items) for items in (pairs,repeats))
    def misses(items):
        lo,hi = gates["texture_ratio"]
        return [p["station"] for p in items if p["shared"] < gates["min_shared_valid"]
                or p["luma_median"] > gates["max_median_luma"] or not lo <= p["texture"] <= hi]
    extras = {k:new[k]["mean"]-baseline[k]["mean"] for k in ("gt1m_pct","changed_validity_pct")}
    failed, repeat_failed = misses(pairs), misses(repeats)
    ok = (not failed and not repeat_failed and extras["gt1m_pct"] <= gates["max_extra_gt1m_pct_points"]
          and extras["changed_validity_pct"] <= gates["max_extra_invalid_pct_points"])
    return dict(quality_pass=ok, failed_sites=failed, baseline_failed_sites=repeat_failed,
                extra_percentage_points=extras, matched=new, historical_two_second=baseline)


def evaluate(ds, plan):
    sessions = {k:Session(k,ds,plan) for k in ORDER}
    require(all(sessions[k].end < sessions[j].start for k,j in zip(ORDER,ORDER[1:])), "Session order")
    for f in ("template.toml","direct_depth.py","atlas_rgb.py","generate_data.py","scripts/atlas_media.py",
              "GTAGeoDirectRgb.asi","GTAGeoDirectDepth.addon64","mod/StaticSceneGuard.cs"):
        require(len({hashfile(s.work/"runtime"/f) for s in sessions.values()}) == 1, f"Runtime drift in {f}")
    perf = timing(sessions, ds, plan)
    pairs, repeats = [], []
    for g,ns in ds["groups"].items():
        for i,n in enumerate(ns):
            a = sessions["A"+g].load(i)
            pairs.append(comparison(a, sessions["B"+g].load(i)))
            repeats.append(comparison(a, reference(ds, n, plan[n])))
            if (i+1)%8 == 0:
                print("Compared",len(pairs),"of 128",file=sys.stderr,flush=True)
    require(len(pairs) == len(repeats) == 128, "Missing comparisons")
    summary = quality(pairs,repeats,ds["gates"])
    gain = perf["overall"]["median_interval_reduction_pct"]
    return dict(design=DESIGN, scored=time.time(), sites=len(pairs), quality=summary,
                speed_target_pass=gain >= ds["gates"]["minimum_speedup_pct"], gates=ds["gates"],
                worker_warnings=[k for k,v in sessions.items() if not v.worker_ok],
                retried_arms=[k for k,v in sessions.items() if v.work.name!=k],
                timing=perf, matched=pairs, historical_two_second=repeats)


def main(argv):
    require(argv in ([],["--save"],["--wait-save"]), "Use --save, --wait-save or no option")
    ds, plan = design_info()
    if argv == ["--wait-save"]:
        limit = time.monotonic()+3*3600
        while not all(completed(label) for label in ORDER):
            require(time.monotonic()<limit, "No complete trial set in 3 hours")
            time.sleep(10)
    out = STUDY / "comparison.json"
    if argv:
        require(not out.exists(), "Existing results are immutable")
    data = evaluate(ds,plan)
    payload = json.dumps(data, allow_nan=False, indent=2)
    if not argv:
        print(payload)
        return
    tmp = STUDY / f"comparison-{time.time_ns()}.tmp"
    with tmp.open("x",encoding="utf-8") as f:
        f.write(payload)
    tmp.rename(out)  # Windows preserves the existing destination on a collision.
    print(out,hashfile(out),data["sites"],data["quality"]["quality_pass"],data["timing"]["overall"])


if __name__ == "__main__":
    main(sys.argv[1:])
