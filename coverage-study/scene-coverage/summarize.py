"""Summarize the two directional coverage tests from the frozen measurements."""

from collections import Counter
import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LABELS = ("well-matched", "over only", "under only", "both")


def classify(extra, gap, threshold=0.1):
    return LABELS[int(extra >= threshold) + 2 * int(gap >= threshold)]


def summarize(scenes, mesh, threshold=0.1, extra="extra", gap="gap"):
    counts = Counter(classify(s[mesh][extra], s[mesh][gap], threshold) for s in scenes)
    return {label: counts[label] for label in LABELS}


def main():
    doc = json.loads((ROOT / "results.json").read_bytes())
    all_scenes = doc["scenes"]
    assert len(all_scenes) == len({s["scene"] for s in all_scenes}) == 160
    current = [s for s in all_scenes if s["eligible"]]
    assert len(current) == 144
    rows = []
    for s in all_scenes:
        row = {
            k: s[k]
            for k in ("scene", "name", "split", "eligible", "stations", "pano_range")
        }
        for ref in ("crop", "original"):
            a = s[ref]
            assert a["extra"] == a["extra_voxels"] / a["near_voxels"]
            assert a["gap"] == a["gap_samples"] / a["sample_n"]
            assert 0 <= a["two_views"] <= a["sample_direct"] <= 1
            assert 0 <= a["gap15"] <= a["gap"] <= a["gap5"] <= 1
            assert 0 <= a["extra"] <= 1 and 0 <= a["direct"] <= 1.001
            row[ref + "_class"] = classify(a["extra"], a["gap"])
            for metric in (
                "extra",
                "gap",
                "direct",
                "two_views",
                "extra_30m",
                "extra_all",
                "gap5",
                "gap15",
            ):
                row[ref + "_" + metric + "_pct"] = round(100 * a[metric], 4)
            row[ref + "_outside_cameras"] = a["outside_cameras"]
            row[ref + "_solid_m2"] = round(a["area_m2"], 1)
        row["inspector"] = "http://g14w:8771/inspector/?scene=gta-road-runs-" + s[
            "scene"
        ].replace("_", "-")
        rows.append(row)
    with (ROOT / "scenes.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=rows[0], lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    groups = {
        "current": current,
        "all": all_scenes,
        "historical": [s for s in all_scenes if not s["eligible"]],
    }
    for split in ("train", "test"):
        groups["current_" + split] = [s for s in current if s["split"] == split]
    summary = {}
    for label, group in groups.items():
        section = summary[label] = dict(
            scenes=len(group),
            memberships=sum(s["stations"] for s in group),
            with_range=sum(s["pano_range"] > 0 for s in group),
            valid_depth_pixels_with_repeats=sum(s["pixels"] for s in group),
        )
        for mesh in ("crop", "original"):
            section[mesh] = {
                f"cutoff_{pct}pct": summarize(group, mesh, pct / 100)
                for pct in (5, 10, 15, 20)
            }
            section[mesh].update(
                {
                    m: summarize(group, mesh, extra=m)
                    for m in ("extra_30m", "extra_all", "extra_any_hit")
                }
            )
            section[mesh].update(
                {m: summarize(group, mesh, gap=m) for m in ("gap5", "gap15")}
            )
            section[mesh]["within_1pp"] = sum(
                min(abs(s[mesh][m] - 0.1) for m in ("extra", "gap")) <= 0.01
                for s in group
            )
        print(
            label,
            len(group),
            *[section[m]["cutoff_10pct"] for m in ("crop", "original")],
        )
    (ROOT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")


if __name__ == "__main__":
    main()
