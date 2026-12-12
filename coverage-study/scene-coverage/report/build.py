"""Build the offline review from the frozen measurements and display samples."""
import base64
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def read(path):
    return json.loads(path.read_bytes())


def inline(data):
    return json.dumps(data, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")


def build(source):
    study = read(ROOT.parent / "results.json")
    preview = read(source)
    summary = read(ROOT.parent / "summary.json")
    assert study["publication"] == preview["publication"]
    geo = preview["geometry"]
    scenes = study["scenes"]
    assert len(geo) == len(scenes) == 160
    for s in scenes:
        g = geo[s["scene"]]
        assert "gta-road-runs-" + s["scene"].replace("_", "-") == g["sid"]
        assert len(g["cams"]) == s["stations"] == len(g["ids"])
        assert len(g["counts"]) == 10 and sum(g["counts"][:6]) == 36000
        assert len(base64.b64decode(g["points"], validate=True)) == 4 * sum(g["counts"])
        for ref in ("crop", "original"):
            m = s[ref]
            assert m["extra"] == m["extra_voxels"] / m["near_voxels"]
            assert m["gap"] == m["gap_samples"] / m["sample_n"]
    for scope, valid in {
        "all": lambda s: True, "current": lambda s: s["eligible"],
        "historical": lambda s: not s["eligible"],
        "current_train": lambda s: s["eligible"] and s["split"] == "train",
        "current_test": lambda s: s["eligible"] and s["split"] == "test",
    }.items():
        for ref in ("crop", "original"):
            for cutoff in (5, 10, 15, 20):
                totals = dict.fromkeys(("well-matched", "over only", "under only", "both"), 0)
                for row in filter(valid, scenes):
                    m = row[ref]
                    index = (m["extra"] >= cutoff / 100) + 2 * (m["gap"] >= cutoff / 100)
                    totals[list(totals)[index]] += 1
                assert totals == summary[scope][ref][f"cutoff_{cutoff}pct"]
    page = (ROOT / "report.template.html").read_text()
    for name in ("review.css", "viewer.js", "review.js"):
        page = page.replace("@@" + name + "@@", (ROOT / name).read_text())
    page = page.replace("@@study@@", inline(study)).replace("@@geometry@@", inline(geo))
    target = ROOT / "coverage-review.html"
    target.write_text(page)
    print(f"{len(scenes)} scenes · {target.stat().st_size:,} bytes · {target}")


if __name__ == "__main__":
    assert __debug__
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "geometry.json")
