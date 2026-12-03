from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import os
os.environ.setdefault("OPENCV_IO_ENABLE_OPENEXR", "1")
import cv2
import numpy as np

from direct_rgb import encode_direct_rgb
from watchdog.events import FileMovedEvent


class DirectRgbTest(unittest.TestCase):
    def test_direct_frame_is_published_only_after_a_valid_readback(self):
        from generate_data import CONFIG, EventHandler
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handler = EventHandler(True, True, True)
            self.addCleanup(handler.finish)
            image = root / "station_NE_rgb.jpg"
            image.write_bytes(b"previous")
            with patch.dict(CONFIG['Paths'], DataGroundViewPano=str(root)), patch.dict(CONFIG['Generation'], Resolution=32):
                broken = root / ("station_NE.direct-" + uuid4().hex + ".rgbframe")
                broken.write_bytes(b"short")
                with self.assertLogs("generate_data", level="ERROR"):
                    handler.on_moved(FileMovedEvent(str(broken) + ".tmp", str(broken)))
                self.assertTrue(broken.exists())
                self.assertTrue(Path(str(broken) + ".failed").exists())
                self.assertFalse(Path(str(broken) + ".ok").exists())
                self.assertEqual(image.read_bytes(), b"previous")
                frame = root / ("station_NE.direct-" + uuid4().hex + ".rgbframe")
                frame.write_bytes(struct.pack("<III", 32, 32, 87) + bytes(32 * 32 * 4))
                handler.on_moved(FileMovedEvent(str(frame) + ".tmp", str(frame)))
                self.assertTrue(Path(str(frame) + ".ok").exists())
                self.assertFalse(frame.exists())
                self.assertEqual(cv2.imread(str(image)).shape, (32, 32, 3))

    def test_dxgi_formats_have_consistent_color_and_orientation(self):
        bgr = np.zeros((32, 32, 3), np.uint8)
        bgr[:16] = (8, 48, 224)
        bgr[16:] = (212, 70, 15)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for fmt in (28, 29, 87, 88, 91, 93):
                rgba = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGBA if fmt in (28, 29) else cv2.COLOR_BGR2BGRA)
                frame = root / "frame.rgbframe"
                frame.write_bytes(struct.pack("<III", 32, 32, fmt) + rgba.tobytes())
                dest = root / "result.jpg"
                encode_direct_rgb(frame, dest, 32)
                decoded = cv2.imread(str(dest))
                np.testing.assert_allclose(decoded[[4, 27]], bgr[[4, 27]], atol=2)
                ok, expected = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, 100,
                                            cv2.IMWRITE_JPEG_SAMPLING_FACTOR, cv2.IMWRITE_JPEG_SAMPLING_FACTOR_420])
                self.assertTrue(ok)
                self.assertEqual(dest.read_bytes(), expected.tobytes())

    def test_rejects_truncated_and_wrong_size_before_publish(self):
        with tempfile.TemporaryDirectory() as tmp:
            frame = Path(tmp) / "frame.rgbframe"
            dest = Path(tmp) / "rgb.jpg"
            for data in (b"bad", struct.pack("<III", 32, 32, 87), struct.pack("<III", 2, 2, 87),
                         struct.pack("<III", 32, 32, 10)):
                frame.write_bytes(data)
                with self.assertRaises(ValueError):
                    encode_direct_rgb(frame, dest, 32)
                self.assertFalse(dest.exists())
