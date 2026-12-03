"""Export panorama range and overhead axial depth in metres for a calibrated GTAGeo station."""
import argparse
import json
import os
from pathlib import Path

os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
import cv2
import numpy as np
from panorama_cache import stitch
import warnings
from utils import load_config


def depth_coefficients(camera_path, camera):
    prefix = camera_path.name.removesuffix('_camera.json')
    projection_path = camera_path.with_name(prefix + '_projection.json')
    if projection_path.is_file():
        projection = json.loads(projection_path.read_text(encoding='utf-8'))
        offset, scale = projection['device_depth_offset'], projection['device_depth_scale']
        if not np.isfinite([offset, scale]).all() or offset > 1e-8 or scale <= 0:
            raise ValueError(f'Invalid depth projection in {projection_path}.')
        return offset, scale
    near, far = camera['near_clip'], camera['far_clip']
    if not 0 < near < far:
        raise ValueError(f'Invalid clip distances for {prefix}.')
    warnings.warn(f'{prefix} has no captured GPU projection. Depth from script clip distances is approximate.',
                  stacklevel=2)
    return -near / (far - near), near * far / (far - near)



def metric_image(directory, stem, *, radial):
    camera_path = directory / (stem + '_camera.json')
    camera = json.loads(camera_path.read_text(encoding='utf-8-sig'))
    if not (directory / (stem + '_projection.json')).is_file():
        raise ValueError(f'Missing GPU projection for {stem}.')
    offset, scale = depth_coefficients(camera_path, camera)
    raw = cv2.imread(str(directory / (stem + '_depth.exr')), cv2.IMREAD_UNCHANGED)
    if raw is None or list(raw.shape[:2][::-1]) != camera['resolution'] or raw.dtype != np.float32:
        raise ValueError(f'Missing or invalid perspective depth for {stem}.')
    if raw.ndim == 3:
        raw = raw[..., 0]
    valid = np.isfinite(raw) & (raw > 0) & (raw <= 1)
    metres = np.zeros(raw.shape, dtype=np.float32)
    np.divide(scale, raw - offset, out=metres, where=valid)
    if radial:
        K = np.asarray(camera['K'])
        y, x = np.ogrid[:raw.shape[0], :raw.shape[1]]
        metres *= np.sqrt(1 + ((x - K[0, 2]) / K[0, 0]) ** 2 + ((y - K[1, 2]) / K[1, 1]) ** 2)
    return metres


def write_metric_image(path, values):
    stage = path.with_suffix('.tmp.exr')
    if not cv2.imwrite(str(stage), values):
        raise OSError(f'Failed to write {stage}.')
    stage.replace(path)


def export_station(config, station):
    ground = Path(config['Paths']['DataGroundViewPano'])
    aerial = Path(config['Paths']['DataAerialView'])
    faces = [metric_image(ground, station + h, radial=True) for h in config['Panorama']['PanoramaHeadings'][:6]]
    pano = stitch(faces)
    nadir = metric_image(aerial, station, radial=False)
    write_metric_image(ground / (station + '_range_m.exr'), pano)
    write_metric_image(aerial / (station + '_z_m.exr'), nadir)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('station', help='Station filename prefix, e.g. urban_0000000')
    export_station(load_config(), parser.parse_args().station)
