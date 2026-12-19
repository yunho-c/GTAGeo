# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a standalone tile reader without changing the production project or its binaries."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from static_geometry.__main__ import runtime
from static_geometry.reference import checksum

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "static_geometry" / "extractor"
V1_SOURCE = "e542d9de65fa2d2d07a56fc9305070d542f13a6c7822924d54726eee098ec993"
V1_REVISION = "0f3969f0193e121fd0c892dfb77a77ee928d7b2b"
V1_WORLD = "dcc1705b696fc252367ef204ff5ff9570d4f06a650d40ce0847649b313e8963b"
V2_SOURCE = "16714564ed467d19187d61198a338c19ea96d4421c8123fe53525bc3137bf431"
V2_REVISION = "91d210f774fb7cebdac03f37bd86cbc9fe4be761"
V3_SOURCE = "766925cf22a9615778016c43e722ac0fcf3d412d63555e69988e228b79b11018"
V3_REVISION = "1c94e4b6073d41771826a67a8632a46582ebf18d"


def build(output, *, csc=None, dependencies=None, source=SOURCE / "Extract.cs", checker=False,
          station_checker=False, recovery=False):
    output = output.resolve()
    code = source.read_text(encoding="utf-8-sig")
    if recovery:
        entry, sources = "Recovery", [HERE / "Recovery.cs"]
    elif station_checker:
        entry, sources = "StationCheck", [HERE / "StationCheck.cs"]
    elif checker:
        entry, sources = "LandCheck", [HERE / "World.cs", HERE / "LandCheck.cs"]
    else:
        entry, sources = "TileTool", [HERE / "World.cs"]
    if code.count("class Extract\n{") != 1:
        raise ValueError("Expected the repaired reader's Extract class")
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        folder = Path(temp)
        # Windows checkouts can use CRLF. Match the text as compiled and keep
        # the exact on-disk hash in the output manifest.
        digest = hashlib.sha256(code.encode("utf-8")).hexdigest()
        revision = {V1_SOURCE: V1_REVISION, V2_SOURCE: V2_REVISION, V3_SOURCE: V3_REVISION}.get(digest)
        if revision:
            if (recovery and revision != V3_REVISION) or (station_checker and revision == V1_REVISION):
                raise ValueError(f"{entry} requires a newer extractor")
            # Pin the partial class extensions to the extractor they were built with.
            for addition in sources:
                data = subprocess.check_output(["git", "show", f"{revision}:experiments/world_tiles/{addition.name}"],
                                               cwd=HERE)
                (folder / addition.name).write_bytes(data)
            sources = [folder / p.name for p in sources]
        partial = folder / "Extract.cs"
        partial.write_text(code.replace("class Extract\n{", "partial class Extract\n{"), encoding="utf8")
        if csc:
            # A runtime-only machine can use the same .NET 9 libraries as its pinned reader.
            runtime_list = subprocess.check_output([runtime(), "--list-runtimes"], text=True)
            candidates = [line.split(" ", 2) for line in runtime_list.splitlines()
                          if line.startswith("Microsoft.NETCore.App 9.")]
            if not candidates:
                raise ValueError("Install the x64 .NET 9 runtime")
            _, version, base = candidates[-1]
            libraries = Path(base.strip("[]")) / version
            refs = sorted(p for p in libraries.glob("*.dll") if p.name.startswith("System.")
                          and not p.name.endswith(".Native.dll"))
            refs.extend(libraries / name for name in ("netstandard.dll", "mscorlib.dll", "Microsoft.CSharp.dll"))
            for name in ("CodeWalker.Core.dll", "SharpDX.dll", "SharpDX.Mathematics.dll"):
                refs.append(Path(shutil.copy2(dependencies / name, output)))
            shutil.copy2(dependencies / "MeshDetail.runtimeconfig.json", output / f"{entry}.runtimeconfig.json")
            response = folder / "refs.rsp"
            response.write_text("".join(f'/r:"{p}"\n' for p in refs), encoding="utf8")
            subprocess.run([csc, "/nologo", "/noconfig", "/nostdlib+", "/langversion:latest", "/target:exe",
                            "/optimize+", "/platform:x64", f"/main:{entry}", f"@{response}",
                            f"/out:{output / entry}.dll", partial, *sources], check=True)
        else:
            for addition in sources:
                if addition.parent != folder:
                    shutil.copy2(addition, folder)
            project = folder / f"{entry}.csproj"
            shutil.copy2(SOURCE / "MeshDetail.csproj", project)
            subprocess.run([runtime(), "build", project, "-c", "Release", "-o", output,
                            f"-p:StartupObject={entry}"], check=True)
        provenance = {p.name: checksum(p) for p in
                      [source, *sources, output / f"{entry}.dll", output / "CodeWalker.Core.dll"]}
    manifest = "reader.json" if entry == "TileTool" else "checker.json"
    (output / manifest).write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--csc", type=Path, help="Optional Visual Studio Roslyn csc.exe on runtime-only machines")
    parser.add_argument("--dependencies", type=Path, help="MeshDetail directory for --csc")
    parser.add_argument("--source", type=Path, default=SOURCE / "Extract.cs", help="Pinned Extract.cs")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--checker", action="store_true", help="Build the landmass audit utility")
    mode.add_argument("--station-checker", action="store_true", help="Build the independent archive geometry check")
    mode.add_argument("--recovery", action="store_true", help="Inspect missing placements from the original v2 atlas")
    args = parser.parse_args()
    if bool(args.csc) != bool(args.dependencies):
        parser.error("Supply both --csc and --dependencies or neither")
    build(args.output, csc=args.csc, dependencies=args.dependencies, source=args.source,
          checker=args.checker, station_checker=args.station_checker, recovery=args.recovery)
