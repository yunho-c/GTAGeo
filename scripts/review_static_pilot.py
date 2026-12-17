"""Audit the static pilot using full-resolution metric returns and build an offline review."""
import base64
from collections import Counter, defaultdict
import csv
import gzip
import json
from pathlib import Path
import statistics
import tempfile

import cv2
import numpy as np

import atlas_media
from static_rgb import menu_repetition
from run_atlas_pilot import digest, load, save
from run_static_pilot import CONDITIONS, OUTPUT, SOURCE, WORK, directory, existing, manifest

LEVELS = (100, 250, 1000)
ORDER = [r[0] for r in CONDITIONS]


def report_spread(original, static):
    """Per-ray max minus min in integer mm, on identical all-valid support."""
    if len(original) != len(static) or len(static) < 2:
        raise ValueError("Need matched condition groups")
    lo, hi = np.minimum.reduce(original), np.maximum.reduce(original)
    new_lo, new_hi = np.minimum.reduce(static), np.maximum.reduce(static)
    old, new = lo > 0, new_lo > 0
    common = old & new
    shared = int(common.sum())
    if not shared:
        raise ValueError("No common range samples")
    before = hi - lo
    after = new_hi - new_lo
    result = dict(rays=int(lo.size), shared=shared, original_valid=int(old.sum()),
                  static_valid=int(new.sum()), original_only=int((old & ~new).sum()),
                  static_only=int((new & ~old).sum()))
    lower = slice(lo.shape[0] // 2, None)
    result["lower_shared"] = int(common[lower].sum())
    for mm in LEVELS:
        left = (before > mm) & common
        right = (after > mm) & common
        result[f"original_gt_{mm}mm"] = int(left.sum())
        result[f"static_gt_{mm}mm"] = int(right.sum())
        result[f"resolved_{mm}mm"] = int((left & ~right).sum())
        result[f"introduced_{mm}mm"] = int((right & ~left).sum())
        result[f"lower_original_gt_{mm}mm"] = int(left[lower].sum())
        result[f"lower_static_gt_{mm}mm"] = int(right[lower].sum())
    return result


def ratios(stats):
    result = dict(stats)
    for mm in LEVELS:
        old = stats[f"original_gt_{mm}mm"]
        new = stats[f"static_gt_{mm}mm"]
        result[f"original_gt_{mm}mm_pct"] = 100 * old / stats["shared"]
        result[f"static_gt_{mm}mm_pct"] = 100 * new / stats["shared"]
        result[f"relative_reduction_{mm}mm_pct"] = 100 * (old-new) / old if old else None
    return result


def frame(pair, static):
    folder = directory(pair) if static else SOURCE / pair["original"]
    meta = load(folder / "capture.json")
    if static:
        if not existing(pair):
            raise ValueError(f"Missing verified JPEG XL pair at {folder}")
        qc = meta["static_scene"]
        hist = {int(k):v for k,v in qc["histogram"].items()}
        if (qc["samples"] != 6 * 1024**2 or sum(hist.values()) != qc["samples"]
                or sum(v for k,v in hist.items() if k in (1,2)) != qc["actor_pixels"]
                or sum(v for k,v in hist.items() if k & 15 in (1,2)) != qc["flagged_pixels"]
                or bool(qc["flagged_pixels"]) != meta["needs_review"]
                or qc["frames"] < 18 or meta["rgb_stitch"]["encoding"] != atlas_media.RGB_ENCODING):
            raise ValueError(f"Invalid capture evidence at {folder}")
    else:
        if digest(folder / "capture.json") != pair["original_record_sha256"]:
            raise ValueError(f"Original metadata changed for {folder}")
        if any(digest(folder / name) != sha for name,sha in meta["sha256"].items()):
            raise ValueError(f"Original image checksum mismatch for {folder}")
    if len(meta["views"]) != 18 or len(meta["depth_projections"]) != 6:
        raise ValueError(f"Missing camera or depth records for {folder}")
    for view in meta["views"]:
        obs = view["observed"]
        w = obs["weather"].upper()
        if ("RAIN" if w == "RAINING" else w) != pair["weather"]:
            raise ValueError(f"Recorded weather mismatch at {folder}")
        if (static or pair["condition"] != "daylight") and obs["time"] != pair["clock"] + ":00":
            raise ValueError(f"Recorded time mismatch at {folder}")
    mm = atlas_media.read_range_mm(folder, meta)
    rgb = atlas_media.read_rgb(folder / atlas_media.JXL[0],
                               reversible_jpeg=meta["rgb_stitch"]["encoding"].get("reversible_jpeg", False))
    if rgb.shape != (2048,4096,3):
        raise ValueError(f"Invalid RGB dimensions for {folder}")
    return meta, rgb, mm


def check_pose(pair, left, right):
    if [v["heading"] for v in left["views"]] != [v["heading"] for v in right["views"]]:
        raise ValueError("Mismatched view order")
    distances, angles = [], []
    for a,b in zip(left["views"], right["views"]):
        ca, cb = a["camera"], b["camera"]
        np.testing.assert_allclose(ca["K"], cb["K"], atol=.001, rtol=0)
        if ca["resolution"] != cb["resolution"] or ca["resolution"] != [1024,1024]:
            raise ValueError("Camera resolution changed")
        p, q = np.array(ca["camera_to_world"]), np.array(cb["camera_to_world"])
        distances.extend([np.linalg.norm(p[:3,3]-q[:3,3]), np.linalg.norm(q[:3,3]-pair["baseline_center"])])
        for u,v in zip(p[:3,:3].T, q[:3,:3].T):
            angles.append(float(np.degrees(np.arctan2(np.linalg.norm(np.cross(u,v)), u @ v))))
    if max(distances) > .02 or max(angles) > .02:
        raise ValueError(f"Camera poses differ for {pair['original']}")
    return float(max(distances)), max(angles)


def preview(rgb, mm):
    # Reduced browser data is embedded in the review only. Metrics use the full images.
    ok, webp = cv2.imencode(".webp", cv2.resize(rgb, (1536, 768), interpolation=cv2.INTER_AREA),
                           [cv2.IMWRITE_WEBP_QUALITY, 85])
    if not ok:
        raise ValueError("Cannot create review preview")
    sampled = mm[4::8,4::8].astype("<u4")
    raw = sampled.view(np.uint8).reshape(256,512,4)[:,:,:3].transpose(2,0,1).tobytes()
    return dict(rgb=base64.b64encode(webp).decode(), mm=base64.b64encode(gzip.compress(raw, 2, mtime=0)).decode())


def paired_counts(a, b):
    common = (a > 0) & (b > 0)
    diff = b - a
    return dict(shared=int(common.sum()), original_positive=int((a > 0).sum()),
                static_positive=int((b > 0).sum()), farther_1m=int((common & (diff > 1000)).sum()),
                closer_1m=int((common & (diff < -1000)).sum()),
                lost_return=int(((a > 0) & (b == 0)).sum()), new_return=int(((b > 0) & (a == 0)).sum()))


def hud_repetition(rgb):
    """Screen for a minimap repeated every 45 degrees in the lower part of the stitch.

    Compare band-pass luminance in the same local region of eight sectors. The
    median of the 28 pair scores limits the effect of a few repeated road features.
    Treat a hit as a reason to inspect RGB, never as a segmentation label.
    """
    gray = cv2.cvtColor(rgb[1220:1490], cv2.COLOR_BGR2GRAY).astype(np.float32)
    detail = cv2.GaussianBlur(gray, (0,0), 1.5) - cv2.GaussianBlur(gray, (0,0), 8)
    sectors = detail.reshape(270,8,512).transpose(1,0,2)[:,40:228,12:284]
    patches = np.clip(sectors, -10, 10).reshape(8,-1)
    pairs = np.tril_indices(8,-1)
    strength = float(np.median((patches @ patches.T / patches.shape[1])[pairs]))
    centered = patches - patches.mean(axis=1, keepdims=True)
    unit = centered / np.maximum(np.linalg.norm(centered, axis=1, keepdims=True), 1e-6)
    score = float(np.median((unit @ unit.T)[pairs]))
    # The quit prompt repeats at the horizon, outside the minimap crop.
    menu = menu_repetition(rgb)["suspect"] if rgb.shape == (2048, 4096, 3) else False
    return dict(strength=strength, correlation=score, menu=menu,
                suspect=menu or (strength > .25 and score > .02))


def compare(pair):
    old, rgb, a = frame(pair, False)
    old_hud = hud_repetition(rgb)
    left = preview(rgb, a)
    del rgb
    meta, rgb, b = frame(pair, True)
    new_hud = hud_repetition(rgb)
    right = preview(rgb, b)
    distance, angle = check_pose(pair, old, meta)
    qc = meta["static_scene"]
    dest = directory(pair)
    row = dict(station=pair["station"], station_id=pair["station_id"], road=pair["road"],
               condition=pair["condition"], old_clock=old["views"][0]["observed"]["time"],
               new_clock=meta["views"][0]["observed"]["time"], old_stitch=old["rgb_stitch"]["version"],
               center_delta_m=distance, axis_delta_degrees=angle, completed=meta["completed"],
               **{"original_hud_"+k:v for k,v in old_hud.items()},
               **{"static_hud_"+k:v for k,v in new_hud.items()},
               session=meta["session"], prefix=meta["prefix"], attempt=meta["attempt"],
               actor_pixels=qc["actor_pixels"], flagged_pixels=qc["flagged_pixels"], frames=qc["frames"],
               samples=qc["samples"], views=qc["views"], vehicle_hides=qc["vehicle_hides"],
               ped_hides=qc["ped_hides"], bytes=sum((dest / k).stat().st_size for k in meta["sha256"]),
               capture_sha256=digest(dest / "capture.json"), original=pair["original"], **paired_counts(a,b))
    return row, a, b, [left,right]


def throughput(rows):
    """Separate warm inter-checkpoint time from launch-inclusive time and failed preflight."""
    details, gaps = [], []
    per_condition = defaultdict(list)
    rows_by_key = {(r["session"],r["prefix"]):r for r in rows}
    for session in sorted(WORK.glob("session-*")):
        if not (session / "launch.json").is_file():
            continue
        launch = load(session / "launch.json")["time"]
        done = load(session / "closed.json")["time"]
        records, finished, superseded = [], set(), set()
        for i,p in enumerate(load(session / "pairs.json")):
            prefix = f"urban_{i:07d}"
            row = rows_by_key.get((session.name,prefix))
            reject = session / (prefix+"-retry.json")
            replaced = session / (prefix+"-superseded.json")
            if row:
                records.append((row["completed"],row["condition"],True))
            elif reject.exists():
                records.append((load(reject)["time"], p["condition"], False))
            elif replaced.exists():
                marker = load(replaced)
                if (marker["station"],marker["condition"]) != (p["station"],p["condition"]):
                    raise ValueError(f"Incorrect replay record for {session.name}/{prefix}")
                superseded.add(prefix)
            else:
                continue
            finished.add(prefix)
        rendered = set()
        if (session / "metadata.csv").exists():
            with (session / "metadata.csv").open(encoding="utf-8-sig", newline="") as f:
                rendered = {Path(v["file"]).name.rsplit("_", 1)[0] for v in csv.DictReader(f, delimiter=";")}
        if not finished <= rendered:
            raise ValueError(f"Missing per-view logs for {session.name}")
        records.sort()
        for first, second in zip(records, records[1:]):
            seconds = second[0] - first[0]
            gaps.append(seconds)
            per_condition[second[1]].append(seconds)
        accepted = sum(t[2] for t in records)
        deployment = load(session/"game-backup/deployed.json")
        details.append(dict(session=session.name, launch=launch, closed=done, attempts=len(rendered),
                            interrupted=sorted(rendered-finished), superseded=len(superseded),
                            retries=len(records)-accepted,
                            retained=accepted, first_checkpoint_s=records[0][0]-launch if records else None,
                            elapsed_s=done-launch, mod_sha256=next(v for k,v in deployment.items()
                                                                if k.endswith("DataGeneration.dll"))))
    active = [d for d in details if d["attempts"] and not d["superseded"]]
    if sum(d["retained"] for d in active) != len(rows):
        raise ValueError("Session timestamps do not account for every pair")
    wall = active[-1]["closed"]-active[0]["launch"]
    total = details[-1]["closed"]-details[0]["launch"]
    return dict(sessions=details, attempt_count=sum(d["attempts"] for d in active),
                all_rendered_attempts=sum(d["attempts"] for d in details),
                superseded=sum(d["superseded"] for d in details),
                retries=sum(d["retries"] for d in active), interrupted=sum(len(d["interrupted"]) for d in active),
                launch_to_close_s=wall, retained_per_hour=3600*len(rows)/wall,
                elapsed_including_preflight_s=total, per_hour_including_preflight=3600*len(rows)/total,
                median_s=statistics.median(gaps), p90_s=float(np.percentile(gaps,90)),
                mean_s=statistics.mean(gaps), interval_count=len(gaps),
                median_by_condition_s={k:statistics.median(v) for k,v in per_condition.items()})


def csv_file(name, rows):
    with (OUTPUT/name).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def station_result(group):
    rows, original, static, media = [], [], [], []
    for pair in group:
        row, a, b, previews = compare(pair)
        rows.append(row)
        original.append(a)
        static.append(b)
        media.append(previews)
    # Exclude the legacy daylight capture in a separate sensitivity analysis.
    return rows, report_spread(original,static), report_spread(original[1:],static[1:]), media


def main():
    pairs = manifest()
    if pairs != load(OUTPUT / "manifest.json"):
        raise ValueError("Pilot plan changed")
    wanted = {directory(p).resolve() for p in pairs}
    if {p.parent.resolve() for p in OUTPUT.glob("station-*/*/capture.json")} != wanted:
        raise ValueError("Missing or unexpected capture folders")
    if any(p.is_file() for p in WORK.glob("session-*/ground-view-pano/**/*")):
        raise ValueError("Pilot scratch files remain")
    baseline = load(OUTPUT / "daylight-comparison.json")
    grouped = defaultdict(list)
    for p in pairs:
        grouped[p["station"]].append(p)
    all_four, extra_three = Counter(), Counter()
    station_rows, captures, data = [], [], {}
    for k,group in grouped.items():
        if [r["condition"] for r in group] != ORDER:
            raise ValueError(f"Wrong condition order for {k}")
        rows, counts, extras, encoded = station_result(group)
        all_four.update(counts)
        extra_three.update(extras)
        captures.extend(rows)
        data[k] = encoded
        station_rows.append(dict(station=k, road=rows[0]["road"], station_id=rows[0]["station_id"],
                                 day_original_actors=baseline[k]["actor_pixels"],
                                 day_lost=baseline[k]["original_only"],
                                 day_behind=baseline[k]["farther_25cm"], day_common=baseline[k]["common"],
                                 day_static_actors=rows[0]["actor_pixels"],
                                 flagged=sum(r["flagged_pixels"] for r in rows), **ratios(counts)))
        print(k, counts["shared"], counts["original_gt_1000mm"], counts["static_gt_1000mm"],flush=True)
    day = {k:sum(v[k] for v in baseline.values()) for k in next(iter(baseline.values()))
           if k not in ("histogram","source_sha256")}
    day["static_actor_pixels"] = sum(r["day_static_actors"] for r in station_rows)
    summary = dict(stations=len(grouped), pairs=len(captures), actor_samples=sum(r["samples"] for r in captures),
                   actor_pixels=sum(r["actor_pixels"] for r in captures),
                   flagged_pixels=sum(r["flagged_pixels"] for r in captures),
                   original_hud_suspects=sum(r["original_hud_suspect"] for r in captures),
                   static_hud_suspects=sum(r["static_hud_suspect"] for r in captures),
                   max_pose_delta_m=max(r["center_delta_m"] for r in captures),
                   max_axis_delta_deg=max(r["axis_delta_degrees"] for r in captures),
                   image_bytes=sum(r["bytes"] for r in captures), throughput=throughput(captures),
                   day=day, all_four=ratios(all_four), extra_three=ratios(extra_three),
                   stations_improved=sum(r["original_gt_1000mm"] > r["static_gt_1000mm"] for r in station_rows),
                   stations_equal=sum(r["original_gt_1000mm"] == r["static_gt_1000mm"] for r in station_rows),
                   original_root=SOURCE.as_uri(), station_results=station_rows, rows=captures)
    csv_file("paired-captures.csv", captures)
    csv_file("depth-consistency.csv", station_rows)
    save(OUTPUT/"pilot-summary.json",summary)
    write_review(summary, data)
    print(json.dumps({k:v for k,v in summary.items() if k not in ("station_results","rows")},indent=2))


def write_review(summary, data):
    template = Path(__file__).with_name("static_pilot_review.html").read_text(encoding="utf-8")
    encoded = json.dumps(summary,separators=(",",":"),allow_nan=False).replace("<","\\u003c")
    with tempfile.TemporaryDirectory(dir=OUTPUT) as temp:
        staged = Path(temp) / "review.html"
        with staged.open("w",encoding="utf-8") as f:
            first,last = template.replace("__SUMMARY__",encoded).split("<!--PREVIEWS-->")
            f.write(first)
            for k,values in data.items():
                f.write(f'<script id="media-{k}" type="application/json">')
                json.dump(values,f,separators=(",",":"))
                f.write('</script>\n')
            f.write(last)
        staged.replace(OUTPUT/"review.html")


if __name__ == "__main__":
    main()
