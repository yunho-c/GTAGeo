# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the O16W ground mesh atlas and follow verified static panorama receipts.

Run as a module from the repository root with the static geometry interpreter.
The completed JPEG XL archive supplies the original camera centres. A new
capture is only bound after publication and gets its own mesh if the centre moved.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import ctypes
from datetime import datetime
import io
from itertools import batched
import json
import os
from pathlib import Path
import shutil
import time
import tomllib
import traceback

from scripts import atlas_media, augmentation_storage as storage
from static_geometry import Reference
from static_geometry.__main__ import runtime, shader_table
from static_geometry.build import Extractor, build
from static_geometry.inputs import atlas_source, center, digest
from static_geometry.reference import check_file, checksum, verify_scene


RUN = "meshes-20261217-repaired"
STATIC = "static-20261217"
ARCHIVE = "jxl-d05-mm-v1"
CONDITIONS = ("daylight", "0630-foggy", "1830-rain", "2200-overcast")
GIB = 2**30
REPO = Path(__file__).resolve().parents[1]


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def read(path):
    return json.loads(path.read_bytes())


def publish(path, data):
    if not isinstance(data, str):
        data = json.dumps(data, indent=2, allow_nan=False) + "\n"
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(data, encoding="utf-8", newline="")
    tmp.replace(path)


def table(path, rows):
    text = io.StringIO(newline="")
    out = csv.DictWriter(text, fieldnames=list(rows[0]))
    out.writeheader()
    out.writerows(rows)
    publish(path, text.getvalue())


def station_id(row):
    return digest(center(row["baseline_center"]))[:32]


def mapping(stations):
    """Preserve repeated station visits. Frame numbers alone are not unique."""
    locations, visits = [], []
    seen = set()
    for i, row in enumerate(stations, 1):
        name = row["station"]
        if name != f"station-{i:05d}" or not row["baseline"]:
            raise ValueError(f"Incomplete station plan at {name}")
        key = station_id(row)
        x, y, z = center(row["baseline_center"])
        fields = dict(station=name, station_id=row["station_id"], split=row["split"],
                      road=row["road"], x_m=x, y_m=y, z_m=z, mesh=f"scenes/{key}/high.ply")
        locations.append(fields)
        for original in row["baseline"]:
            link = {k: original[k] for k in ("scene", "part", "run", "position_in_run", "source_frame")}
            unique = tuple(link[k] for k in ("scene", "part", "run", "position_in_run"))
            if (unique in seen or original["status"] != "verified" or
                    any(row[k] != original[k] for k in ("station_id", "split"))):
                raise ValueError(f"Invalid association at {name}")
            seen.add(unique)
            visits.append(link | fields)
    if any(len({row[k] for row in locations}) != len(locations) for k in ("station_id", "mesh")):
        raise ValueError("Repeated station identity or baseline camera")
    return locations, sorted(visits, key=lambda r: (r["scene"], int(r["part"]),
                                                    int(r["run"]), int(r["position_in_run"])))


def catalog(base, live):
    archive = base / ARCHIVE
    complete = read(archive / "complete.json")
    hashes = complete["catalog_sha256"]
    if complete["state"] != "complete":
        raise ValueError("The original collection is incomplete")
    def checked(name):
        path = archive / "catalog" / name
        check_file(path, hashes[name])
        return read(path)

    stations = checked("stations.json")["stations"]
    day = checked("daylight.json")
    aug = checked("augmentation.json")
    started = read(live / "started.json")
    for name in ("started.json", "stations.json"):
        check_file(base / STATIC / "catalog" / "plan" / name, checksum(live / name))
    if (started["source_catalog_sha256"] != hashes["stations.json"] or
            started["run"] != STATIC or started["requested"] != 17024 or
            tuple(c[0] for c in started["conditions"]) != CONDITIONS or
            read(live / "stations.json")["stations"] != stations or
            Counter(r["split"] for r in stations) != {"train": 4021, "test": 235} or
            len(day) != 4256 or len(day) + len(aug) != complete["total_pairs"]):
        raise ValueError("Unexpected station plan or collection coverage")
    sources = {}
    for row in stations:
        name = row["station"]
        records = {"daylight": day[name]}
        for condition in CONDITIONS[1:]:
            if item := aug.get(name + "/" + condition):
                records[condition] = item
        sources[name] = records
    if sum(map(len, sources.values())) != complete["total_pairs"]:
        raise ValueError("Unmatched archive views")
    return stations, sources


