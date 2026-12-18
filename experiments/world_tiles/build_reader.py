# SPDX-License-Identifier: GPL-3.0-or-later
"""Build a standalone tile reader without changing the production project or its binaries."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

from static_geometry.__main__ import runtime
from static_geometry.reference import checksum

HERE = Path(__file__).resolve().parent
SOURCE = HERE.parents[1] / "static_geometry" / "extractor"


def build(output, *, csc=None, dependencies=None, source=SOURCE / "Extract.cs", checker=False):
    output = output.resolve()
    code = source.read_text(encoding="utf-8-sig")
    entry = "LandCheck" if checker else "TileTool"
    sources = [HERE / "World.cs"]
    if checker:
        sources.append(HERE / "LandCheck.cs")
    if code.count("class Extract\n{") != 1:
        raise ValueError("Expected the repaired reader's Extract class")
    output.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(dir=output) as temp:
        folder = Path(temp)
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
                shutil.copy2(addition, folder)
            project = folder / f"{entry}.csproj"
            shutil.copy2(SOURCE / "MeshDetail.csproj", project)
            subprocess.run([runtime(), "build", project, "-c", "Release", "-o", output,
                            f"-p:StartupObject={entry}"], check=True)
    provenance = {p.name: checksum(p) for p in
                  [source, *sources, output / f"{entry}.dll", output / "CodeWalker.Core.dll"]}
    manifest = "checker.json" if checker else "reader.json"
    (output / manifest).write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--csc", type=Path, help="Optional Visual Studio Roslyn csc.exe on runtime-only machines")
    parser.add_argument("--dependencies", type=Path, help="MeshDetail directory for --csc")
    parser.add_argument("--source", type=Path, default=SOURCE / "Extract.cs", help="Pinned Extract.cs")
    parser.add_argument("--checker", action="store_true", help="Build the landmass audit utility")
    args = parser.parse_args()
    if bool(args.csc) != bool(args.dependencies):
        parser.error("Supply both --csc and --dependencies or neither")
    build(args.output, csc=args.csc, dependencies=args.dependencies, source=args.source, checker=args.checker)
