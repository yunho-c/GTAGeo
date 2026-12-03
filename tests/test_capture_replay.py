"""Replay the controlled D3D11 fixture through the Windows capture watcher."""

import shutil
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

import numpy as np
import panorama_projection_toolkit as ppt
from watchdog.observers import Observer
from watchdog.events import FileMovedEvent

from generate_data import CAPTURE_EVENT_TIMEOUT_S, CONFIG, EventHandler


class CapturePipelineTest(unittest.TestCase):
    def test_watcher_extracts_and_stitches_a_station(self):
        self.check_station(overlap=False)

    def test_overlap_acknowledges_completed_views_and_stitches(self):
        self.check_station(overlap=True)

    def test_overlap_failure_keeps_raw_and_rejects_stale_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame = root / ('station.replay-' + uuid4().hex + '.rdc')
            frame.write_bytes(b'raw')
            (root / 'station_rgb.jpg').write_bytes(b'old')
            handler = EventHandler(True, False, False)
            self.addCleanup(handler.finish)
            with patch.dict(CONFIG['Paths'], Logs=str(root)), patch('generate_data.rdc_to_data'), \
                    self.assertLogs('generate_data', level='ERROR'):
                handler.on_moved(FileMovedEvent(str(frame.with_suffix('.tmp')), str(frame)))
            self.assertEqual(frame.read_bytes(), b'raw')
            self.assertEqual((root / 'station_rgb.jpg').read_bytes(), b'old')
            self.assertTrue(frame.with_suffix('.rdc.failed').is_file())
            self.assertFalse(frame.with_suffix('.rdc.ok').exists())
            self.assertFalse(frame.with_suffix('.rdc.extracted').exists())

    def test_interrupted_replay_can_be_retried_from_retained_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            view = root / 'station_rgb.jpg'
            frame = root / ('station.replay-' + uuid4().hex + '.rdc')
            staged = frame.with_name(frame.stem + '_rgb.jpg')
            frame.write_bytes(b'raw')
            event = FileMovedEvent(str(frame.with_suffix('.tmp')), str(frame))
            handler = EventHandler(True, False, False)
            self.addCleanup(handler.finish)
            self.enterContext(patch.dict(CONFIG['Paths'], Logs=str(root)))

            def interrupted(*args, **kwargs):
                staged.write_bytes(b'partial')
                raise KeyboardInterrupt

            with patch('generate_data.rdc_to_data', side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
                handler.on_moved(event)
            self.assertTrue(frame.exists())
            self.assertFalse(view.exists())
            self.assertFalse(frame.with_suffix('.rdc.ok').exists())
            with patch('generate_data.rdc_to_data', side_effect=lambda *a, **k: staged.write_bytes(b'complete')):
                handler.on_moved(event)
            self.assertEqual(view.read_bytes(), b'complete')
            self.assertTrue(frame.with_suffix('.rdc.ok').is_file())
            self.assertFalse(frame.exists())

    def test_failed_stitch_withholds_ack_and_retains_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            frame = root / ('station_DW.replay-' + uuid4().hex + '.rdc')
            frame.write_bytes(b'raw')
            frame.with_name(frame.stem + '_rgb.jpg').write_bytes(b'face')
            handler = EventHandler(True, False, False)
            with patch.dict(CONFIG['Paths'], DataGroundViewPano=str(root)), \
                    patch('generate_data.process_cubemaps', return_value=None), self.assertLogs(level='ERROR'):
                handler.publish_replay(frame, 'station_DW', False, False)
                handler.finish()
            self.assertTrue(frame.is_file())
            self.assertTrue(frame.with_suffix('.rdc.failed').is_file())
            self.assertFalse(frame.with_suffix('.rdc.ok').exists())
            self.assertFalse(frame.with_suffix('.rdc.extracted').exists())

    def check_station(self, overlap):
        # A 64x64 full-screen triangle writes RGB (204,102,51), depth .375,
        # and stencil 7. Its resolve annotation exercises GTAGeo's draw selection.
        source = Path(__file__).parent / 'fixtures' / 'controlled.rdc'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            # The directory and station ID deliberately contain heading tokens.
            ground = root / 'area_DW'
            aerial = root / 'aerial'
            ground.mkdir()
            aerial.mkdir()
            self.enterContext(patch.dict(CONFIG['Paths'], Logs=str(root), DataGroundViewPano=str(ground)))
            # This triangle has no GTA projection shader.
            self.enterContext(patch.dict(CONFIG['Generation'], ExportOpenCVCameras=False))
            from process_rdc import CONFIG as replay_config
            self.enterContext(patch.dict(replay_config['Generation'], ExportOpenCVCameras=False))
            observer = Observer(timeout=CAPTURE_EVENT_TIMEOUT_S)
            handler = EventHandler(True, True, True)
            stitching, release = Event(), Event()
            from generate_data import process_cubemaps

            def slow_rgb_stitch(path, count):
                if count == 18:
                    stitching.set()
                    if not release.wait(60):
                        raise TimeoutError('Test did not release the stitch worker')
                return process_cubemaps(path, count)

            self.enterContext(patch('generate_data.process_cubemaps', slow_rgb_stitch))
            observer.schedule(handler, root, recursive=True)
            observer.start()
            try:
                prefix = 'downtown_DW_station'
                captures = [ground / (prefix + h + '.rdc') for h in CONFIG['Panorama']['PanoramaHeadings']]
                captures.append(aerial / (prefix + '.rdc'))
                if overlap:
                    captures = [p.with_name(p.stem + '.replay-' + uuid4().hex + '.rdc') for p in captures]
                for path in captures:
                    if path.parent == aerial:
                        self.assertTrue(stitching.wait(90), 'Ground panorama did not start stitching')
                    staging = path.with_suffix('.tmp')
                    shutil.copyfile(source, staging)
                    staging.rename(path)
                deadline = time.monotonic() + 30
                while captures[-1].exists() and time.monotonic() < deadline:
                    time.sleep(0.1)
                self.assertFalse(captures[-1].exists(), 'Panorama stitching blocked aerial extraction')
                if overlap:
                    self.assertTrue(captures[-1].with_suffix('.rdc.ok').is_file())
                    self.assertTrue(captures[-2].is_file())
                    self.assertTrue(captures[-2].with_suffix('.rdc.extracted').is_file())
                    self.assertFalse(captures[-2].with_suffix('.rdc.ok').exists())
                release.set()
                expected = {'_rgb.jpg': 18, '_depth.exr': 6, '_stencil.png': 6}
                deadline = time.monotonic() + 120
                while any(p.exists() for p in captures) or not all((ground / (prefix + s)).is_file() for s in expected):
                    if time.monotonic() >= deadline:
                        self.fail(f'Watcher timed out. Remaining captures: {[p.name for p in captures if p.exists()]}')
                    time.sleep(0.1)
            finally:
                release.set()
                observer.stop()
                observer.join()
                handler.finish()

            if overlap:
                self.assertTrue(all(p.with_suffix('.rdc.ok').is_file() for p in captures))
                self.assertFalse(any(p.with_suffix('.rdc.extracted').exists() for p in captures))

            for suffix, count in expected.items():
                self.assertEqual(len(list(ground.glob('*' + suffix))), count + 1)
                self.assertEqual(len(list(aerial.glob('*' + suffix))), 1)
                for directory, shape in [(ground, (128, 256)), (aerial, (64, 64))]:
                    pixels = ppt.load_image(directory / (prefix + suffix))
                    self.assertEqual(pixels.shape[:2], shape)
                    if suffix == '_rgb.jpg':
                        np.testing.assert_allclose(pixels.astype(int) - [51, 102, 204], 0, atol=3)
                    elif suffix == '_depth.exr':
                        if directory == ground:
                            self.assertEqual(pixels.ndim, 2)
                            self.assertEqual(pixels.dtype, np.float32)
                        np.testing.assert_allclose(pixels, .375, atol=1e-6)
                    else:
                        np.testing.assert_array_equal(pixels, 7)
