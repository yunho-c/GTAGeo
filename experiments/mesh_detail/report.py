# SPDX-License-Identifier: GPL-3.0-or-later
"""Collect validation counts and link local previews. No game data is embedded."""
import argparse
from collections import Counter
import csv
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def stations(root):
    seen = set()
    for split in ("release", "confirmation"):
        source = read(root / split / "calibrated-s2.json")
        if source["stride"] != 2 or not source["sample_zero"]:
            raise ValueError("Expected the calibrated stride-two run")
        expected = {p.parents[1].name for p in (root / split).glob("station-*/*/scene.json")}
        if not expected or source["stations"].keys() != expected:
            raise ValueError(f"Incomplete station scores for {split}")
        for name, variants in source["stations"].items():
            if name in seen:
                raise ValueError(f"Repeated station {name}")
            seen.add(name)
            base, preview = variants["original"], variants["preview"]
            if base["valid"] != preview["valid"]:
                raise ValueError("Geometry variants used different denominators")
            condition, = (p.parent.name for p in (root / split / name).glob("*/scene.json"))
            row = dict(split=split, station=name, condition=condition, samples=base["valid"])
            for variant, stats in variants.items():
                for key in ("within_5cm", "within_20cm", "misses", "layer_limit"):
                    row[f"{variant}_{key}"] = stats[key]
            yield row


def build(root):
    rows = list(stations(root))
    if not rows:
        raise ValueError("Nothing scored")
    with (root / "stations.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    reference = read(root / "release" / "sollumz.json")
    count = sum(r["matched_faces"] for r in reference.values())
    normals = Counter()
    for name, asset in reference.items():
        metrics = asset["metrics"]
        if metrics["Position"]["corners"] != 3 * asset["matched_faces"]:
            raise ValueError(f"Missing corner positions for {name}")
        for attr, measurement in metrics.items():
            if attr == "Normal":
                normals.update({k: measurement[k] for k in ("within_one_degree", "corners")})
            elif measurement["exact"] != measurement["corners"]:
                raise ValueError(f"{attr} differs from the reference on {name}")
    lines = ["# Static High mesh review", "",
             f"Across {len(reference)} drawables, {count:,} oriented triangles matched the saved Sollumz reference. "
             f"Of {normals['corners']:,} comparable corner normals, "
             f"{normals['within_one_degree']/normals['corners']:.2%} agreed within one degree.", "",
             "Open the packed Blender scenes for full-resolution terrain layers. The wire version gives both "
             "panels geometric holes. Its strands lie on planes. Use the masked version for wider views.", ""]
    models = sorted((root / "release").glob("*/*/*.glb"))
    for path in models:
        stem = "wire-" if path.name == "wire.glb" else ""
        result = read(path.parent / (stem + "roundtrip.json"))
        check = read(Path(str(path) + ".audit.json"))["issues"]
        if (not result["exact_oriented_positions"] or result["empty_images"]
                or check["numErrors"] or check["numWarnings"]):
            raise ValueError(f"Failed validation for {path}")
        name = "wire" if stem else "layered"
        folder = path.parent.relative_to(root).as_posix()
        label = path.parents[1].name + (" with explicit wire" if stem else "")
        links = [f"[GLB]({folder}/{path.name})"]
        if stem:
            links.append(f"[Geometry only]({folder}/contour_1.ply)")
        for ext, title in (("blend", "Blender"), ("png", "Render")):
            if (path.parent / f"{name}.{ext}").exists():
                links.append(f"[{title}]({folder}/{name}.{ext})")
        lines.append(f"- **{label}** · {result['triangles']:,} triangles · " + " · ".join(links))
    lines += ["", "## Depth agreement", "",
              "The 5 cm and 20 cm columns include misses as failures. Each row pools all valid panorama samples "
              "within 45 m. All cameras use the same sample-zero correction.", "",
              "| Set | Samples | Original 5 cm | Preview 5 cm | Preview 20 cm | Preview misses |",
              "|---|---:|---:|---:|---:|---:|"]
    for split in ("release", "confirmation", "all"):
        totals = Counter()
        for r in rows:
            if r["split"] == split or split == "all":
                totals.update({k: v for k, v in r.items() if isinstance(v, int)})
        n = totals["samples"]
        columns = ["original_within_5cm", "preview_within_5cm", "preview_within_20cm", "preview_misses"]
        lines.append(f"| {split} | {n:,} | " + " | ".join(f"{totals[k]/n:.2%}" for k in columns) + " |")
    lines += ["", "[Station counts](stations.csv) · [Sollumz comparison](release/sollumz.json) · "
              "[Main validation](release/calibrated-s2.json) · [Fresh locations](confirmation/calibrated-s2.json)",
              "", "The camera test evaluates the mesh and its alpha rule. Materials, lighting and gameplay state "
              "can differ in Blender. Auxiliary UVs and vertex masks remain available in the original streams."]
    (root / "RESULTS.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    build(parser.parse_args().root)
