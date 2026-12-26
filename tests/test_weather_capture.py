"""Check the archived O16W capture sources without starting a dispatcher or game."""
import ast
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
SOURCE = SCRIPTS / "weather_capture"
MOD = "mod/DataGenerator.cs"
GUARD = "mod/StaticSceneGuard.cs"
EXPECTED = {
    MOD: "4c723e03c50bfaba80e027b236c3d05916cdaa621df7c3b2299c5f2ebdfafda7",
    GUARD: "4ac5c472f8b0803ac427c4519f01550ea675554c94afff83293324ac41e0345a",
}


class WeatherCaptureTests(unittest.TestCase):
    def test_pinned_dispatcher_inputs(self):
        # Read the pin table without importing Windows deployment code.
        module = ast.parse((SOURCE / "rain_run.py").read_text(encoding="utf-8"))
        pins = next(ast.literal_eval(node.value) for node in module.body
                    if isinstance(node, ast.Assign) and node.targets[0].id == "PIN")
        for name in ("daylight.py", "daylight_regions.py", "daylight_workers_regions.py",
                     "yaw-test-20261221/P2/player_anchor.py"):
            directory = SCRIPTS if name == "daylight_regions.py" else SOURCE
            path = directory / Path(name).name
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), pins[name], name)

    def test_production_sources(self):
        runtime = os.environ.get("GTAGEO_STATIC_TIMING_RUNTIME")
        if not runtime:
            self.skipTest("Set GTAGEO_STATIC_TIMING_RUNTIME to an installed static-timing-v1 runtime")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "mod").mkdir()
            for name in EXPECTED:
                src = (Path(runtime) / name).read_text(encoding="utf-8")
                (root / name).write_bytes(src.encode())
            subprocess.run(["git", "apply", "-"], cwd=root, check=True,
                           input=(SOURCE / "static-rain.patch").read_bytes())
            for name, expected in EXPECTED.items():
                text = (root / name).read_text(encoding="utf-8")
                actual = hashlib.sha256(text.replace("\n", "\r\n").encode()).hexdigest()
                self.assertEqual(actual, expected, name)
