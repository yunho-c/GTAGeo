"""Audit a finished O16W ground pilot and write its local paired review."""
import base64
import csv
import json
import os
from pathlib import Path
import statistics

os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
import cv2
import numpy as np

import atlas_media
from run_atlas_pilot import OUTPUT, WORK, baseline_directory, digest, is_published, load, save


def webp_preview(rgb):
    ok, data = cv2.imencode(".webp", rgb, [cv2.IMWRITE_WEBP_QUALITY, 85])
    if not ok:
        raise OSError("Could not create review preview")
    return "data:image/webp;base64," + base64.b64encode(data).decode()


def range_preview(depth):
    small = cv2.resize(depth, (640, 320), interpolation=cv2.INTER_NEAREST)
    scale = np.minimum(np.log1p(small) / np.log(201), 1)
    rgb = cv2.applyColorMap(np.uint8(255 * scale), cv2.COLORMAP_VIRIDIS)
    rgb[small == 0] = 0
    return webp_preview(rgb)


def main():
    pairs = load(OUTPUT / "manifest.json")
    if len(pairs) != 128 or len({(p["station_id"], p["condition"]) for p in pairs}) != 128:
        raise ValueError("Expected eight stations across sixteen conditions")
    wanted = set()
    if any(p.is_file() for p in WORK.glob("session-*/ground-view-pano/*")):
        raise ValueError("Temporary capture files are still present")
    stats, review, stamps, originals, controls = [], [], {}, {}, {}
    for pair in pairs:
        if not is_published(pair):
            raise ValueError(f"Missing {pair['station_id']} {pair['condition']}")
        dest = OUTPUT / pair["station"] / pair["condition"]
        report = load(dest / "capture.json")
        rgb_name, range_name = atlas_media.media_names(report)
        wanted.update([dest / rgb_name, dest / range_name])
        source = pair["baseline"][0]
        if pair["station"] not in originals:
            directory = baseline_directory(source)
            with (directory / "metadata.csv").open(encoding="utf-8-sig", newline="") as f:
                originals[pair["station"]] = {Path(r["file"]).name: r for r in csv.DictReader(f, delimiter=";")}
        max_angle = 0.
        for view in report["views"]:
            original = originals[pair["station"]][source["capture_prefix"] + view["heading"]]
            now = view["observed"]
            weather = {"RAINING": "RAIN"}.get(now["weather"].upper(), now["weather"].upper())
            if now["time"] != pair["clock"] + ":00" or weather != pair["weather"]:
                raise ValueError(f"Per-face condition differs from the manifest in {dest}")
            max_angle = max(max_angle, max(abs((a-b+180) % 360-180) for a,b in
                                          zip(json.loads(now["rotation"]), json.loads(original["rotation"]))))
            np.testing.assert_allclose(json.loads(now["K"]), json.loads(original["K"]), atol=.001, rtol=0)
            if abs(float(now["FOV"]) - float(original["FOV"])) > .001:
                raise ValueError("FOV differs from original atlas")
        rgb, depth = atlas_media.read_pair(dest, report)
        reduced = cv2.resize(rgb, (512, 256), interpolation=cv2.INTER_AREA)
        center = np.array(report["ground_center"])
        sampled_depth = depth[::8, ::8]
        if pair["condition"] == "1100-extrasunny":
            controls[pair["station"]] = (reduced, center, sampled_depth.copy())
        reference, control_center, control_depth = controls[pair["station"]]
        difference = float(cv2.absdiff(reference, reduced).mean())
        common = (sampled_depth > 0) & (control_depth > 0)
        if not common.any():
            raise ValueError(f"No shared metric returns with the control in {dest}")
        matched_depth = np.abs(sampled_depth[common] - control_depth[common]) <= 1
        stamps.setdefault(report["session"], []).append((report["completed"], pair["condition"]))
        stats.append(dict(station=pair["station"], condition=pair["condition"],
                          archived_pose_delta_m=report["archived_center_offset_m"], angle_delta_deg=max_angle,
                          control_pose_delta_m=float(np.linalg.norm(center - control_center)),
                          mean_abs_rgb_difference_from_control=difference,
                          common_positive_range_samples_stride8=int(common.sum()),
                          fraction_common_range_within_1m_of_control=float(matched_depth.mean()),
                          bytes=sum((dest / name).stat().st_size for name in (rgb_name, range_name))))
        road = {"400.516~400.529@20/1": "Parking deck", "401.374~401.382@20/0": "Cypress Flats"}.get(
            pair["station_id"], pair["road"])
        review.append(dict(station=pair["station"], id=pair["station_id"], road=road,
                           condition=pair["condition"], clock=pair["clock"], weather=pair["weather"],
                           rgbName=rgb_name, rangeName=range_name,
                           preview=webp_preview(cv2.resize(rgb, (1280, 640), interpolation=cv2.INTER_AREA))
                           if rgb_name.endswith(".jxl") else None,
                           pose=round(report["archived_center_offset_m"], 3), depth=range_preview(depth)))
    media = {p for p in OUTPUT.rglob("*") if p.suffix.lower() in
             {".jpg", ".jpeg", ".jxl", ".png", ".exr", ".rdc", ".rgbframe", ".depthframe"}}
    if media != wanted:
        raise ValueError(f"Pilot image inventory differs by {len(media ^ wanted)} files")
    sessions, intervals, by_condition = [], [], {}
    for key, records in stamps.items():
        records.sort()
        times = [t for t, condition in records]
        for (t1, c1), (t2, c2) in zip(records, records[1:]):
            if c1 == c2:
                by_condition.setdefault(c2, []).append(t2-t1)
        session_dir = WORK / key
        launch = load(session_dir / "launch.json")["time"]
        conditions = session_dir / "capture-conditions.csv"
        with conditions.open() as stream:
            has_centers = "camera_z" in stream.readline().split(";")[-1]
        deployed = load(session_dir / "game-backup/deployed.json")
        script_hash = next(h for path,h in deployed.items() if Path(path).name == "DataGeneration.dll")
        spacing = np.diff(times).tolist()
        sessions.append(dict(session=key, launch=launch, retained_pairs=len(times),
                             camera_position_source="archived center" if has_centers else "live ground camera",
                             mod_sha256=script_hash, conditions_sha256=digest(conditions),
                             launch_to_first_verified_s=times[0]-launch,
                             launch_to_last_verified_s=times[-1]-launch,
                             median_interval_s=statistics.median(spacing) if spacing else None,
                             launch_to_last_verified_pairs_per_hour=3600*len(times)/(times[-1]-launch)))
        intervals.extend(spacing)
    final_session = max(sessions, key=lambda s:s["launch"])
    wall = max(t for v in stamps.values() for t, _ in v) - min(load(p)["time"] for p in WORK.glob("session-*/launch.json"))
    summary = dict(station_conditions=len(pairs), rgb_panoramas=len(pairs), metric_range_panoramas=len(pairs),
                   image_bytes=sum(r["bytes"] for r in stats), sessions=sessions, final_session=final_session,
                   median_checkpoint_interval_s=statistics.median(intervals) if intervals else None,
                   per_condition_intervals={k:dict(samples=len(v), median_s=statistics.median(v)) for k,v in by_condition.items()},
                   first_launch_to_last_verified_s=wall, overall_retained_pairs_per_hour=3600*len(pairs)/wall,
                   max_baseline_center_delta_m=max(r["archived_pose_delta_m"] for r in stats),
                   max_control_center_delta_m=max(r["control_pose_delta_m"] for r in stats),
                   max_baseline_angle_delta_deg=max(r["angle_delta_deg"] for r in stats), rows=stats)
    save(OUTPUT / "pilot-summary.json", summary)
    template = Path(__file__).with_name("atlas_pilot_review.html").read_text(encoding="utf-8")
    (OUTPUT / "review.html").write_text(template.replace("__CAPTURES__", json.dumps(review).replace("<","\\u003c"))
                                         .replace("__RATE__", str(round(final_session["launch_to_last_verified_pairs_per_hour"]))),
                                         encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k != "rows"}, indent=2))


if __name__ == "__main__":
    main()
