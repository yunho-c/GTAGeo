# SPDX-License-Identifier: GPL-3.0-or-later
"""Export camera-centred, textured glTF 2.0 previews of --rich surveys."""
import argparse
from collections import Counter
import json
from pathlib import Path
import struct

import cv2
import numpy as np

if __package__:
    from . import analyze, gate, terrain
    from .normal_audit import rgba, tangents
    from .streams import Survey, normalize
else:
    import analyze
    import gate
    import terrain
    from normal_audit import rgba, tangents
    from streams import Survey, normalize


def y_up(xyz):
    return xyz[:, [0, 2, 1]] * [1., 1., -1.]


def pack_normals(rg):
    # Source channels are slopes in the calibrated tangent frame.
    xy = rg[:, :, :2].astype(np.float32) / 127.5 - 1
    z = np.ones((*xy.shape[:2], 1), np.float32)
    return np.rint(127.5 * (1 + normalize(np.concatenate((xy, z), axis=2)))).astype("u1")


def repair_normals(normal, positions, faces):
    """Only repair broken inputs in the preview. Leave the raw archive streams intact."""
    good = np.isfinite(normal).all(axis=1) & (np.linalg.norm(normal, axis=1) > .5)
    if not good.all():
        a, b, c = positions[faces].transpose(1, 0, 2)
        area = np.cross(b - a, c - a)
        sums = np.zeros_like(normal)
        for col in faces.T:
            np.add.at(sums, col, area)
        normal[~good] = normalize(sums[~good])
        normal[np.linalg.norm(normal, axis=1) < .5] = [0., 0., 1.]
    return int((~good).sum())


def split_duplicate_faces(arrays, indices):
    """Blender removes reversed faces sharing three indices. Preserve both windings."""
    _, first = np.unique(np.sort(indices, axis=1), axis=0, return_index=True)
    extra = np.setdiff1d(np.arange(len(indices)), first)
    if not len(extra):
        return arrays, indices, 0
    copy = indices[extra].ravel()
    start = len(arrays["POSITION"])
    arrays = {key: np.concatenate((a, a[copy])) for key, a in arrays.items()}
    indices = indices.copy()
    indices[extra] = np.arange(start, start+len(copy)).reshape(-1, 3)
    return arrays, indices, len(extra)


def panel_attributes(arrays, faces, points, traces):
    """Interpolate per-side attributes without welding opposite windings."""
    def winding(uv, triangles):
        a, b, c = uv[triangles].astype(float).transpose(1, 0, 2)
        x, y = b-a, c-a
        return np.sign(x[:, 0]*y[:, 1] - x[:, 1]*y[:, 0])

    uv = arrays["TEXCOORD_0"]
    old = winding(uv, faces)
    new = winding(points[:, 6:8], traces)
    if not old.all() or not new.all() or len(faces) > 32:
        raise ValueError("Expected a small panel with nondegenerate UVs")
    output = {k: [] for k in arrays}
    result, offset = [], 0
    for side in np.unique(new):
        used, local = np.unique(traces[new == side].ravel(), return_inverse=True)
        q = points[used, 6:8].astype(float)
        best = np.full(len(q), -np.inf)
        ids = np.zeros((len(q), 3), int)
        bary = np.zeros((len(q), 3))
        for tri in faces[old == side]:
            a, b, c = uv[tri].astype(float)
            xy = (q-a) @ np.linalg.inv(np.stack((b-a, c-a)))
            w = np.column_stack((1-xy.sum(axis=1), xy))
            take = w.min(axis=1) > best
            best[take], ids[take], bary[take] = w[take].min(axis=1), tri, w[take]
        if best.min() < -1e-4:
            raise ValueError("Traced vertex is outside the source panel")
        for k, a in arrays.items():
            vals = (a[ids] * bary[:, :, None]).sum(axis=1)
            if k == "POSITION":
                vals = y_up(points[used, :3])
            elif k.startswith("_GT_COLOUR"):
                vals = np.rint(np.clip(vals, 0, 255))
            elif k == "NORMAL":
                vals = normalize(vals)
            elif k == "TANGENT":
                vals = np.column_stack((normalize(vals[:, :3]), np.sign(vals[:, 3])))
            output[k].append(vals)
        result.append(offset + local.reshape(-1, 3))
        offset += len(q)
    return {k: np.vstack(a) for k, a in output.items()}, np.vstack(result)


