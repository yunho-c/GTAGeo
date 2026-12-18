# SPDX-License-Identifier: GPL-3.0-or-later
"""Query a pinned tile store offline. No game installation or capture process required."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from static_geometry.__main__ import runtime
from static_geometry.build import build, write_json
from static_geometry.inputs import center, collect, digest
from static_geometry.reference import Reference, check_file, checksum


class TileReader:
    """An offline extractor accepted by static_geometry.build.build."""

    def __init__(self, world, tool):
        self.game = Path(world).resolve()  # the source protected by the regular builder
        self.tool = Path(tool).resolve()
        self.receipt = json.loads((self.game / "receipt.json").read_bytes())
        check_file(self.tool, self.receipt["reader_sha256"])
        check_file(self.tool.with_name("CodeWalker.Core.dll"), self.receipt["profile"]["extractor"]["codewalker"])
        self.manifest = checksum(self.game / "receipt.json")

    def provenance(self):
        check_file(self.game / "receipt.json", self.manifest)
        return dict(self.receipt["profile"]["extractor"], tiled_world=self.manifest,
                    tile_reader=self.receipt["reader_sha256"])

    def verify(self):
        self.provenance()
        for relative, expected in self.receipt["files"].items():
            path = (self.game / relative).resolve()
            if not path.is_relative_to(self.game):
                raise ValueError("Invalid tile receipt path")
            check_file(path, expected)

    def _query(self, mode, output, jobs, radius, hour=None):
        if output.resolve().is_relative_to(self.game):
            raise ValueError("Choose an output outside the tile store")
        extra = []
        if hour is not None:
            if self.receipt["profile"].get("format") != "gtageo-world-tiles-v2":
                raise ValueError("An explicit PLY hour requires a v2 tile store")
            if type(hour) is not int or not 0 <= hour < 24:
                raise ValueError("Expected an integer hour from 0 through 23")
            extra.append(str(hour))
        with tempfile.TemporaryDirectory() as temp:
            plan = Path(temp) / "jobs.json"
            write_json(plan, jobs)
            subprocess.run([runtime(), self.tool, mode, output, plan, str(radius), self.game, *extra], check=True)

    def ply(self, output, centers, radius=45., *, hour=None):
        coords = [center(list(p)) for p in centers]
        jobs = {digest(xyz)[:32]: xyz for xyz in coords}
        self._query("ply", Path(output), jobs, radius, hour)
        return [Path(output) / (key + ".ply") for key in jobs]

    def extract(self, stage, centers, radius):
        folder = stage / "expanded"
        self._query("replay", folder, centers, radius)
        for name in ("scenes", "textures"):
            (folder / name).rename(stage / name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("world", type=Path)
    parser.add_argument("--tool", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--radius", type=float, default=45.)
    parser.add_argument("--hour", type=int, choices=range(24), help="v2 High PLY hour, default 11")
    parser.add_argument("--verify", action="store_true", help="Rehash the full world before querying")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--xyz", type=float, nargs=3, action="append", help="One High PLY per distinct camera centre")
    mode.add_argument("--captures", type=Path, nargs="+", help="Build a regular rich reference for camera records")
    args = parser.parse_args()
    if args.hour is not None and not args.xyz:
        parser.error("Use --hour with --xyz. Capture records supply their own hours.")
    if os.name == "nt":
        from scripts.run_mesh_atlas import pin_worker
        pin_worker()
    reader = TileReader(args.world, args.tool)
    if os.name == "nt" and reader.receipt["profile"].get("format") == "gtageo-world-tiles-v2":
        os.environ["DOTNET_GCHeapHardLimit"] = "80000000"
    if args.verify:
        reader.verify()
    if args.xyz:
        for path in reader.ply(args.output, args.xyz, args.radius, hour=args.hour):
            print(path)
    else:
        sources = collect(args.captures, None)
        build(args.output, sources, reader, radius=args.radius, trace_fences=True)
        print(Reference(args.output).verify())


if __name__ == "__main__":
    main()
