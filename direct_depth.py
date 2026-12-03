"""Decode a single Present and its last four-render-target depth/stencil draw."""
import json
import os
import struct

os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
import cv2
import numpy as np

from direct_rgb import write_rgb


HEADER = struct.Struct('<7I18f')


def depth_projection(matrix, min_depth, max_depth):
    """Recover device_depth = offset + scale / camera_z from the row-vector D3D transform."""
    m = np.asarray(matrix, dtype=float).reshape(4, 4)
    z, w = m[:3, 2], m[:3, 3]
    if not np.isfinite(m).all() or np.dot(w, w) < 1e-10 or not 0 <= min_depth < max_depth <= 1:
        return None
    coefficient = np.dot(z, w) / np.dot(w, w)
    if not np.allclose(z, coefficient * w, rtol=1e-4, atol=1e-8):
        return None
    offset = min_depth + (max_depth - min_depth) * coefficient
    scale = (max_depth - min_depth) * (m[3, 2] - coefficient * m[3, 3])
    if scale <= 0 or offset > 1e-8:
        return None
    return {'device_depth_offset': float(offset), 'device_depth_scale': float(scale)}


def unpack_frame(frame, resolution):
    with frame.open('rb') as stream:
        raw = stream.read(HEADER.size)
        if len(raw) != HEADER.size:
            raise ValueError('Truncated direct depth header')
        magic, w, h, fmt, samples, draw, column_major, lo, hi, *matrix = HEADER.unpack(raw)
        if (magic != 0x31444447 or (w, h) != (resolution, resolution) or fmt not in (28, 29, 87, 88, 91, 93)
                or samples not in (1, 2, 4, 8, 16, 32) or not draw or column_major not in (0, 1)):
            raise ValueError('Unsupported direct depth frame')
        m = np.asarray(matrix).reshape(4, 4)
        proj = depth_projection(m.T if column_major else m, lo, hi)
        if proj is None:
            raise ValueError('Invalid GPU projection in direct depth frame')
        payload = stream.read(w * h * 12 + 1)
        if len(payload) != w * h * 12:
            raise ValueError('Incorrect direct depth payload size')
    rgb = memoryview(payload)[:w*h*4]
    packed = np.frombuffer(payload, dtype='<u4', offset=w*h*4).reshape(h, w, 2)
    depth, stencil = packed[..., 0].view('<f4'), packed[..., 1]
    if not np.isfinite(depth).all() or depth.min() < 0 or depth.max() > 1 or stencil.max() > 255:
        raise ValueError('Invalid depth or stencil samples')
    return rgb, fmt, depth, stencil.astype(np.uint8), dict(proj, source='rage_matrices.gWorldViewProj',
                                                           draw_ordinal=draw, samples=samples)


def encode_direct_depth(frame, gen, save_rgb, save_stencil):
    size = gen['Resolution']
    rgb, fmt, depth, stencil, projection = unpack_frame(frame, size)

    def output(suffix):
        return frame.with_name(frame.stem + suffix)

    if save_rgb:
        write_rgb(rgb, size, size, fmt, output(gen['WaitForFileRGB']))
    # These are perspective intermediates. Avoid spending capture time on ZIP compression.
    if not cv2.imwrite(str(output(gen['WaitForFileDepth'])), depth,
                       [cv2.IMWRITE_EXR_COMPRESSION, cv2.IMWRITE_EXR_COMPRESSION_NO]):
        raise OSError('Could not encode direct depth')
    if save_stencil and not cv2.imwrite(str(output(gen['WaitForFileStencil'])), stencil):
        raise OSError('Could not encode direct stencil')
    output('_projection.json').write_text(json.dumps(projection), encoding='utf-8')


def compare_reference(frame, reference, gen, save_rgb, save_stencil):
    def image(prefix, suffix):
        return cv2.imread(str(prefix.with_name(prefix.stem + suffix)), cv2.IMREAD_UNCHANGED)

    for suffix in [gen['WaitForFileDepth']] + ([gen['WaitForFileStencil']] if save_stencil else []):
        actual, expected = image(frame, suffix), image(reference, suffix)
        if expected is None or actual is None:
            raise ValueError(f'Missing paired output {suffix}')
        if expected.ndim == 3:
            expected = expected[..., 0]
        if suffix == gen['WaitForFileDepth']:
            if actual.dtype != np.float32 or expected.dtype != np.float32:
                raise ValueError('Paired depth must be float32')
            actual, expected = actual.view(np.uint32), expected.view(np.uint32)
        np.testing.assert_array_equal(actual, expected, err_msg=suffix)
    actual_proj, expected_proj = [json.loads(p.with_name(p.stem + '_projection.json').read_text())
                                  for p in (frame, reference)]
    for key in ('device_depth_offset', 'device_depth_scale'):
        np.testing.assert_allclose(actual_proj[key], expected_proj[key], rtol=1e-5, atol=1e-10, err_msg=key)
    if save_rgb:
        actual, expected = image(frame, gen['WaitForFileRGB']), image(reference, gen['WaitForFileRGB'])
        if actual is None or expected is None or actual.shape != expected.shape:
            raise ValueError('Paired RGB dimensions differ')
        delta = cv2.absdiff(actual, expected)
        if delta.mean() > 1 or np.percentile(delta, 99) > 4:
            raise ValueError('Paired RGB images exceed the calibrated JPEG tolerance')
