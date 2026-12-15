"""Create a separate, resumable JPEG XL export of existing ground atlas pairs."""
import argparse
import hashlib
import json
from pathlib import Path
import tempfile

import atlas_media as media
import cv2
import numpy as np


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read_source(folder, receipt=None):
    """Check the original bytes before decoding. Optionally pin all three to an archive receipt."""
    data = {n: (folder / n).read_bytes() for n in ("capture.json", *media.LEGACY)}
    hashes = {n: sha(b) for n, b in data.items()}
    record = json.loads(data["capture.json"].decode("utf-8-sig"))
    if (media.media_names(record) != media.LEGACY
            or any(hashes[n] != record["sha256"][n] for n in media.LEGACY)
            or record["rgb_stitch"]["panorama_sha256"] != hashes["panorama.jpg"]
            or record["condition"] != folder.name):
        raise ValueError(f"Invalid legacy capture at {folder}")
    if receipt is not None and (receipt["sha256"] != hashes or receipt["station_id"] != record["station_id"]
                                or receipt["relative"] != folder.parent.name + "/" + folder.name):
        raise ValueError(f"Source disagrees with receipt for {folder}")
    return data, record, hashes


def check_export(folder, original, mode):
    """A restart may reuse a matching export, never overwrite a previous result."""
    raw = (folder / "capture.json").read_bytes()
    record = json.loads(raw)
    names = media.media_names(record)
    if (names not in (media.JXL, media.FALLBACK)
            or record.get("source_capture", {}).get("sha256") != original
            or record["source_capture"]["mode"] != mode
            or {f.name for f in folder.iterdir()} != {"capture.json", *names}):
        raise ValueError(f"Conflicting export at {folder}")
    for name in names:
        if sha((folder / name).read_bytes()) != record["sha256"][name]:
            raise ValueError(f"Invalid output hash at {folder / name}")
    return dict(station_id=record["station_id"], condition=record["condition"],
                sha256={"capture.json": sha(raw), **record["sha256"]},
                bytes=sum(p.stat().st_size for p in folder.iterdir()))


def convert_pair(source, dest, mode="d0.5", receipt=None):
    """Read a verified JPEG/EXR pair and publish a fully checked sibling in another tree."""
    if mode not in ("d0.5", "d0.25", "reversible"):
        raise ValueError("Unknown transcode mode")
    if source.resolve() in dest.resolve().parents or source.resolve() == dest.resolve():
        raise ValueError("Export must be outside the source pair")
    data, record, original = read_source(source, receipt)
    if dest.exists():
        return check_export(dest, original, mode)
    rgb = cv2.imdecode(np.frombuffer(data["panorama.jpg"], np.uint8), cv2.IMREAD_COLOR)
    depth = cv2.imdecode(np.frombuffer(data["range_m.exr"], np.uint8), cv2.IMREAD_UNCHANGED)
    if (rgb is None or rgb.shape != (2048, 4096, 3) or depth is None or depth.shape != rgb.shape[:2]
            or depth.dtype != np.float32 or np.count_nonzero(depth) != record["range_positive"]):
        raise ValueError(f"Invalid source image pair at {source}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".jxl-", dir=dest.parent) as scratch:
        stage = Path(scratch) / "pair"
        stage.mkdir()
        image = stage / media.JXL[0]
        if mode == "reversible":
            image.write_bytes(media._run("cjxl", data["panorama.jpg"], "--lossless_jpeg=1",
                                         "-e", str(media.EFFORT)))
            if media._run("djxl", image.read_bytes(), "--output_format=jpg") != data["panorama.jpg"]:
                raise ValueError("JPEG byte reconstruction failed")
            encoding = dict(codec="jxl", reversible_jpeg=True, effort=media.EFFORT)
        else:
            distance = float(mode[1:])
            image.write_bytes(media.encode_rgb(rgb, distance=distance))
            encoding = dict(codec="jxl", distance=distance, effort=media.EFFORT)
        metric = stage / media.JXL[1]
        try:
            restored = media.write_range(metric, depth)
            info = dict(media.RANGE_ENCODING, shape=list(depth.shape), effort=media.EFFORT)
        except media.UnrepresentableRange:
            metric = stage / media.LEGACY[1]
            metric.write_bytes(data["range_m.exr"])
            restored = depth
            info = dict(codec="float32-exr", reason="outside mm24 range")
        hashes = {p.name: sha(p.read_bytes()) for p in (image, metric)}
        record.update(source_capture=dict(sha256=original, mode=mode),
                      rgb_stitch=dict(record["rgb_stitch"], encoding=encoding,
                                      panorama_sha256=hashes[image.name]),
                      range_encoding=info, range_max_m=float(restored.max()), sha256=hashes)
        (stage / "capture.json").write_text(json.dumps(record, indent=2, allow_nan=False), encoding="utf-8")
        bgr, meters = media.read_pair(stage)
        if not np.array_equal(restored, meters) or not np.array_equal(depth == 0, meters == 0):
            raise ValueError("Exported depth or mask failed verification")
        if mode == "reversible" and not np.array_equal(rgb, bgr):
            raise ValueError("JPEG pixels changed on readback")
        if bgr.std() <= 1 or cv2.PSNR(rgb, bgr) < 30:
            raise ValueError("Unexpected RGB degradation")
        result = check_export(stage, original, mode)
        stage.rename(dest)
        return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Input collection directory")
    parser.add_argument("output", type=Path, help="Separate export directory")
    parser.add_argument("--mode", choices=("d0.5", "d0.25", "reversible"), default="d0.5")
    parser.add_argument("--receipts", type=Path, help="Check against the authoritative receipt tree")
    parser.add_argument("--volume", help="Process only receipts on this volume")
    args = parser.parse_args()
    src, dst = args.source.resolve(), args.output.resolve()
    if src == dst or src in dst.parents or dst in src.parents:
        parser.error("Input and output trees must be separate")
    if args.volume and not args.receipts:
        parser.error("--volume requires --receipts")
    if args.receipts:
        files = sorted(args.receipts.glob("station-*/*/receipt.json"))
    else:
        files = sorted(src.glob("station-*/*/capture.json"))
    count = total = 0
    for p in files:
        receipt = json.loads(p.read_text(encoding="utf-8-sig")) if args.receipts else None
        if args.volume and receipt["volume"] != args.volume:
            continue
        key = Path(p.parent.parent.name) / p.parent.name
        result = convert_pair(src/key, dst/key, args.mode, receipt)
        count += 1
        total += result["bytes"]
        print(json.dumps(dict(relative=key.as_posix(), **result)), flush=True)
    if not count:
        parser.error("No matching captures")
    print(json.dumps(dict(verified=count, bytes=total, mode=args.mode)), flush=True)


if __name__ == "__main__":
    main()
