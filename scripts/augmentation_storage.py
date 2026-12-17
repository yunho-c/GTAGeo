"""Atomic, volume-checked writes for the O16W ground panorama collection."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zlib

LOCAL = "O16W-E"
EXT4 = "YunhoStrgExt4"
TOSHIBA = "G14W-E"
VOLUMES = {
    LOCAL: "96fadcf9-5e31-4909-83b2-049170676393",
    EXT4: "80d4b6c4-c8e3-43b0-a502-fa504b6e4882",
    TOSHIBA: "279d1cec-036e-4a84-a096-3ce4d78e0140",
}
RUN = "augmentation-20261211"
SUBDIR = Path("GTAGeo-data/road-runs/20m") / RUN
# Legacy inventory for older callers. New uploads use the verified capture manifest.
FILES = ("capture.json", "panorama.jpg", "range_m.exr")


def root(volume):
    if volume == EXT4:
        mount = Path("/mnt/YunhoStrgExt4")
        uuid = subprocess.check_output(["findmnt", "-no", "UUID", "-M", str(mount)], text=True).strip()
        if uuid != VOLUMES[volume]:
            raise OSError("Expected external ext4 volume is unavailable")
        return mount / "Datasets" / SUBDIR
    import ctypes
    name = ctypes.create_unicode_buffer(128)
    if (not ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW("E:\\", name, len(name))
            or VOLUMES[volume] not in name.value.lower()):
        raise OSError("Expected E: volume is unavailable on " + volume)
    return Path(name.value) / SUBDIR


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(directory, hashes):
    if {f.name for f in directory.iterdir()} != set(hashes):
        raise ValueError("Unexpected archive contents at " + str(directory))
    for name, expected in hashes.items():
        if checksum(directory / name) != expected:
            raise ValueError("Readback hash mismatch at " + str(directory / name))


def receive(volume, stream):
    header = json.loads(stream.readline())
    if "audit" in header:
        base = root(volume)
        failures = []
        for key, hashes in header["audit"].items():
            try:
                verify(base / key, hashes)
            except (OSError, ValueError):
                failures.append(key)
        if root(volume) != base:
            raise OSError("Archive volume unavailable at sign-off")
        return dict(checked=len(header["audit"]), failures=failures)
    relative = Path(header["relative"])
    if relative.is_absolute() or relative.drive or ".." in relative.parts:
        raise ValueError("Invalid destination")
    base = root(volume)
    dest = base / relative
    dest.parent.mkdir(exist_ok=True, parents=True)
    sizes, hashes = header["sizes"], header["hashes"]
    if not sizes or sizes.keys() != hashes.keys() or any(Path(k).name != k or k in (".", "..") for k in sizes):
        raise ValueError("Invalid file list")
    if shutil.disk_usage(dest.parent).free < sum(sizes.values()) + 2**30:
        raise OSError("Archive volume is full")
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=dest.parent) as scratch:
        stage = Path(scratch) / "verified"
        stage.mkdir()
        for name, size in sizes.items():
            data = stream.read(size)
            if len(data) != size or hashlib.sha256(data).hexdigest() != hashes[name]:
                raise OSError("Incoming data differs from source")
            with (stage / name).open("xb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
        if dest.exists():
            if header.get("probe"):
                raise FileExistsError("Refusing to replace an existing probe path")
            verify(dest, hashes)
        else:
            verify(stage, hashes)
            stage.rename(dest)
            if os.name == "posix":
                fd = os.open(dest.parent, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
        if root(volume) != base:
            raise OSError("Archive volume changed during publication")
        if header.get("probe"):
            for name in sizes:
                (dest / name).unlink()
            dest.rmdir()
    return dict(volume=volume, relative=relative.as_posix(), bytes=sum(sizes.values()), sha256=hashes)


def send(volume, relative, files, probe=False):
    payload = {name: path.read_bytes() for name, path in files.items()}
    header = dict(relative=relative, probe=probe,
                  sizes={k: len(v) for k,v in payload.items()},
                  hashes={k: hashlib.sha256(v).hexdigest() for k,v in payload.items()})
    packet = json.dumps(header).encode() + b"\n" + b"".join(payload.values())
    receipt = request(volume, packet)
    if (receipt["sha256"] != header["hashes"] or receipt["relative"] != relative
            or receipt["volume"] != volume or receipt["bytes"] != sum(header["sizes"].values())):
        raise ValueError("Unexpected archive receipt")
    return receipt


def request(volume, packet, timeout=150):
    if volume == LOCAL:
        return receive(volume, io.BytesIO(packet))
    interpreter = "wsl.exe -d Ubuntu-24.04 -- python3" if volume == EXT4 else "python"
    code = Path(__file__).read_bytes() + f'\nprint(json.dumps(receive({volume!r},sys.stdin.buffer)))\n'.encode()
    encoded = base64.b64encode(zlib.compress(code)).decode()
    command = f"""{interpreter} -c "import base64,zlib;exec(zlib.decompress(base64.b64decode('{encoded}')))" """
    run = subprocess.run(["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
                          "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "G14@g14w", command],
                         input=packet, capture_output=True, timeout=timeout, creationflags=subprocess.CREATE_NO_WINDOW)
    if run.returncode:
        raise OSError(run.stderr.decode(errors="replace")[-650:])
    return json.loads(run.stdout)


def audit(volume, entries):
    result = request(volume, json.dumps(dict(audit=entries)).encode() + b"\n", timeout=1800)
    if result["checked"] != len(entries):
        raise OSError("Partial archive audit")
    return result["failures"]
