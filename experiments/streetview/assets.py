# SPDX-License-Identifier: GPL-3.0-or-later
"""Build lazy, file://-compatible previews without modifying the reference files."""
from base64 import b64encode
import gzip
from io import BytesIO
import json
import struct

from PIL import Image

from static_geometry.reference import check_file
from .relief import displacements, inspection_mesh, maps, usable_groups


def preview_glb(path, limit=768):
    """Repack GTAGeo's single-buffer GLB, retaining the original vertex and index streams."""
    source = path.read_bytes()
    magic, version, length, size, kind = struct.unpack_from("<4sIII4s", source)
    start = 20 + size
    data_size, data_type = struct.unpack_from("<I4s", source, start)
    binary = memoryview(source)[start+8:]
    if ((magic, version, length, kind) != (b"glTF", 2, len(source), b"JSON")
            or data_type != b"BIN\0" or len(binary) != data_size):
        raise ValueError(f"Invalid GLB at {path}")
    doc = json.loads(source[20:start])
    if len(doc["buffers"]) != 1 or any("uri" in entry for entry in doc["buffers"] + doc["images"]):
        raise ValueError("Expected a self-contained GTAGeo export")
    images = {img["bufferView"]: img for img in doc["images"]}
    result = bytearray()
    for index, view in enumerate(doc["bufferViews"]):
        offset = view.get("byteOffset", 0)
        value = binary[offset:offset+view["byteLength"]]
        if index in images:
            with Image.open(BytesIO(value)) as image:
                image.thumbnail((limit, limit), Image.Resampling.LANCZOS)
                preview = BytesIO()
                if "A" in image.getbands() or "transparency" in image.info:
                    image.save(preview, "PNG")
                else:
                    image.convert("RGB").save(preview, "JPEG", quality=90, subsampling=0)
                    images[index]["mimeType"] = "image/jpeg"
                value = preview.getvalue()
        view.update(byteOffset=len(result), byteLength=len(value))
        result.extend(value)
        result.extend(bytes(-len(result) % 4))
    doc["buffers"][0]["byteLength"] = len(result)
    header = json.dumps(doc, separators=(",", ":")).encode()
    header += b" " * (-len(header) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28+len(header)+len(result), len(header), b"JSON")
            + header + struct.pack("<I4s", len(result), b"BIN\0") + result)


def payload(path, content):
    # Classic scripts can read adjacent local files without a server. Keep each payload
    # on its own script element so an old load can't overwrite a newly selected scene.
    data = b64encode(gzip.compress(content, compresslevel=1, mtime=0))
    temp = path.with_suffix(".tmp")
    temp.write_bytes(b'document.currentScript.payload="' + data + b'"\n')
    temp.replace(path)


def prepare(folder, destination, receipt, refresh=False):
    destination.mkdir(parents=True, exist_ok=True)
    for kind, name in [("mesh", "high.ply"), ("textured", "high.glb")]:
        source = folder / name
        check_file(source, receipt["files"][name])
        target = destination / f"{kind}.js"
        if refresh or not target.is_file():
            payload(target, source.read_bytes() if kind == "mesh" else preview_glb(source))


def prepare_inspection(folder, destination, receipt, refresh=False):
    groups, vertices, faces, ids = inspection_mesh(folder, receipt)
    usable = list(usable_groups(groups, ids, vertices, faces))
    normals = destination / "normals.js"
    if refresh or not normals.exists():
        payload(normals, vertices[:, 3:6].astype("<f4").tobytes())
    if usable:
        heights = maps(folder, receipt, vertices, faces, usable)
        if refresh or not (destination / "height.js").exists():
            payload(destination / "height.js", heights)
        if refresh or not (destination / "displacement.js").exists():
            payload(destination / "displacement.js", displacements(folder, vertices, faces, usable))
    return len(usable)
