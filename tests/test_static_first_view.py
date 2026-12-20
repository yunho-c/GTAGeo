"""Reproduce the two tested recorder sources without deploying or launching GTA V."""
import hashlib
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest


PATCH = Path(__file__).resolve().parents[1] / "scripts/atlas-static-first-view.patch"
SOURCE = Path("mod/DataGenerator.cs")
BASE = "5a1197d8bbe9fdfe7f73ceb26bc91908a256c8a28a1b9675f49b08140bedba95"
CONTROL = "afe625f1b2fb6fdb5f142986fa50319cbf4626af15509807420f105d53b555e8"
CANDIDATE = "d5f9d5bef15d59ebcb38152a0261567db8b8413615a30e837710e1052bbad7ab"


def windows_hash(text):
    # The two study projects were written with CRLF, independent of Git checkout settings.
    return hashlib.sha256(text.replace("\n", "\r\n").encode("utf-8")).hexdigest()


class FirstViewPatchTest(unittest.TestCase):
    def test_reproduce_both_study_sources(self):
        runtime = os.environ.get("GTAGEO_STATIC_TIMING_RUNTIME")
        if not runtime:
            self.skipTest("Set GTAGEO_STATIC_TIMING_RUNTIME to a static-timing-v1 runtime")
        original = (Path(runtime) / SOURCE).read_text(encoding="utf-8")
        self.assertEqual(hashlib.sha256(original.encode()).hexdigest(), BASE)
        patch = PATCH.read_text(encoding="utf-8").encode()
        with TemporaryDirectory() as temp:
            target = Path(temp) / SOURCE
            target.parent.mkdir()
            target.write_bytes(original.encode())
            subprocess.run(["git", "apply", "-"], input=patch, cwd=temp, check=True)
            candidate = target.read_text(encoding="utf-8")
            self.assertEqual(windows_hash(candidate), CANDIDATE)
            wait = "Script.Wait(afterTeleport == null ? GlobalConfig.Config.Generation.WaitAfterChange : 1000);"
            self.assertEqual(candidate.count(wait), 1)
            control = candidate.replace(wait, wait.replace("1000", "2000"))
            self.assertEqual(windows_hash(control), CONTROL)
            subprocess.run(["git", "apply", "--reverse", "-"], input=patch, cwd=temp, check=True)
            self.assertEqual(target.read_text(encoding="utf-8"), original)


if __name__ == "__main__":
    unittest.main()
