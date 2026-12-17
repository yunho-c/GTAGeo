# SPDX-License-Identifier: GPL-3.0-or-later
"""Validate exported surfaces against checksummed atlas captures, with optional texture alpha."""
import argparse
import json
from pathlib import Path

if __package__:
    from . import analyze
    from .streams import Survey
else:
    import analyze
    from streams import Survey

from static_geometry.raycast import Surface, score, mip_level, pyramid, sample_pyramid


def atlas_samples(survey, stride, sample_zero=False):
    return analyze.capture_samples(survey.scene, stride, sample_zero)[1:]


def station_folders(root, requested):
    """Resolve every requested station exactly once before writing partial scores."""
    folders = {}
    for path in sorted(root.glob("station-*/*/scene.json")):
        name = path.parents[1].name
        if requested and name not in requested:
            continue
        if name in folders:
            raise ValueError(f"Multiple capture conditions for {name} in {root}")
        folders[name] = path.parent
    missing = set(requested) - folders.keys()
    if missing or not folders:
        raise ValueError(f"No scene data for {sorted(missing) or root}")
    return folders


def evaluate(folder, stride, variants, sample_zero=False, visible=False):
    survey = Survey(folder)
    origins, rays, ref = atlas_samples(survey, stride, sample_zero)
    record = {}
    for fragments in (False, True):
        if not any(v[0] == fragments for v in variants.values()):
            continue
        surface = Surface(survey, fragments, interiors=fragments)
        for name, (include, policy, footprint) in variants.items():
            if include != fragments:
                continue
            depth, face, overflow = surface.trace(origins, rays, policy, footprint=footprint)
            stats = score(depth, ref, survey.scene["radius"])
            stats["layer_limit"] = overflow
            record[name] = stats
    if visible:
        for two_sided in (False, True):
            mesh = Surface(survey, visible=True, two_sided=two_sided)
            for cutoff in ((.5, .25) if two_sided else (.5,)):
                key = ("two_sided" if cutoff == .5 else "preview") if two_sided else "visible"
                depth, _, overflow = mesh.trace(origins, rays, "all", foliage=cutoff)
                record[key] = score(depth, ref, survey.scene["radius"])
                record[key]["layer_limit"] = overflow
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("stations", nargs="*")
    parser.add_argument("--stride", type=int, default=4)
    parser.add_argument("--sample-zero", action="store_true")
    parser.add_argument("--visible", action="store_true", help="Compare render masks and two-sided foliage")
    parser.add_argument("--out", default="validation.json")
    args = parser.parse_args()
    if args.stride < 1:
        parser.error("stride must be positive")
    variants = {"original": (False, "solid", 0), "fragments": (True, "solid", 0),
                "cutout": (True, "cutout", 0), "all": (True, "all", 0),
                "filtered": (True, "all", 1/512)}
    if args.visible:
        variants = {"original": (False, "solid", 0), "all": (True, "all", 0)}
    report = dict(stride=args.stride, sample_zero=args.sample_zero, variants=variants.copy(), stations={})
    if args.visible:
        report["variants"].update(visible="render bit 0", two_sided="also two-sided trees",
                                  preview="also tree alpha >= 0.25")
    for name, folder in station_folders(args.root, args.stations).items():
        scores = evaluate(folder, args.stride, variants, args.sample_zero, args.visible)
        report["stations"][name] = scores
        print(name, *(f"{k} {100 * v['within_5cm']/v['valid']:.2f}" for k, v in scores.items()), flush=True)
        (args.root / args.out).write_text(json.dumps(report, indent=2))
