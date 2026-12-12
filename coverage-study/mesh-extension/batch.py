"""Expand the frozen 10% crop selection in an isolated G14W directory."""

from concurrent.futures import ProcessPoolExecutor, as_completed
from hashlib import sha256
from pathlib import Path
from time import monotonic
import json
import sys
import traceback

HERE = Path(__file__).resolve().parent
STUDY = HERE.parent / "GTAGeo_SceneCoverage_20261211"
PROTOTYPE = HERE.parent / "GTAGeo_MeshExtension_20261211"
SCORE_HASH = "472eeefab5998429c475e45aefdbc06676ed6f07f7f4a83653fe6b76d7b5f3f9"


def selection():
    path = STUDY / "results.json"
    if not path.exists():
        path = HERE.parent / "scene-coverage/results.json"
    data = path.read_bytes()
    assert sha256(data).hexdigest() == SCORE_HASH
    rows = {
        r["scene"]: r for r in json.loads(data)["scenes"] if r["crop"]["extra"] >= 0.10
    }
    assert len(rows) == 70 and sum(r["eligible"] for r in rows.values()) == 65
    return rows


def execute(stage, key):
    import build as b
    from pack import pack

    start = monotonic()
    r = selection()[key]
    original, score = b.reference(key)
    assert r == score and original["layer"]["file"] == r["hull_file"]
    receipt = b.ROOT / "receipts" / (key + ".json")
    if stage == "build" and not receipt.exists():
        b.build(key)
    rec = b.read(receipt)
    assert rec["base"] == r["hull_file"] and rec["sequence"] == key
    variant = rec["layer"]["file"]
    check = PROTOTYPE / "variant/receipts" / receipt.name
    if check.exists():
        assert b.read(check)["layer"]["file"] == variant
    result = dict(scene=key, variant=variant)
    if stage == "build":
        raw = pack(b.ROOT, key)
        b.e.save(HERE / "portable" / (key + ".glb"), raw)
        result.update(
            sha256=sha256(raw).hexdigest(),
            size=len(raw),
            triangles=rec["layer"]["triangles"],
        )
    elif stage == "surface":
        from surfaces import check as surface

        surface(key)
        assert b.read(HERE / "audit" / (key + ".surface.json"))["variant"] == variant
    elif stage == "rays":
        from native import run

        run(key)
        report = b.read(HERE / "audit" / (key + ".json"))
        assert (
            report["variant"] == variant and report["totals"]["all"]["n"] == r["pixels"]
        )
    else:
        raise ValueError(stage)
    result["seconds"] = round(monotonic() - start, 2)
    b.e.save(HERE / "progress" / stage / (key + ".json"), b.e.enc(result))
    return result


if __name__ == "__main__":
    assert __debug__ and HERE != PROTOTYPE and STUDY.is_dir()
    stage = sys.argv[1]
    rows = selection()
    keys = sys.argv[3:] or sorted(rows, key=lambda k: -rows[k]["stations"])
    assert set(keys) <= rows.keys()
    todo = [k for k in keys if not (HERE / "progress" / stage / (k + ".json")).exists()]
    errors = []
    with ProcessPoolExecutor(max_workers=int(sys.argv[2])) as pool:
        jobs = {pool.submit(execute, stage, k): k for k in todo}
        for f in as_completed(jobs):
            try:
                print("done", stage, f.result(), flush=True)
            except Exception:
                traceback.print_exc()
                print("failed", stage, jobs[f], flush=True)
                errors.append(jobs[f])
    if errors:
        sys.exit("Failed: " + ", ".join(errors))
    print("Complete", stage, len(keys))
