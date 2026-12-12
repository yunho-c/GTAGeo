"""Read the default configs from a running Inspector and check mesh identities."""

from concurrent.futures import ThreadPoolExecutor
from urllib.request import urlopen
import json
from pathlib import Path
import sys

root = Path(__file__).resolve().parent
base = sys.argv[1] if len(sys.argv) > 1 else "http://g14w:8771"


def fetch(path):
    with urlopen(base + "/inspector/api/" + path, timeout=30) as f:
        return json.load(f)


def inspect(sid):
    config = fetch("config?scene=" + sid)
    assert config["scene_id"] == sid
    sources = {s["id"]: s["file"] for s in config["mesh_sources"]}
    assert config["default_mesh_source"] == "capture-hull"
    return sid[14:].replace("-", "_"), [
        sources[s] for s in ("original", "capture-hull", "capture-mask")
    ]


if __name__ == "__main__":
    assert __debug__
    ids = [
        s["id"]
        for s in fetch("scenes")
        if s["id"].startswith("gta-road-runs-") and s["id"] != "gta-road-runs-20m"
    ]
    with ThreadPoolExecutor(3) as pool:
        current = dict(pool.map(inspect, ids))
    print("Live scenes", len(current))
    result = root / "results.json"
    if result.is_file():
        expected = {
            s["scene"]: [s[k + "_file"] for k in ("original", "hull", "mask")]
            for s in json.loads(result.read_bytes())["scenes"]
        }
        assert expected == current
        print("Verified all three mesh identities per scene.")
