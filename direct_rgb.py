from pathlib import Path
import struct

import cv2
import numpy as np


def encode_direct_rgb(frame: Path, destination: Path, resolution: int):
    """Match RenderDoc's quality-100 JPEG and 4:2:0 chroma sampling."""
    with frame.open('rb') as stream:
        header = stream.read(12)
        if len(header) != 12:
            raise ValueError(f'Truncated direct RGB header in {frame}')
        width, height, fmt = struct.unpack('<III', header)
        if (width, height) != (resolution, resolution) or fmt not in (28, 29, 87, 88, 91, 93):
            raise ValueError(f'Unexpected direct RGB surface {width}x{height}, format {fmt}')
        data = stream.read(width * height * 4 + 1)
    if len(data) != width * height * 4:
        raise ValueError(f'Incorrect direct RGB byte count in {frame}')
    write_rgb(data, width, height, fmt, destination)


def write_rgb(data, width, height, fmt, destination):
    image = np.frombuffer(data, dtype=np.uint8).reshape(height, width, 4)
    conversion = cv2.COLOR_RGBA2BGR if fmt in (28, 29) else cv2.COLOR_BGRA2BGR
    bgr = cv2.cvtColor(image, conversion)
    if not cv2.imwrite(str(destination), bgr, [cv2.IMWRITE_JPEG_QUALITY, 100,
                        cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420]):
        raise OSError(f'Could not encode {destination}')
