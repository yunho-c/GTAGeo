"""Build an isolated additive 3D Tiles variant on G14W. No live-config writes."""

# ruff: noqa: E402 -- the frozen capture and production directories determine import paths.
from pathlib import Path
import os
import sys
import gzip
import json
from collections import defaultdict

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "GTAGeo_SceneCoverage_20261211"))
import capture
from capture import BASE, WIN, WORK, PROD, owner, read, digest, np
from measure_scenes import ConvexHull, gta, distance
from clip import Crop

SOURCE = BASE / "src-production"
ROOT = HERE / "variant"
os.environ.update(
    GTA_SFM_ROOT=str(WIN / "GitHub/GTA-SfM"),
    GTA_ALPHA_CACHE=str(PROD / "alpha"),
    GTA_MESH_LIB_DIR=str(BASE / "libs"),
    GTA_HULL_OUTPUT=str(ROOT),
)
sys.path.insert(0, str(SOURCE / "mesh"))
import hull_crop as kernels
from hull_crop import e
from map_tiles import geometry, plant_instances, to_world
from pack_verify import children, inspect_tile
import build_preview as mesh

world = read(e.WORLD / "manifest.json")
sums = {
    name: h
    for h, name in (
        line.split(maxsplit=1)
        for line in (e.WORLD / "SHA256SUMS").read_text().splitlines()
    )
}
examples = ["20190126_132037", "20190127_165303", "20190126_124517", "20190221_150216"]
scenes = capture.catalog()


def obj(root, name):
    return mesh.checked(
        gzip.decompress((root / "objects" / name[:2] / (name + ".gz")).read_bytes()),
        name.split(".")[0],
    )


def asset(name, sources):
    b = mesh.checked((e.WORLD / name).read_bytes(), sums[name])
    sources[name] = sums[name]
    return b


def reference(key):
    rec = read(owner(key) / "hull-release/receipts" / (key + ".json"))
    old = read(WORK / "scores" / (key + ".json"))
    assert (
        rec["layer"]["file"] == old["hull_file"] and rec["scene"] == scenes[key]["id"]
    )
    assert rec["stations"] == sorted(r["id"] for r in scenes[key]["capture_rows"])
    base = (
        WIN / "SVFN-runtime/ground-truth-mesh-v1/hull-1.0-exact"
        if owner(key) == capture.OLDER
        else PROD / "reference"
    )
    original = read(base / "receipts" / (rec["scene"] + ".json"))
    assert original["layer"]["file"] == old["original_file"] and str(
        original["build"]
    ) == str(world["build"])
    return rec, old


def support(key, rec, old):
    path = WORK / "hits" / (key + ".npz")
    with np.load(path) as hits:
        cells = hits["cells"]
        assert (
            int(hits["hits"]) == old["pixels"]
            and sorted(hits["stations"]) == rec["stations"]
        )
    vertices = gta(rec["hull_vertices"])
    planes = np.unique(ConvexHull(vertices).equations.round(12), axis=0)
    poly = vertices[ConvexHull(vertices[:, :2]).vertices, :2]
    valid = cells[:, 4] >= 4
    near = cells[valid & (cells[:, 3] <= 20), :3] + 0.5
    spill = distance(near[:, :2], poly) > 5
    assert int(spill.sum()) == old["crop"]["extra_voxels"]
    # Add ten metres of context beyond the measured near-field ROI.
    seeds = cells[valid & (cells[:, 3] <= 30), :3] + 0.5
    return (
        Crop(seeds, planes),
        near,
        spill,
        dict(
            range_m=30,
            hits_min=4,
            block_m=2,
            padding_blocks=1,
            seeds=len(seeds),
            hits_sha256=digest(path.read_bytes()),
        ),
    )


def volumes(node):
    box = np.array(node["boundingVolume"]["box"])
    radius = np.abs(box[3:].reshape(3, 3)).sum(0)
    return box[:3] - radius, box[:3] + radius


