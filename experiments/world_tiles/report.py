# SPDX-License-Identifier: GPL-3.0-or-later
"""Roll up completed paired trials. Keep query and verification overheads explicit."""
import argparse
from collections import Counter
import csv
from pathlib import Path

from .benchmark import read


def paired(folder):
    result = read(folder / "result.json")
    with (folder / "agreement.csv").open(encoding="utf8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    primary = [r for r in rows if r["extra"] == "False"]
    extra = [r for r in rows if r["extra"] == "True"]
    if (len(primary) != result["stations"] or len(extra) != result.get("extra_stations", 4)
            or len(set(r["scene"] for r in rows)) != len(rows)
            or any(r["exact_ply"] != "True" for r in rows)
            or any(r["exact_rich"] != "True" for r in primary)):
        raise ValueError(f"Incomplete agreement check at {folder}")
    baseline, world, replay = (result[k] for k in ("baseline", "world", "replay"))
    if baseline["bytes"]["ply"] != result["fast"]["bytes"]:
        raise ValueError(f"Fast mesh sizes do not match at {folder}")
    metrics = dict(stations=len(primary), extra=len(extra), multi_tile=sum(int(r["tiles"])>1 for r in rows),
                   triangles=result["triangles"], extra_triangles=result["extra_triangles"],
                   tiles=world["tiles"], assets=world["assets"], placements=world["placements"],
                   baseline_extract_s=baseline["extract_s"], tile_extract_s=world["extract_s"],
                   baseline_ready_s=baseline["extract_s"] + baseline["prepare_s"] + baseline["verify_s"],
                   tile_ready_s=world["extract_s"] + world["verify_s"],
                   cached_ply_s=result["fast"]["seconds"], extra_ply_s=result["extra"]["seconds"],
                   replay_s=replay["extract_s"] + replay["prepare_s"] + replay["verify_s"],
                   baseline_bytes=baseline["bytes"]["total"], tile_bytes=world["bytes"]["total"],
                   baseline_geometry_bytes=baseline["bytes"]["geometry"],
                   tile_geometry_bytes=world["bytes"]["geometry"], ply_bytes=result["fast"]["bytes"],
                   baseline_dds_bytes=baseline["bytes"]["textures"], tile_dds_bytes=world["bytes"]["textures"])
    return metrics


def summary(name, counts):
    total = counts["tile_ready_s"] + counts["cached_ply_s"]
    return dict(case=name, **counts,
                extraction_speedup=counts["baseline_extract_s"]/counts["tile_extract_s"],
                ready_plus_ply_speedup=counts["baseline_ready_s"]/total,
                tile_plus_ply_bytes=counts["tile_bytes"] + counts["ply_bytes"],
                storage_reduction=1 - counts["tile_bytes"]/counts["baseline_bytes"],
                with_ply_reduction=1 - (counts["tile_bytes"] + counts["ply_bytes"])/counts["baseline_bytes"])


def report(root):
    totals, rows = Counter(), []
    for trial in sorted(root.glob("*/result.json")):
        counts = paired(trial.parent)
        totals.update(counts)
        rows.append(summary(trial.parent.name, counts))
    if not rows:
        raise ValueError("No completed trials")
    rows.append(summary("sum", totals))
    with (root / "benchmark.csv").open("w", newline="", encoding="utf8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    for row in report(parser.parse_args().root):
        print(f"{row['case']:<12} {row['extraction_speedup']:.2f}x extraction, "
              f"{row['storage_reduction']:.1%} less storage, "
              f"{row['stations'] + row['extra']} exact High PLYs")
