"""Resumable, offline 2048 px aerial capture for a validated 128 m route.

Run after the benchmark has finished. This never creates or removes a daylight
hold. Live publication accepts only .ready frames. Each launch has an isolated
spool, and the final readback checks file hashes, camera records and the route.
"""

import argparse
import csv
import json
import math
import os
import shutil
import subprocess
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

if __package__:
    from . import archive, run
else:
    import archive
    import run

SIZE = 2048
FOV = 60
STEP = 128
LIMIT = 288


def validate_plan(route):
    rows = run.rows(route)
    cells = set()
    for i, r in enumerate(rows, 1):
        cell = int(r["grid_x"]), int(r["grid_y"])
        if (
            int(r["seq"]) != i
            or cell in cells
            or int(r["grid_m"]) != STEP
            or int(r["square_px"]) != SIZE
            or float(r["fov_deg"]) != FOV
            or (float(r["world_x_m"]), float(r["world_y_m"]))
            != tuple((v + 0.5) * STEP for v in cell)
            or (float(r["camera_world_z_m"]) - float(r["max_surface_z_m"]))
            * math.tan(math.pi / 6)
            < 0.625 * STEP - 0.001
        ):
            raise ValueError(f"Route mismatch at row {i}")
        cells.add(cell)
    return rows


def check_record(rec, row, sha, settle):
    if (
        rec["planned"] != row
        or rec["plan_sha256"] != sha
        or rec["size"] != SIZE
        or rec["seq"] != int(row["seq"])
        or rec["settle_ms"] != settle
        or rec["observed"]["time"] != "11:00:00"
        or rec["observed"]["weather"].lower() != "extrasunny"
        or float(rec["observed"]["FOV"]) != FOV
        or not 0 < rec["valid_fraction"] <= 1
        or not rec["rgb_std"] > 0
    ):
        raise ValueError(f"Frame does not match the survey at row {row['seq']}")
    archive.check_pose(rec["camera"], row, SIZE)


def check_restore(local):
    manifest = local / "game-backup/deployed.json"
    if not manifest.is_file():
        raise RuntimeError(f"No deployment record at {local}")
    for name in run.read(manifest):
        p = Path(name)
        original = manifest.parent / p.name
        if original.is_file():
            if not p.is_file() or run.digest(original) != run.digest(p):
                raise RuntimeError(f"External change or unrecovered backup at {name}")
        elif p.exists() or not (manifest.parent / (p.name + ".absent")).is_file():
            raise RuntimeError(f"Unexpected file at {name}")


def process_list():
    import wmi

    return wmi.WMI().query(
        "SELECT Name,ProcessId,CommandLine,ExecutablePath FROM Win32_Process"
    )


def busy(procs):
    for p in procs:
        name = p.Name.lower()
        cmd = (p.CommandLine or "").lower()
        if (
            name
            in (
                "gta5.exe",
                "playgtav.exe",
                "gtavlauncher.exe",
                "launcher.exe",
                "launcherpatcher.exe",
            )
            or "steamapps\\common\\" in (p.ExecutablePath or "").lower()
            or name in ("htp_worker.exe", "gpu_worker.exe")
            or (
                name in ("python.exe", "pythonw.exe", "pwsh.exe", "powershell.exe")
                and any(
                    term in cmd
                    for term in ("campaign.py", "runs/repeat8", "shape_hybrid\\build\\")
                )
            )
        ):
            return name
    return None


def steam_running():
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\Apps\271590"
    ) as app:
        return bool(winreg.QueryValueEx(app, "Running")[0])


def restore_idle_client(allow_restart):
    """Recover a stale GTA flag only if no other Steam game or benchmark is active."""
    import winreg

    def client():
        procs = process_list()
        active = busy(procs)
        if active:
            raise RuntimeError(f"Active game, launcher or benchmark: {active}")
        return [p for p in procs if p.Name.lower() == "steam.exe"]

    for _ in range(20):
        if not steam_running():
            return
        time.sleep(1)
    if not allow_restart:
        raise RuntimeError("Steam has not released GTA")
    steam = client()
    if len(steam) != 1 or not steam[0].ExecutablePath:
        raise RuntimeError("Expected one idle Steam client")
    base = r"Software\Valve\Steam"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base) as root:
        if winreg.QueryValueEx(root, "RunningAppID")[0] != 271590:
            raise RuntimeError("Unexpected Steam activity")
        with winreg.OpenKey(root, "Apps") as apps:
            for i in range(winreg.QueryInfoKey(apps)[0]):
                key = winreg.EnumKey(apps, i)
                if key == "271590":
                    continue
                with winreg.OpenKey(apps, key) as app:
                    try:
                        if winreg.QueryValueEx(app, "Running")[0]:
                            raise RuntimeError("Another Steam app is running")
                    except FileNotFoundError:
                        pass
    exe = steam[0].ExecutablePath
    if not steam_running():
        return
    print("Restarting idle Steam client after stale GTA flag", flush=True)
    subprocess.Popen([exe, "-shutdown"], creationflags=subprocess.CREATE_NO_WINDOW)
    for _ in range(60):
        time.sleep(1)
        if not any(p.Name.lower() == "steam.exe" for p in process_list()):
            break
    else:
        raise RuntimeError("Steam did not exit cleanly")
    subprocess.Popen([exe, "-silent"], creationflags=subprocess.CREATE_NO_WINDOW)
    time.sleep(20)
    if not client() or steam_running():
        raise RuntimeError("Steam not ready after restart")


