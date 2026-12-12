"""Bundle the exact GLBs, scores and exterior-cell overlays in one offline review."""

from pathlib import Path
import base64
import gzip
import json
import sys
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from pack import read, digest, np

HERE = Path(__file__).resolve().parent
POSES = {
    "20190126_132037": ("Alta Street", 332.6, 49.1),
    "20190127_165303": ("Unnamed road", 84.6, 40.3),
    "20190126_124517": ("Didion Drive", 147.4, 44.4),
    "20190221_150216": ("Bay City Avenue", 136.8, 60.4),
}


def xyz(x):
    return np.round(np.array(x)[:, [0, 2, 1]] * [1, 1, -1], 4).tolist()


def build(base):
    study_path = HERE.parent / "scene-coverage/results.json"
    if not study_path.is_file():
        study_path = HERE.parent / "GTAGeo_SceneCoverage_20261211/results.json"
    study = read(study_path)
    receipts = HERE / "receipts"
    if not receipts.is_dir():
        receipts = base / "variant/receipts"
    ref = {s["scene"]: s for s in study["scenes"]}
    scenes = []
    binary = []
    hashes = []
    for key, (short, heading, pitch) in POSES.items():
        score = ref[key]
        old = score["crop"]
        rec = read(receipts / (key + ".json"))
        audit = read(HERE / "audit" / (key + ".json"))
        surf = read(HERE / "audit" / (key + ".surface.json"))
        assert audit["variant"] == rec["layer"]["file"] == surf["variant"]
        assert audit["base"] == rec["base"] == score["hull_file"]
        assert rec["split"] == score["split"]
        assert sorted(c["station"] for c in surf["cameras"]) == rec["stations"]
        totals = audit["totals"]
        assert totals["all"]["n"] == score["pixels"]
        for group in ["all", "nearby", "cells", "extra_cells"]:
            s = totals[group]
            assert s["after"] - s["before"] == s["gained"] - s["lost"]
        with np.load(HERE / "audit" / (key + ".npz")) as data:
            near, spill = data["near"], data["spill"]
            n, a, b = data["votes"]
            assert (
                len(near) == old["near_voxels"] and spill.sum() == old["extra_voxels"]
            )
            assert (2 * a[spill] <= n[spill]).all()
            correct = 2 * b > n
            recovered = xyz(near[spill & correct])
            missed = xyz(near[spill & ~correct])
            assert len(recovered) == totals["extra_cells"]["gained"]
        label = {
            (True, False): "Over only",
            (True, True): "Both",
            (False, True): "Under only",
        }[old["extra"] >= 0.1, old["gap"] >= 0.1]
        item = dict(
            key=key,
            name=score["name"],
            short=short,
            split=score["split"],
            label=label,
            extra=old["extra"],
            gap=old["gap"],
            panos=score["pano_range"],
            counts=rec["triangle_counts"],
            pose=[heading, pitch],
            totals=totals,
            triangleCount=rec["layer"]["triangles"],
            stations=[c["station"] for c in surf["cameras"]],
            cameras=xyz([c["gta"] for c in surf.pop("cameras")]),
            surface=surf,
            missed=missed,
            recovered=recovered,
            scene=rec["scene"],
        )
        scenes.append(item)
        raw = (base / "portable" / (key + ".glb")).read_bytes()
        assert rec["layer"]["file"].encode() in raw
        hashes.append(digest(raw) + "  " + key + ".glb")
        # Normalize the gzip OS byte across the G14W and macOS Python versions.
        compressed = bytearray(gzip.compress(raw, compresslevel=4, mtime=0))
        compressed[9] = 255
        encoded = base64.b64encode(compressed).decode()
        binary.append(
            f'<script type="application/octet-stream" id="glb-{key}">{encoded}</script>'
        )
    template = (HERE / "viewer.html").read_text()
    content = (
        template.replace("/*APP*/", (HERE / "viewer.js").read_text())
        .replace(
            "/*SCENES*/",
            json.dumps(scenes, separators=(",", ":")).replace("<", r"\u003c"),
        )
        .replace("<!--BINARY-->", "\n".join(binary))
    )
    (HERE / "compare.html").write_text(content)
    (HERE / "GLB-SHA256SUMS").write_text("\n".join(hashes) + "\n")
    with ZipFile(HERE / "meshes.zip", "w") as dst:
        for key in POSES:
            name = key + ".glb"
            dst.writestr(
                ZipInfo(name),
                (base / "portable" / name).read_bytes(),
                compress_type=ZIP_DEFLATED,
                compresslevel=5,
            )
        dst.writestr(ZipInfo("GLB-SHA256SUMS"), (HERE / "GLB-SHA256SUMS").read_bytes())
    print(len(scenes), len(content))


if __name__ == "__main__":
    assert __debug__
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else HERE)
