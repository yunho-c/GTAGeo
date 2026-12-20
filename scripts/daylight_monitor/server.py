"""Read-only loopback monitor for O16W's static daylight expansion."""
import argparse
from collections import Counter
from datetime import datetime
from functools import lru_cache
import gzip
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

if os.name == "nt":
    from pywintypes import error as WindowsReadError
else:
    WindowsReadError = OSError

HERE = Path(__file__).resolve().parent
OPS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "GTAGeo"
MAP_DIR = HERE.parents[1] / "data" / "planner-preview-20261218"
VERIFIED = re.compile(r"^(\S+) Verified station-(\d+)/daylight on \S+, review=(True|False)$")
RETRY = re.compile(r"^Retry station-(\d+) daylight\b")
READBACK = re.compile(r"^\S+ Read back (\d+)/(\d+) pairs$")


def shared_read(path, offset=0):
    # Windows snapshots are replaced atomically. Share delete access so a
    # browser refresh cannot block the recorder's rename.
    if os.name == "nt":
        import msvcrt
        import win32file
        h = win32file.CreateFile(str(path), win32file.GENERIC_READ, 7, None,
                                 win32file.OPEN_EXISTING, win32file.FILE_ATTRIBUTE_NORMAL, None)
        stream = os.fdopen(msvcrt.open_osfhandle(h.Detach(), os.O_RDONLY | os.O_BINARY), "rb")
    else:
        stream = path.open("rb")
    with stream:
        stream.seek(offset)
        return stream.read()


def read(path):
    return json.loads(shared_read(path))


def encode(value):
    return gzip.compress(json.dumps(value, separators=(",", ":"), allow_nan=False).encode(), compresslevel=2)


def sid(key):
    m = re.fullmatch(r"station-(\d+)(?:/daylight)?", key or "")
    return m[1] if m else None


def regional_status(root, stations, verified, info):
    """Read the dispatcher's last selection, minus receipts gained in this batch."""
    path = root / "regions.json"
    if not path.exists():
        return None
    try:
        data = read(path)

        def key(name):
            value = sid(name)
            if value not in stations:
                raise ValueError("Unknown regional station")
            return value

        crashes = {key(k): n for k, n in data["crashes"].items()}
        if any(type(n) is not int or n < 1 for n in crashes.values()):
            raise ValueError("Invalid crash count")
        # Only the dispatcher identifies triggers. Its deferred list also
        # includes the tunnel hold and stations awaiting validation.
        centers = {key(k) for k in data.get("centers", [])}
        radius = data.get("radius_xy_m")
        if centers and (not centers.issubset(crashes) or type(radius) not in (float, int)
                        or not math.isfinite(radius) or radius <= 0):
            centers.clear()
        deferred = {key(k) for k in data["deferred"]}
        deferred.difference_update(verified)
        if info["archived"] == info["requested"]:
            deferred.clear()
        validation = {key(k) for k in data.get("validation_deferred", [])}
        return dict(crashes=crashes, deferred=sorted(deferred),
                    centers=sorted(centers), radius_m=radius if centers else None,
                    validation=sorted(validation & deferred), phase=data["phase"],
                    previous=data["controller"] != info["pid"])
    except (KeyError, ValueError, AttributeError, TypeError, OSError, WindowsReadError):
        # An unavailable optional overlay must not take the whole dashboard offline.
        return None


class Tail:
    """Process complete log records once, including across recorder restarts."""
    def __init__(self, path):
        self.path, self.offset = path, 0

    def lines(self):
        if not self.path.exists():
            return
        size = self.path.stat().st_size
        if size < self.offset:
            self.offset = 0
        if self.offset == size:
            return
        buf = shared_read(self.path, self.offset)
        complete = buf.rfind(b"\n") + 1
        self.offset += complete
        yield from buf[:complete].decode("utf-8", errors="replace").splitlines()


