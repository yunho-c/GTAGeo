# SPDX-License-Identifier: GPL-3.0-or-later
"""Build or verify GTAGeo's static High geometry without launching the game."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess

from .inputs import collect
from .reference import Reference

ROOT = Path(__file__).resolve().parents[1]


def runtime():
    local = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "dotnet/x64/dotnet.exe"
    if local.is_file():
        return local
    return Path(shutil.which("dotnet") or "dotnet")


def shader_table():
    module = importlib.util.find_spec("szio")
    if not module:
        raise ValueError("Install static_geometry/requirements.txt or pass --shaders")
    return Path(module.origin).parent / "gta5/Shaders.xml"


def main(argv=None, *, build_prog=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify", help="Check an existing index, streams, textures and products offline")
    verify.add_argument("root", type=Path)
    make = commands.add_parser("build", help="Add metadata rows or atlas captures to a static reference")
    if build_prog:
        make.prog = build_prog
    make.add_argument("inputs", type=Path, nargs="*", help="Run, metadata.csv, atlas, station or capture.json")
    make.add_argument("--config", type=Path, default=ROOT / "config.toml")
    make.add_argument("--output", type=Path, help="Default is static-geometry under Paths.Data")
    make.add_argument("--folder", action="append", help="Metadata subfolder to include. Repeat for more folders.")
    make.add_argument("--radius", type=float, default=45., help="Search radius in metres (default 45)")
    make.add_argument("--batch-size", type=int, default=8, help="Number of distinct centres per extractor process")
    make.add_argument("--glb", action="store_true", help="Also produce a textured GLB for each location")
    make.add_argument("--trace-fences", action="store_true", help="Add a separate wire mesh for tested gate materials")
    make.add_argument("--ranges", action="store_true", help="Save aligned range and group maps and score atlas depth")
    make.add_argument("--stride", type=int, default=1, help="Sample every Nth row and column of --ranges")
    make.add_argument("--plan", action="store_true", help="Count views and distinct centres without extracting")
    make.add_argument("--extractor", type=Path, default=ROOT / "data/static-tools/MeshDetail.dll")
    make.add_argument("--dotnet", type=Path, default=runtime())
    make.add_argument("--shaders", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "verify":
            print(json.dumps(Reference(args.root).verify()))
            return
        from utils import load_config
        from .build import Extractor, build

        paths = load_config(args.config)["Paths"]
        data = Path(paths["Data"])
        folders = args.folder or [Path(paths[k]).name for k in ("DataGroundView", "DataGroundViewPano")]
        sources = collect(args.inputs or [data], folders)
        output = (args.output or data / "static-geometry").resolve()
        print(f"Views {len(sources)}, centres {len({v.scene_id for v in sources})} -> {output}", flush=True)
        unknown = sum(s.uncalibrated for s in sources)
        if unknown:
            print(f"{unknown} atlas records lack the sample count. Their centre rays will be unscored.")
        if args.plan:
            return
        if not args.extractor.is_file():
            raise ValueError("Build static_geometry/extractor into data/static-tools or specify --extractor")
        reader = Extractor(args.dotnet, args.extractor, Path(paths["GTAV"]).resolve(), args.shaders or shader_table())
        result = build(output, sources, reader, radius=args.radius, batch_size=args.batch_size,
                       glb=args.glb, trace_fences=args.trace_fences, ranges=args.ranges, stride=args.stride)
        print(json.dumps(result))
    except (ValueError, OSError, KeyError, ImportError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Static geometry failed: {exc}\n")


if __name__ == "__main__":
    main()
