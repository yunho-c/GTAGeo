"""Produce compact, verified display samples beside the frozen G14W study."""
import base64
from concurrent.futures import ThreadPoolExecutor
import json

from capture import WORK, EXAMPLES, catalog, np, read
from measure_scenes import cKDTree, distance, mesh_data


def reduce_scene(key):
    scene = scenes[key]
    score = scores[key]
    rows = scene["capture_rows"]
    cams = np.asarray([[r["e"], r["n"], r["camera_height"]] for r in rows])
    orig, mask, hull, xyz, votes, inside, src, crop, sample_hash = mesh_data(key, scene)
    assert score["sample_sha256"] == sample_hash
    assert score["original_file"] == orig["layer"]["file"]
    assert score["mask_file"] == mask["layer"]["file"]
    assert score["hull_file"] == hull["layer"]["file"]
    with np.load(WORK / "hits" / (key + ".npz")) as hits:
        assert list(hits["stations"]) == [r["id"] for r in rows]
        cells = hits["cells"]
        assert int(hits["hits"]) == score["pixels"]
    cells = cells[(cells[:, 4] >= 4) & (cells[:, 3] <= 20), :3] + .5
    match = votes > 0
    gaps = cKDTree(xyz[match]).query(xyz, distance_upper_bound=16)[0] > 10
    spill = np.zeros(len(cells), dtype=np.uint8)
    offsets = []
    for flag, name, poly, keep in [
        (1, "crop", crop, inside),
        (2, "original", src, np.ones(len(xyz), bool)),
    ]:
        off = distance(cams[:, :2], poly)
        offsets.append(off)
        outside = distance(cells[:, :2], poly) > 5
        spill[outside] |= flag
        s = score[name]
        assert s["sample_n"] == keep.sum()
        assert s["gap_samples"] == gaps[keep].sum()
        assert s["sample_direct"] == match[keep].mean()
        assert s["outside_cameras"] == (off > 5).sum()
        assert s["near_voxels"] == len(cells)
        assert s["extra_voxels"] == outside.sum()

    # Reuse the same point positions in both views, grouping by layer membership.
    rng = np.random.default_rng(int(key.replace("_", "")))
    idx = rng.choice(len(xyz), size=36000, replace=False)
    layer = (~inside[idx]).astype(int) * 3 + match[idx] + 2 * gaps[idx]
    parts = [xyz[idx[layer == i]] for i in range(6)]
    for i in range(4):
        part = cells[spill == i]
        limit = 8000 if i else 10000
        if len(part) > limit:
            part = part[rng.choice(len(part), size=limit, replace=False)]
        parts.append(part)
    points = np.concatenate(parts)
    base = points.min(axis=0)
    unit = np.maximum(points.max(axis=0) - base, .001) / [2047, 2047, 1023]
    x, y, z = np.rint((points - base) / unit).astype(np.uint32).T
    packed = (x | (y << 11) | (z << 22)).astype("<u4").tobytes()
    result = dict(
        origin=base.tolist(), unit=unit.tolist(), counts=list(map(len, parts)),
        crop=crop.round(3).tolist(), original=src.round(3).tolist(),
        cams=np.column_stack((cams, *offsets)).round(5).tolist(),
        ids=[r["id"] for r in rows], sid=scene["id"],
        captured=any(r["id"] == "captured-depth" for r in scene["reconstructions"]),
        points=base64.b64encode(packed).decode("ascii"),
    )
    print(key, len(points), flush=True)
    return key, result


if __name__ == "__main__":
    assert __debug__
    scenes = catalog()
    study = read(WORK / "results.json")
    scores = {r["scene"]: r for r in study["scenes"]}
    assert scenes.keys() == scores.keys()
    with ThreadPoolExecutor(3) as pool:
        geometry = dict(pool.map(reduce_scene, EXAMPLES + sorted(set(scenes) - set(EXAMPLES))))
    target = WORK / "report" / "geometry.json"
    target.write_text(json.dumps(dict(publication=study["publication"], geometry=geometry),
                                 separators=(",", ":"), allow_nan=False))
    print("Verified", len(geometry), "scenes", target.stat().st_size, "bytes")