def load_source(base, row, kind, condition, receipt, rejected_rgb=()):
    name = row["station"]
    if kind == "static":
        relative = f"{name}/{condition}"
        directory = base / STATIC
        if receipt["volume"] != storage.LOCAL or receipt["condition"] != condition:
            raise ValueError(f"Invalid receipt for {relative}")
    else:
        relative = (f"daylight/{name}" if condition == "daylight"
                    else f"augmentation-20261211/{name}/{condition}")
        directory = base / ARCHIVE
    if (receipt["relative"] != relative or receipt["station_id"] != row["station_id"]
            or receipt["split"] != row["split"]):
        raise ValueError(f"Unexpected capture association for {relative}")
    path = directory / relative / "capture.json"
    check_file(path, receipt["sha256"]["capture.json"])
    source = atlas_source(path)
    if source.key != [kind, row["station_id"], condition]:
        raise ValueError(f"Capture does not match its receipt at {path}")
    if kind == "atlas" and condition == "daylight" and source.scene_id != station_id(row):
        raise ValueError(f"Incorrect daylight centre at {path}")
    if kind == "static":
        source.review |= bool(receipt["needs_review"] or receipt["flagged_samples"]
                              or receipt["sha256"].get(atlas_media.JXL[0]) in rejected_rgb)
    return source


class IntactExtractor(Extractor):
    def extract(self, stage, centers, radius):
        super().extract(stage, centers, radius)
        for key in centers:
            # Fail before publishing a batch if an older local DLL was selected.
            path = stage / "scenes" / key / "scene.json"
            if read(path).get("fragmentPose") != "intact-bind-v1":
                raise SystemExit(f"Expected an intact fragment reader at {self.dll}")


class Memory(ctypes.Structure):
    _fields_ = [("size", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
        (key, ctypes.c_ulonglong) for key in ("total", "free", "commit", "left", "virtual", "vfree", "ext")]


def free_memory():
    info = Memory()
    info.size = ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise ctypes.WinError()
    return info.free / GIB


def pin_worker():
    # Inherit idle priority in the .NET reader and decoder. Leave the game alone.
    if not ctypes.windll.kernel32.SetPriorityClass(ctypes.c_void_p(-1), 0x40):
        raise ctypes.WinError()
    os.environ.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", DOTNET_PROCESSOR_COUNT="2",
                      DOTNET_GCHeapHardLimit="50000000", DOTNET_GCConserveMemory="6")


def destination():
    base = storage.root(storage.LOCAL).parent
    if base.name != "20m" or not (base / ARCHIVE / "complete.json").is_file():
        raise OSError("Original O16W archive unavailable")
    return base


def guard(base, home, live):
    if (home / "stop-after-batch").exists():
        return "stopped"
    if destination() != base or shutil.disk_usage(base).free < 110 * GIB:
        return "waiting for archive space"
    if shutil.disk_usage(home).free < 10 * GIB or free_memory() < 2.75:
        return "waiting for working space or memory"
    status = read(live / "status.json")
    age = time.time() - datetime.fromisoformat(status["updated"]).timestamp()
    if age < 120 and status["state"] in ("battery pause", "waiting for local storage",
                                        "retrying capture", "starting Story Mode"):
        return "yielding to image capture"
    return None


def missing(rows, records, views, kind):
    for row in rows:
        name = row["station"]
        if any(digest([kind, row["station_id"], cond])[:32] not in views
               for cond in records.get(name, {})):
            yield row


def coverage(index, rows, visits):
    scenes = index["scenes"]
    done = {r["station"] for r in rows if station_id(r) in scenes}
    kinds = Counter(v["key"][0] for v in index["views"].values())
    unfinished = {v["scene"] for v in visits if v["station"] not in done}
    sequences = len({v["scene"] for v in visits})
    return dict(stations=len(done), requested=len(rows), remaining=len(rows) - len(done),
                meshes=len(scenes), triangles=sum(s["triangles"] for s in scenes.values()),
                splits=Counter(r["split"] for r in rows if r["station"] in done),
                sequences_complete=sequences - len(unfinished), sequences_total=sequences,
                visits=sum(v["station"] in done for v in visits), visits_total=len(visits),
                original_views=kinds["atlas"], static_views=kinds["static"],
                flagged_views=sum(bool(v.get("needs_review")) for v in index["views"].values()))


