"""Isolated, restartable O16W aerial sessions. Runs only explicitly selected routes."""

import argparse
import csv
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = Path(os.environ.get("LOCALAPPDATA", ".")) / "GTAGeo"
DAY = BASE / "static-daylight-20261219"
SYNC = Path(
    "E:/GTAGeo-data/road-runs/20m/static-daylight-20261219/catalog/settle-1s-sync6-v1"
)
WORK = BASE / "aerial-pilot-20261222"


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, content):
    tmp = path.with_suffix(".writing")
    tmp.write_text(json.dumps(content, indent=2, allow_nan=False), encoding="utf-8")
    # A Windows status reader can temporarily deny FILE_SHARE_DELETE. Keep
    # publication atomic and let it close before interrupting a flight.
    for attempt in range(9):
        try:
            tmp.replace(path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 8:
                raise
            time.sleep(min(0.01 * 2**attempt, 0.25))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        result = list(csv.DictReader(stream))
    ids = set()
    for r in result:
        i = int(r["seq"])
        x, y, z, fov = (
            float(r[k])
            for k in ("world_x_m", "world_y_m", "camera_world_z_m", "fov_deg")
        )
        if (
            i < 1
            or i in ids
            or not (-4224 <= x <= 5376 and -4736 <= y <= 8576)
            or not (0 < z < 1500 and 20 <= fov <= 100)
            or tuple(float(r[k]) for k in ("pitch_deg", "roll_deg", "yaw_deg"))
            != (-90, 0, 0)
        ):
            raise ValueError(f"Invalid or duplicated nadir camera {i}")
        ids.add(i)
    if not result:
        raise ValueError("Empty flight plan")
    return result


def replace_once(text, old, new):
    if text.count(old) != 1:
        raise ValueError(f"Unexpected recorder version at {old!r}")
    return text.replace(old, new)


def tune_worker(dest):
    """Adapt only the private aerial copy of the pinned direct capture worker."""
    if dest.resolve().parent != WORK.resolve() or not dest.name.startswith("recorder-"):
        raise ValueError("Expected a private aerial recorder")
    depth, color = dest / "direct_depth.py", dest / "direct_rgb.py"
    for path in (depth, color):
        if path.is_symlink() or digest(path) != digest(DAY / "runtime" / path.name):
            raise ValueError(f"Unexpected worker source {path}")
    # The file notification may arrive before the D3D writer releases the
    # renamed frame on Windows. Retry only sharing errors on that same token.
    code = replace_once(
        depth.read_text(encoding="utf-8-sig"),
        "    rgb, fmt, depth, stencil, projection = unpack_frame(frame, size)",
        """    import time
    for attempt in range(9):
        try:
            rgb, fmt, depth, stencil, projection = unpack_frame(frame, size)
            break
        except PermissionError:
            if attempt == 8:
                raise
            time.sleep(min(0.01 * 2**attempt, 0.25))""",
    )
    line = "    bgr = cv2.cvtColor(image, conversion)"
    rgb = replace_once(
        color.read_text(encoding="utf-8-sig"),
        line,
        line
        + """
    if destination.suffix == '.bmp':
        if not cv2.imwrite(str(destination), bgr):
            raise OSError(f'Could not encode {destination}')
        return""",
    )
    for path, contents in ((depth, code), (color, rgb)):
        compile(contents, str(path), "exec")
    for path, contents in ((depth, code), (color, rgb)):
        staged = path.with_suffix(".writing")
        staged.write_text(contents, encoding="utf-8")
        staged.replace(path)


def build():
    """Build against the existing private direct-depth installation without changing it."""
    dest = WORK / ("recorder-" + str(time.time_ns()))
    shutil.copytree(
        DAY / "runtime", dest, ignore=shutil.ignore_patterns("obj", "__pycache__")
    )
    tune_worker(dest)
    mod = dest / "mod"
    # A decorated window can be limited by the monitor's maximum tracking size.
    launcher = dest / "generate_data.py"
    launch = launcher.read_text(encoding="utf-8-sig")
    launch = replace_once(
        launch,
        "'-width', resolution, '-height', resolution]",
        "'-width', resolution, '-height', resolution]\n"
        "            if resolution == '2048': steam_args.append('-borderless')",
    )
    launcher.write_text(launch, encoding="utf-8")
    hashes = read(SYNC / "profile.json")["sha256"]
    for name in ("DataGenerator.cs", "StaticSceneGuard.cs"):
        if digest(SYNC / name) != hashes["mod/" + name]:
            raise ValueError("Sync6 source mismatch")
        shutil.copy2(SYNC / name, mod / name)
    script = mod / "DataGenerator.cs"
    code = script.read_text(encoding="utf-8-sig")
    code = replace_once(
        code,
        "public static class DataGenerator",
        "public static partial class DataGenerator",
    )
    code = replace_once(
        code,
        "public Camera Active { get; private set; }",
        "public Camera Active { get; set; }",
    )
    marker = "private void CaptureMapPanoramas()\n        {"
    code = replace_once(
        code,
        marker,
        marker
        + """
            if (File.Exists(Path.Combine(GlobalConfig.Config.Paths.Data, "aerial-route.tsv")))
            {
                DataGenerator.CaptureSurvey(gameState);
                return;
            }""",
    )
    script.write_text(code, encoding="utf-8-sig")
    shutil.copy2(HERE / "AerialSurvey.cs", mod / "AerialSurvey.cs")
    proj = mod / "DataGeneration.csproj"
    inc = '<Compile Include="DataGenerator.cs" />'
    proj.write_text(
        replace_once(
            proj.read_text(encoding="utf-8-sig"),
            inc,
            inc + '\n    <Compile Include="AerialSurvey.cs" />',
        ),
        encoding="utf-8",
    )
    config = tomllib.loads((dest / "template.toml").read_text())
    build_exe = Path(config["Paths"]["VS"]) / "MSBuild/Current/Bin/MSBuild.exe"
    subprocess.run(
        [
            build_exe,
            proj,
            "/t:Rebuild",
            "/p:Configuration=Release",
            "/p:Platform=x64",
            "/p:GTAVDir=" + config["Paths"]["GTAV"],
            "/verbosity:quiet",
            "/nologo",
        ],
        check=True,
        cwd=mod,
    )
    save(
        WORK / "build.json",
        {
            "runtime": str(dest),
            "source": digest(HERE / "AerialSurvey.cs"),
            "dll": digest(mod / "bin/x64/Release/DataGeneration.dll"),
        },
    )
    print("Built", dest)


def make_condition(clock, weather, *, fog_suppression_pct=0):
    """Custom flights keep the native atmosphere unless suppression is requested."""
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock, re.ASCII):
        raise ValueError("Expected a 24-hour HH:MM clock")
    weather = weather.upper()
    # Native SET_WEATHER_TYPE_NOW_PERSIST tokens from the recorder configuration.
    if weather not in {
        "EXTRASUNNY",
        "CLEAR",
        "CLOUDS",
        "OVERCAST",
        "SMOG",
        "FOGGY",
        "RAIN",
    }:
        raise ValueError(f"Unsupported aerial weather {weather}")
    if type(fog_suppression_pct) is not int or not 0 <= fog_suppression_pct <= 100:
        raise ValueError("Fog suppression must be an integer percentage from 0 to 100")
    settings = {"time": clock + ":00", "weather": weather, "preserve_atmosphere": True}
    if fog_suppression_pct:
        settings.update(
            preserve_atmosphere=False, fog_suppression_pct=fog_suppression_pct
        )
    return settings


