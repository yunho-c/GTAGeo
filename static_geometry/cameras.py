# SPDX-License-Identifier: GPL-3.0-or-later
"""Rays and calibrated radial ranges for GTAGeo camera records."""
import hashlib
import json
from pathlib import Path

import numpy as np
from panorama_projection_toolkit.utils import angles_to_R, get_orientations, rotate_vectors, vectors_from_grid

from scripts import atlas_media


def checked_range_path(capture, record):
    _, name = atlas_media.media_names(record)
    path = capture / name
    if hashlib.sha256(path.read_bytes()).hexdigest() != record["sha256"][name]:
        raise ValueError(f"Range checksum mismatch at {path}")
    return path


def read_range(capture, record):
    checked_range_path(capture, record)
    return atlas_media.read_range(capture, record)


def sample_rays(record, shape, stride, *, sample_offset=None, start=0, stop=None):
    """Reproduce the six-face depth stitch's integer source samples, excluding overlapping seams."""
    h, w = shape
    rows, cols = np.ogrid[start:(stop or h):stride, :w:stride]
    grid = np.broadcast_arrays(*vectors_from_grid(rows, cols, h, w))
    hits = np.zeros(grid[0].shape, np.uint8)
    directions = np.zeros((*hits.shape, 3), np.float32)
    origins = np.zeros_like(directions)
    if sample_offset is not None:
        correction = np.ones(hits.shape, np.float32)
    for i, angles in enumerate(get_orientations(6)):
        view = record["views"][i]
        camera = view["camera"]
        side, height = camera["resolution"]
        if view["heading"] != "_" + "NSEWUD"[i] or side != height or shape != (2 * side, 4 * side):
            raise ValueError("Unexpected cubemap layout")
        a, b, c = rotate_vectors(angles_to_R(angles), *grid)
        mask = (b > 0) & (b >= abs(a) - 1e-6) & (b >= abs(c) - 1e-6)
        hits[mask] += 1
        def pixel(axis):
            return np.clip((axis[mask] / b[mask] + 1) * 0.5 * (side - 1), 0, side - 1).astype(np.int32)

        pixels = np.stack((pixel(a), pixel(c), np.ones(mask.sum())), axis=1)
        pose = np.asarray(camera["camera_to_world"])
        if (pose.shape != (4, 4) or not np.isfinite(pose).all()
                or np.linalg.norm(pose[:3, 3] - record["ground_center"]) > .02):
            raise ValueError("The six depth cameras must share the recorded centre")
        intrinsic = np.asarray(camera["K"])
        if intrinsic.shape != (3, 3) or not np.isfinite(intrinsic).all():
            raise ValueError("Invalid atlas intrinsics")
        basis = pose[:3, :3] @ np.linalg.inv(intrinsic)
        rays = pixels @ basis.T
        if sample_offset is not None:
            # The atlas converted axial depth to range using the pixel centre.
            # Restore axial depth and evaluate the same sample on its subpixel ray.
            center_length = np.linalg.norm(rays, axis=1)
            rays += basis[:, :2] @ sample_offset
            correction[mask] = np.linalg.norm(rays, axis=1) / center_length
        directions[mask] = rays / np.linalg.norm(rays, axis=1, keepdims=True)
        origins[mask] = pose[:3, 3] - record["ground_center"]
    if sample_offset is not None:
        return origins, directions, hits == 1, correction
    return origins, directions, hits == 1


def capture_samples(scene, stride, sample_zero=False):
    capture = Path(scene["capture"])
    record = json.loads((capture / "capture.json").read_text(encoding="utf-8-sig"))
    if not np.allclose(record["ground_center"], scene["center"], atol=.0005, rtol=0):
        raise ValueError("Mesh and range capture have different centres")
    depth = read_range(capture, record)
    if sample_zero:
        counts = [p.get("samples") for p in record.get("depth_projections", [])]
        if counts != [4] * 6:
            raise ValueError("Calibrated only for these 4x sample-zero captures")
        origins, directions, valid, scale = sample_rays(
            record, depth.shape, stride, sample_offset=(-2/16, -6/16))
    else:
        origins, directions, valid = sample_rays(record, depth.shape, stride)
    reference = depth[::stride, ::stride]
    valid &= (reference > 0) & (reference <= scene["radius"])
    origins, directions, reference = origins[valid], directions[valid], reference[valid]
    if sample_zero:
        reference = reference * scale[valid]
    return record, origins, directions, reference


