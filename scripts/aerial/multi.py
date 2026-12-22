"""Resume the five-direction survey, keeping the original nadirs and route immutable.

Run as python -m scripts.aerial.multi ROOT. Capture requires --capture and a
cooperative daylight hold. The separate --verify command never opens the game.
"""

import argparse
import csv
import json
import os
import shutil
import subprocess
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path

from . import production, run, views
from .production import FOV, LIMIT, SIZE, STEP, frame_name
from .scheduling import worker_speed
from .views import FACES


def pilot_stations(plan):
    """Match the 32 unique pilot cells while retaining the full survey's IDs and heights."""
    cells = {(r["grid_x"], r["grid_y"]) for r in run.rows(run.HERE / "pilot-64.csv")}
    ids = [int(r["seq"]) for r in plan if (r["grid_x"], r["grid_y"]) in cells]
    if len(ids) != len(cells) or len(ids) != 32:
        raise ValueError("Grid does not cover all pilot cells")
    return ids


def initialize(root, route, *, condition=None, pilot=False, nadir_only=False):
    """Make a new production catalog from the planner's reference-resolution CSV."""
    build = run.read(run.WORK / "build.json")
    if build["source"] != run.digest(run.HERE / "AerialSurvey.cs"):
        raise ValueError("Build the grouped recorder first")
    plan = run.rows(route)
    if condition is not None:
        run.condition_line(condition)
    selection = pilot_stations(plan) if pilot else None
    catalog = root / "catalog"
    catalog.mkdir(parents=True, exist_ok=False)
    target = catalog / "grid-128m.csv"
    with target.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(plan[0]))
        writer.writeheader()
        writer.writerows(dict(r, square_px=SIZE) for r in plan)
    production.validate_plan(target)
    manifest = {
        "count": len(plan),
        "size": SIZE,
        "fov_deg": FOV,
        "spacing_m": STEP,
        "settle_ms": 1500,
        "rgb_encoding": views.RGB_ENCODING,
        "route": target.name,
        "sha256": run.digest(target),
        "original_sha256": run.digest(route),
        "build": build,
    }
    if condition is not None:
        manifest["condition"] = condition
    if pilot:
        manifest["station_ids"] = selection
    if nadir_only:
        manifest["nadir_only"] = True
    run.save(catalog / "plan.json", manifest)
    run.save(catalog / "five-plan.json", profile(manifest, build))


def missing(plan, accepted, failures, bearings=FACES):
    """Stable serpentine order, grouping all missing bearings into one visit."""
    todo = []
    for row in plan:
        seq = int(row["seq"])
        faces = "".join(f for f in bearings if (seq, f) not in accepted)
        if faces:
            todo.append(dict(row, faces=faces))
    todo.sort(key=lambda item: failures.get(int(item["seq"]), 0))
    return todo[:LIMIT]


def profile(manifest, build):
    faces = "D" if manifest.get("nadir_only") else FACES
    count = (
        len(manifest["station_ids"]) if "station_ids" in manifest else manifest["count"]
    )
    return dict(
        manifest,
        build=build,
        faces=faces,
        tilt_deg=35,
        views=len(faces) * count,
        profile="five-v1",
    )


