"""Compare the frozen Inspector meshes with the capture observations on G14W."""

from capture import (
    BASE,
    EXAMPLES,
    OLDER,
    PROD,
    SCOPE,
    WIN,
    WORK,
    catalog,
    digest,
    np,
    owner,
    read,
)
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import json
from scipy.spatial import ConvexHull, HalfspaceIntersection, cKDTree
import sys


def gta(points):
    return np.asarray(points, dtype=float)[:, [0, 2, 1]] * [1, -1, 1]


def footprint(vertices):
    xy = vertices[:, :2]
    return xy[ConvexHull(xy).vertices]


def distance(xy, polygon):
    """Euclidean distance to the closed convex polygon (zero inside)."""
    best = np.full(len(xy), np.inf)
    outside = np.zeros(len(xy), bool)
    for a, b in zip(polygon, np.roll(polygon, -1, axis=0)):
        x, y = (xy - a).T
        dx, dy = b - a
        outside |= dx * y < dy * x
        t = np.clip((dx * x + dy * y) / (dx * dx + dy * dy), 0, 1)
        best = np.minimum(best, (x - t * dx) ** 2 + (y - t * dy) ** 2)
    return np.where(outside, np.sqrt(best), 0)


def inside_hull(xyz, vertices):
    planes = np.unique(ConvexHull(vertices).equations.round(12), axis=0)
    normal = np.ascontiguousarray(planes[:, :3].T)
    out = []
    for points in np.array_split(xyz, 60):
        d = points @ normal
        d += planes[:, 3]
        out.append(d.max(1) <= 0.002)
    return np.concatenate(out)


def mesh_data(key, scene):
    source = owner(key)
    base = (
        WIN / "SVFN-runtime/ground-truth-mesh-v1/hull-1.0-exact"
        if source == OLDER
        else PROD / "reference"
    )
    original = read(base / "receipts" / (scene["id"] + ".json"))
    mask, hull = [
        read(source / sub / "receipts" / (key + ".json"))
        for sub in ("release", "hull-release")
    ]
    stations = sorted(r["id"] for r in scene["capture_rows"])
    assert hull["stations"] == mask["stations"] == stations
    assert hull["scene"] == mask["scene"] == scene["id"]
    assert (
        original["layer"]["file"]
        == "ground-truth/" + mask["original"]
        == "ground-truth/" + hull["original"]
    )
    assert hull["support"] == mask["layer"]["file"]
    assert hull["stats"]["solid_input_area"] == mask["stats"]["solid_input_area"]
    path = source / "samples" / (key + ".npz")
    if not path.exists():
        # Some production checkpoints were imported intact from the full run.
        for sub in ("release", "hull-release"):
            rel = Path(sub) / "receipts" / (key + ".json")
            assert (source / rel).read_bytes() == (BASE / "full" / rel).read_bytes()
        path = BASE / "full/samples" / (key + ".npz")
    with np.load(path) as samples:
        xyz = gta(samples["inspector_xyz_m"])
        votes = samples["base"]
    assert len(xyz) == len(votes) == 120000
    assert abs((votes > 0).mean() - mask["stats"]["sample_supported_fraction"]) < 0.0002
    vertices = gta(hull["hull_vertices"])
    inside = inside_hull(xyz, vertices)
    assert abs(inside.mean() - hull["stats"]["clipped_solid_fraction"]) < 0.009
    planes = np.asarray(original["hull"]["planes"])
    interior = xyz.mean(0)
    assert (planes[:, :3] @ interior + planes[:, 3]).max() < 0
    bounds = HalfspaceIntersection(planes, interior).intersections
    return (
        original,
        mask,
        hull,
        xyz,
        votes,
        inside,
        footprint(bounds),
        footprint(vertices),
        digest(path.read_bytes()),
    )


