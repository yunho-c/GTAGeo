"""Build the expanded offline viewer and its compact scene-level audit."""

import base64
import csv
import gzip
import json
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

from batch import selection
from report import POSES, HERE, read, digest, make_item


def render(template, scenes):
    return template.replace(
        "/*SCENES*/",
        json.dumps(scenes, allow_nan=False, separators=(",", ":")).replace(
            "<", r"\u003c"
        ),
    )


def bundle(base, output, partial=False, index_only=False):
    scores = selection()
    layers = read(HERE / "batch-results/capture-layers.json")
    assert set(layers) == set(scores)
    receipts = base / "variant/receipts"
    audit = base / "audit"
    out = output / "scenes"
    out.mkdir(exist_ok=True, parents=True)
    overview = []
    flat = []
    hashes = []
    template = (
        (HERE / "viewer.html")
        .read_text()
        .replace("/*APP*/", (HERE / "viewer.js").read_text())
    )
    template = template.replace(
        "</head>",
        """<style>
      #scenes{display:none}main{height:calc(100dvh - 64px);min-height:540px}
      @media(max-width:880px){main{height:auto}}
      @media(min-width:881px) and (max-height:650px){main{min-height:400px}}
    </style></head>""",
    ).replace("Prototype 01", "Extension 01")
    template = (
        template.replace("These four scenes use", "The extension uses")
        .replace(
            "Each tab shows its previous classification",
            "The label shows the original classification",
        )
        .replace(
            "The test scene is for inspection only.",
            "Test scenes are for inspection only.",
        )
        .replace(
            "The camera button uses",
            "For the three screenshot examples, the camera button uses",
        )
    )
    for key, score in scores.items():
        marker = base / "progress/rays" / (key + ".json")
        if partial and not marker.exists():
            continue
        record = read(base / "progress/build" / (key + ".json"))
        assert (
            read(marker)["variant"]
            == record["variant"]
            == read(base / "progress/surface" / (key + ".json"))["variant"]
        )
        item = make_item(
            key, score, POSES.get(key, (score["name"], 35, 52)), receipts, audit
        )
        assert record["variant"] == item["surface"]["variant"]
        assert (
            record["triangles"] == item["triangleCount"]
            and item["surface"]["worst_plane_margin_m"] >= -0.001
        )
        item.update(captured=layers[key], eligible=score["eligible"])
        totals = item["totals"]
        assert len(item["cameras"]) == score["stations"]
        assert totals["extra_cells"]["before"] == 0
        for metric in ("gained", "lost", "new_foreground"):
            assert (
                sum(v[metric] for v in totals["added_first_hit"].values())
                == totals["all"][metric]
            )
        if not index_only:
            compressed = base / "compressed" / (key + ".glb.gz")
            if compressed.is_file():
                data = compressed.read_bytes()
                raw = gzip.decompress(data)
            else:
                raw = (base / "portable" / (key + ".glb")).read_bytes()
                data = bytearray(gzip.compress(raw, compresslevel=4, mtime=0))
                data[9] = 255
            assert digest(raw) == record["sha256"] and record["variant"].encode() in raw
            embed = (
                '<script type="application/octet-stream" id="glb-'
                + key
                + '">'
                + base64.b64encode(data).decode()
                + "</script>"
            )
            html = (
                render(template, [item])
                .replace("<!--BINARY-->", embed)
                .replace("<title>Mesh extension", f"<title>{key} · Mesh extension")
            )
            (out / (key + ".html")).write_text(html)
        hashes.append(record["sha256"] + "  " + key + ".glb")
        s = {
            k: v
            for k, v in item.items()
            if k not in ("recovered", "missed", "stations", "pose", "short")
        }
        s["sha256"] = record["sha256"]
        s["cohort"] = score["split"] if score["eligible"] else "historical"
        overview.append(s)
        row = dict(
            scene=key,
            name=s["name"],
            cohort=s["cohort"],
            split=s["split"],
            classification=s["label"],
            stations=score["stations"],
            old_extra_pct=100 * item["extra"],
            old_gap_pct=100 * item["gap"],
            before_triangles=s["counts"]["base"],
            after_triangles=s["triangleCount"],
        )
        for name in ("nearby", "all", "extra_cells", "cells"):
            m = totals[name]
            row.update({name + "_" + k: v for k, v in m.items()})
            for k in ("before", "after"):
                row[name + "_" + k + "_pct"] = 100 * m[k] / m["n"]
        for tier, m in totals["added_first_hit"].items():
            row.update({"all_" + tier + "_" + k: v for k, v in m.items()})
        row.update(s["surface"], glb_sha256=s["sha256"], inspector_scene=item["scene"])
        row.pop("key")
        flat.append(row)
    assert overview and (partial or len(overview) == 70)
    with (output / "results.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(flat[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(flat)
    (output / "GLB-SHA256SUMS").write_text("\n".join(hashes) + "\n")
    (output / "index.html").write_text(
        render((HERE / "dashboard.html").read_text(), overview)
    )
    print(len(overview), "scenes in", output)


def package(base, output):
    with ZipFile(output / "meshes.zip", "w") as archive:
        manifest = (output / "GLB-SHA256SUMS").read_bytes()
        assert len(manifest.splitlines()) == 70
        for line in manifest.decode().splitlines():
            h, name = line.split()
            data = (base / "portable" / name).read_bytes()
            assert digest(data) == h
            archive.writestr(
                ZipInfo(name), data, compress_type=ZIP_DEFLATED, compresslevel=4
            )
        archive.writestr(ZipInfo("GLB-SHA256SUMS"), manifest)
    with ZipFile(output / "meshes.zip") as archive:
        for line in manifest.decode().splitlines():
            h, name = line.split()
            assert digest(archive.read(name)) == h


if __name__ == "__main__":
    assert __debug__
    base = Path(sys.argv[1])
    dest = Path(sys.argv[2])
    bundle(base, dest, "--partial" in sys.argv, "--index-only" in sys.argv)
    if "--zip" in sys.argv:
        package(base, dest)
