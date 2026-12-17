# SPDX-License-Identifier: GPL-3.0-or-later
"""Read DDS textures and transform source tangents for shading."""
from functools import lru_cache
import struct

import numpy as np
from PIL import Image
from scipy.spatial.transform import Rotation

from .streams import normalize


def tangents(attrs, stream, normals):
    """Transform tangents as directions, keeping UVs in top-left convention."""
    t = attrs["Tangent"].astype(float)
    direction = t[:, :3]
    pose = stream.get("pose")
    if pose and pose["kind"] == "rigid":
        direction = direction @ np.asarray(pose["matrix"]).reshape(4, 4)[:3, :3]
    rotated = Rotation.from_quat(stream["rotation"]).apply(direction * stream["scale"])
    rotated -= (rotated * normals).sum(axis=1, keepdims=True) * normals
    # Source W is relative to the opposite V convention.
    return np.column_stack((normalize(rotated), np.where(t[:, 3] < 0, 1., -1.)))


@lru_cache(maxsize=16)
def rgba(path):
    # Legacy DDS A8 stores alpha only. The source color for these swatches is black.
    with path.open("rb") as f:
        header = f.read(128)
        if (header[:4] == b"DDS " and len(header) == 128 and
                struct.unpack_from("<3I", header, 80) == (2, 0, 8)):
            h, w = struct.unpack_from("<2I", header, 12)
            if not 0 < w * h <= 16_777_216:
                raise ValueError("Invalid A8 texture dimensions")
            image = np.zeros((h, w, 4), np.uint8)
            image[:, :, 3] = np.frombuffer(f.read(w*h), np.uint8).reshape(h, w)
            return image
    with Image.open(path) as image:
        return np.asarray(image.convert("RGBA"))