def add_world(crop):
    assets = {}
    asset("manifest.json", assets)
    asset(world["plants"]["index"], assets)
    plants = defaultdict(list)
    solids = defaultdict(list)
    for level in world["levels"]:
        tier = level["name"]
        if tier not in ("hd", "near"):
            continue
        for t in level["tiles"]:
            lo, hi = np.array(t["min"]), np.array(t["max"])
            parts = t["parts"]
            solid = (
                "near" in parts
                and not ((lo > crop.hi + 0.1) | (hi < crop.origin - 0.1)).any()
            )
            plant = (
                "plants" in parts
                and not ((lo > crop.hi + 100) | (hi < crop.origin - 100)).any()
            )
            if not (solid or plant):
                continue
            blob = asset(t["file"], assets)
            if solid:
                start, n = parts["near"]
                for category, v, f in geometry(blob[start : start + n]):
                    if category != "opaque":
                        continue
                    triangles = crop.cut(v, f)
                    if len(triangles):
                        solids[tier].append(triangles[:, :, :3].copy())
            if plant:
                start, n = parts["plants"]
                for variant, pos, rot, scale in plant_instances(
                    blob[start : start + n]
                ):
                    info = e.VARIANTS[variant]
                    radius = (np.linalg.norm(info["centre"]) + info["radius"]) * max(
                        scale
                    )
                    eye = pos[[0, 2, 1]] * [1, -1, 1]
                    if ((eye + radius < crop.origin) | (eye - radius > crop.hi)).any():
                        continue
                    plants[int(variant)].append(np.r_[pos, rot, scale].astype("f"))
    elements = []
    tiers = {}
    for tier, parts in solids.items():
        tri = np.concatenate(parts)
        v, indices = np.unique(tri.reshape(-1, 3), axis=0, return_inverse=True)
        for item in e.solid_tiles(v, indices.reshape(-1, 3)):
            elements.append(item)
            tiers[item[2]] = tier
    alpha = {}
    for variant, rows in sorted(plants.items()):
        asset("plants/" + e.VARIANTS[variant]["file"], assets)
        alpha[str(variant)] = digest((e.ALPHA / (str(variant) + ".gz")).read_bytes())
        v, uv, prims = kernels.plant_data(variant)
        pieces = defaultdict(list)
        for row in np.unique(rows, axis=0):
            xyz = to_world(v, row[:3], row[3:7], row[7:])
            for j, (_, indices) in enumerate(prims):
                part = crop.cut(xyz, indices, uv)
                if len(part):
                    pieces[j].append(part)
        if pieces:
            item = kernels.baked_tile(variant, pieces)
            elements.append(item)
            tiers[item[2]] = "plants"
    assert elements and len(tiers) == len(elements)
    return elements, tiers, assets, alpha


def build(key):
    old, score = reference(key)
    crop, near, spill, params = support(key, old, score)
    print(
        key,
        "support boxes",
        int(crop.grid.sum()),
        "planes",
        len(crop.planes),
        flush=True,
    )
    elements, tiers, assets, alpha = add_world(crop)
    base = owner(key) / "hull-release"
    oldtree = json.loads(obj(base, old["layer"]["file"].split("/")[-1]))
    # Reuse every GLB byte-for-byte and make a new root. Assemble a standalone object store.
    oldroot = oldtree["root"]
    transform = oldroot.pop("transform")
    oldnames = set(children(oldroot))
    assert not oldnames.intersection(tiers)
    files = set(oldnames)
    for name in oldnames:
        assert e.store(obj(base, name), ".glb") == name
    for item in elements:
        files.update(item[3])
    newroot = e.tree(elements)
    lo1, hi1 = volumes(oldroot)
    lo2, hi2 = volumes(newroot)
    lo = np.minimum(lo1, lo2)
    hi = np.maximum(hi1, hi2)
    root = dict(
        refine="ADD",
        transform=transform,
        children=[oldroot, newroot],
        boundingVolume=e.box(lo, hi),
        geometricError=float(np.linalg.norm(hi - lo)),
    )
    tree = dict(oldtree, root=root, geometricError=root["geometricError"])
    name = e.store(e.enc(tree), ".json")
    files.add(name)
    metrics = defaultdict(int)
    for tile in children(json.loads(obj(ROOT, name))["root"]):
        data = obj(ROOT, tile)
        count, deps = inspect_tile(data)
        for filename, size in deps.items():
            assert filename in files and len(obj(ROOT, filename)) == size
        metrics[tiers.get(tile, "base")] += count
        if tile in tiers:
            metrics["added_vertices"] += sum(
                a["count"]
                for a in json.loads(
                    data[20 : 20 + int.from_bytes(data[12:16], "little")]
                )["accessors"]
                if a["type"] == "VEC3"
            )
    assert metrics["base"] == old["layer"]["triangles"]
    layer = dict(
        old["layer"],
        id="capture-extended",
        name="Extended capture mesh",
        file="coverage-mask/" + name,
        triangles=sum(metrics[k] for k in ["base", "hd", "near", "plants"]),
        count=old["layer"]["count"] + metrics["added_vertices"],
    )
    result = dict(
        scene=old["scene"],
        sequence=key,
        split=score["split"],
        stations=old["stations"],
        source_build=world["build"],
        original=old["original"],
        base=old["layer"]["file"],
        support=params,
        layer=layer,
        triangle_counts=dict(metrics),
        files=sorted(files),
        added_tiles=tiers,
        source_sha256=assets,
        alpha_sha256=alpha,
    )
    e.save(ROOT / "receipts" / (key + ".json"), e.enc(result))
    print(key, dict(metrics), name, flush=True)


if __name__ == "__main__":
    assert __debug__
    for key in sys.argv[1:] or examples:
        build(key)