class Monitor:
    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()
        self.preview_lock = threading.Lock()
        self.decoder = OPS / "libjxl/0.13.0/bin/djxl.exe"
        self.events = Tail(root / "events.log")
        self.dispatch = Tail(root / "dispatch.log")
        self.verified = {}
        self.readback = 0
        self.retries = set()
        self.batch = []
        self.session = None
        self.snapshot = None
        self.cached_at = 0
        q = read(root / "queued.json")
        self.archive = Path(q["archive"])
        plan = read(root / "stations.json")
        self.stations = {
            sid(s["station"]): [s["road"], s["phase"], round(s["xyz"][0], 2),
                                round(s["xyz"][1], 2), s["station_id"]]
            for s in plan["stations"]
        }
        if (None in self.stations or len(self.stations) != q["stations"]
                or q["source_sha256"] != plan["source_sha256"] or q["run"] != root.name):
            raise ValueError("Station inventory does not match the installed queue")
        # Only the optional offline basemap comes from the planner.
        land, roads = [], []
        for p in MAP_DIR.glob("*.json"):
            if not re.fullmatch(r"[0-9a-f]{64}", p.stem):
                continue
            m = read(p)
            if m.get("sourceSHA256") == plan["source_sha256"]:
                land, roads = m["land"], m["roads"]
                break
        self.plan = encode(dict(stations=self.stations, land=land, roads=roads,
                                condition=plan["conditions"][0], run=root.name))

    def scan(self):
        for line in self.events.lines():
            if (m := VERIFIED.match(line)) and m[2] in self.stations:
                self.verified[m[2]] = (datetime.fromisoformat(m[1]).timestamp(), m[3] == "True")
            elif (m := READBACK.match(line)) and int(m[2]) == len(self.stations):
                self.readback = int(m[1])
            elif " Loaded " in line and " already verified" in line:
                self.readback = 0
        for line in self.dispatch.lines():
            if (m := RETRY.match(line)) and m[1] in self.stations:
                self.retries.add(m[1])

    def live(self):
        with self.lock:
            if self.snapshot and time.monotonic() - self.cached_at < 2:
                return self.snapshot
            self.snapshot = encode(self.collect())
            self.cached_at = time.monotonic()
            return self.snapshot

    def collect(self):
        info = read(self.root / "status.json")
        dispatcher = read(self.root / "dispatch.json")
        self.scan()
        now = time.time()
        updated = datetime.fromisoformat(info["updated"]).timestamp()
        total, done = info["requested"], info["archived"]
        if total != len(self.stations) or not 0 <= done <= total:
            raise ValueError("Unexpected recorder totals")
        state = info["state"]
        signed = self.root / "expansion-complete.json"
        reviews = {k for k, (_, flag) in self.verified.items() if flag}
        if state == "complete":
            state = "awaiting final signoff"
        if signed.exists() and done == total:
            signoff = read(signed)
            if signoff["verified"] == total:
                state = "complete"
                reviews = {sid(k) for k in signoff["review"]}
        elif dispatcher["state"] in ("dispatch error", "paused", "waiting for Steam",
                                     "waiting for space", "waiting for existing GTA session") and (
                datetime.fromisoformat(dispatcher["updated"]).timestamp() >= updated):
            state = dispatcher["state"]
        paused = "paus" in state or "waiting" in state or "unresolved" in state
        stale = now - updated > 180 and state != "complete" and not paused
        active = state in ("capturing", "draining queue", "starting Story Mode", "retrying capture")
        session = info.get("current_session")
        if self.session != session:
            if session and re.fullmatch(r"session-\d+", session):
                self.batch = [sid(p["key"]) for p in read(self.root / session / "pairs.json")]
            else:
                self.batch = []
            self.session = session
        current = sid(info.get("current_pair")) if active and not stale else None
        pending = sorted(self.retries - self.verified.keys())
        errors = {sid(k): v for k, v in info["errors"].items() if sid(k) not in self.verified}
        latest = sorted(self.verified, key=lambda k: self.verified[k][0], reverse=True)
        window = min(max(0, now - info["started"]), 3600)
        bins = [0] * 12
        for key in latest:
            delta = max(0, now - self.verified[key][0])
            if delta >= 3600:
                break
            bins[11 - int(delta // 300)] += 1
        rate = sum(bins) * 3600 / window if window else 0
        eta = None
        if (not stale and active and window >= 600 and sum(bins) >= 10 and
                done < total and abs(done - len(self.verified)) <= 1):
            eta = (total - done) * 3600 / rate
        try:
            free = shutil.disk_usage(self.archive).free
        except OSError:
            free = None
        return dict(
            now=now, state=state, stale=stale, updated=updated, start=info["started"],
            current=current, total=total, done=done, ids=latest, bins=bins, rate=rate,
            eta=eta, window=window, free=free, size=info["archived_bytes"],
            retries=pending, reviews=sorted(reviews), errors=errors, readback=self.readback,
            regions=regional_status(self.root, self.stations, self.verified, info),
            stopping=(self.root / "stop-after-batch").exists() and active,
            recent=[[k, self.verified[k][0]] for k in latest[:16]],
            phases=Counter(self.stations[k][1] for k in latest),
            batch=dict(total=len(self.batch), done=sum(k in self.verified for k in self.batch),
                       position=self.batch.index(current) + 1 if current in self.batch else None))

    def preview(self, key):
        with self.lock:
            if key not in self.verified:
                return None
        # One low-priority decoder, only on request. No thumbnail files.
        with self.preview_lock:
            return self._preview(key)

    @lru_cache(maxsize=4)
    def _preview(self, key):
        image = self.archive / ("station-" + key) / "daylight" / "panorama.jxl"
        result = subprocess.run(
            [str(self.decoder), str(image), "-", "--output_format=jpg", "--num_threads=1",
             "--jpeg_quality=82", "--downsampling=2"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        if not result.stdout.startswith(b"\xff\xd8"):
            raise ValueError("Invalid decoder output")
        return result.stdout


ASSETS = {"/": ("index.html", "text/html; charset=utf-8"),
          "/monitor.css": ("monitor.css", "text/css"),
          "/monitor.js": ("monitor.js", "text/javascript")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        port = self.server.server_port
        if self.headers.get("Host", "").lower() not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
            return self.send_error(403)
        path = urlsplit(self.path).path
        monitor = self.server.monitor
        try:
            if path in ASSETS:
                name, mime = ASSETS[path]
                return self.reply((HERE / name).read_bytes(), mime)
            if path == "/api/plan":
                return self.reply(monitor.plan, "application/json", compressed=True)
            if path == "/api/live":
                return self.reply(monitor.live(), "application/json", compressed=True)
            if match := re.fullmatch(r"/preview/(\d{5})\.jpg", path):
                data = monitor.preview(match[1])
                if data is not None:
                    return self.reply(data, "image/jpeg", immutable=True)
            self.send_error(404)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            return
        except Exception:
            self.send_error(503, "Snapshot unavailable")

    def reply(self, body, mime, compressed=False, immutable=False):
        self.send_response(200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "private, max-age=86400" if immutable else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        if compressed:
            self.send_header("Content-Encoding", "gzip")
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, default=OPS / "static-daylight-20261219")
    parser.add_argument("--port", type=int, default=8791)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.monitor = Monitor(args.job)
        server.serve_forever()