def perspective(camera):
    """GTAGeo logs pixel-edge intrinsics and GTA pitch, roll, yaw in degrees."""
    from scipy.spatial.transform import Rotation

    k = np.asarray(camera["K"], float).reshape(3, 3)
    rotation = np.asarray(camera["rotation"], float)
    if (rotation.shape != (3,) or not np.isfinite(rotation).all() or not np.isfinite(k).all()
            or min(k[0, 0], k[1, 1]) <= 0 or not np.array_equal(k[2], [0., 0., 1.])):
        raise ValueError("Invalid metadata camera")
    size = 2 * k[:2, 2]
    if (size <= 0).any() or not np.array_equal(size, np.round(size)):
        raise ValueError("Expected centred GTAGeo image intrinsics")
    # GTAGeo's logged Rt can disagree with the in-game orientation for mixed pitch and yaw.
    pitch, roll, yaw = rotation
    axes = Rotation.from_euler("ZXY", [yaw, pitch, roll], degrees=True).as_matrix()
    # Columns of the camera-to-world rotation are right, down and forward.
    return tuple(map(int, size[::-1])), (axes[:, [0, 2, 1]] * [1, -1, 1]) @ np.linalg.inv(k)


def atlas_pixel(camera):
    """Angular footprint of a source cubemap pixel, independent of panorama subsampling."""
    focal = np.array([[v["camera"]["K"][i][i] for i in (0, 1)] for v in camera["views"][:6]])
    if focal.shape != (6, 2) or not np.allclose(focal, focal[0, 0]) or not focal[0, 0] > 0:
        raise ValueError("Expected six equal, square depth cameras")
    return float(1. / focal[0, 0])


# Existing fence audits import this name.
fence_pixel = atlas_pixel


def project(surface, camera, stride, *, filter_fences=False):
    """Trace all pixels, including those without a captured return, in bounded row strips."""
    if stride < 1:
        raise ValueError("Stride must be positive")
    atlas = "views" in camera
    if atlas:
        if len(camera["views"]) != 6 or camera["samples"] not in ([4]*6, [1]*6, [None]*6, []):
            raise ValueError("Expected six atlas faces with a supported, consistent depth sample count")
        side = camera["views"][0]["camera"]["resolution"][0]
        h, w = 2 * side, 4 * side
        offset = (-2/16, -6/16) if camera["samples"] == [4]*6 else (0., 0.)
        pixel = atlas_pixel(camera)
    else:
        (h, w), basis = perspective(camera)
        # Equivalent square pixel for the isotropic texture footprint.
        pixel = np.sqrt(np.linalg.norm(np.cross(basis[:, 0], basis[:, 1])))
    shape = (len(range(0, h, stride)), len(range(0, w, stride)))
    result = dict(range_m=np.zeros(shape, np.float32), group_id=np.full(shape, -1, np.int32),
                  valid_ray=np.zeros(shape, bool), through_mask=np.zeros(shape, bool),
                  near_instance=np.zeros(shape, bool))
    if atlas:
        result["capture_scale"] = np.ones(shape, np.float32)
    limit = 0
    # A larger stride samples fewer rays without enlarging the camera pixels.
    options = dict(tree_footprint=pixel, fence_footprint=pixel if filter_fences and atlas else 0.)
    rows = max(1, 262144 // shape[1])
    for y in range(0, shape[0], rows):
        start, stop = y*stride, min(h, (y+rows)*stride)
        if atlas:
            origins, rays, valid, scale = sample_rays(camera, (h, w), stride, sample_offset=offset,
                                                      start=start, stop=stop)
            result["capture_scale"][y:y+rows] = scale
        else:
            j, i = np.mgrid[start:stop:stride, :w:stride]
            pixels = np.stack((i+.5, j+.5, np.ones_like(i)), axis=-1)
            rays = pixels @ basis.T
            rays = (rays / np.linalg.norm(rays, axis=2, keepdims=True)).astype(np.float32)
            origins = np.zeros_like(rays)
            valid = np.ones(i.shape, bool)
        if not np.isfinite(rays[valid]).all():
            raise ValueError("Nonfinite camera rays")
        result["valid_ray"][y:y+rows] = valid
        if valid.any():
            o, r = origins[valid], rays[valid]
            crossed = np.zeros(len(r), bool)
            d, group, overflow = surface.reference_hits(o, r, through_mask=crossed, **options)
            limit += overflow
            result["range_m"][y:y+rows][valid] = d
            result["group_id"][y:y+rows][valid] = group
            result["through_mask"][y:y+rows][valid] = crossed
            if len(surface.instances.anchors):
                hit = group >= 0
                near = np.zeros(len(r), bool)
                near[hit] = surface.instances.contains(o[hit] + r[hit] * d[hit, None])
                result["near_instance"][y:y+rows][valid] = near
    return result, limit


def agreement(path, record, projection, stride, radius):
    """Use the original validity set. Correct the length of each captured sample only once."""
    from .raycast import score

    raw = read_range(path, record)[::stride, ::stride]
    if raw.shape != projection["range_m"].shape:
        raise ValueError("Capture and static range shapes differ")
    valid = projection["valid_ray"] & (raw > 0) & (raw <= radius)
    return score(projection["range_m"][valid], raw[valid] * projection["capture_scale"][valid], radius)
