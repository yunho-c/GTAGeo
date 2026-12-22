"""Compare the same five camera poses in multiple completed lighting surveys.

The reference blocks use 32 station IDs from the full grid. Publication checks
the condition, pose, original metadata and all three media hashes in each run.
"""

import argparse
import csv
import hashlib
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor
from itertools import combinations
from pathlib import Path

from . import multi, run, views
from .production import SIZE
from .views import FACES, cv2, media, np

PREVIEW = 1024


def condition(survey):
    settings = survey.condition or {
        "time": "11:00:00",
        "weather": "EXTRASUNNY",
        "preserve_atmosphere": False,
    }
    clock = settings["time"][:5]
    preset = settings["weather"]
    key = clock.replace(":", "") + "-" + preset.lower()
    name = "Extra sunny" if preset == "EXTRASUNNY" else preset.title()
    label = f"{clock} · {name}"
    # Preserve the original sunny survey's links. Its unsuffixed ID stands for
    # full suppression, unlike the other weather presets' unfiltered IDs.
    legacy_sun = survey.condition is None
    pct = 100 if legacy_sun else settings.get("fog_suppression_pct", 0)
    native_id = f"{key}-fogcut0" if key == "1100-extrasunny" else key
    key_id = f"{key}-fogcut{pct}" if pct else native_id
    return {
        **settings,
        "id": key if legacy_sun else key_id,
        "label": f"{label} · {pct}% filter" if pct else label,
        "weather_label": name,
        "fog_suppression_pct": pct,
        "unfiltered_id": native_id if pct and not legacy_sun else None,
        "encoding": survey.rgb_encoding,
        "root": survey.root.as_uri(),
    }


def prepare(out, roots):
    def order(survey):
        d = condition(survey)
        return d["time"], d["weather"], d["fog_suppression_pct"]

    surveys = sorted((multi.Survey(path) for path in roots), key=order)
    keys = {condition(s)["id"] for s in surveys}
    if len(surveys) < 2 or len(keys) != len(surveys):
        raise ValueError("Expected at least two distinct conditions")
    first = surveys[0]
    ids = multi.pilot_stations(first.plan)
    if any(
        s.sha != first.sha or not s.ids.issuperset(ids) or s.faces != FACES
        for s in surveys
    ):
        raise ValueError(
            "Expected matching grids with all five directions at every reference station"
        )
    zones = {
        (r["grid_x"], r["grid_y"]): r["zone"]
        for r in run.rows(run.HERE / "pilot-64.csv")
    }
    jobs = []
    for seq in ids:
        row = first.plan[seq - 1]
        zone = zones[row["grid_x"], row["grid_y"]]
        jobs.extend((row, face, zone) for face in FACES)
    for key in keys:
        (out / "lighting" / key).mkdir(exist_ok=True, parents=True)
    return surveys, jobs


def load_frame(survey, row, face, folder):
    rec = views.verify(
        folder,
        row,
        face,
        survey.sha,
        survey.settle,
        condition=survey.condition,
        rgb_encoding=survey.rgb_encoding,
    )
    bgr = media.read_rgb(folder / "rgb.jxl")
    mm = media.unpack_range_mm(media._decode((folder / "z_m.jxl").read_bytes(), "pgm"))
    if (
        bgr.shape != (SIZE, SIZE, 3)
        or mm.shape != (SIZE, SIZE)
        or np.count_nonzero(mm) != round(rec["valid_fraction"] * mm.size)
    ):
        raise ValueError(f"Inconsistent planes in {folder}")
    return rec, bgr, mm


def compare_pixels(first, second):
    """Use original grayscale and millimetres. Zeros never vote on depth agreement."""
    a, za = first
    b, zb = second
    valid = (za > 0) & (zb > 0)
    count = int(np.count_nonzero(valid))
    if not count:
        raise ValueError("No overlapping depth")
    agree = int(np.count_nonzero(valid & (cv2.absdiff(za, zb) <= 250)))
    return {
        "gray_mae": cv2.norm(a, b, cv2.NORM_L1) / a.size,
        "joint_pixels": count,
        "within_25cm": agree,
        "agreement_pct": 100 * agree / count,
    }


def patch_contrast(first, second):
    """Measure 32px patch contrast on the same surfaces in a filter A/B pair."""
    a, za = first
    b, zb = second
    match = (za > 0) & (zb > 0) & (cv2.absdiff(za, zb) <= 250)
    side = 32

    def totals(integral):
        grid = integral[::side, ::side].astype(np.float64)
        return np.diff(np.diff(grid, axis=0), axis=1)

    count = totals(cv2.integral(match.astype(np.uint8)))
    keep = count >= 0.95 * side**2
    n = count[keep]
    if not n.size:
        raise ValueError("No matching patches for fog comparison")

    def mean_contrast(gray):
        # Both statistics exclude even the few invalid pixels in retained patches.
        total, squares = cv2.integral2(gray * match, sqdepth=cv2.CV_64F)
        variance = totals(squares)[keep] / n - (totals(total)[keep] / n) ** 2
        return float(np.sqrt(np.maximum(variance, 0)).mean())

    return {
        "patches": int(n.size),
        "original_patch_std": mean_contrast(a),
        "filtered_patch_std": mean_contrast(b),
    }