class GLB:
    def __init__(self, center):
        scene = {"nodes": [], "extras": {"ground_center": center, "local_axes": "X Z -Y", "unit": "m"}}
        self.doc = dict(asset=dict(version="2.0", generator="GTAGeo mesh_detail"), scene=0,
                        scenes=[scene], nodes=[], meshes=[], materials=[], textures=[], images=[],
                        bufferViews=[], accessors=[])
        self.binary = bytearray()
        self.textures = {}
        self.materials = {}
        self.objects = {}
        self.stats = Counter()

    def view(self, data, target=None):
        view = dict(buffer=0, byteOffset=len(self.binary), byteLength=len(data))
        if target:
            view["target"] = target
        self.binary.extend(data)
        self.binary.extend(bytes(-len(self.binary) % 4))
        self.doc["bufferViews"].append(view)
        return len(self.doc["bufferViews"]) - 1

    def accessor(self, data, name):
        index = name == "indices"
        color = name.startswith("_GT_COLOUR")
        a = np.asarray(data, dtype="<u4" if index else "u1" if color else "<f4")
        if not np.isfinite(a).all():
            raise ValueError(f"Nonfinite {name}")
        item = dict(bufferView=self.view(a.tobytes(), 34963 if index else 34962),
                    componentType=5125 if index else 5121 if color else 5126, count=len(a),
                    type="SCALAR" if index else f"VEC{a.shape[1]}")
        if name == "POSITION":
            item.update(min=a.min(axis=0).tolist(), max=a.max(axis=0).tolist())
        if color:
            item["normalized"] = True
        self.doc["accessors"].append(item)
        return len(self.doc["accessors"]) - 1

    def texture(self, key, pixels):
        if key not in self.textures:
            image = pixels()
            channels = [2, 1, 0, 3] if image.shape[2] == 4 else [2, 1, 0]
            ok, data = cv2.imencode(".png", image[:, :, channels], [cv2.IMWRITE_PNG_COMPRESSION, 2])
            if not ok:
                raise ValueError("PNG encoding failed")
            i = len(self.textures)
            self.doc["images"].append(dict(bufferView=self.view(data.tobytes()), mimeType="image/png"))
            self.doc["textures"].append(dict(source=i))
            self.textures[key] = i
        return self.textures[key]

    def material(self, survey, group, baked, normal_ok, key):
        m = group["material"]
        maps = m["maps"]
        base, bump = maps.get("DiffuseSampler"), maps.get("BumpSampler")
        mask = bool(m["alpha"])
        pbr = dict(metallicFactor=0., roughnessFactor=.8)
        out = dict(name=m["name"] + " / " + m["samplers"].get("DiffuseSampler", group["asset"]),
                   pbrMetallicRoughness=pbr)
        tree = m["name"].startswith("trees_")
        if tree:
            out["doubleSided"] = True
        if mask:
            out.update(alphaMode="MASK", alphaCutoff=.25 if tree else .5)
        normal_texture = None
        if baked:
            pbr["baseColorTexture"] = dict(index=self.texture((key, "diffuse"), lambda: baked[0]), texCoord=1)
            if normal_ok:
                normal_texture = dict(index=self.texture((key, "normal"), lambda: baked[1]), texCoord=1)
            self.stats["terrain_bakes"] += 1
        else:
            if base:
                def diffuse():
                    pixels = rgba(survey.texture(base))
                    return pixels if mask else pixels[:, :, :3]
                pbr["baseColorTexture"] = dict(index=self.texture((base["file"], mask), diffuse))
            else:
                self.stats["untextured_groups"] += 1
            if bump and normal_ok:
                normal_texture = dict(index=self.texture((bump["file"], "normal"),
                                      lambda: pack_normals(rgba(survey.texture(bump)))))
        if normal_texture:
            normal_texture["scale"] = float(m["parameters"].get("bumpiness", 1.))
            out["normalTexture"] = normal_texture
            self.stats["normal_groups"] += 1
        encoded = json.dumps(out, sort_keys=True)
        if encoded not in self.materials:
            self.materials[encoded] = len(self.doc["materials"])
            self.doc["materials"].append(out)
        return self.materials[encoded]

    def add(self, group_id, group, material, arrays, indices, uv_names):
        identity = (group["map"], group.get("interior"), group["entity"], group["asset"])
        if identity not in self.objects:
            node = len(self.doc["nodes"])
            self.objects[identity] = node
            self.doc["scenes"][0]["nodes"].append(node)
            self.doc["nodes"].append(dict(mesh=node, name=f"{group['asset']} / {group['entity']}",
                                           extras=dict(map=group["map"], entity=group["entity"])))
            self.doc["meshes"].append(dict(primitives=[], name=group["asset"]))
        mesh = self.doc["meshes"][self.objects[identity]]
        values = {k: self.accessor(v, k) for k, v in arrays.items()}
        mesh["primitives"].append(dict(attributes=values, indices=self.accessor(indices.ravel(), "indices"),
                                       material=material, extras=dict(group_id=int(group_id), uv_names=uv_names)))
        self.stats.update(groups=1, triangles=len(indices), vertices=len(arrays["POSITION"]))

    def write(self, path):
        self.doc["buffers"] = [dict(byteLength=len(self.binary))]
        header = json.dumps(self.doc, separators=(",", ":"), allow_nan=False).encode()
        header += b" " * (-len(header) % 4)
        size = 28 + len(header) + len(self.binary)
        with path.open("wb") as f:
            f.write(struct.pack("<4sIII4s", b"glTF", 2, size, len(header), b"JSON"))
            f.write(header)
            f.write(struct.pack("<I4s", len(self.binary), b"BIN\x00"))
            f.write(self.binary)
        self.stats.update(images=len(self.textures), materials=len(self.materials), objects=len(self.objects),
                          bytes=size)
        return dict(self.stats)


