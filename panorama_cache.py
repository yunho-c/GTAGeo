"""Cache the toolkit's camera geometry for repeated fixed-size road panoramas on O16W."""
import os
import tempfile
from importlib.metadata import version
from pathlib import Path

import numpy as np
import panorama_projection_toolkit as ppt
from scipy.ndimage import distance_transform_edt
from panorama_projection_toolkit.utils import (angles_to_R, get_orientations, restore_dtype,
                                              rotate_vectors, sample, vectors_from_grid)


def load_panorama_face(path):
    face = ppt.load_image(str(path))
    # RenderDoc repeats the extracted depth in RGB. Stitch its scalar samples directly.
    if path.name.endswith('_depth.exr') and face.ndim == 3:
        return np.ascontiguousarray(face[..., 0])
    return face


def build(directory, size, count):
    height, width = 2*size, 4*size
    total = np.zeros((height, width), np.float32) if count == 18 else None
    for i, angles in enumerate(get_orientations(count)):
        rotation = angles_to_R(angles)
        mask = np.zeros((height, width), bool)
        rows, cols = [], []
        for start in range(0, height, 64):
            band = slice(start, min(start+64, height))
            y, x = np.ogrid[band, :width]
            rays = vectors_from_grid(y, x, height, width)
            a, b, c = rotate_vectors(rotation, *np.broadcast_arrays(*rays))
            visible = (b > 0) & (np.abs(b) >= np.abs(a)-1e-6) & (np.abs(b) >= np.abs(c)-1e-6)
            mask[band] = visible
            rows.append(np.clip((c[visible]/b[visible]+1)*0.5*(size-1), 0, size-1))
            cols.append(np.clip((a[visible]/b[visible]+1)*0.5*(size-1), 0, size-1))
        dest = np.flatnonzero(mask).astype(np.int32)
        np.save(directory/f"{i}-dest.npy", dest)
        u, v = np.concatenate(rows), np.concatenate(cols)
        if count == 6:
            np.save(directory/f"{i}-src.npy", u.astype(np.int32)*size+v.astype(np.int32))
        else:
            np.save(directory/f"{i}-u.npy", u)
            np.save(directory/f"{i}-v.npy", v)
            distance = distance_transform_edt(mask)[mask]
            weights = distance / distance.max()
            np.save(directory/f"{i}-weight.npy", weights)
            total.ravel()[dest] += weights
    if total is not None:
        np.save(directory/"normalizer.npy", np.where(total <= 0, 1.0, total))


def geometry(size, count):
    base = Path(os.environ["LOCALAPPDATA"])/"GTAGeo/panorama-cache"
    base.mkdir(parents=True, exist_ok=True)
    cache = base / f"ppt-{version('panorama-projection-toolkit')}-{size}-{count}-v1"
    if not cache.is_dir():
        with tempfile.TemporaryDirectory(dir=base) as tmp:
            stage = Path(tmp)/"map"
            stage.mkdir()
            build(stage, size, count)
            try:
                stage.rename(cache)
            except OSError:
                if not cache.is_dir():
                    raise
    return cache


def stitch(faces):
    count, size = len(faces), faces[0].shape[0]
    if count not in (6, 18) or any(f.shape != faces[0].shape for f in faces) or faces[0].shape[1] != size:
        raise ValueError("Expected six or eighteen matching square faces")
    cache = geometry(size, count)
    shape = (2*size, 4*size, *faces[0].shape[2:])
    pano = np.zeros(shape, dtype=np.float32)
    flat = pano.reshape(-1, *shape[2:])
    for i, face in enumerate(faces):
        def load(key):
            return np.load(cache/f"{i}-{key}.npy", mmap_mode="r")
        dest = load("dest")
        if count == 6:
            flat[dest] += face.reshape(-1, *shape[2:])[load("src")]
            continue
        face = face.astype(np.float32)
        u, v, weight = load("u"), load("v"), load("weight")
        for start in range(0, len(dest), 100_000):
            band = slice(start, start+100_000)
            pixels = sample(face, u[band], v[band], mode="bilinear").astype(np.float32)
            flat[dest[band]] += pixels * weight[band, None]
    if count == 18:
        pano /= np.load(cache/"normalizer.npy", mmap_mode="r")[..., None]
    return restore_dtype(pano, faces[0].dtype)
