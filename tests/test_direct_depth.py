import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from uuid import uuid4

os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
import cv2
import numpy as np

from direct_depth import HEADER, compare_reference, encode_direct_depth, unpack_frame


class DirectDepthTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.frame = Path(self.temp.name) / 'station.direct-test.depthframe'
        self.gen = dict(Resolution=8, WaitForFileRGB='_rgb.jpg', WaitForFileDepth='_depth.exr',
                        WaitForFileStencil='_stencil.png')
        self.matrix = np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, -1e-5, 1],
                                [0, 0, .25, 0]], dtype='<f4')
        self.pixels = np.zeros((8, 8, 2), dtype='<u4')
        self.pixels[..., 0] = np.linspace(0, 1, 64, dtype='<f4').reshape(8, 8).view('<u4')
        self.pixels[..., 1] = np.arange(64).reshape(8, 8)

    def write(self, column_major=0, matrix=None):
        matrix = self.matrix if matrix is None else matrix
        storage = matrix.T if column_major else matrix
        header = HEADER.pack(0x31444447, 8, 8, 28, 4, 175, column_major, 0, 1, *storage.flat)
        self.frame.write_bytes(header + bytes(8 * 8 * 4) + self.pixels.tobytes())

    def test_matrix_layout_and_lossless_outputs(self):
        for major in (0, 1):
            self.write(major)
            encode_direct_depth(self.frame, self.gen, True, True)
            base = self.frame.with_suffix('')
            np.testing.assert_array_equal(cv2.imread(str(base) + '_depth.exr', -1).view('<u4'), self.pixels[..., 0])
            np.testing.assert_array_equal(cv2.imread(str(base) + '_stencil.png', -1), self.pixels[..., 1])
            proj = json.loads(Path(str(base) + '_projection.json').read_text())
            self.assertAlmostEqual(proj['device_depth_offset'], -1e-5)
            self.assertEqual(proj['device_depth_scale'], .25)

    def test_invalid_projection_and_truncation(self):
        self.write(matrix=np.zeros((4, 4)))
        with self.assertRaisesRegex(ValueError, 'projection'):
            unpack_frame(self.frame, 8)
        self.write()
        self.frame.write_bytes(self.frame.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, 'payload'):
            unpack_frame(self.frame, 8)

    def test_one_wrong_stencil_byte_rejects_reference(self):
        self.write()
        encode_direct_depth(self.frame, self.gen, True, True)
        ref = Path(str(self.frame) + '.reference')
        self.pixels[2, 3, 1] += 1
        self.write()
        ref.write_bytes(self.frame.read_bytes())
        encode_direct_depth(ref, self.gen, True, True)
        with self.assertRaises(AssertionError):
            compare_reference(self.frame, ref, self.gen, True, True)

    def test_watcher_requires_a_matching_pair_before_publication(self):
        from generate_data import CONFIG, EventHandler
        from watchdog.events import FileMovedEvent
        root = Path(self.temp.name)
        handler = EventHandler(True, True, True)
        self.addCleanup(handler.finish)
        self.frame = root / ('station_N.direct-' + uuid4().hex + '.depthframe')
        self.write()
        reference = Path(str(self.frame) + '.reference')
        reference.write_bytes(self.frame.read_bytes())
        settings = dict(self.gen, DirectDepthMode='compare', ExportOpenCVCameras=True)
        previous = root / 'station_N_depth.exr'
        previous.write_bytes(b'previous')
        self.enterContext(patch.dict(CONFIG['Generation'], settings))
        self.enterContext(patch.dict(CONFIG['Paths'], DataGroundViewPano=str(root)))
        def replay(path, rgb, depth, stencil):
            encode_direct_depth(Path(path), settings, rgb, stencil)
        self.enterContext(patch('generate_data.rdc_to_data', side_effect=replay))
        self.pixels[1, 1, 1] += 1
        self.write()
        event = FileMovedEvent(str(self.frame) + '.tmp', str(self.frame))
        with self.assertLogs('generate_data', level='ERROR'):
            handler.on_moved(event)
        self.assertEqual(previous.read_bytes(), b'previous')
        self.assertTrue(self.frame.exists() and reference.exists())
        self.assertTrue(Path(str(self.frame) + '.failed').exists())
        self.assertFalse(Path(str(self.frame) + '.ok').exists())
        # A new attempt has its own token and its own acknowledged, matching reference.
        self.frame = root / ('station_N.direct-' + uuid4().hex + '.depthframe')
        self.write()
        Path(str(self.frame) + '.reference').write_bytes(self.frame.read_bytes())
        handler.on_moved(FileMovedEvent(str(self.frame) + '.tmp', str(self.frame)))
        self.assertTrue(Path(str(self.frame) + '.ok').exists())
        np.testing.assert_array_equal(cv2.imread(str(previous), -1).view('<u4'), self.pixels[..., 0])