def export(survey, path, resolution=1024, panels=()):
    v, f, ids = analyze.read_geometry(survey.folder, survey.scene, visible=True)
    out = GLB(survey.scene["center"])
    if not set(panels).issubset(np.unique(ids)):
        raise ValueError("Every wire panel must appear in visible High")
    for i in np.unique(ids):
        group = survey.groups[i]
        stream, m = group["stream"], group["material"]
        verts, indices = np.unique(f[ids == i].ravel(), return_inverse=True)
        indices = indices.reshape(-1, 3)
        attrs = {k: a[verts - stream["firstVertex"]] for k, a in survey.attributes(i).items()}
        xyz = v[verts, :3]
        normal = normalize(v[verts, 3:6].astype(float))
        arrays = {"POSITION": y_up(xyz)}
        if "Normal" in attrs:
            out.stats["repaired_normals"] += repair_normals(normal, xyz, indices)
            arrays["NORMAL"] = y_up(normal)
        for name, data in attrs.items():
            if name.startswith("Colour"):
                # These are shader masks. Do not multiply them into glTF base color.
                arrays["_GT_" + name.upper()] = data
        # Use consecutive standard UVs. Blender 4.5 can mix widths when reading
        # both custom VEC2 and VEC4 attributes from a single mesh.
        uv_names = []
        for name in sorted(k for k in attrs if k.startswith("TexCoord")):
            data = v[verts, 6:8] if name == "TexCoord0" else attrs[name]
            arrays[f"TEXCOORD_{len(uv_names)}"] = np.nan_to_num(data.astype(float), posinf=0, neginf=0)
            uv_names.append(name)
        baked = None
        if m["name"].startswith("terrain_") and "TextureSampler_layer3" in m["maps"]:
            if "Colour1" not in attrs or any(not m["maps"].get(f"{prefix}_layer{j}")
                    for prefix in ("TextureSampler", "BumpSampler") for j in range(4)):
                raise ValueError(f"Incomplete terrain inputs for group {i}")
            remap, indices, uv1, c, n = terrain.bake(survey, m, attrs, xyz, indices, resolution)
            arrays = {k: a[remap] for k, a in arrays.items()}
            for j in reversed(range(1, len(uv_names))):
                arrays[f"TEXCOORD_{j+1}"] = arrays[f"TEXCOORD_{j}"]
            uv_names.insert(1, "TerrainBake")
            arrays["TEXCOORD_1"] = uv1
            baked = (c, n)
        tangent = tangents(attrs, stream, normal) if "Tangent" in attrs else None
        normal_ok = tangent is not None and "NORMAL" in arrays
        if normal_ok:
            bad = ~np.isfinite(tangent).all(axis=1) | (np.linalg.norm(tangent[:, :3], axis=1) < .5)
            if bad.any():
                least = np.eye(3)[np.argmin(np.abs(normal[bad]), axis=1)]
                tangent[bad, :3] = normalize(np.cross(normal[bad], least))
                out.stats["repaired_tangents"] += int(bad.sum())
        if normal_ok and (baked or m["maps"].get("BumpSampler")):
            t = np.column_stack((y_up(tangent[:, :3]), tangent[:, 3]))
            arrays["TANGENT"] = t if not baked else t[remap]
        if (baked or m["maps"].get("BumpSampler")) and not normal_ok:
            out.stats["invalid_or_missing_tangent_frames"] += 1
        if i in panels:
            if not m["alpha"] or baked:
                raise ValueError("Wire panels require a resolved diffuse alpha mask")
            dense, wires = gate.panel_surface(survey, v[verts], indices, i, 1)
            arrays, indices = panel_attributes(arrays, indices, dense, wires)
            group = dict(group, material=dict(m, alpha=None))
            out.stats["wire_triangles"] += len(indices)
        elif m["alpha"]:
            out.stats["masked_groups"] += 1
        mat = out.material(survey, group, baked, normal_ok, int(i))
        arrays, indices, split = split_duplicate_faces(arrays, indices)
        out.stats["separated_duplicate_faces"] += split
        out.add(i, group, mat, arrays, indices, uv_names)
    return out.write(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="+", type=Path)
    parser.add_argument("--resolution", type=int, default=1024, choices=(256, 512, 1024, 2048, 4096))
    parser.add_argument("--panels", type=int, nargs="+", default=[])
    args = parser.parse_args()
    if args.panels and len(args.folder) != 1:
        parser.error("Panel IDs are local to one survey")
    for folder in args.folder:
        name = "wire" if args.panels else "high"
        result = export(Survey(folder), folder / (name + ".glb"), args.resolution, args.panels)
        result.update(panels=args.panels, terrain_resolution=args.resolution)
        report = "wire.json" if args.panels else "export.json"
        (folder / report).write_text(json.dumps(result, indent=2))
        print(folder, result, flush=True)
