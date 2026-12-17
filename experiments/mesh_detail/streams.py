# SPDX-License-Identifier: GPL-3.0-or-later
"""Read intact interleaved attributes from --rich surveys."""
import json
from pathlib import Path

import numpy as np


TYPES = {"Float2": ("<f4", 2), "Float3": ("<f4", 3), "Float4": ("<f4", 4),
         "Half2": ("<f2", 2), "Half4": ("<f2", 4), "Colour": ("u1", 4),
         "RGBA8SNorm": ("i1", 4), "UByte4": ("u1", 4)}


def normalize(a):
    return a / np.maximum(np.linalg.norm(a, axis=-1, keepdims=True), 1e-15)


def angle(a, b):
    x, y = normalize(a.astype(float)), normalize(b.astype(float))
    return np.degrees(np.arccos(np.clip((x * y).sum(axis=-1), -1, 1)))


class Survey:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.scene = json.loads((self.folder / "scene.json").read_text(encoding="utf-8"))
        self.groups = self.scene["groups"]
        if not self.groups or not all(g.get("stream") for g in self.groups):
            raise ValueError("Run the extractor with --rich first")
        self.raw = np.memmap(self.folder / "source.bin", dtype="u1", mode="r")
        self.vertices = np.memmap(self.folder / "vertices.f32", dtype="<f4", mode="r").reshape(-1, 8)
        self.faces = np.memmap(self.folder / "faces.i32", dtype="<i4", mode="r").reshape(-1, 3)
        self.starts = np.cumsum([0] + [g["triangles"] for g in self.groups])
        if self.starts[-1] != len(self.faces):
            raise ValueError("Face count does not match scene")

    def indices(self, i):
        s = self.groups[i]["stream"]
        faces = self.faces[self.starts[i]:self.starts[i+1]] - s["firstVertex"]
        if faces.size and (faces.min() < 0 or faces.max() >= s["count"]):
            raise ValueError("Face references a different group")
        return faces

    def attributes(self, i):
        s = self.groups[i]["stream"]
        result = {}
        for name, field in s["layout"].items():
            dtype, dim = TYPES[field["type"]]
            itemsize = np.dtype(dtype).itemsize
            if not 0 <= field["offset"] <= s["stride"] - itemsize * dim:
                raise ValueError("Invalid attribute offset")
            a = np.ndarray((s["count"], dim), dtype=dtype, buffer=self.raw,
                           offset=s["offset"] + field["offset"], strides=(s["stride"], itemsize))
            if field["type"] == "RGBA8SNorm":
                a = np.maximum(a.astype(np.float32) / 127, -1)
            if name == "Normal":
                a = a[:, :3]
            result[name] = a
        return result

    def texture(self, image):
        name = image["file"]
        if len(name) != 68 or not name.endswith(".dds") or not all(c in "0123456789abcdef" for c in name[:-4]):
            raise ValueError("Expected content-addressed DDS")
        return self.folder.parents[1] / "textures" / name
