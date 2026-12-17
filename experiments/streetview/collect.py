# SPDX-License-Identifier: GPL-3.0-or-later
"""Reproduce a Street View collection from the unflagged static daylight captures."""
import argparse
import csv
import hashlib
import io
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import zipfile

import numpy as np

from scripts import atlas_media
from static_geometry import Reference
from static_geometry.inputs import atlas_source
from static_geometry.reference import check_file, checksum

HERE = Path(__file__).resolve().parent
SELECTION = HERE / "selection.csv"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def csv_text(rows):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return stream.getvalue()


def selection(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (not rows or len({r["station"] for r in rows}) != len(rows)
            or len({r["station_id"] for r in rows}) != len(rows)):
        raise ValueError("Expected distinct station numbers and IDs")
    for row in rows:
        if not (re.fullmatch(r"station-[0-9]{5}", row["station"])
                and re.fullmatch(r"[\w .'-]+", row["road"])):
            raise ValueError(f"Invalid station name or road in {path}")
    return rows


def validate(record, station_id):
    qc = record["static_scene"]
    hist = {int(k): v for k, v in qc["histogram"].items()}
    if (record["station_id"] != station_id or record["condition"] != "daylight"
            or record["pose_review"] is not False or record["needs_review"] is not False
            or record["archived_center_offset_m"] > .02
            or qc["views"] != 18 or len(record["views"]) != 18
            or qc["actor_pixels"] or qc["flagged_pixels"]
            or qc["samples"] != 6 * 1024**2 or sum(hist.values()) != qc["samples"]
            or any(n for k, n in hist.items() if (k & 15) in (1, 2))
            or [face.get("samples") for face in record["depth_projections"]] != [4] * 6):
        raise ValueError(f"Expected an unflagged, calibrated static daylight capture at {station_id}")


def sources(pilot, rows):
    seen = set()
    for row in rows:
        folder = pilot / row["station"] / "daylight"
        record = read(folder / "capture.json")
        validate(record, row["station_id"])
        centre = atlas_source(folder / "capture.json").scene_id
        if centre in seen:
            raise ValueError(f"Repeated camera centre at {folder}")
        seen.add(centre)
        if atlas_media.media_names(record) != atlas_media.JXL:
            raise ValueError(f"Expected a JPEG XL pair at {folder}")
        for name, digest in record["sha256"].items():
            check_file(folder / name, digest)
        yield folder


def texture_gaps(row, scene):
    ids, counts = np.unique(scene.mesh()[2], return_counts=True)
    for i, n in zip(ids, counts):
        group = scene.groups[i]
        mat = group["material"]
        for sampler, image in mat["maps"].items():
            if not image:
                yield dict(station=row["station"], road=row["road"], group=int(i),
                           asset=group["asset"], shader=mat["name"], sampler=sampler,
                           name=mat["samplers"].get(sampler), triangles_in_group=int(n))


def package(root, rows):
    portable = []
    archive = root / f"StreetView-{len(rows)}-GLB.zip"
    with zipfile.ZipFile(archive, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as bundle:
        for row in rows:
            name = f"{row['station'][-5:]} - {row['road']}.glb"
            bundle.write(root / row["glb"], name)
            portable.append({k: row[k] for k in ("station", "road", "station_id", "x_m", "y_m", "z_m",
                                                   "radius_m", "triangles", "glb_sha256")} | {"glb": name})
        bundle.writestr("stations.csv", csv_text(portable))
        if (root / "texture-gaps.csv").is_file():
            bundle.write(root / "texture-gaps.csv", "texture-gaps.csv")
    with zipfile.ZipFile(archive) as bundle:
        for row in portable:
            with bundle.open(row["glb"]) as file:
                if hashlib.file_digest(file, "sha256").hexdigest() != row["glb_sha256"]:
                    raise ValueError(f"Archive mismatch for {row['glb']}")
    return dict(file=archive.name, bytes=archive.stat().st_size, sha256=checksum(archive))


def collect(pilot, output, blender_python, recipe=SELECTION):
    rows = selection(recipe)
    inputs = list(sources(pilot, rows))
    if output.exists() and any(output.iterdir()):
        raise ValueError("Use an empty directory for a new collection")
    subprocess.run([sys.executable, "-m", "static_geometry", "build", *inputs, "--output", output,
                    "--glb", "--ranges", "--trace-fences", "--batch-size", "3"], check=True)
    ref = Reference(output)
    checks = dict(verification=ref.verify(), results=[])
    (output / "Blender").mkdir()
    (output / "previews").mkdir()
    stations, gaps = [], []
    for row, folder in zip(rows, inputs, strict=True):
        station = row["station"]
        label = f"{station[-5:]} - {row['road']}"
        copy = output / "captures" / station / "daylight"
        copy.mkdir(parents=True)
        for name in ("capture.json", *atlas_media.JXL):
            shutil.copyfile(folder / name, copy / name)
        record = read(copy / "capture.json")
        for name, digest in record["sha256"].items():
            check_file(copy / name, digest)
        view = ref.for_capture(copy)
        scene = view.scene
        entry = view.entry
        info = ref.index["scenes"][entry["scene"]]
        stats = entry["agreement"]
        blend = output / "Blender" / (label + ".blend")
        image = output / "previews" / (station[-5:] + ".png")
        # Keep bpy and the extractor environment isolated. Reopen the saved project in a fresh process.
        command = [blender_python, HERE / "pack.py", view.folder, blend, image, json.dumps(row)]
        subprocess.run(command, check=True)
        subprocess.run([*command, "--check"], check=True)
        glb = view.folder / "high.glb"
        report = json.loads(subprocess.check_output(["node", HERE / "validate.cjs", glb]))
        unresolved = list(texture_gaps(row, scene))
        gaps.extend(unresolved)
        stations.append(dict(station=station, road=row["road"], station_id=row["station_id"],
                             condition="daylight", x_m=scene.center[0], y_m=scene.center[1], z_m=scene.center[2],
                             radius_m=ref.index["profile"]["radius_m"], triangles=info["triangles"],
                             visible_unresolved_bindings=len(unresolved),
                             flagged_pixels=record["static_scene"]["flagged_pixels"],
                             actor_pixels=record["static_scene"]["actor_pixels"],
                             pose_review=record["pose_review"], needs_review=record["needs_review"],
                             eligible=stats["valid"],
                             within_5cm=stats["within_5cm"], within_20cm=stats["within_20cm"],
                             misses=stats["misses"], agreement_percent=100*stats["within_5cm"]/stats["valid"],
                             glb_sha256=checksum(glb), blender=blend.relative_to(output).as_posix(),
                             glb=glb.relative_to(output).as_posix(),
                             ply=(view.folder / "high.ply").relative_to(output).as_posix(),
                             ranges=f"projections/{entry['projection']}.npz", capture=copy.relative_to(output).as_posix(),
                             render=image.relative_to(output).as_posix()))
        checks["results"].append(dict(station=station, glb_validation=report, agreement=stats,
                                      glb_reimport=read(view.folder / "roundtrip.json"),
                                      packed_blender=read(view.folder / "packed.json"),
                                      blend_sha256=checksum(blend), preview_sha256=checksum(image)))
    if gaps:
        (output / "texture-gaps.csv").write_text(csv_text(gaps), encoding="utf-8", newline="")
    (output / "stations.csv").write_text(csv_text(stations), encoding="utf-8", newline="")
    checks["glb_archive"] = package(output, stations)
    (output / "checks.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
    shutil.copyfile(recipe, output / "selection.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pilot", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--blender-python", type=Path, required=True, help="Python with Blender 4.5 bpy")
    parser.add_argument("--selection", type=Path, default=SELECTION)
    args = parser.parse_args()
    collect(args.pilot.resolve(), args.output.resolve(), args.blender_python.resolve(), args.selection)
