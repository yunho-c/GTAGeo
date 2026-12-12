"""Accelerated stride-one face audit. Reuse the reference tile decoder and score writer."""

import ctypes as ct
import sys
from raycheck import (
    HERE,
    ROOT,
    reference,
    read,
    support,
    tiles,
    np,
    e,
    scenes,
    capture,
    owner,
    finish,
    cv2,
)

lib = ct.CDLL(str(HERE / "first_hits.so"))
p, i = ct.c_void_p, ct.c_int
lib.create_scene.restype = p
lib.create_scene.argtypes = []
lib.add_mesh.argtypes = [p, p, i, p, i, p, p, i, i, i, ct.c_double]
lib.release_scene.argtypes = [p]
lib.release_scene.restype = None
lib.commit_scene.argtypes = [p]
lib.count_hits.argtypes = [p] * 9 + [i, p]
tiers = ["hd", "near", "plants"]
metrics = [
    "n",
    "before",
    "after",
    "gained",
    "lost",
    "new_foreground",
    "was_missing",
    "now_missing",
]


def run(key):
    rec = read(ROOT / "receipts" / (key + ".json"))
    base, score = reference(key)
    _, near, spill, params = support(key, base, score)
    assert params == rec["support"]
    center = np.round(near.mean(0))
    low = np.floor(near.min(0)).astype("i") - 1
    shape = np.floor(near.max(0)).astype("i") + 2 - low
    cell_id = np.zeros(shape, np.int32)
    cell_id[tuple((np.floor(near).astype(int) - low).T)] = np.arange(1, len(near) + 1)
    votes = np.zeros((3, len(near) + 1), np.int64)
    old, delta = lib.create_scene(), lib.create_scene()
    assert old and delta
    records = []
    arrays = []
    tex = {}
    triangles = 0
    try:
        for name, v, f, uv, mask in tiles(rec):
            vertices = np.ascontiguousarray(e.world(v) - center, dtype="f")
            idx = np.ascontiguousarray(f, dtype="i")
            arrays.append(idx)
            alpha_ptr = uv_ptr = None
            h = w = 0
            cutoff = 0
            if mask:
                data, cutoff = mask
                if data not in tex:
                    rgba = cv2.imdecode(
                        np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED
                    )
                    tex[data] = rgba[:, :, 3].copy()
                texture = tex[data]
                alpha_ptr = texture.ctypes.data
                h, w = texture.shape
                uv = np.ascontiguousarray(uv, dtype="f")
                assert uv.shape == (len(vertices), 2)
                arrays.append(uv)
                uv_ptr = uv.ctypes.data
            tier = (
                tiers.index(rec["added_tiles"][name])
                if name in rec["added_tiles"]
                else -1
            )
            assert (
                lib.add_mesh(
                    delta if tier >= 0 else old,
                    vertices.ctypes.data,
                    len(v),
                    idx.ctypes.data,
                    len(idx),
                    uv_ptr,
                    alpha_ptr,
                    w,
                    h,
                    tier,
                    cutoff,
                )
                == 0
            )
            triangles += len(f)
        assert triangles == rec["layer"]["triangles"]
        assert lib.commit_scene(old) == lib.commit_scene(delta) == 0
        rows = scenes[key]["capture_rows"]
        modern = owner(key) != capture.OLDER
        for k, row in enumerate(rows):
            for face, cam, z, good in capture.faces(row, modern):
                pose = np.ascontiguousarray(cam["camera_to_world"], np.float64)
                eye = np.ascontiguousarray(pose[:3, 3] - center, dtype="f")
                if good is not None:
                    z = np.where(good, z, 0)
                depth = np.ascontiguousarray(z, dtype="f")
                assert depth.shape == (1024, 1024) and pose.shape == (4, 4)
                out = np.zeros(27, np.int64)
                assert (
                    lib.count_hits(
                        old,
                        delta,
                        pose.ctypes.data,
                        eye.ctypes.data,
                        depth.ctypes.data,
                        low.ctypes.data,
                        shape.ctypes.data,
                        cell_id.ctypes.data,
                        votes.ctypes.data,
                        votes.shape[1],
                        out.ctypes.data,
                    )
                    == 0
                )
                if out[25:].any():
                    print(
                        "Long alpha traversal",
                        key,
                        k + 1,
                        face,
                        out[25:].tolist(),
                        flush=True,
                    )
                layer = out[16:25].reshape(3, 3).tolist()
                records.append(
                    dict(
                        camera=k + 1,
                        face=face,
                        all=dict(zip(metrics, out[:8].tolist())),
                        nearby=dict(zip(metrics, out[8:16].tolist())),
                        added_first_hit={
                            t: dict(zip(("lost", "gained", "new_foreground"), counts))
                            for t, counts in zip(tiers, layer)
                        },
                    )
                )
            if k % 8 == 0:
                print(key, k + 1, "/", len(rows), flush=True)
    finally:
        lib.release_scene(old)
        lib.release_scene(delta)
    finish(rec, key, score, near, spill, votes, records)


if __name__ == "__main__":
    assert __debug__
    for k in sys.argv[1:]:
        run(k)
