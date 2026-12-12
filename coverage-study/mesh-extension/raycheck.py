"""Compare first hits of the published and additive meshes on the same recorded rays."""

from build import (
    np,
    capture,
    read,
    e,
    obj,
    ROOT,
    HERE,
    mesh,
    reference,
    support,
    children,
    scenes,
    examples,
    sys,
    json,
    owner,
)
from embreex.mesh_construction import TriangleMesh
from embreex.rtcore_scene import EmbreeScene
import cv2

mesh.source = lambda name: obj(ROOT, name)
cv2.setNumThreads(1)
capture.legacy = {r["id"]: r for r in read(capture.ARCHIVE / "stations.json")}


def tiles(record):
    root = json.loads(obj(ROOT, record["layer"]["file"].split("/")[-1]))["root"]
    for name in children(root):
        tile = mesh.MeshTile(obj(ROOT, name))
        assert tile.doc["nodes"] == [{"mesh": 0}]
        for pr in tile.doc["meshes"][0]["primitives"]:
            attr = pr["attributes"]
            v = tile.attr(attr["POSITION"])
            f = tile.attr(pr["indices"]).reshape(-1, 3)
            mat = tile.doc["materials"][pr["material"]]
            mask = None
            if mat.get("alphaMode") == "MASK":
                tx = mat["pbrMetallicRoughness"]["baseColorTexture"]["index"]
                src = tile.doc["textures"][tx]["source"]
                raw = bytes(tile.view_bytes(tile.doc["images"][src]["bufferView"]))
                mask = (raw, mat["alphaCutoff"])
            uv = tile.attr(attr["TEXCOORD_0"]) if "TEXCOORD_0" in attr else None
            assert f.max() < len(v) and np.isfinite(v).all()
            yield name, v, f, uv, mask


class Surface:
    def __init__(self, parts, center):
        self.scene = EmbreeScene()
        self.center = center
        self.groups = []
        self.names = []
        self.alpha = {}
        for name, v, f, uv, mask in parts:
            xyz = np.ascontiguousarray(e.world(v) - center, dtype="f")
            idx = np.ascontiguousarray(f, dtype="i")
            if mask:
                data, cut = mask
                if data not in self.alpha:
                    rgba = cv2.imdecode(
                        np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED
                    )
                    self.alpha[data] = rgba[:, :, 3].copy()
                mask = self.alpha[data], cut
            self.names.append(name)
            self.groups.append((xyz, idx, uv, mask, TriangleMesh(self.scene, xyz, idx)))
        self.masked = np.array([g[3] is not None for g in self.groups] + [False])
        self.pending = 0

    def cast(self, eye, rays, labels=None):
        # Ray vectors have unit forward component, so t is directly axial depth.
        eye = np.asarray(eye - self.center, dtype="f")
        result = np.full(len(rays), np.inf, "f")
        ids = np.arange(len(rays))
        start = np.zeros(len(rays), "f")
        for _ in range(4096):
            if not len(ids):
                break
            dirs = rays[ids]
            hit = self.scene.run(
                np.ascontiguousarray(eye + start[ids, None] * dirs), dirs, output=1
            )
            depth = start[ids] + hit["tfar"]
            valid = (hit["geomID"] >= 0) & (depth <= 82)
            retry = np.zeros(len(valid), bool)
            # Partition just the alpha-tested hits, avoiding a full image scan per plant.
            masked = np.flatnonzero(valid & self.masked[hit["geomID"]])
            bins = hit["geomID"][masked]
            order = np.argsort(bins, kind="stable")
            groups, counts = np.unique(bins, return_counts=True)
            cursor = 0
            for group, count in zip(groups, counts):
                _, idx, uv, mask, _handle = self.groups[group]
                use = masked[order[cursor : cursor + count]]
                cursor += count
                a, b, c = uv[idx[hit["primID"][use]]].transpose(1, 0, 2)
                u, v = hit["u"][use, None], hit["v"][use, None]
                alpha, cutoff = mask
                h, w = alpha.shape
                xy = (a * (1 - u - v) + b * u + c * v) * [w, h] - 0.5
                base = np.floor(xy).astype(int)
                x, y = base.T
                dx, dy = (xy - base).T
                value = (1 - dy) * (
                    (1 - dx) * alpha[y % h, x % w] + dx * alpha[y % h, (x + 1) % w]
                ) + dy * (
                    (1 - dx) * alpha[(y + 1) % h, x % w]
                    + dx * alpha[(y + 1) % h, (x + 1) % w]
                )
                retry[use] = value < cutoff * 255
            good = valid & ~retry
            result[ids[good]] = depth[good]
            if labels is not None:
                labels[ids[good]] = hit["geomID"][good]
            ids = ids[retry]
            start[ids] = depth[retry] + 0.0002
        self.pending += len(ids)
        return result


