# SPDX-License-Identifier: GPL-3.0-or-later
"""Compare one unplaced instance per YDR to Blender's actual High corner data."""
import argparse
import json
from pathlib import Path

import numpy as np

if __package__:
    from .streams import Survey, angle
else:
    from streams import Survey, angle


def match_faces(source, reference):
    """Check oriented triples, preserving even the order of the three corners.

    Blender validation may choose either copy of a two-sided triangle. Account
    for every remaining source face by unordered vertex IDs, without welding.
    """
    lookup = {tuple(face): i for i, face in enumerate(source.tolist())}
    matched = np.array([lookup.get(tuple(face), -1) for face in reference.tolist()])
    if (matched < 0).any() or len(np.unique(matched)) != len(matched):
        raise ValueError("Missing or reused oriented triangle")
    if not np.array_equal(np.unique(np.sort(source, axis=1), axis=0),
                          np.unique(np.sort(reference, axis=1), axis=0)):
        raise ValueError("Distinct triangle sets differ")
    return matched


def compare(survey, ids, ref):
    offsets = np.cumsum([0] + [survey.groups[i]["stream"]["count"] for i in ids])
    if offsets[-1] != ref["vertices"]:
        raise ValueError("Vertex counts differ")
    faces = np.vstack([survey.indices(i) + offset for i, offset in zip(ids, offsets)])
    attrs = [survey.attributes(i) for i in ids]
    shader = np.repeat([survey.groups[i]["material"]["name"] for i in ids],
                       [survey.groups[i]["triangles"] for i in ids])
    corners = ref["index"]
    matched = match_faces(faces, corners.reshape(-1, 3))
    if not np.array_equal(shader[matched], ref["shader"]):
        raise ValueError("Shader filename differs")
    omitted = np.setdiff1d(np.arange(len(faces)), matched)
    report = dict(vertices=int(offsets[-1]), source_faces=len(faces), matched_faces=len(matched),
                  duplicate_faces={str(s): int((shader[omitted] == s).sum()) for s in np.unique(shader[omitted])})
    metrics = {}
    for key in sorted(set().union(*attrs)):
        if key not in ref:
            if key.startswith(("TexCoord", "Colour")):
                raise ValueError(f"Missing {key} in reference")
            continue
        target = ref[key]
        # Missing attributes are not comparable, e.g. colors on an unlit shadow proxy.
        present = np.repeat([key in a for a in attrs], np.diff(offsets))[corners]
        values = np.vstack([a[key] if key in a else np.zeros((len(a["Position"]), target.shape[1]))
                            for a in attrs])[corners][present].astype(float)
        target = target[present]
        if key == "Normal":
            delta = angle(values, target)
        else:
            delta = np.abs(values - target).max(axis=1)
        metrics[key] = {"corners": len(delta), "max": float(delta.max()),
                        "p99": float(np.percentile(delta, 99)), "exact": int((delta == 0).sum())}
        if key == "Normal":
            metrics[key]["within_one_degree"] = int((delta <= 1).sum())
    report["metrics"] = metrics
    return report


def benchmark(root, reference):
    files = {p.stem: p for p in reference.glob("*.ydr.npz")}
    if not files or set(files) != {p.stem for p in reference.glob("*.ydr.xml")}:
        raise ValueError("Incomplete reference. Run sollumz_reference.py first.")
    results = {}
    for path in sorted(root.glob("*/*/scene.json")):
        s = Survey(path.parent)
        for name in sorted({g["asset"] for g in s.groups} & files.keys()):
            first = next(g for g in s.groups if g["asset"] == name)
            ids = [i for i, g in enumerate(s.groups) if g["asset"] == name and
                   (g["map"], g["entity"]) == (first["map"], first["entity"])]
            with np.load(files.pop(name)) as ref:
                results[name] = compare(s, ids, ref)
    if files:
        raise ValueError(f"No matching instance for {list(files)}")
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("reference", type=Path)
    args = parser.parse_args()
    results = benchmark(args.root, args.reference)
    (args.root / "sollumz.json").write_text(json.dumps(results, indent=2))
    for name, r in results.items():
        print(name, r["matched_faces"], r["duplicate_faces"],
              {k: round(v["max"], 7) for k, v in r["metrics"].items()})