def compute(key):
    path = WORK / "scores" / (key + ".json")
    if path.is_file():
        return
    scene = scenes[key]
    rows = scene["capture_rows"]
    cams = np.asarray([[r["e"], r["n"], r["camera_height"]] for r in rows])
    orig, mask, hull, xyz, votes, inside, src, crop, sample_hash = mesh_data(key, scene)
    (split,) = {a["split"] for row in rows for a in row["associations"]}
    stats = hull["stats"]
    hpath = WORK / "hits" / (key + ".npz")
    with np.load(hpath) as hits:
        assert list(hits["stations"]) == [r["id"] for r in rows]
        cells = hits["cells"]
        count = int(hits["hits"])
    record = dict(
        scene=key,
        name=scene["name"][16:],
        split=split,
        eligible=key in eligible,
        stations=len(cams),
        pano_range=sum(
            r.get("depth_source") == "captured metric panorama" for r in rows
        ),
        pixels=count,
        voxels=len(cells),
        samples=len(xyz),
        sample_sha256=sample_hash,
        original_file=orig["layer"]["file"],
        hull_file=hull["layer"]["file"],
        mask_file=mask["layer"]["file"],
        support_m2=mask["stats"]["solid_output_area"],
    )
    # Nearest confirmed solid surface sample, in 3D. Keep unobserved roofs and sides.
    match = votes > 0
    near = cKDTree(xyz[match]).query(xyz, distance_upper_bound=16)[0]
    assert match.any()
    xy = cells[:, :2] + 0.5
    # Saturated cell count >= 4 filters isolated hits. Range refers to nearest hit.
    keep = cells[:, 4] >= 4
    nearby = keep & (cells[:, 3] <= 20)
    assert nearby.any()
    for label, polygon, subset, area in [
        ("original", src, np.ones(len(xyz), bool), stats["solid_input_area"]),
        ("crop", crop, inside, stats["solid_output_area"]),
    ]:
        offsets = distance(cams[:, :2], polygon)
        spill = distance(xy, polygon)
        gap = near[subset]
        result = dict(
            area_m2=area,
            direct=record["support_m2"] / area,
            sample_n=len(gap),
            sample_direct=float(match[subset].mean()),
            two_views=float((votes[subset] >= 2).mean()),
            outside_cameras=int((offsets > 5).sum()),
            max_outside_m=float(offsets.max()),
            near_voxels=int(nearby.sum()),
            extra_voxels=int((spill[nearby] > 5).sum()),
            extra=float((spill[nearby] > 5).mean()),
            extra_all=float((spill[keep] > 5).mean()),
            extra_30m=float((spill[keep & (cells[:, 3] <= 30)] > 5).mean()),
            extra_any_hit=float((spill[cells[:, 3] <= 20] > 5).mean()),
            gap_samples=int((gap > 10).sum()),
            gap=float((gap > 10).mean()),
            gap5=float((gap > 5).mean()),
            gap15=float((gap > 15).mean()),
        )
        record[label] = result
        if key in EXAMPLES:
            record[label]["camera_offsets_m"] = np.round(offsets, 2).tolist()
    if key in EXAMPLES:
        np.savez_compressed(
            WORK / "scores" / (key + ".npz"),
            xyz=xyz.astype("f4"),
            votes=votes,
            inside=inside,
            near=near.astype("f4"),
            src=src,
            crop=crop,
            cams=cams,
            cells=cells,
        )
    path.write_text(json.dumps(record, allow_nan=False))
    print(
        key,
        *[round(record["crop"][metric], 3) for metric in ("extra", "gap", "direct")],
        flush=True,
    )


if __name__ == "__main__":
    assert __debug__
    scenes = catalog()
    eligible = {
        p["scene"]
        for p in read(SCOPE)["parts"]
        if not p["sequenceFlagged"] and p["stations"]
    }
    assert len(eligible) == 144 and eligible <= scenes.keys()
    (WORK / "scores").mkdir(exist_ok=True)
    import time

    keys = sys.argv[1:] or EXAMPLES + sorted(set(scenes) - set(EXAMPLES))
    pending = set(keys)
    until = time.monotonic() + 1200
    with ThreadPoolExecutor(2) as pool:
        while pending:
            ready = [
                k
                for k in keys
                if k in pending and (WORK / "hits" / (k + ".npz")).exists()
            ]
            if not ready:
                if time.monotonic() >= until:
                    raise TimeoutError(sorted(pending))
                time.sleep(3)
                continue
            list(pool.map(compute, ready))
            pending.difference_update(ready)
    paths = [WORK / "scores" / (k + ".json") for k in sorted(scenes)]
    if all(p.is_file() for p in paths):
        publication = read(PROD / "inspector-sequences/published.json")
        (WORK / "results.json").write_text(
            json.dumps(
                dict(publication=publication, scenes=[read(p) for p in paths]), indent=2
            )
        )