def accumulate(d):
    return {name: int(val.sum()) for name, val in d.items()}


def run(key):
    rec = read(ROOT / "receipts" / (key + ".json"))
    base, score = reference(key)
    crop, near, spill, params = support(key, base, score)
    assert rec["support"] == params
    paths = list(tiles(rec))
    assert sum(len(item[2]) for item in paths) == rec["layer"]["triangles"]
    center = np.round(near.mean(0))
    added = rec["added_tiles"]
    old = Surface([x for x in paths if x[0] not in added], center)
    delta = Surface([x for x in paths if x[0] in added], center)
    tiers = ["hd", "near", "plants"]
    tier_index = np.array([tiers.index(added[name]) for name in delta.names] + [-1])
    rows = scenes[key]["capture_rows"]
    low = np.floor(near.min(0)).astype(int) - 1
    shape = np.floor(near.max(0)).astype(int) + 2 - low
    cell_id = np.zeros(shape, np.int32)
    cell_id[tuple((np.floor(near).astype(int) - low).T)] = np.arange(1, len(near) + 1)
    # Index zero collects unscored cells. A ray counts for a near cube regardless of camera.
    votes = np.zeros((3, len(near) + 1), np.int64)
    records = []
    print("Evaluating", key, len(near), int(spill.sum()), flush=True)
    y, x = np.indices((1024, 1024))
    local = np.column_stack(
        ((x.ravel() - 511.5) / 512, (y.ravel() - 511.5) / 512, np.ones(x.size))
    )
    import os

    shard = int(os.environ.get("SHARD", 0))
    nshard = int(os.environ.get("SHARDS", 1))
    for i, row in enumerate(rows):
        if i % nshard != shard:
            continue
        for face, cam, z, good in capture.faces(row, owner(key) != capture.OLDER):
            pose = np.asarray(cam["camera_to_world"], float)
            eye = pose[:3, 3]
            valid = (z > 0.3) & (z <= 80)
            if good is not None:
                valid &= good
            d = z[valid]
            rays = local[valid.ravel()] @ pose[:3, :3].T
            offset = d[:, None] * rays
            coords = np.floor((eye - low) + offset).astype(int)
            inside = ((coords >= 0) & (coords < shape)).all(1)
            index = np.zeros(len(d), np.int32)
            index[inside] = cell_id[tuple(coords[inside].T)]
            directions = np.ascontiguousarray(rays, dtype="f")
            before = old.cast(eye, directions)
            labels = np.full(len(d), -1, np.int32)
            part = delta.cast(eye, directions, labels)
            source = tier_index[labels]
            after = np.minimum(part, before)
            tolerance = np.maximum(0.25, 0.01 * d)
            a = np.abs(before - d) <= tolerance
            b = np.abs(after - d) <= tolerance
            for dest, idx in zip(votes, [index, index[a], index[b]]):
                dest += np.bincount(idx, minlength=len(dest))

            def stats(sel):
                return accumulate(
                    dict(
                        n=sel,
                        before=sel & a,
                        after=sel & b,
                        gained=sel & ~a & b,
                        lost=sel & a & ~b,
                        new_foreground=sel
                        & (before >= d - tolerance)
                        & (after < d - tolerance),
                        was_missing=sel & ~np.isfinite(before),
                        now_missing=sel & ~np.isfinite(after),
                    )
                )

            foreground = (before >= d - tolerance) & (after < d - tolerance)
            records.append(
                dict(
                    added_first_hit={
                        tier: accumulate(
                            dict(
                                lost=(source == j) & a & ~b,
                                gained=(source == j) & ~a & b,
                                new_foreground=(source == j) & foreground,
                            )
                        )
                        for j, tier in enumerate(tiers)
                    },
                    camera=i + 1,
                    face=face,
                    all=stats(np.ones(len(d), bool)),
                    nearby=stats(np.sum(offset * offset, axis=1) <= 400),
                )
            )
        if i % 8 == 0:
            print(key, i + 1, "/", len(rows), flush=True)
    assert not old.pending and not delta.pending
    (HERE / "audit").mkdir(exist_ok=True)
    if nshard > 1:
        part = HERE / "audit" / f"{key}.{nshard}.{shard}.npz"
        np.savez_compressed(
            part, votes=votes, records=json.dumps(records), variant=rec["layer"]["file"]
        )
        return
    finish(rec, key, score, near, spill, votes, records)


