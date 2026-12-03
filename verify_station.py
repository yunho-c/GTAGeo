"""Read back the Steam pilot's output files and per-view camera metadata."""
import argparse
import csv
import json
import os
from pathlib import Path

os.environ['OPENCV_IO_ENABLE_OPENEXR'] = '1'
import cv2
import numpy as np

from utils import load_config
from export_metric_depth import depth_coefficients


def read_image(path, shape):
    pixels = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    if pixels is None or pixels.shape[:2] != shape:
        raise ValueError(f'{path}: expected {shape}, got {getattr(pixels, "shape", None)}')
    return pixels


def read_scalar(path, shape):
    pixels = read_image(path, shape)
    if pixels.ndim == 3:
        # RenderDoc repeats the selected channel in RGB and adds an opaque alpha.
        np.testing.assert_array_equal(pixels[..., 0], pixels[..., 1])
        np.testing.assert_array_equal(pixels[..., 0], pixels[..., 2])
        return pixels[..., 0]
    return pixels


def camera(path, size):
    obj = json.loads(path.read_text(encoding='utf-8-sig'))
    assert obj['resolution'] == [size, size], (path, obj['resolution'])
    pose, K = np.array(obj['camera_to_world']), np.array(obj['K'])
    assert pose.shape == (4, 4) and K.shape == (3, 3)
    np.testing.assert_allclose(pose[3], [0, 0, 0, 1], atol=1e-5)
    rot = pose[:3, :3]
    np.testing.assert_allclose(rot.T @ rot, np.eye(3), atol=1e-4)
    np.testing.assert_allclose(np.linalg.det(rot), 1, atol=1e-4)
    np.testing.assert_allclose(K[:2, 2], (size - 1) / 2, atol=1e-4)
    np.testing.assert_allclose(K[[0, 1], [0, 1]], size / 2, atol=1e-3)
    assert 0 < obj['near_clip'] < obj['far_clip'] and obj['depth_encoding'] == 'hardware_depth'
    return pose


def compare_projected_depth(ground, aerial, name, headings, size, *, script_clip_baseline=False):
    """Compare common scene points under the reversed-Z pinhole model."""
    def read_view(directory, stem):
        meta = json.loads((directory / (stem + '_camera.json')).read_text(encoding='utf-8-sig'))
        raw = read_scalar(directory / (stem + '_depth.exr'), (size, size))
        camera_path = directory / (stem + '_camera.json')
        assert (directory / (stem + '_projection.json')).is_file(), 'Missing captured GPU projection'
        if script_clip_baseline:
            n, f = meta['near_clip'], meta['far_clip']
            offset, scale = -n / (f - n), n * f / (f - n)
        else:
            offset, scale = depth_coefficients(camera_path, meta)
        z = scale / (raw.astype(np.float64) - offset)
        return np.array(meta['K']), np.array(meta['camera_to_world']), raw, z

    Ka, Ta, aerial_raw, aerial_z = read_view(aerial, name)
    world_to_aerial = np.linalg.inv(Ta)
    errors = []
    for heading in headings:
        K, T, raw, z = read_view(ground, name + heading)
        v, u = np.mgrid[0:size:8, 0:size:8]
        depths = z[v, u]
        valid = (raw[v, u] > 0) & (depths < 200)
        uv1 = np.stack([u[valid], v[valid], np.ones(valid.sum())])
        xyz = np.linalg.solve(K, uv1) * depths[valid]
        target = (world_to_aerial @ T) @ np.vstack([xyz, np.ones(xyz.shape[1])])
        target = target[:3, target[2] > 0]
        uv = (Ka @ target)[:2] / target[2]
        ix, iy = np.rint(uv).astype(int)
        inside = (ix >= 0) & (ix < size) & (iy >= 0) & (iy < size)
        ix, iy = ix[inside], iy[inside]
        covered = aerial_raw[iy, ix] > 0
        errors.append((target[2, inside] - aerial_z[iy, ix])[covered])
    delta = np.concatenate(errors)
    if not delta.size:
        raise ValueError('No ground depth samples project into the aerial depth image.')
    return {'projection': 'script clip distances' if script_clip_baseline else 'per-frame GPU world-view-projection matrix',
            'ground_pixel_stride': 8,
            'samples_in_aerial': int(delta.size), 'fraction_within_1m': float(np.mean(np.abs(delta) <= 1)),
            'median_abs_error_m': float(np.median(np.abs(delta))),
            'fraction_behind_aerial_surface_by_more_than_1m': float(np.mean(delta > 1))}