class Survey(production.Survey):
    def __init__(self, root):
        super().__init__(root)
        self.original = self.dest
        self.dest = self.root / "views"
        self.spool = self.root / "flights"
        self.accepted = set()
        self.profile_path = self.catalog / "five-plan.json"
        if self.profile_path.exists():
            existing = run.read(self.profile_path)
            if existing != profile(self.manifest, existing["build"]):
                raise ValueError("Five-view profile does not match original grid")
            self.manifest = existing
        self.rgb_encoding = views.survey_encoding(self.manifest)
        self.condition = self.manifest.get("condition")
        if self.condition is not None:
            run.condition_line(self.condition)
        self.faces = "D" if self.manifest.get("nadir_only") else FACES
        ids = self.manifest.get("station_ids", list(range(1, len(self.plan) + 1)))
        if not ids or ids != sorted(set(ids)) or ids[0] < 1 or ids[-1] > len(self.plan):
            raise ValueError("Invalid station selection")
        self.ids = set(ids)
        self.targets = [self.plan[seq - 1] for seq in ids]
        self.total = len(self.targets) * len(self.faces)

    def status(self, state, **data):
        count = len(self.accepted)
        run.save(
            self.root / "status.json",
            dict(
                state=state,
                updated=time.time(),
                pid=os.getpid(),
                since=self.start,
                verified=count,
                planned=self.total,
                remaining=self.total - count,
                stations=len(self.targets),
                **data,
            ),
        )

    def folder(self, seq, face):
        return self.dest / frame_name(seq) / face

    def scan(self, deep=False):
        self.accepted.clear()
        for folder in self.dest.glob("aerial_*"):
            if not folder.is_dir():
                continue
            seq = int(folder.name.removeprefix("aerial_"))
            if folder.name != frame_name(seq) or seq not in self.ids:
                raise ValueError(f"Unexpected station {folder}")
            for path in folder.iterdir():
                if path.name not in tuple(self.faces):
                    if (path / "capture.json").is_file():
                        raise ValueError(f"Unexpected view {path}")
                    continue
                views.verify(
                    path,
                    self.plan[seq - 1],
                    path.name,
                    self.sha,
                    self.settle,
                    deep,
                    condition=self.condition,
                    rgb_encoding=self.rgb_encoding,
                )
                self.accepted.add((seq, path.name))
        return len(self.accepted)

    def adopt_nadirs(self):
        if self.condition is not None or "station_ids" in self.manifest:
            return
        for source in sorted(self.original.glob("aerial_*")):
            seq = int(source.name.removeprefix("aerial_"))
            if not 1 <= seq <= len(self.plan) or source.name != frame_name(seq):
                raise ValueError(f"Unexpected original {source}")
            if (seq, "D") not in self.accepted:
                views.migrate(
                    source,
                    self.folder(seq, "D"),
                    self.plan[seq - 1],
                    self.sha,
                    self.settle,
                    rgb_encoding=self.rgb_encoding,
                )
                self.accepted.add((seq, "D"))
                self.status("adopting nadirs", seq=seq)

    def ready(self, flight):
        info = run.read(flight / "flight.json")
        if (
            info["sha256"] != self.sha
            or info["size"] != SIZE
            or info["settle_ms"] != self.settle
            or info["build"] != self.manifest["build"]
            or info.get("condition") != self.condition
        ):
            raise ValueError(f"Unrecognized flight {flight}")
        seen = set()
        for item in info["records"]:
            seq = int(item["seq"])
            faces = item["faces"]
            if (
                seq not in self.ids
                or seq in seen
                or not faces
                or faces != "".join(f for f in self.faces if f in faces)
                or item != dict(self.plan[seq - 1], faces=faces)
            ):
                raise ValueError(f"Invalid route entry in {flight}")
            seen.add(seq)
            if (flight / "aerial-view" / (frame_name(seq) + ".ready")).is_file():
                yield item

    def publish(self, flight, item):
        seq = int(item["seq"])
        row = self.plan[seq - 1]
        info, observed = views.station(flight, row, item["faces"])
        done = set()
        failures = {}
        for face in item["faces"]:
            folder = self.folder(seq, face)
            if folder.exists():
                views.verify(
                    folder,
                    row,
                    face,
                    self.sha,
                    self.settle,
                    condition=self.condition,
                    rgb_encoding=self.rgb_encoding,
                )
            else:
                try:
                    views.from_checkpoint(
                        flight,
                        folder,
                        row,
                        face,
                        self.sha,
                        self.settle,
                        info,
                        observed,
                        condition=self.condition,
                        rgb_encoding=self.rgb_encoding,
                    )
                except (
                    ValueError,
                    KeyError,
                    AssertionError,
                    FileNotFoundError,
                    views.cv2.error,
                ) as exc:
                    if folder.exists():
                        raise
                    failures[face] = str(exc)
                    continue
            done.add((seq, face))
        return done, failures

    def reconcile(self, flight):
        """Retry live reads after close. Keep individual successful directions."""
        if not (flight / "closed.json").is_file():
            raise RuntimeError(f"Inspect unclosed session {flight}")
        rejected = {}
        for item in self.ready(flight):
            seq = int(item["seq"])
            if all((seq, f) in self.accepted for f in item["faces"]):
                continue
            done, failures = self.publish(flight, item)
            self.accepted.update(done)
            if failures:
                rejected[seq] = failures
                self.failures[seq] = self.failures.get(seq, 0) + 1
                print("Re-flight required", seq, failures, flush=True)
            self.status("checking batch", session=flight.name, seq=seq)
        run.save(flight / "archived.json", {"rejected": rejected, "time": time.time()})

    def fly(self, batch, recover=False):
        runtime = Path(self.manifest["build"]["runtime"])
        flight = run.prepare(
            self.route,
            batch,
            SIZE,
            self.settle,
            runtime,
            spool=self.spool,
            condition=self.condition,
        )
        backup = self.local / flight.name
        details = {
            "session": flight.name,
            "first": int(batch[0]["seq"]),
            "batch": len(batch),
        }
        self.status("starting", **details)
        issue = None
        jobs = {}
        failed = set()
        stopping = False
        with ThreadPoolExecutor(max_workers=2) as pool:

            def collect(block=False):
                if block and jobs:
                    wait(jobs, timeout=15, return_when=FIRST_COMPLETED)
                for task in list(jobs):
                    if not task.done():
                        continue
                    seq = jobs.pop(task)
                    try:
                        done, errors = task.result()
                        self.accepted.update(done)
                    except (
                        OSError,
                        ValueError,
                        KeyError,
                        AssertionError,
                        views.cv2.error,
                        subprocess.SubprocessError,
                    ) as exc:
                        errors = {"station": repr(exc)}
                    if errors:
                        failed.add(seq)
                        print("Retry at close", seq, errors, flush=True)

            def checkpoint(i):
                nonlocal stopping
                collect()
                row = batch[i]
                seq = int(row["seq"])
                jobs[pool.submit(self.publish, flight, row)] = seq
                if (
                    len(failed) >= 4
                    or (self.root / "stop").exists()
                    or shutil.disk_usage(self.root).free < 14 * 1024**3
                ):
                    stopping = True
                    (flight / "stop").touch()
                self.status(
                    "capturing",
                    **details,
                    seq=seq,
                    checkpoint=i + 1,
                    queued=len(jobs),
                    retry=len(failed),
                )

            try:
                run.run(
                    flight,
                    runtime,
                    SIZE,
                    len(batch),
                    local=backup,
                    on_checkpoint=checkpoint,
                )
            except (
                OSError,
                RuntimeError,
                ValueError,
                subprocess.SubprocessError,
            ) as exc:
                issue = str(exc)
                traceback.print_exc()
                print("Flight interrupted", issue, flush=True)
            closed = flight / "closed.json"
            if not closed.is_file():
                raise RuntimeError(f"Session not closed: {flight}, {issue}")
            production.check_restore(backup)
            # Steam may hold a stale GTA running flag after Story Mode closes.
            # Overlap its grace period and idle-only recovery with queued JXL work.
            if recover and not stopping and jobs and not (self.root / "stop").exists():
                self.status("checking batch", **details, queued=len(jobs))
                production.restore_idle_client(recover)
            while jobs:
                self.status("checking batch", **details, queued=len(jobs))
                collect(block=True)
        self.status("checking batch", **details)
        self.reconcile(flight)
        if issue:
            run.save(flight / "interrupted.json", {"reason": issue})
            active = flight / "active-row.txt"
            if active.is_file():
                seq = int(active.read_text().split("_")[-1])
                self.failures[seq] = self.failures.get(seq, 0) + 1
        if stopping:
            raise RuntimeError(
                f"Stopped at a station boundary. Check disk, stop file and {flight}"
            )
        return run.read(closed)["time"]

    def capture(self, token, recover):
        self.local.mkdir(exist_ok=True)
        if not self.profile_path.exists():
            self.manifest = profile(self.manifest, run.read(run.WORK / "build.json"))
            self.protect(token)
            run.save(self.profile_path, self.manifest)
        self.status("scanning")
        self.scan()
        self.adopt_nadirs()
        for flight in sorted(self.spool.glob("flight-*")):
            if not (flight / "archived.json").is_file():
                self.reconcile(flight)
            active = flight / "active-row.txt"
            if (flight / "interrupted.json").is_file() and active.is_file():
                seq = int(active.read_text().split("_")[-1])
                self.failures[seq] = self.failures.get(seq, 0) + 1
        stalls = 0
        while len(self.accepted) < self.total:
            self.status("between flights")
            self.protect(token)
            production.restore_idle_client(recover)
            self.protect(token)
            batch = missing(self.targets, self.accepted, self.failures, self.faces)
            before = len(self.accepted)
            closed = self.fly(batch, recover)
            stalls = stalls + 1 if len(self.accepted) == before else 0
            if stalls >= 2:
                raise RuntimeError(
                    "Two flights made no progress. Inspect launcher and survey logs."
                )
            if len(self.accepted) < self.total:
                time.sleep(min(12, max(0, closed + 12 - time.time())))
        self.finish()
        production.restore_idle_client(recover)
        self.status("complete", index=str(self.catalog / "frames.csv"))

    def finish(self):
        """Read every media hash and camera record back in deterministic order."""
        index = self.catalog / "frames.csv"
        tmp = index.with_suffix(".tmp")
        counts = {f: 0 for f in self.faces}
        sessions = set()
        self.accepted.clear()
        fields = (
            "seq",
            "face",
            "grid_x",
            "grid_y",
            "x",
            "y",
            "z",
            "pitch_deg",
            "yaw_deg",
            "size",
            "fov_deg",
            "session",
            "source",
            "valid",
            "gray_std",
            "depth_m",
            "total_ms",
            "checkpoint",
            "directory",
            "capture_sha256",
        )
        with tmp.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerow(fields)
            for i, row in enumerate(self.targets):
                seq = int(row["seq"])
                if i % 20 == 0:
                    self.status("final readback", checked=len(self.accepted))
                for face in self.faces:
                    folder = self.folder(seq, face)
                    rec = views.verify(
                        folder,
                        row,
                        face,
                        self.sha,
                        self.settle,
                        condition=self.condition,
                        rgb_encoding=self.rgb_encoding,
                    )
                    p = rec["planned"]
                    writer.writerow(
                        [
                            seq,
                            face,
                            p["grid_x"],
                            p["grid_y"],
                            p["world_x_m"],
                            p["world_y_m"],
                            p["camera_world_z_m"],
                            p["pitch_deg"],
                            p["yaw_deg"],
                            SIZE,
                            FOV,
                            rec["session"],
                            rec["source"],
                            rec["valid_fraction"],
                            rec["rgb_std"],
                            rec["median_depth_m"],
                            rec["total_ms"],
                            rec["checkpoint"],
                            folder.relative_to(self.root).as_posix(),
                            run.digest(folder / "capture.json"),
                        ]
                    )
                    sessions.add(rec["session"])
                    counts[face] += 1
                    self.accepted.add((seq, face))
        if len(self.accepted) != self.total or run.digest(self.route) != self.sha:
            raise ValueError("Incomplete or modified route")
        tmp.replace(index)
        result = {
            "verified": len(self.accepted),
            "stations": len(self.targets),
            "counts": counts,
            "sessions": len(sessions),
            "size": SIZE,
            "fov_deg": FOV,
            "spacing_m": STEP,
            "tilt_deg": 35,
            "finished": time.time(),
            "route_sha256": self.sha,
            "frames_sha256": run.digest(index),
        }
        if self.condition is not None:
            result["condition"] = self.condition
        if "rgb_encoding" in self.manifest:
            result["rgb_encoding"] = self.rgb_encoding
        run.save(self.catalog / "complete.json", result)
        print(json.dumps(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--hold-token")
    parser.add_argument("--recover-steam", action="store_true")
    parser.add_argument("--condition", nargs=2, metavar=("HH:MM", "WEATHER"))
    parser.add_argument(
        "--fog-suppression-pct",
        type=int,
        metavar="0..100",
        help="Strength of INT_NO_fogALPHA on a custom flight (default 0)",
    )
    parser.add_argument(
        "--pilot", action="store_true", help="Only the 32 reference cells"
    )
    parser.add_argument("--nadir-only", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--initialize", metavar="GRID_CSV", type=Path)
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    views.cv2.setNumThreads(1)
    if args.fog_suppression_pct is not None and (
        not args.condition or not 0 <= args.fog_suppression_pct <= 100
    ):
        parser.error(
            "--fog-suppression-pct requires --condition and a value from 0 to 100"
        )
    if args.initialize:
        initialize(
            args.root,
            args.initialize,
            condition=run.make_condition(
                *args.condition, fog_suppression_pct=args.fog_suppression_pct or 0
            )
            if args.condition
            else None,
            pilot=args.pilot,
            nadir_only=args.nadir_only,
        )
    elif args.condition or args.pilot or args.nadir_only:
        parser.error("Select condition and coverage only with --initialize")
    survey = Survey(args.root)
    if not args.capture and not args.verify:
        print(f"{survey.scan()} of {survey.total} archived at {survey.root}")
        return
    if os.name == "nt":
        import win32api
        import win32event

        mutex = win32event.CreateMutex(None, False, r"Local\GTAGeoFullAerialSurvey")
        if win32api.GetLastError() == 183 or not mutex:
            raise RuntimeError("Survey controller is already running")
    try:
        if args.verify:
            survey.finish()
            survey.status("complete", index=str(survey.catalog / "frames.csv"))
        else:
            if not args.hold_token:
                parser.error("Missing hold token")
            with worker_speed():
                survey.capture(args.hold_token, args.recover_steam)
    except Exception as exc:
        survey.status("attention", error=str(exc))
        raise


if __name__ == "__main__":
    main()
