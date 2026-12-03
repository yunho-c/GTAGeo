import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import verify_run


class CheckpointVerificationTest(unittest.TestCase):
    def test_recover_scalar_depth_and_keep_legacy_panorama(self):
        import cv2
        import numpy as np

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            headings = ['_N', '_S', '_E', '_W', '_U', '_D']
            cfg = {'Paths': {'DataGroundViewPano': root}, 'Generation': {'Resolution': 16},
                   'Panorama': {'PanoramaHeadings': headings}}
            depth_path = root/'station_depth.exr'
            for suffix in ('_rgb.jpg', '_stencil.png'):
                self.assertTrue(cv2.imwrite(str(root/('station'+suffix)), np.zeros((32, 64, 3), np.uint8)))
            for i, heading in enumerate(headings):
                face = np.full((16, 16), (i+1)/8, np.float32)
                if i % 2:
                    face = np.repeat(face[..., None], 3, axis=2)
                self.assertTrue(cv2.imwrite(str(root/('station'+heading+'_depth.exr')), face))
            self.assertTrue(verify_run.recover_panorama(cfg, 'station'))
            scalar = cv2.imread(str(depth_path), cv2.IMREAD_UNCHANGED)
            self.assertEqual(scalar.shape, (32, 64))
            self.assertEqual(scalar.dtype, np.float32)
            np.testing.assert_array_equal(np.unique(scalar), np.arange(1, 7) / 8)
            self.assertTrue(cv2.imwrite(str(depth_path), np.repeat(scalar[..., None], 3, axis=2)))
            legacy = depth_path.read_bytes()
            self.assertFalse(verify_run.recover_panorama(cfg, 'station'))
            self.assertEqual(depth_path.read_bytes(), legacy)

    def test_partial_checkpoint_resume_and_metadata_signoff(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = {'Generation': {'Resolution': 32}, 'Paths': {'DataGroundViewPano': str(root/'ground'),
                        'DataAerialView': str(root/'overhead')}, 'Panorama': {'PanoramaHeadings': ['_N']}}
            prefixes = ['urban_0000000', 'urban_0000001']
            stations = [dict(id=str(i), capture_prefix=p, road='test', xyz=[0, 0, 0], planned_eye_z=2)
                        for i, p in enumerate(prefixes)]
            (root/'plan.json').write_text(json.dumps({'stations': stations}))
            targets = root/'render_targets.csv'
            targets.write_text('setting;x;y;z;rendered\nurban;0;0;0;True\nurban;0;0;0;False\n')
            records = [record for p in prefixes for record in (f'ground/{p}_N', f'overhead/{p}')]
            metadata = root/'metadata.csv'
            metadata.write_text('file\n' + '\n'.join(records[:-1]))
            self.enterContext(patch.object(verify_run, 'ROOT', root))
            self.enterContext(patch.object(verify_run, 'load_config', return_value=settings))
            self.enterContext(patch.object(verify_run, 'verify', side_effect=lambda i, **kw:
                {'station': prefixes[i], 'camera_centers_ground_aerial': [[0, 0, 2], [0, 0, 20]]}))
            export = self.enterContext(patch.object(verify_run, 'export_station'))
            self.enterContext(patch.object(verify_run, 'final_images', return_value={'ground': {}, 'overhead': {}}))
            self.assertFalse(verify_run.verify_checkpoint(live=True))
            self.assertFalse((root/'verification-summary.json').exists())
            targets.write_text(targets.read_text().replace('False', 'True'))
            with self.assertRaisesRegex(ValueError, 'Perspective metadata'):
                verify_run.verify_checkpoint(live=True)
            self.assertFalse((root/'verification-summary.json').exists())
            metadata.write_text('file\n' + '\n'.join(records))
            self.assertTrue(verify_run.verify_checkpoint(live=True))
            self.assertEqual([call.args[1] for call in export.call_args_list], prefixes)
            summary = json.loads((root/'verification-summary.json').read_text())
            self.assertEqual((summary['station_count'], summary['final_images']), (2, 8))
