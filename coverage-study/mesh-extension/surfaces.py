"""Check the extension against the old hull and estimate depth support on added solids."""

from raycheck import (
    ROOT,
    HERE,
    examples,
    reference,
    support,
    tiles,
    capture,
    scenes,
    owner,
    read,
    e,
    np,
)
from scipy.spatial import cKDTree
from measure_scenes import gta
import ctypes as ct

_separation = ct.CDLL(str(HERE / "extension.so")).separation
_separation.argtypes = [ct.c_void_p, ct.c_size_t, ct.c_void_p, ct.c_size_t]
_separation.restype = ct.c_double


def check(key):
    rec = read(ROOT / "receipts" / (key + ".json"))
    old, score = reference(key)
    crop, *_ = support(key, old, score)
    solid = []
    min_separation = np.inf
    for name, v, f, uv, mask in tiles(rec):
        if name not in rec["added_tiles"]:
            continue
        tri = e.world(v).astype(float)[f]
        # At least one hull plane must separate all three vertices, allowing float32 storage.
        tri = np.ascontiguousarray(tri, dtype="d")
        min_separation = min(
            min_separation,
            _separation(
                tri.ctypes.data, len(tri), crop.planes.ctypes.data, len(crop.planes)
            ),
        )
        if rec["added_tiles"][name] != "plants":
            assert uv is None
            solid.append(tri)
    assert min_separation >= -0.001, min_separation
    tri = np.concatenate(solid)
    a, b, c = tri.transpose(1, 0, 2)
    area = np.linalg.norm(np.cross(b - a, c - a), axis=1) / 2
    size = 50000
    rng = np.random.default_rng(20261211)
    t = tri[rng.choice(len(area), size, p=area / area.sum())]
    points = (t * rng.dirichlet([1, 1, 1], size)[:, :, None]).sum(1)
    rows = scenes[key]["capture_rows"]
    votes = np.zeros(size, "i")
    for row in rows:
        seen = np.zeros(size, bool)
        for face, cam, z, good in capture.faces(row, owner(key) != capture.OLDER):
            pose = np.array(cam["camera_to_world"])
            p = (points - pose[:3, 3]) @ np.linalg.inv(pose[:3, :3]).T
            ids = np.flatnonzero((p[:, 2] > 0.3) & (p[:, 2] <= 80))
            x, y = np.floor(512 + p[ids, :2] * 512 / p[ids, 2, None]).astype(int).T
            valid = (x >= 0) & (x < 1024) & (y >= 0) & (y < 1024)
            x, y, ids = x[valid], y[valid], ids[valid]
            d = p[ids, 2]
            observed = z[y, x]
            ok = (
                (observed > 0.3)
                & (observed <= 80)
                & (abs(d - observed) <= np.maximum(0.25, 0.01 * d))
            )
            if good is not None:
                ok &= good[y, x]
            seen[ids[ok]] = True
        votes += seen
    # The study only persisted display caches for four scenes. Use the checked source.
    path = owner(key) / "samples" / (key + ".npz")
    if not path.is_file():
        path = capture.BASE / "full/samples" / (key + ".npz")
    assert capture.digest(path.read_bytes()) == score["sample_sha256"]
    with np.load(path) as samples:
        original = gta(samples["inspector_xyz_m"]).astype("f4")[samples["base"] > 0]
    cams = np.array([[r["e"], r["n"], r["camera_height"]] for r in rows])
    closest = cKDTree(np.concatenate((original, points[votes > 0]))).query(points)[0]
    out = dict(
        key=key,
        variant=rec["layer"]["file"],
        worst_plane_margin_m=float(min_separation),
        added_solid_area_m2=float(area.sum()),
        samples=size,
        direct=int((votes > 0).sum()),
        two_views=int((votes >= 2).sum()),
        farther_than_10m=int((closest > 10).sum()),
        cameras=[dict(station=r["id"], gta=pos) for r, pos in zip(rows, cams.tolist())],
    )
    print(key, {k: v for k, v in out.items() if k != "cameras"}, flush=True)
    e.save(HERE / "audit" / (key + ".surface.json"), e.enc(out))


if __name__ == "__main__":
    assert __debug__
    for key in examples:
        check(key)
