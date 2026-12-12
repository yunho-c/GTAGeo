"""Run beside the frozen G14W expansion. No Inspector or capture files are changed."""

import os

os.environ.update(OPENBLAS_NUM_THREADS="1", OPENCV_IO_ENABLE_OPENEXR="1")
import ctypes as ct
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import sys
import time
import numpy as np

WORK = Path(__file__).resolve().parent
BASE = WORK.parent / "GTAGeo_Expansion_20261211"
PROD = BASE / "production"
ARCHIVE = WORK.parent / "GTAGeo_AllStations_B300_20261203"
WIN = Path("/mnt/c/Users/G14")
OLDER = WIN / "GTAGeo_CoveragePreview_20261211"
SCOPE = Path(
    "/mnt/e/GTAGeo-data/.inspector-inputs-20261211/atlas/catalog/unstarred-20m/collection-scope.json"
)
EXAMPLES = ["20190127_165303", "20190126_132037", "20190126_124517", "20190221_150216"]
sys.path.insert(0, str(BASE / "src-production/coverage-study/inspector-preview"))
import measure  # noqa: E402 - use the release-specific depth reader.


def read(path):
    return json.loads(path.read_bytes())


def digest(data):
    return sha256(data).hexdigest()


def catalog():
    top = PROD / "inspector-sequences"
    pub = read(top / "published.json")
    data = (top / pub["release"] / "scenes.json").read_bytes()
    assert digest(data) == pub["scenes_sha256"]
    scenes = {s["name"][:15]: s for s in json.loads(data)}
    assert len(scenes) == 160
    return scenes


def owner(key):
    checkpoint = BASE / "range-hull-checkpoints" / (key + ".json")
    if checkpoint.exists():
        return BASE / ("range-hulls-" + read(checkpoint)["lane"])
    return PROD if (PROD / "completed" / (key + ".json")).exists() else OLDER


def faces(row, modern):
    key = row["id"]
    if not modern:
        yield from measure.archived_faces(ARCHIVE, legacy[key])
        return
    folder = PROD / "cache/stations" / digest(key.encode())[:24]
    rec = read(folder / "receipt.json")
    assert rec["row"]["id"] == key and rec["row"]["sha256"] == row["sha256"]
    assert ("prepared_from" in rec) == (
        row.get("depth_source") == "captured metric panorama"
    )
    data = (folder / "depth.f32").read_bytes()
    assert digest(data) == rec["depth"]
    for face, z in zip("NESW", np.frombuffer(data, "<f4").reshape(4, 1024, 1024)):
        yield face, rec["cameras"][face], z, None


def project(key):
    dest = WORK / "hits" / (key + ".npz")
    if dest.exists():
        return
    start = time.monotonic()
    scene = scenes[key]
    modern = owner(key) != OLDER
    rows = scene["capture_rows"]
    eyes = np.array([[r["e"], r["n"], r["camera_height"]] for r in rows])
    origin = np.floor(eyes.min(0) - 82).astype(np.int32)
    shape = np.ceil(eyes.max(0) + 82 - origin).astype(np.int32)
    grid = np.zeros((*shape, 2), np.uint8)
    n = 0
    for row, eye in zip(rows, eyes):
        for face, cam, z, valid in faces(row, modern):
            pose = np.ascontiguousarray(cam["camera_to_world"], np.float64)
            assert pose.shape == (4, 4) and np.max(abs(pose[:3, 3] - eye)) < 0.05
            assert (
                np.max(
                    abs(
                        np.array(cam["K"])
                        - [[512, 0, 511.5], [0, 512, 511.5], [0, 0, 1]]
                    )
                )
                < 0.00001
            )
            if valid is not None:
                z = np.where(valid, z, 0)
            depth = np.ascontiguousarray(z, np.float32)
            assert depth.shape == (1024, 1024)
            count = record(*(a.ctypes.data for a in (depth, pose, grid, origin, shape)))
            assert count >= 0
            n += count
    x, y, z = np.nonzero(grid[..., 0])
    assert n and len(x)
    cells = np.column_stack(
        [np.column_stack((x, y, z)) + origin, grid[x, y, z]]
    ).astype(np.int16)
    temp = dest.with_suffix(".tmp.npz")
    np.savez(temp, cells=cells, hits=n, stations=[r["id"] for r in rows])
    temp.replace(dest)
    print(key, len(rows), n, len(cells), round(time.monotonic() - start, 1), flush=True)


if __name__ == "__main__":
    assert __debug__
    scenes = catalog()
    legacy = {r["id"]: r for r in read(ARCHIVE / "stations.json")}
    record = ct.CDLL(str(WORK / "hits.so")).record
    record.argtypes = [ct.c_void_p] * 5
    record.restype = ct.c_int
    (WORK / "hits").mkdir(exist_ok=True)
    keys = sys.argv[1:] or EXAMPLES + sorted(
        set(scenes) - set(EXAMPLES), key=lambda k: -len(scenes[k]["capture_rows"])
    )
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(project, keys))
