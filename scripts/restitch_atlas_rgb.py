"""Rebuild one RGB panorama from a GTAGeo 20 m atlas station ZIP.

The radial calibration was measured on the 1024 px, 90-degree, presented
RGB faces in batch 00006 and checked independently on batch 00008.
Usage: python scripts/restitch_atlas_rgb.py station.zip corrected.jpg
"""

import argparse
import json
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np


HEADINGS = "N S E W U D NE NW SE SW UN US UE UW DN DS DE DW".split()
SIDE = 1024
# Forward map from ideal x/z, y/z to the displayed RGB image plane.
K1 = 0.01034
K2 = 0.00214


def read_faces(archive):
    prefix = json.loads(archive.read("station.json"))["capture_prefix"]
    center = (SIDE - 1) / 2
    expected = [[SIDE / 2, 0, center], [0, SIDE / 2, center], [0, 0, 1]]
    faces = []
    for heading in HEADINGS:
        base = f"ground-view-pano/{prefix}_{heading}"
        camera = json.loads(archive.read(base + "_camera.json"))
        intrinsic = np.asarray(camera["K"])
        if camera["resolution"] != [SIDE, SIDE] or not np.allclose(intrinsic, expected):
            raise ValueError(f"{heading} does not match the calibrated RGB camera.")
        transform = np.asarray(camera["camera_to_world"], dtype=np.float32)
        jpeg = np.frombuffer(archive.read(base + "_rgb.jpg"), np.uint8)
        image = cv2.imdecode(jpeg, cv2.IMREAD_COLOR)
        if image is None or image.shape != (SIDE, SIDE, 3):
            raise ValueError(f"Invalid RGB image for {heading}.")
        faces.append((transform[:3, :3], image))
    return faces


def panorama(faces):
    height, width = 2 * SIDE, 4 * SIDE
    longitude = np.linspace(-np.pi, np.pi, width, dtype=np.float32)
    latitude = np.linspace(np.pi / 2, -np.pi / 2, height, dtype=np.float32)
    east = np.sin(longitude)
    north = np.cos(longitude)
    result = np.empty((height, width, 3), np.uint8)
    center = (SIDE - 1) / 2

    for start in range(0, height, 64):
        rows = slice(start, start + 64)
        pitch = latitude[rows, None]
        rays = np.stack(np.broadcast_arrays(np.cos(pitch) * east,
                                            np.cos(pitch) * north,
                                            np.sin(pitch)), axis=-1)
        total = np.zeros(rays.shape[:2], np.float32)
        colors = np.zeros_like(rays)
        for rotation, face in faces:
            x, y, z = (rays @ rotation).transpose(2, 0, 1)
            visible = (z > np.abs(x)) & (z > np.abs(y))
            if not visible.any():
                continue
            # Directions outside this face contribute zero weight.
            x = np.divide(x, z, out=np.zeros_like(x), where=visible)
            y = np.divide(y, z, out=np.zeros_like(y), where=visible)
            radius_sq = x * x + y * y
            scale = (SIDE / 2) * (1 + radius_sq * (K1 + K2 * radius_sq))
            dx, dy = x * scale, y * scale
            # Feather to zero at the actual face border, including across
            # the panorama's longitude wrap. Sample each source only once.
            weight = np.maximum(center - np.maximum(np.abs(dx), np.abs(dy)), 0) * visible
            pixels = cv2.remap(face, center + dx, center + dy, cv2.INTER_LINEAR)
            colors += pixels * weight[..., None]
            total += weight
        if np.any(total <= 0):
            raise ValueError("The recorded face rotations leave a gap in the panorama.")
        result[rows] = np.rint(colors / total[..., None]).clip(0, 255).astype(np.uint8)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("output", type=Path, help="Path for a new JPEG panorama.")
    args = parser.parse_args()
    if args.output.suffix.lower() not in (".jpg", ".jpeg"):
        parser.error("The output must be a .jpg or .jpeg file.")
    with ZipFile(args.archive) as archive:
        faces = read_faces(archive)
    ok, jpeg = cv2.imencode(".jpg", panorama(faces), [cv2.IMWRITE_JPEG_QUALITY, 100])
    if not ok:
        raise OSError("Could not encode the RGB panorama.")
    with args.output.open("xb") as output:
        output.write(jpeg)


if __name__ == "__main__":
    main()
