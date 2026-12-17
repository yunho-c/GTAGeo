# SPDX-License-Identifier: GPL-3.0-or-later
"""Export camera-centred, textured glTF 2.0 previews of --rich surveys."""
import argparse
import json
from pathlib import Path

if not __package__:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from static_geometry.glb import export, y_up, split_duplicate_faces, panel_attributes
from static_geometry.streams import Survey


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="+", type=Path)
    parser.add_argument("--resolution", type=int, default=1024, choices=(256, 512, 1024, 2048, 4096))
    parser.add_argument("--panels", type=int, nargs="+", default=[])
    args = parser.parse_args()
    if args.panels and len(args.folder) != 1:
        parser.error("Panel IDs are local to one survey")
    for folder in args.folder:
        name = "wire" if args.panels else "high"
        result = export(Survey(folder), folder / (name + ".glb"), args.resolution, args.panels)
        result.update(panels=args.panels, terrain_resolution=args.resolution)
        report = "wire.json" if args.panels else "export.json"
        (folder / report).write_text(json.dumps(result, indent=2))
        print(folder, result, flush=True)
