"""Lossless flattening of the object store for the prototype's renderer and GLB export."""

import hashlib
import gzip
import struct
import json
from pathlib import Path
import sys
from collections import defaultdict
import numpy as np


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return hashlib.sha256(data).hexdigest()


def walk(node):
    if "content" in node:
        yield node["content"]["uri"]
    for c in node.get("children", []):
        assert "transform" not in c
        yield from walk(c)


def decode(b):
    magic, v, total, n, t = struct.unpack_from("<4sIIII", b)
    assert magic == b"glTF" and v == 2 and total == len(b) and t == 0x4E4F534A
    return json.loads(b[20 : 20 + n]), memoryview(b)[28 + n :]


def pack(source, key):
    rec = read(source / "receipts" / (key + ".json"))

    def blob(name):
        b = gzip.decompress(
            (source / "objects" / name[:2] / (name + ".gz")).read_bytes()
        )
        assert digest(b) == name.split(".")[0]
        return b

    root = json.loads(blob(Path(rec["layer"]["file"]).name))["root"]
    data = bytearray()
    views = []
    acc = []
    images = []
    masks = {}
    groups = defaultdict(list)
    mat = [
        dict(
            doubleSided=True,
            pbrMetallicRoughness=dict(metallicFactor=0, roughnessFactor=1),
        )
    ]
    sampler = dict(minFilter=9729, magFilter=9729, wrapS=10497, wrapT=10497)

    def append(raw):
        views.append(dict(buffer=0, byteOffset=len(data), byteLength=len(raw)))
        data.extend(raw)
        data.extend(bytes(-len(data) % 4))
        return len(views) - 1

    totals = defaultdict(int)
    expected = []
    for name in walk(root):
        doc, binary = decode(blob(name))
        assert doc["nodes"] == [{"mesh": 0}]
        bufs = [blob(b["uri"]) if "uri" in b else binary for b in doc["buffers"]]

        def view(i):
            v = doc["bufferViews"][i]
            assert "byteStride" not in v
            offset = v.get("byteOffset", 0)
            return bufs[v["buffer"]][offset : offset + v["byteLength"]]

        def attr(i):
            a = doc["accessors"][i]
            assert not a.get("byteOffset", 0)
            raw = view(a["bufferView"])
            expected.append(digest(raw))
            acc.append(dict(a, bufferView=append(raw)))
            return len(acc) - 1

        tier = rec["added_tiles"].get(name, "base")
        for pr in doc["meshes"][0]["primitives"]:
            assert pr.get("mode", 4) == 4
            material = doc["materials"][pr["material"]]
            mask = 0
            if material.get("alphaMode") == "MASK":
                tex = doc["textures"][
                    material["pbrMetallicRoughness"]["baseColorTexture"]["index"]
                ]
                assert (
                    doc["samplers"][tex["sampler"]] == sampler
                    and material["alphaCutoff"] == 0.33
                )
                img = doc["images"][tex["source"]]
                png = view(img["bufferView"])
                assert img["mimeType"] == "image/png" and png[:4] == b"\x89PNG"
                h = digest(png)
                if h not in masks:
                    masks[h] = len(mat)
                    images.append(dict(bufferView=append(png), mimeType="image/png"))
                    mat.append(
                        dict(
                            material,
                            pbrMetallicRoughness=dict(
                                material["pbrMetallicRoughness"],
                                baseColorTexture=dict(index=len(images) - 1),
                            ),
                        )
                    )
                mask = masks[h]
            else:
                assert material == mat[0]
            attrs = {k: attr(i) for k, i in pr["attributes"].items()}
            plant = "TEXCOORD_0" in attrs
            assert tier == "base" or plant == (tier == "plants")
            idx = attr(pr["indices"])
            groups[(tier, plant)].append(
                dict(attributes=attrs, indices=idx, material=mask)
            )
            totals[tier] += acc[idx]["count"] // 3
    assert all(
        totals[t] == rec["triangle_counts"][t] for t in ("hd", "near", "plants", "base")
    )
    nodes = []
    meshes = []
    for (tier, plant), prims in sorted(groups.items()):
        label = "Existing crop" if tier == "base" else "Extension"
        category = (
            "Vegetation"
            if plant
            else {"base": "Solids", "hd": "HD", "near": "Near"}[tier]
        )
        nodes.append(
            dict(
                name=f"{label} / {category}",
                mesh=len(meshes),
                extras=dict(added=tier != "base", plant=plant, tier=tier),
            )
        )
        meshes.append(dict(primitives=prims))
    doc = dict(
        asset=dict(version="2.0", generator="GTAGeo capture extension"),
        scene=0,
        scenes=[dict(name=key, nodes=list(range(len(nodes))))],
        nodes=nodes,
        meshes=meshes,
        accessors=acc,
        bufferViews=views,
        buffers=[dict(byteLength=len(data))],
        materials=mat,
        extras=dict(
            variant=rec["layer"]["file"],
            base=rec["base"],
            frame="Inspector m, east/up/south",
        ),
    )
    if images:
        doc.update(
            images=images,
            samplers=[sampler],
            textures=[dict(source=i, sampler=0) for i in range(len(images))],
        )
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    out = (
        struct.pack(
            "<4sIIII", b"glTF", 2, 28 + len(js) + len(data), len(js), 0x4E4F534A
        )
        + js
        + struct.pack("<I4s", len(data), b"BIN\0")
        + data
    )
    # Re-read attributes including the originally external payloads and verify all indices.
    doc, raw = decode(out)
    arrays = []
    for i, a in enumerate(doc["accessors"]):
        view = doc["bufferViews"][a["bufferView"]]
        start = view["byteOffset"]
        part = raw[start : start + view["byteLength"]]
        assert start % 4 == 0 and digest(part) == expected[i]
        values = np.frombuffer(
            part, {5126: "<f4", 5123: "<u2", 5125: "<u4"}[a["componentType"]]
        )
        assert (
            len(values) == a["count"] * {"VEC3": 3, "VEC2": 2, "SCALAR": 1}[a["type"]]
            and np.isfinite(values).all()
        )
        arrays.append(values)
    for mesh in doc["meshes"]:
        for pr in mesh["primitives"]:
            index = arrays[pr["indices"]]
            attrs = pr["attributes"]
            assert (
                len(index) % 3 == 0
                and index.max() < len(arrays[attrs["POSITION"]]) // 3
            )
            if "TEXCOORD_0" in attrs:
                assert (
                    len(arrays[attrs["POSITION"]]) * 2
                    == len(arrays[attrs["TEXCOORD_0"]]) * 3
                )
    assert sum(totals.values()) == rec["layer"]["triangles"]
    return out


if __name__ == "__main__":
    assert __debug__
    base = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent
    (base / "portable").mkdir(exist_ok=True)
    for receipt in sorted((base / "variant/receipts").glob("*.json")):
        key = receipt.stem
        output = pack(base / "variant", key)
        (base / "portable" / (key + ".glb")).write_bytes(output)
        print(key, len(output), digest(output))