def verify(station_index=None, config=None):
    if not __debug__:
        raise RuntimeError('Station verification requires Python assertions (run without -O).')
    cfg = config if config is not None else load_config()
    paths, headings = cfg['Paths'], cfg['Panorama']['PanoramaHeadings']
    data, ground, aerial = (Path(paths[k]) for k in ('Data', 'DataGroundViewPano', 'DataAerialView'))
    with (data / 'render_targets.csv').open(encoding='utf-8-sig', newline='') as f:
        targets = list(csv.DictReader(f, delimiter=';'))
    if station_index is None:
        if len(targets) != 1:
            raise ValueError('Select a zero-based target row with --station for a multi-station batch.')
        station_index = 0
    if not 0 <= station_index < len(targets):
        raise ValueError(f'Station index {station_index} is outside the {len(targets)} target rows.')
    target = targets[station_index]
    assert target['rendered'].lower() == 'true', 'Native capture has not finished this station.'
    prefix = f"{target['setting'].lower()}_{station_index:07d}"
    size = cfg['Generation']['Resolution']
    views = [(ground, h) for h in headings] + [(aerial, '')]
    metadata = {row['file'].replace(chr(92), '/') for row in csv.DictReader(
        (data / 'metadata.csv').read_text(encoding='utf-8-sig').splitlines(), delimiter=';')}
    cameras, ranges = {}, {}
    for directory, h in views:
        name = prefix + h
        assert f'{directory.name}/{name}' in metadata, name
        cameras[h] = camera(directory / (name + '_camera.json'), size)
        color = read_image(directory / (name + '_rgb.jpg'), (size, size))
        assert color.dtype == np.uint8 and color.shape[2] == 3
        if h in headings[:6] or not h:
            depth = read_scalar(directory / (name + '_depth.exr'), (size, size))
            stencil = read_scalar(directory / (name + '_stencil.png'), (size, size))
            assert depth.dtype == np.float32 and np.isfinite(depth).all()
            assert stencil.dtype == np.uint8
            ranges[h or 'aerial'] = [float(depth.min()), float(depth.max())]
    for h in headings:
        np.testing.assert_allclose(cameras[h][:3, 3], cameras[headings[0]][:3, 3], atol=.02)
    c = cameras[headings[0]][:3, 3]
    pano_shape = (2 * size, 4 * size)
    pano = read_image(ground / (prefix + '_rgb.jpg'), pano_shape)
    assert pano.dtype == np.uint8 and pano.std() > 1
    pano_depth = read_scalar(ground / (prefix + '_depth.exr'), pano_shape)
    assert pano_depth.dtype == np.float32 and np.isfinite(pano_depth).all() and np.ptp(pano_depth) > 0
    assert read_scalar(ground / (prefix + '_stencil.png'), pano_shape).dtype == np.uint8
    return {'station': prefix, 'perspective_views': len(views), 'camera_centers_ground_aerial': [c.tolist(), cameras[''][:3, 3].tolist()],
            'target_xy': [float(target['x']), float(target['y'])], 'panorama_wh': list(pano.shape[:2][::-1]),
            'panorama_rgb_std': float(pano.std()), 'raw_depth_min_max': ranges,
            'ground_to_aerial_depth': compare_projected_depth(ground, aerial, prefix, headings[:6], size),
            'script_clip_baseline': compare_projected_depth(ground, aerial, prefix, headings[:6], size, script_clip_baseline=True)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--station', type=int, help='Zero-based row in the configured render_targets.csv.')
    print(json.dumps(verify(parser.parse_args().station), indent=2))