def frame_name(seq):
    return f"aerial_{seq:07d}"


class Survey:
    def __init__(self, root):
        self.root = root.resolve()
        self.local = run.BASE / self.root.name
        self.catalog = self.root / "catalog"
        self.manifest = run.read(self.catalog / "plan.json")
        self.route = self.catalog / self.manifest["route"]
        self.sha = run.digest(self.route)
        self.plan = validate_plan(self.route)
        self.settle = self.manifest["settle_ms"]
        if (
            self.sha != self.manifest["sha256"]
            or len(self.plan) != self.manifest["count"]
            or not 1000 <= self.settle <= 10000
        ):
            raise ValueError("Unexpected survey plan")
        self.spool = self.root / "sessions"
        self.dest = self.root / str(SIZE)
        self.accepted = {}
        self.failures = {}
        self.start = time.time()

    def status(self, state, **data):
        run.save(
            self.root / "status.json",
            dict(
                state=state,
                updated=time.time(),
                pid=os.getpid(),
                since=self.start,
                verified=len(self.accepted),
                planned=len(self.plan),
                remaining=len(self.plan) - len(self.accepted),
                **data,
            ),
        )

    def scan(self, deep=False):
        self.accepted.clear()
        for folder in sorted(self.dest.glob("aerial_*")):
            rec = archive.verify(folder) if deep else run.read(folder / "capture.json")
            seq = rec["seq"]
            if not 1 <= seq <= len(self.plan) or frame_name(seq) != folder.name:
                raise ValueError(f"Unknown frame {folder}")
            check_record(rec, self.plan[seq - 1], self.sha, self.settle)
            self.accepted[seq] = rec
            if deep and len(self.accepted) % 100 == 0:
                self.status("final readback", checked=len(self.accepted))
        return len(self.accepted)

    def protect(self, token):
        hold = run.DAY / "hold"
        if not hold.is_file() or hold.read_text() != token:
            raise RuntimeError("Daylight hold ownership changed")
        if (self.root / "stop").exists():
            raise RuntimeError("Survey stop requested")
        active = busy(process_list())
        if active:
            raise RuntimeError(f"Active game, launcher or benchmark: {active}")
        if (
            shutil.disk_usage(self.root).free < 15 * 1024**3
            or shutil.disk_usage(self.local).free < 4 * 1024**3
        ):
            raise RuntimeError("Insufficient storage")
        build = self.manifest["build"]
        if (
            build != run.read(run.WORK / "build.json")
            or build["source"] != run.digest(run.HERE / "AerialSurvey.cs")
            or build["dll"]
            != run.digest(
                Path(build["runtime"]) / "mod/bin/x64/Release/DataGeneration.dll"
            )
            or self.sha != run.digest(self.route)
        ):
            raise RuntimeError("Camera plan or recorder changed")

    def fly(self, batch):
        runtime = Path(self.manifest["build"]["runtime"])
        folder = run.prepare(
            self.route, batch, SIZE, self.settle, runtime, spool=self.spool
        )
        backup = self.local / folder.name
        self.status(
            "starting", session=folder.name, first=batch[0]["seq"], batch=len(batch)
        )
        print(time.ctime(), folder, len(batch), flush=True)

        def publish(i):
            try:
                (rec,) = archive.archive(folder, self.root, checkpoint=i)
                check_record(rec, batch[i], self.sha, self.settle)
                self.accepted[rec["seq"]] = rec
                self.status(
                    "capturing",
                    session=folder.name,
                    seq=rec["seq"],
                    batch=len(batch),
                    checkpoint=i + 1,
                )
            except (
                OSError,
                ValueError,
                KeyError,
                AssertionError,
                archive.cv2.error,
            ) as exc:
                print(
                    "Retry publication after close:",
                    batch[i]["seq"],
                    repr(exc),
                    flush=True,
                )

        issue = None
        with ThreadPoolExecutor(max_workers=1) as pool:
            try:
                run.run(
                    folder,
                    runtime,
                    SIZE,
                    len(batch),
                    local=backup,
                    on_checkpoint=lambda i: pool.submit(publish, i),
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
        if not (folder / "closed.json").exists():
            raise RuntimeError(f"Session not closed: {folder}, {issue}")
        check_restore(backup)
        self.status("checking batch", session=folder.name)
        if (folder / "metadata.csv").is_file():
            self.reconcile(folder)
        if issue:
            run.save(folder / "interrupted.json", {"reason": issue})
            marker = folder / "active-row.txt"
            if marker.is_file():
                seq = int(marker.read_text().split("_")[-1])
                if seq not in self.accepted:
                    self.failures[seq] = self.failures.get(seq, 0) + 1
        return folder

    def reconcile(self, folder):
        rejected = {}
        for rec in archive.archive(folder, self.root, rejected=rejected):
            seq = rec["seq"]
            check_record(rec, self.plan[seq - 1], self.sha, self.settle)
            self.accepted[seq] = rec
        for seq, reason in rejected.items():
            self.failures[seq] = self.failures.get(seq, 0) + 1
            print("Re-flight required", seq, reason, flush=True)

    def capture(self, token, recover):
        import win32api
        import win32event

        mutex = win32event.CreateMutex(None, False, r"Local\GTAGeoFullAerialSurvey")
        if win32api.GetLastError() == 183 or not mutex:
            raise RuntimeError("Survey controller is already running")
        self.local.mkdir(exist_ok=True)
        self.scan()
        for flight in sorted(self.spool.glob("flight-*")):
            if not (flight / "closed.json").exists():
                raise RuntimeError(f"Check previous deployment: {flight}")
            if (flight / "metadata.csv").is_file() and not (
                self.dest / (flight.name + ".json")
            ).exists():
                self.reconcile(flight)
        stalls = 0
        while len(self.accepted) < len(self.plan):
            self.status("between flights")
            self.protect(token)
            restore_idle_client(recover)
            self.protect(token)
            todo = [r for r in self.plan if int(r["seq"]) not in self.accepted]
            todo.sort(key=lambda r: self.failures.get(int(r["seq"]), 0))
            before = len(self.accepted)
            self.fly(todo[:LIMIT])
            stalls = stalls + 1 if len(self.accepted) == before else 0
            if stalls >= 2:
                raise RuntimeError(
                    "Two flights made no progress. Inspect launcher and survey logs."
                )
            if len(self.accepted) < len(self.plan):
                time.sleep(12)
        self.finish()

    def finish(self):
        if self.scan(deep=True) != len(self.plan):
            raise RuntimeError("Incomplete survey")
        records = []
        for seq, rec in sorted(self.accepted.items()):
            p = rec["planned"]
            records.append(
                {
                    "seq": seq,
                    "grid_x": p["grid_x"],
                    "grid_y": p["grid_y"],
                    "x": p["world_x_m"],
                    "y": p["world_y_m"],
                    "z": p["camera_world_z_m"],
                    "size": SIZE,
                    "fov_deg": FOV,
                    "session": rec["session"],
                    "valid": rec["valid_fraction"],
                    "gray_std": rec["rgb_std"],
                    "depth_m": rec["median_depth_m"],
                    "total_ms": rec["total_ms"],
                    "checkpoint": rec["checkpoint"],
                    "directory": f"{SIZE}/{frame_name(seq)}",
                    "capture_sha256": run.digest(
                        self.dest / frame_name(seq) / "capture.json"
                    ),
                }
            )
        index = self.catalog / "frames.csv"
        with index.with_suffix(".tmp").open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
        index.with_suffix(".tmp").replace(index)
        result = {
            "verified": len(records),
            "sessions": len({r["session"] for r in records}),
            "size": SIZE,
            "fov_deg": FOV,
            "spacing_m": STEP,
            "finished": time.time(),
            "route_sha256": self.sha,
            "frames_sha256": run.digest(index),
        }
        run.save(self.catalog / "complete.json", result)
        self.status("complete", index=str(index))
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--hold-token")
    parser.add_argument(
        "--recover-steam",
        action="store_true",
        help="Restart idle Steam only for a stale GTA running flag.",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--capture", action="store_true")
    mode.add_argument("--verify", action="store_true")
    args = parser.parse_args()
    archive.cv2.setNumThreads(1)
    s = Survey(args.root)
    if args.capture:
        if not args.hold_token:
            parser.error("Missing hold token")
        try:
            s.capture(args.hold_token, args.recover_steam)
        except Exception as error:
            s.status("attention", error=str(error))
            raise
    elif args.verify:
        s.finish()
    else:
        print(f"{s.scan()} of {len(s.plan)} present at {s.root}")