def merge(key, nshard):
    rec = read(ROOT / "receipts" / (key + ".json"))
    base, score = reference(key)
    _, near, spill, params = support(key, base, score)
    votes = np.zeros((3, len(near) + 1), np.int64)
    records = []
    for shard in range(nshard):
        with np.load(HERE / "audit" / f"{key}.{nshard}.{shard}.npz") as part:
            assert str(part["variant"]) == rec["layer"]["file"]
            votes += part["votes"]
            records += json.loads(str(part["records"]))
    records.sort(key=lambda r: (r["camera"], "NESW".index(r["face"])))
    finish(rec, key, score, near, spill, votes, records)


def finish(rec, key, score, near, spill, votes, records):
    assert [(r["camera"], r["face"]) for r in records] == [
        (i + 1, f) for i in range(score["stations"]) for f in "NESW"
    ]
    totals = {}
    for label in ["all", "nearby"]:
        totals[label] = {
            k: sum(r[label][k] for r in records) for k in records[0][label]
        }
    assert totals["all"]["n"] == score["pixels"]
    totals["added_first_hit"] = {
        tier: {
            metric: sum(r["added_first_hit"][tier][metric] for r in records)
            for metric in ["lost", "gained", "new_foreground"]
        }
        for tier in ["hd", "near", "plants"]
    }
    for metric in ["lost", "gained", "new_foreground"]:
        assert (
            sum(t[metric] for t in totals["added_first_hit"].values())
            == totals["all"][metric]
        )
    n, before, after = votes[:, 1:]
    assert (n >= 4).all(), (int((n < 4).sum()), int(n.min()))
    for label, select in [("cells", np.ones(len(n), bool)), ("extra_cells", spill)]:
        a = 2 * before > n
        b = 2 * after > n
        totals[label] = accumulate(
            dict(
                n=select,
                before=select & a,
                after=select & b,
                gained=select & ~a & b,
                lost=select & a & ~b,
            )
        )
    result = dict(
        key=key,
        base=rec["base"],
        variant=rec["layer"]["file"],
        totals=totals,
        faces=records,
    )
    (HERE / "audit").mkdir(exist_ok=True)
    np.savez_compressed(
        HERE / "audit" / (key + ".npz"), near=near, spill=spill, votes=votes[:, 1:]
    )
    e.save(HERE / "audit" / (key + ".json"), e.enc(result))
    print("Result", key, totals, flush=True)


if __name__ == "__main__":
    assert __debug__
    for k in sys.argv[1:] or examples:
        run(k)