def save_preview(out, key, seq, face, bgr):
    reduced = cv2.resize(bgr, (PREVIEW, PREVIEW), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", reduced, [cv2.IMWRITE_JPEG_QUALITY, 93])
    if not ok:
        raise OSError("Preview encode failed")
    sha = hashlib.sha256(buf).hexdigest()
    name = f"lighting/{key}/{seq}-{face}-{sha[:12]}.jpg"
    path = out / name
    if not path.exists():
        tmp = path.with_suffix(".partial")
        tmp.write_bytes(buf.tobytes())
        tmp.replace(path)
    if run.digest(path) != sha:
        raise OSError(f"Preview readback failed at {path}")
    return name, sha


def pair_metrics(first, second, left, right):
    """Keep matched fog comparisons ordered from lower to higher strength."""
    score = compare_pixels(first, second)
    if (
        left["time"] == right["time"]
        and left["weather"] == right["weather"]
        and left["fog_suppression_pct"] < right["fog_suppression_pct"]
    ):
        score.update(patch_contrast(first, second))
    return score


def inspect_frame(out, s, row, face):
    seq = int(row["seq"])
    folder = s.folder(seq, face)
    rec, bgr, z = load_frame(s, row, face, folder)
    pose = [rec["camera"][key] for key in ("resolution", "K", "camera_to_world")]
    desc = condition(s)
    name, sha = save_preview(out, desc["id"], seq, face, bgr)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    mean, std = cv2.meanStdDev(gray)
    image = {
        "condition": desc["id"],
        "observed_time": rec["observed"]["time"],
        "observed_weather": rec["observed"]["weather"],
        "directory": folder.relative_to(s.root).as_posix(),
        "capture_sha256": run.digest(folder / "capture.json"),
        "preview": name,
        "preview_sha256": sha,
        "gray_mean": float(mean[0, 0]),
        "gray_std": float(std[0, 0]),
        "valid": rec["valid_fraction"],
    }

    return image, pose, (gray, z)


def inspect_pose(out, surveys, job):
    row, face, zone = job
    seq = int(row["seq"])
    images, sampled, camera = [], [], None
    for s in surveys:
        image, pose, sample = inspect_frame(out, s, row, face)
        if camera is None:
            camera = pose
        if pose != camera:
            raise ValueError(f"Camera does not match at {s.folder(seq, face)}")
        images.append(image)
        sampled.append(sample)
    conditions = [condition(s) for s in surveys]
    pairs = {
        f"{i}-{j}": pair_metrics(sampled[i], sampled[j], conditions[i], conditions[j])
        for i, j in combinations(range(len(surveys)), 2)
    }
    return {
        "seq": seq,
        "face": face,
        "zone": zone,
        "x": float(row["world_x_m"]),
        "y": float(row["world_y_m"]),
        "z": float(row["camera_world_z_m"]),
        "images": images,
        "pairs": pairs,
    }


def verify_sources(surveys, records):
    expected = {
        (seq, f) for seq in multi.pilot_stations(surveys[0].plan) for f in FACES
    }
    if (
        len(records) != len(expected)
        or {(d["seq"], d["face"]) for d in records} != expected
    ):
        raise ValueError("Incomplete camera comparison")
    for i, s in enumerate(surveys):
        receipt = run.read(s.catalog / "complete.json")
        index = s.catalog / "frames.csv"
        if (
            receipt["route_sha256"] != s.sha
            or run.digest(s.route) != s.sha
            or run.digest(index) != receipt["frames_sha256"]
            or receipt["verified"] != s.total
            or receipt.get("condition") != s.condition
            or views.survey_encoding(receipt) != s.rgb_encoding
        ):
            raise ValueError(f"Changed or incomplete survey {s.root}")
        with index.open(encoding="utf-8", newline="") as stream:
            inventory = {
                (int(row["seq"]), row["face"]): row for row in csv.DictReader(stream)
            }
        if len(inventory) != s.total:
            raise ValueError("Unexpected frame count")
        for item in records:
            entry = inventory[item["seq"], item["face"]]
            image = item["images"][i]
            if (
                image["capture_sha256"] != entry["capture_sha256"]
                or image["directory"] != entry["directory"]
                or image["condition"] != condition(s)["id"]
            ):
                raise ValueError(f"Source index disagrees at {image['directory']}")


def write_table(path, rows):
    tmp = path.with_suffix(".writing")
    with tmp.open("w", newline="", encoding="utf-8") as stream:
        fields = list(dict.fromkeys(key for row in rows for key in row))
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    tmp.replace(path)


def haze_result(left, right, records, scores):
    """Pool by matching patch count before comparing the two contrast means."""
    subsets = {"all": scores, "nadir": [], "oblique": []}
    for item, score in zip(records, scores, strict=True):
        subsets.setdefault(item["zone"], []).append(score)
        subsets["nadir" if item["face"] == "D" else "oblique"].append(score)

    def change(rows):
        low = math.fsum(r["patches"] * r["original_patch_std"] for r in rows)
        high = math.fsum(r["patches"] * r["filtered_patch_std"] for r in rows)
        return 100 * (high / low - 1) if low else None

    return {
        "left": left["id"],
        "right": right["id"],
        "lower_pct": left["fog_suppression_pct"],
        "higher_pct": right["fog_suppression_pct"],
        "poses": len(scores),
        "improved": sum(
            r["filtered_patch_std"] > r["original_patch_std"] for r in scores
        ),
        "patches": sum(r["patches"] for r in scores),
        **{name + "_change_pct": change(rows) for name, rows in subsets.items()},
    }


def publish(out, surveys, records):
    verify_sources(surveys, records)
    descriptions = [condition(s) for s in surveys]
    available = {desc["id"] for desc in descriptions}
    for desc in descriptions:
        if desc["unfiltered_id"] not in available:
            desc["unfiltered_id"] = None
    catalog = out / "catalog"
    catalog.mkdir(exist_ok=True)
    pair_rows, image_rows, summary, haze = [], [], [], []
    for item in records:
        info = {k: item[k] for k in ("seq", "face", "zone", "x", "y", "z")}
        for desc, image in zip(descriptions, item["images"], strict=True):
            image_rows.append(
                {
                    **info,
                    **image,
                    "source": desc["root"] + "/" + image["directory"] + "/",
                    "preserve_atmosphere": desc["preserve_atmosphere"],
                    "fog_suppression_pct": desc["fog_suppression_pct"],
                    "rgb_quality": desc["encoding"].get("quality"),
                    "rgb_distance": desc["encoding"].get("distance"),
                }
            )
    for i, j in combinations(range(len(surveys)), 2):
        fields = {"left": descriptions[i]["id"], "right": descriptions[j]["id"]}
        values = []
        for item in records:
            score = item["pairs"][f"{i}-{j}"]
            values.append(score)
            pair_rows.append(
                {
                    "seq": item["seq"],
                    "face": item["face"],
                    "zone": item["zone"],
                    **fields,
                    **score,
                }
            )
        summary.append(
            {
                **fields,
                "gray_mae": math.fsum(row["gray_mae"] for row in values) / len(records),
                "agreement_pct": 100
                * sum(row["within_25cm"] for row in values)
                / sum(row["joint_pixels"] for row in values),
            }
        )
        if "patches" in values[0]:
            result = haze_result(descriptions[i], descriptions[j], records, values)
            haze.append(result)
            patches = result["patches"]
            summary[-1]["patches"] = patches
            for key in ("original_patch_std", "filtered_patch_std"):
                summary[-1][key] = (
                    math.fsum(row["patches"] * row[key] for row in values) / patches
                )
    for i, d in enumerate(descriptions):
        d["gray_mean"] = math.fsum(r["images"][i]["gray_mean"] for r in records) / len(
            records
        )
        d["gray_std"] = math.fsum(r["images"][i]["gray_std"] for r in records) / len(
            records
        )
    write_table(catalog / "lighting-views.csv", image_rows)
    write_table(catalog / "lighting-pairs.csv", pair_rows)
    if haze:
        haze.sort(
            key=lambda item: (item["lower_pct"], -item["higher_pct"], item["left"])
        )
        write_table(catalog / "lighting-haze.csv", haze)
    report = {
        "conditions": descriptions,
        "pairs": summary,
        "haze": haze,
        "cameras": len(records),
        "views": len(image_rows),
        "comparisons": len(pair_rows),
        "route_sha256": surveys[0].sha,
        "size": SIZE,
        "preview": PREVIEW,
        "metrics": (
            "Mean absolute 8-bit grayscale difference across all source pixels. "
            "Depth agreement within 250 mm over pixels with positive axial depth in both views. "
            "Haze pairs also report the mean grayscale standard deviation on matching pixels "
            "in 32x32 patches where at least 95% of pixels have valid depth within 250 mm. "
            "Changes compare the stronger setting to the weaker one after pooling by patch count."
        ),
    }
    run.save(catalog / "lighting.json", report)
    payload = json.dumps(
        {**report, "records": records}, separators=(",", ":"), allow_nan=False
    ).replace("<", "\\u003c")
    template = (run.HERE / "lighting.html").read_text(encoding="utf-8")
    page = run.replace_once(template, "__LIGHTING_DATA__", payload)
    tmp = out / "preview.html.writing"
    tmp.write_text(page, encoding="utf-8")
    tmp.replace(out / "preview.html")
    print("Published", len(image_rows), "views at", out / "preview.html", flush=True)


def build(out, roots, workers):
    surveys, jobs = prepare(out, roots)
    start = time.monotonic()
    records = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for item in pool.map(lambda job: inspect_pose(out, surveys, job), jobs):
            records.append(item)
            if len(records) % 5 == 0:
                print(
                    len(records),
                    "/",
                    len(jobs),
                    "cameras",
                    round(time.monotonic() - start, 1),
                    "s",
                    flush=True,
                )
    publish(out, surveys, records)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--workers", type=int, default=2)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    build(args.out, args.roots, args.workers)