class Collection:
    def __init__(self, home, live, reader, batch_size):
        self.home, self.live = home, live
        self.base = destination()
        self.root = self.base / RUN
        self.reader, self.batch_size = reader, batch_size
        self.rows, self.original = catalog(self.base, live)
        self.locations, self.visits = mapping(self.rows)
        self.expected = sum(map(len, self.original.values()))
        self.requested = len(self.rows) * len(CONDITIONS)
        self.rejected_rgb = set()
        exclusions = home / "exclude-and-recapture.csv"
        if exclusions.is_file():
            with exclusions.open(encoding="utf-8-sig", newline="") as stream:
                self.rejected_rgb = {row["rgb_sha256"] for row in csv.DictReader(stream)}
        self.published = {}
        self.checked = set()
        self.failed = {}
        self.last_link = 0
        self.index = {"scenes": {}, "views": {}}
        if (self.root / "index.json").is_file():
            self.index = Reference(self.root).index
            if self.index["profile"]["extractor"] != reader.provenance():
                raise ValueError("Changed game or reader, refusing to mix mesh versions")
        self.stats = coverage(self.index, self.rows, self.visits)

    def status(self, state, **extra):
        report = dict(state=state, updated=now(), pid=os.getpid(), **self.stats,
                      original_requested=self.expected, static_requested=self.requested,
                      deferred=self.failed, **extra)
        publish(self.home / "status.json", report)
        if (self.root / "index.json").is_file():
            publish(self.root / "status.json", report)

    def ready(self):
        while reason := guard(self.base, self.home, self.live):
            self.status(reason)
            if reason == "stopped":
                raise SystemExit(0)
            time.sleep(30)

    def process(self, batch, kind, records):
        self.ready()
        names = [r["station"] for r in batch]
        self.status("building meshes" if kind == "atlas" else "linking static captures",
                    batch=names, available_gib=round(free_memory(), 2))
        start = time.monotonic()
        inputs = []
        for row in batch:
            for condition, receipt in records[row["station"]].items():
                key = digest([kind, row["station_id"], condition])[:32]
                if key not in self.index["views"]:
                    inputs.append(load_source(self.base, row, kind, condition, receipt, self.rejected_rgb))
            if kind == "atlas":
                # Bind published captures at matching centres while the new mesh is in memory.
                # A changed centre is handled separately by link().
                for condition, path in self.published.get(row["station"], {}).items():
                    key = digest(["static", row["station_id"], condition])[:32]
                    if key not in self.index["views"]:
                        source = load_source(self.base, row, "static", condition, read(path), self.rejected_rgb)
                        if source.scene_id == station_id(row):
                            inputs.append(source)
        if not inputs:
            return
        result = build(self.root, inputs, self.reader, trace_fences=True, batch_size=len(inputs))
        ref = Reference(self.root)
        for item in inputs:
            entry = ref.index["views"][item.view_id]
            if entry["scene"] != item.scene_id or entry["source"] != item.fingerprint:
                raise ValueError(f"Incorrect view association for {item.key}")
        # Reread newly published bytes. The builder already revalidates reused scenes.
        for key in {v.scene_id for v in inputs} - self.index["scenes"].keys():
            verify_scene(self.root, key, ref.index["scenes"][key], self.checked, ref.index["profile"])
        self.index = ref.index
        self.stats = coverage(self.index, self.rows, self.visits)
        for name in names:
            self.failed.pop(kind + "/" + name, None)
        print(now(), kind, names[0], names[-1], result, round(time.monotonic()-start, 1), "s", flush=True)
        self.status("batch verified", last_batch=names)

    def attempt(self, batch, kind, records):
        try:
            self.process(batch, kind, records)
        except (OSError, SystemExit):
            raise
        except Exception as exc:
            traceback.print_exc()
            # A malformed asset must not strand later stations. Split a failed batch
            # and retry individual stations on the next pass.
            if len(batch) > 1:
                mid = len(batch) // 2
                self.attempt(batch[:mid], kind, records)
                self.attempt(batch[mid:], kind, records)
            else:
                self.failed[kind + "/" + batch[0]["station"]] = str(exc)[:500]
                self.status("deferred station")

    def published_receipts(self):
        # Read only the controller's final, volume-verified receipts. Avoid locks,
        # scratch files and capture directories that are still being populated.
        records = {}
        for path in (self.live / "receipts").glob("station-*/*/receipt.json"):
            name, condition = path.parent.relative_to(self.live / "receipts").parts
            if condition not in CONDITIONS:
                raise ValueError(f"Unexpected static condition {condition}")
            records.setdefault(name, {})[condition] = path
        return records

    def link(self, force=False):
        captured = read(self.live / "status.json")["archived"]
        pending = captured - self.stats["static_views"]
        if pending <= 0 or (not force and (pending < 16 or time.monotonic() - self.last_link < 240)):
            return
        self.last_link = time.monotonic()
        self.published = records = self.published_receipts()
        rows = [r for r in missing(self.rows, records, self.index["views"], "static")
                if station_id(r) in self.index["scenes"]]
        for batch in batched(rows, 32):
            receipts = {r["station"]: {condition: read(path) for condition, path
                        in records[r["station"]].items()} for r in batch}
            self.attempt(batch, "static", receipts)

    def verify(self, name):
        self.status("verifying " + name)
        ref = Reference(self.root)
        checked = set()
        # Read in station order with bounded I/O concurrency. Each thread checks
        # its own textures. The main thread merges those sets between batches.
        keys = dict.fromkeys(map(station_id, self.rows))
        keys.update(dict.fromkeys(ref.index["scenes"]))
        def check_batch(batch):
            local = checked.copy()
            for key in batch:
                verify_scene(self.root, key, ref.index["scenes"][key], local, ref.index["profile"])
            return local - checked
        with ThreadPoolExecutor(max_workers=3) as pool:
            for i, batch in enumerate(batched(keys, 48)):
                self.ready()
                self.status("verifying " + name, verified_meshes=i * 48)
                additions = list(pool.map(check_batch, batched(batch, 16)))
                checked.update(*additions)
        # Validate set equality as well as counts, including repeated visits.
        expected = {digest(["atlas", r["station_id"], c])[:32] for r in self.rows
                    for c in self.original[r["station"]]}
        if name == "complete":
            expected.update(digest(["static", r["station_id"], c])[:32]
                            for r in self.rows for c in CONDITIONS)
        actual = {k for k, v in ref.index["views"].items()
                  if name == "complete" or v["key"][0] == "atlas"}
        if expected != actual or self.stats["remaining"]:
            raise ValueError("Incomplete station or view coverage")
        report = dict(verified=now(), **self.stats, textures=len(checked),
                      tables={f: checksum(self.root / f) for f in ("stations.csv", "sequences.csv")})
        if name == "complete":
            report["index_sha256"] = checksum(self.root / "index.json")
        publish(self.root / (name + ".json"), report)
        print(now(), name, report, flush=True)

    def run(self):
        if (self.root / "complete.json").is_file():
            self.status("complete")
            return
        self.ready()
        pending = list(missing(self.rows, self.original, self.index["views"], "atlas"))
        if pending:
            self.published = self.published_receipts()
        for batch in batched(pending, self.batch_size):
            self.attempt(batch, "atlas", self.original)
            if not (self.root / "stations.csv").exists():
                table(self.root / "stations.csv", self.locations)
                table(self.root / "sequences.csv", self.visits)
            self.link()
            time.sleep(1)
        table(self.root / "stations.csv", self.locations)
        table(self.root / "sequences.csv", self.visits)
        while self.stats["original_views"] < self.expected:
            self.status("retrying deferred archive stations")
            time.sleep(180)
            for row in missing(self.rows, self.original, self.index["views"], "atlas"):
                self.attempt([row], "atlas", self.original)
        if not (self.root / "geometry-complete.json").exists():
            self.verify("geometry-complete")
        while True:
            self.ready()
            self.link(force=True)
            if self.stats["static_views"] == self.requested:
                self.verify("complete")
                self.status("complete")
                return
            self.status("meshes complete, following static captures")
            time.sleep(300)


def main():
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch-size", type=int, default=16, choices=range(1, 33))
    parser.add_argument("--extractor", type=Path, default=REPO / "data/static-tools/MeshDetail.dll")
    args = parser.parse_args()
    pin_worker()
    base = Path(os.environ["LOCALAPPDATA"]) / "GTAGeo"
    home, live = base / RUN, base / STATIC
    home.mkdir(parents=True, exist_ok=True)
    game = tomllib.loads((REPO / "config.toml").read_text(encoding="utf-8-sig"))["Paths"]["GTAV"]
    reader = IntactExtractor(runtime(), args.extractor.resolve(),
                             Path(os.path.expandvars(game)).resolve(), shader_table())
    with (home / "writer.lock").open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        while True:
            try:
                Collection(home, live, reader, args.batch_size).run()
                return
            except Exception as exc:
                traceback.print_exc()
                publish(home / "status.json", dict(state="retrying", updated=now(), pid=os.getpid(),
                                                    error=str(exc)[:500]))
                time.sleep(90)


if __name__ == "__main__":
    main()
