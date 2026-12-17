# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish an offline gallery for a verified, camera-centred Street View collection."""
import argparse
import csv
from html import escape
from pathlib import Path
import shutil
from string import Template
from urllib.parse import quote

from static_geometry import Reference
from static_geometry.reference import check_file
from .assets import prepare, prepare_inspection
from .collect import HERE, SELECTION, read, selection, validate


def local(root, relative):
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError(f"Missing or invalid gallery file {relative}")
    return quote(path.relative_to(root).as_posix())


def card(root, row, pose, model, patches):
    number = pose["station"][-5:]
    road = escape(pose["road"])
    exports = []
    for key, label, ext in (("blender", "Blender", "blend"), ("glb", "GLB", "glb"),
                            ("ply", "PLY", "ply"), ("ranges", "Range map", "npz")):
        source = local(root, row[key])
        exports.append(f'<a href="{source}" download="{number} - {road}.{ext}">{label}</a>')
    capture = Path(row["capture"])
    links = [f'<a href="{local(root, capture / name)}">{title}</a>'
             for name, title in (("panorama.jxl", "Panorama"), ("range_m.jxl", "Captured range"),
                                 ("capture.json", "Camera record"))]
    render = local(root, row["render"])
    yaw, pitch, lens = (float(pose[k]) for k in ("yaw_deg", "pitch_deg", "lens_mm"))
    return f"""<article>
    <button class="photo" aria-haspopup="dialog" aria-label="View {road} in 3D"
            data-model="{model}" data-yaw="{yaw}" data-pitch="{pitch}" data-lens="{lens}"
            data-triangles="{int(row['triangles'])}" data-road="{road}" data-patches="{patches}">
      <img src="{render}" width="720" height="432" alt="">
      <span><svg aria-hidden="true"><use href="#cube"/></svg>View in 3D</span>
    </button>
    <div class="body">
      <div class="name"><h2>{road}</h2><span class="id">{number}</span></div>
      <p class="stats">{int(row['triangles']):,} triangles · {float(row['agreement_percent']):.2f}% depth agreement</p>
      <div class="exports">{''.join(exports)}</div>
      <details><summary>Capture files</summary>
        <div class="source"><a href="{render}">Blender render</a> · {' · '.join(links)}</div>
      </details>
    </div>
  </article>"""


def publish(root, refresh=False):
    root = root.resolve()
    bundle = HERE / "dist/viewer.js"
    if not bundle.exists():
        raise ValueError(f"Run npm ci and npm run bundle in {HERE} first")
    reference = Reference(root)
    recipe = root / "selection.csv"
    poses = {p["station"]: p for p in selection(recipe if recipe.exists() else SELECTION)}
    with (root / "stations.csv").open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    if not rows or len({r["station"] for r in rows}) != len(rows):
        raise ValueError("Expected one gallery entry per station")
    viewer = root / "viewer"
    cards = []
    for row in rows:
        pose = poses[row["station"]]
        capture = root / row["capture"] / "capture.json"
        local(root, capture)
        validate(read(capture), pose["station_id"])
        view = reference.for_capture(capture)
        info = reference.index["scenes"][view.entry["scene"]]
        agreement = view.entry["agreement"]
        if (row["road"] != pose["road"] or row["station_id"] != pose["station_id"]
                or int(row["triangles"]) != info["triangles"]
                or int(row["eligible"]) != agreement["valid"] or int(row["within_5cm"]) != agreement["within_5cm"]
                or (root / row["ranges"]).resolve() != root / "projections" / (view.entry["projection"] + ".npz")
                or (root / row["glb"]).resolve() != view.folder / "high.glb"
                or (root / row["ply"]).resolve() != view.folder / "high.ply"):
            raise ValueError(f"Station table and indexed scene disagree for {row['station']}")
        check_file(view.folder / "receipt.json", info["receipt"])
        model = info["receipt"][:20]
        receipt = read(view.folder / "receipt.json")
        prepare(view.folder, viewer / model, receipt, refresh)
        patches = prepare_inspection(view.folder, viewer / model, receipt, refresh)
        row["agreement_percent"] = 100 * agreement["within_5cm"] / agreement["valid"]
        cards.append(card(root, row, pose, model, patches))

    zip_name = f"StreetView-{len(rows)}-GLB.zip"
    links = [("stations.csv", "Station data"), ("checks.json", "Verification"), ("README.md", "Field notes")]
    if (root / zip_name).is_file():
        size = (root / zip_name).stat().st_size / 1e6
        links.insert(0, (zip_name, f"All {len(rows)} GLBs · {size:.0f} MB"))
    nav = "".join(f'<a href="{local(root, path)}">{title}</a>' for path, title in links if (root / path).is_file())

    def total(key):
        return sum(int(r[key]) for r in rows)

    template = Template((HERE / "gallery.html").read_text(encoding="utf-8"))
    page = template.substitute(
        cards="\n".join(cards), links=nav, count=len(rows), triangles=f"{total('triangles'):,}",
        radius=f"{reference.index['profile']['radius_m']:g}",
        agreement=f"{100*total('within_5cm')/total('eligible'):.2f}",
        gaps='<a href="texture-gaps.csv">Unresolved texture references</a>' if (root / "texture-gaps.csv").exists() else "")
    shutil.copyfile(bundle, viewer / "viewer.js")
    shutil.copyfile(HERE / "node_modules/three/LICENSE", viewer / "three-LICENSE.txt")
    shutil.copyfile(HERE / "gallery.css", viewer / "gallery.css")
    temp = root / "index.html.tmp"
    temp.write_text(page, encoding="utf-8")
    temp.replace(root / "index.html")
    print(f"{len(rows)} scenes at {root / 'index.html'}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--refresh", action="store_true", help="Rebuild cached browser assets")
    args = parser.parse_args()
    publish(args.root, args.refresh)