def observed_weather(text):
    """ScriptHookVDotNet reports the game's RAIN preset as Raining."""
    name = text.upper()
    return "RAIN" if name == "RAINING" else name


def condition_line(condition):
    clock, weather = condition["time"][:5], condition["weather"]
    pct = condition.get("fog_suppression_pct", 0)
    if make_condition(clock, weather, fog_suppression_pct=pct) != condition:
        raise ValueError("Invalid survey condition")
    return "\t".join([clock, weather] + ([str(pct)] if pct else [])) + "\n"


def prepare(route, plan, size, settle, runtime, *, spool=None, condition=None):
    grouped = any("faces" in p for p in plan)
    if grouped:
        for p in plan:
            faces = p.get("faces", "")
            if not faces or faces != "".join(f for f in "DNESW" if f in faces):
                raise ValueError("Expected a nonempty ordered subset of DNESW")
    if condition is not None:
        line = condition_line(condition)
    folder = (spool or WORK) / ("flight-" + str(size) + "-" + str(time.time_ns()))
    for sub in ("logs", "aerial-view"):
        (folder / sub).mkdir(parents=True)
    template = (runtime / "template.toml").read_text()
    template = template.replace(
        tomllib.loads(template)["Paths"]["Data"], folder.as_posix()
    )
    template = replace_once(
        template,
        "[Generation]",
        """[Generation]
MapPanoramasGroundOnly = true
StaticScene = true
ZeroWind = true""",
    )
    template = re.sub(
        r"(?m)^Resolution\s*=\s*\d+\s*$", f"Resolution = {size}", template
    )
    # The TSV drives each camera. Keep the fallback in the session config
    # consistent for uniform routes as well.
    angles = {float(p["fov_deg"]) for p in plan}
    if len(angles) == 1:
        template = re.sub(
            r"(?m)^AerialFOV\s*=\s*[\d.]+\s*$",
            f"AerialFOV = {next(iter(angles))}",
            template,
        )
    if grouped:
        # direct_rgb uses imwrite. Pass all color samples to the JXL encoder
        # without the legacy JPEG quantization and chroma subsampling.
        template = replace_once(template, "'_rgb.jpg'", "'_rgb.bmp'")
    cfg = tomllib.loads(template)
    gen = cfg["Generation"]
    if not (
        gen["Resolution"] == size
        and gen["DirectDepthMode"] == "capture"
        and all(
            gen[k]
            for k in (
                "GenerateRGB",
                "GenerateDepth",
                "GenerateStencil",
                "ExportOpenCVCameras",
            )
        )
        and Path(cfg["Paths"]["DataAerialView"]) == folder / "aerial-view"
    ):
        raise ValueError("Invalid capture profile")
    (folder / "config.local.toml").write_text(template, encoding="utf-8")
    if condition is not None:
        (folder / "aerial-condition.tsv").write_text(line, encoding="ascii")
    save(
        folder / "flight.json",
        {
            "plan": str(route.resolve()),
            "sha256": digest(route),
            "size": size,
            "settle_ms": settle,
            "records": plan,
            **({"condition": condition} if condition is not None else {}),
            "build": read(WORK / "build.json"),
            "worker_sha256": {
                name: digest(runtime / name)
                for name in ("direct_rgb.py", "direct_depth.py", "generate_data.py")
            },
        },
    )
    with (folder / "aerial-route.tsv").open("w", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        for p in plan:
            writer.writerow(
                [
                    int(p["seq"]),
                    *(
                        float(p[k])
                        for k in (
                            "world_x_m",
                            "world_y_m",
                            "camera_world_z_m",
                            "fov_deg",
                        )
                    ),
                    size,
                    settle,
                    *([p["faces"]] if grouped else []),
                ]
            )
    return folder


def deploy(atlas, folder, size):
    # Existing installation keeps backups and restores only its own deployed files.
    atlas.deploy(folder)
    manifest = atlas.ROOT / "game-backup/deployed.json"
    hashes = read(manifest)
    xml = next(Path(name) for name in hashes if name.endswith("settings.xml"))
    if digest(xml) != hashes[str(xml)]:
        raise RuntimeError("Game settings changed during deployment")
    updated = xml.read_bytes()
    for key in (b"ScreenWidth", b"ScreenHeight"):
        updated, count = re.subn(
            b"(<" + key + b' value=")1024(")',
            lambda m: m[1] + str(size).encode() + m[2],
            updated,
        )
        if count != 1:
            raise RuntimeError("Missing resolution setting")
    if size == 2048:
        updated = replace_once(updated, b'<Windowed value="1"', b'<Windowed value="2"')
    if updated != xml.read_bytes():
        tmp = manifest.parent / "aerial-settings.xml"
        tmp.write_bytes(updated)
        tmp.replace(xml)
        hashes[str(xml)] = digest(xml)
        save(manifest, hashes)


def run(folder, runtime, size, count, *, local=None, on_checkpoint=None):
    import winreg

    spec = importlib.util.spec_from_file_location(
        "aerial_atlas", DAY / "controller/data/atlas-ops/atlas.py"
    )
    atlas = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(atlas)
    # Backups and the settings swap stay on the system drive even if the
    # large frame buffers and the worker's spool live on another volume.
    atlas.ROOT, atlas.RUNTIME = local or folder, runtime
    atlas.ROOT.mkdir(parents=True, exist_ok=True)
    locks = [
        atlas.singleton(name)
        for name in ("Capture", "GroundAugmentationPilot", "Augmentation20261211")
    ]
    if not all(locks) or atlas.api().Win32_Process(Name="GTA5.exe"):
        raise RuntimeError("An existing capture or game is active")
    if not (DAY / "complete.json").exists() and (
        not (DAY / "hold").is_file()
        or read(DAY / "dispatch.json")["state"]
        not in ("paused", "paused after batch", "complete")
    ):
        raise RuntimeError("The daylight recorder needs to be idle and held")
    if not atlas.api().Win32_Process(Name="steam.exe"):
        raise RuntimeError("Open the signed-in Steam session")
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\Apps\271590"
    ) as key:
        if winreg.QueryValueEx(key, "Running")[0]:
            raise RuntimeError(
                "Steam still reports GTA running. Wait for it to close before launching."
            )
    worker = None
    started = time.time()
    try:
        deploy(atlas, folder, size)
        with (folder / "logs/launcher.log").open("ab") as log:
            worker = subprocess.Popen(
                [
                    sys.executable,
                    "-B",
                    "-u",
                    runtime / "generate_data.py",
                    "--capture-map",
                    "--startup-timeout",
                    "230",
                ],
                cwd=folder,
                stdout=log,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        save(folder / "launch.json", {"pid": worker.pid, "time": started})
        print("Started", folder, flush=True)
        seen, progress = 0, time.monotonic()
        while True:
            if (folder / "survey.error").exists():
                raise RuntimeError((folder / "survey.error").read_text())
            n = sum(1 for _ in (folder / "aerial-view").glob("*.ready"))
            if n != seen:
                if on_checkpoint:
                    for index in range(seen, n):
                        on_checkpoint(index)
                seen, progress = n, time.monotonic()
                print(time.strftime("%H:%M:%S"), size, n, "/", count, flush=True)
            if (folder / "survey.done").exists():
                # The last rename can race the count immediately above.
                n = sum(1 for _ in (folder / "aerial-view").glob("*.ready"))
                if n != count:
                    raise RuntimeError("Survey stopped early")
                if on_checkpoint:
                    for index in range(seen, n):
                        on_checkpoint(index)
                rows_done = read(folder / "flight.json")["records"]
                save(
                    folder / "captured.json",
                    {
                        "time": time.time(),
                        "stations": n,
                        "views": sum(len(r.get("faces", "D")) for r in rows_done),
                    },
                )
                break
            if worker.poll() is not None:
                raise RuntimeError(f"Recorder stopped, see {folder}/logs/launcher.log")
            if (folder / ".battery-pause").exists():
                progress = time.monotonic()
            if time.monotonic() - progress > (125 if seen else 370):
                raise TimeoutError(f"Recorder stalled at {seen}. See {folder}")
            time.sleep(0.4)
    finally:
        if worker is not None:
            game = atlas.owned_game(folder)
            if game:
                game.Terminate()
            worker.wait(timeout=300)
        if not atlas.api().Win32_Process(Name="GTA5.exe"):
            atlas.restore_deployment()
            save(folder / "closed.json", {"time": time.time()})
    print("Closed", folder, flush=True)


def main():
    arg = argparse.ArgumentParser(description=__doc__)
    arg.add_argument("--build", action="store_true")
    arg.add_argument("--plan", type=Path)
    arg.add_argument("--size", choices=(1024, 2048), type=int, default=1024)
    arg.add_argument("--settle-ms", type=int, default=1500)
    arg.add_argument("--first", type=int, default=1)
    arg.add_argument("--limit", type=int, default=288)
    arg.add_argument("--capture", action="store_true")
    arg.add_argument(
        "--output", type=Path, help="Verify and archive the completed flight here"
    )
    args = arg.parse_args()
    if args.output and not args.capture:
        arg.error("--output needs --capture")
    if not (
        1000 <= args.settle_ms <= 10000 and 1 <= args.limit <= 288 and args.first >= 1
    ):
        arg.error(
            "Expected a 1–10 second settle, a positive first row and 1–288 frames"
        )
    if args.build:
        build()
    if args.plan:
        manifest = read(WORK / "build.json")
        runtime = Path(manifest["runtime"])
        if manifest["source"] != digest(HERE / "AerialSurvey.cs") or manifest[
            "dll"
        ] != digest(runtime / "mod/bin/x64/Release/DataGeneration.dll"):
            raise ValueError("Rebuild after source or assembly changes")
        plan = rows(args.plan)[args.first - 1 : args.first - 1 + args.limit]
        if not plan:
            arg.error("No selected poses")
        folder = prepare(args.plan, plan, args.size, args.settle_ms, runtime)
        print("Prepared", folder, flush=True)
        if args.capture:
            run(folder, runtime, args.size, len(plan))
            if args.output:
                if __package__:
                    from .archive import archive
                else:
                    from archive import archive
                archive(folder, args.output)
    elif not args.build or args.capture:
        arg.error("A plan is required")


if __name__ == "__main__":
    main()
