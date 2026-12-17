"""Static-scene QA tests. No active game, drive or archive required."""
from pathlib import Path
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
with patch.dict(os.environ, LOCALAPPDATA=tempfile.gettempdir()):
    import review_static_pilot as review
    import verify_pilot_panoramas as verify
    import run_static_pilot as pilot
    from run_atlas_pilot import prepare, save


class StaticPilotTest(unittest.TestCase):
    def test_stencil_formats(self):
        gray = np.zeros((1024,1024), np.uint8)
        gray[3,4] = 2
        rgb = np.repeat(gray[:,:,None], 3, axis=2)
        for im in (gray, rgb, np.dstack((rgb, np.full_like(gray,255)))):
            np.testing.assert_array_equal(verify.stencil_channel(im), gray)
        rgb[3,4,2] = 1
        for bad in (None, gray[:512,:], gray.astype(np.float32), rgb):
            with self.assertRaises(ValueError):
                verify.stencil_channel(bad)

    def test_activity_hardware_clear_and_flag_bits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            heads = list("NSEWUD")
            log = root / "example_static.csv"
            log.write_text("900,200,10,20,18,287,0.1,0")
            for h in heads:
                save(root / f"example{h}_projection.json", {"clear_stencil":7} if h=="U" else {})
            gray = np.zeros((1024,1024), np.uint8)
            gray[0,:4] = (1,2,33,35)
            up = np.full((1024,1024,3), 7, np.uint8)
            faces = [gray]*4 + [up,gray]
            with patch.object(verify.cv2,"imread",side_effect=faces):
                result = verify.static_quality(root,"example",heads)
            self.assertEqual(result["samples"], 6 * 1024**2)
            self.assertEqual(result["actor_pixels"], 10)
            self.assertEqual(result["flagged_pixels"], 15)
            self.assertEqual(result["channels"]["U"], 3)
            self.assertEqual(result["wind"], dict(target_mps=0, checks=287, max_before_mps=.1, max_after_mps=0))
            up[0,0,:] = 0
            with patch.object(verify.cv2,"imread",side_effect=faces), self.assertRaises(ValueError):
                verify.static_quality(root,"example",heads)
            log.write_text("0,0,0,0,18")
            with self.assertRaises(ValueError):
                verify.static_quality(root,"example",heads)

    def test_wind_evidence_and_opt_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / "test_static.csv"
            header = "600,150,1,2,18"
            heads = list("NSEWUD")
            for suffix in ("", ",1,0,0", ",637,0,0", ",287,0,0.5", ",287,nan,0", ",287,0,nan"):
                log.write_text(header + suffix)
                with self.assertRaisesRegex(ValueError, "(?i)wind"):
                    verify.static_quality(root, "test", heads)
            log.write_text(header)
            face = np.zeros((1024,1024), np.uint8)
            face[0,0] = 7
            with patch.object(verify.cv2, "imread", return_value=face), patch.object(verify, "load", return_value={}):
                stats = verify.static_quality(root, "test", heads, zero_wind=False)
            self.assertIsNone(stats["wind"]["target_mps"])

    def test_common_support_and_thresholds(self):
        v = np.array([2500,2500,2500,2500,2500,2500],np.int32)
        a = [v, v, v, np.array([0,5000,5000,2500,3500,3800])]
        b = [v, v, v, np.array([5000,0,2500,4000,2500,4000])]
        r = review.report_spread(a,b)
        self.assertEqual((r["original_only"], r["static_only"],r["shared"]), (1,1,4))
        self.assertEqual((r["original_gt_1000mm"], r["static_gt_1000mm"]), (2,2))
        self.assertEqual((r["resolved_1000mm"],r["introduced_1000mm"]),(1,1))
        self.assertEqual(review.ratios(r)["static_gt_1000mm_pct"],50.)
        with self.assertRaises(ValueError):
            review.report_spread([v,v],[v,v*0])

    def test_capture_timing(self):
        rows = []
        with tempfile.TemporaryDirectory() as tmp, patch.object(review, "WORK", Path(tmp)):
            # Activation failure, interrupted capture, then successful resume.
            for idx, (start, end, rendered, times) in enumerate([
                (0, 8, 0, []), (10, 25, 2, [15]), (30, 55, 3, [35, 42, 50])
            ]):
                session = Path(tmp) / f"session-{idx}"
                (session/"game-backup").mkdir(parents=True)
                save(session/"game-backup/deployed.json", {"DataGeneration.dll":"digest"})
                save(session/"launch.json", dict(time=start))
                save(session/"closed.json", dict(time=end))
                save(session/"pairs.json", [dict(condition="daylight")]*rendered)
                if rendered:
                    (session/"metadata.csv").write_text("file;time\n" + "".join(
                        f"urban_{i:07d}_N;11:00\n" for i in range(rendered)))
                for i,t in enumerate(times):
                    rows.append(dict(session=session.name, prefix=f"urban_{i:07d}", condition="daylight", completed=t))
            summary = review.throughput(rows)
        self.assertEqual(summary["attempt_count"],5)
        self.assertEqual((summary["interrupted"],summary["retries"]), (1,0))
        self.assertEqual(summary["median_s"],7.5)
        self.assertEqual(summary["launch_to_close_s"],45)
        self.assertEqual(summary["elapsed_including_preflight_s"],55)
        self.assertEqual(summary["retained_per_hour"],320)

    def test_pilot_scope_and_opt_in(self):
        self.assertEqual(len(set(pilot.IDS)), 32)
        self.assertEqual({(t,w) for _,t,w in pilot.CONDITIONS},
                         {("11:00","EXTRASUNNY"),("06:30","FOGGY"),("18:30","RAIN"),("22:00","OVERCAST")})
        import tomllib
        with tempfile.TemporaryDirectory() as tmp, patch("run_atlas_pilot.configure_media", side_effect=lambda r,t:t):
            rt = Path(tmp) / "runtime"
            rt.mkdir()
            (rt/"template.toml").write_text('[Paths]\nData="C:/pilot"\n[Generation]\nGenerateStencil = true\n')
            for enabled in (False,True):
                session = prepare([],rt,static_scene=enabled)
                cfg = tomllib.loads((session/"config.local.toml").read_text())["Generation"]
                self.assertTrue(cfg["MapPanoramasGroundOnly"])
                self.assertEqual(cfg.get("StaticScene",False),enabled)
                self.assertEqual(cfg["GenerateStencil"],enabled)
                self.assertEqual(cfg.get("ZeroWind",False),enabled)
            with (rt/"template.toml").open("a") as config:
                config.write("ZeroWind = false\n")
            session = prepare([], rt, static_scene=True)
            self.assertFalse(tomllib.loads((session/"config.local.toml").read_text())["Generation"]["ZeroWind"])

    def test_repeated_overlay(self):
        rng = np.random.default_rng(8)
        pano = rng.integers(10, 65, (1490,4096,3), dtype=np.uint8)
        self.assertFalse(review.hud_repetition(pano)["suspect"])
        for x in range(0,4096,512):
            pano[1260:1440,x+120:x+150,:] += 24
            pano[1305:1327,x+50:x+265,:] += 24
        self.assertTrue(review.hud_repetition(pano)["suspect"])

    def test_exact_packed_mm(self):
        mm = np.array([[0, 1321, 8390441, 8956371, 16777215]], np.int32)
        planes = np.vstack([mm & 65535, mm >> 16]).astype(np.uint16)
        stored = review.atlas_media.unpack_range_mm(planes)
        self.assertEqual(stored.dtype, np.int32)
        np.testing.assert_array_equal(stored, mm)
        self.assertEqual(int(stored[0,0] - stored[0,1]), -1321)
