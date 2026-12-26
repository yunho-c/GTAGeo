"""Read-only loopback monitor for O16W's matched Street View weather passes."""
import argparse
from collections import Counter
from datetime import datetime
from functools import lru_cache
import gzip
import hashlib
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
from urllib.parse import parse_qs, urlsplit

if os.name == "nt":
    from pywintypes import error as WindowsReadError
else:
    WindowsReadError = OSError

HERE = Path(__file__).resolve().parent
OPS = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "GTAGeo"
MAP_DIR = HERE.parents[1] / "data" / "planner-preview-20261218"
CONDITIONS = {
    "daylight": ("11:00", "EXTRASUNNY"),
    "0630-foggy": ("06:30", "FOGGY"),
    "1830-rain": ("18:30", "RAIN"),
    "2200-overcast": ("22:00", "OVERCAST"),
}
VERIFIED = re.compile(r"^(\S+) Verified (station-\d+/\S+) on \S+, review=(True|False)$")
RETRY = re.compile(r"^Retry (station-\d+) (\S+)")
READBACK = re.compile(r"^\S+ Read back (\d+)/(\d+) pairs$")
SNAPSHOT_ERRORS = (KeyError, ValueError, AttributeError, TypeError, IndexError, OSError, WindowsReadError)
DECODER_LOCK = threading.Lock()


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


def sid(key, condition="daylight"):
    station, sep, suffix = (key or "").partition("/")
    if sep and suffix != condition:
        return None
    m = re.fullmatch(r"station-(\d{5})", station)
    return m[1] if m else None


def regional_status(root, stations, verified, info, condition="daylight"):
    """Read the dispatcher's last selection, minus receipts gained in this batch."""
    path = root / "regions.json"
    if not path.exists():
        return None
    try:
        data = read(path)

        def key(name):
            value = sid(name, condition)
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
        excluded = {key(k) for k in data.get("excluded", [])} - set(verified)
        deferred.difference_update(excluded)
        if info["archived"] == info["requested"]:
            deferred.clear()
        validation = {key(k) for k in data.get("validation_deferred", [])}
        return dict(crashes=crashes, deferred=sorted(deferred), excluded=sorted(excluded),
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
        self.queued = datetime.fromisoformat(q["queued"]).timestamp()
        self.archive = Path(q["archive"])
        plan = read(root / "stations.json")
        self.condition, = q["conditions"]
        self.key = self.condition[0]
        if (self.key not in CONDITIONS or self.condition[1:] != list(CONDITIONS[self.key])
                or plan["conditions"] != [self.condition]):
            raise ValueError("Unexpected time or weather")
        self.source = q.get("source_sha256")
        if not self.source:  # Ranked rain queues only pin the source through the CSV.
            self.source = hashlib.sha256(shared_read(root / "expansion.csv")).hexdigest()
        self.stations = {
            sid(s["station"]): [s["road"], s["phase"], round(s["xyz"][0], 2),
                                round(s["xyz"][1], 2), s["station_id"]]
            for s in plan["stations"]
        }
        if (None in self.stations or len(self.stations) != q["stations"]
                or len(self.stations) != len(plan["stations"])
                or self.source != plan["source_sha256"] or q["run"] != root.name):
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
                                condition=self.condition, run=root.name))

    def scan(self):
        for line in self.events.lines():
            if (m := VERIFIED.match(line)) and (key := sid(m[2], self.key)) in self.stations:
                self.verified[key] = (datetime.fromisoformat(m[1]).timestamp(), m[3] == "True")
            elif (m := READBACK.match(line)) and int(m[2]) == len(self.stations):
                self.readback = int(m[1])
            elif " Loaded " in line and " already verified" in line:
                self.readback = 0
        for line in self.dispatch.lines():
            if (m := RETRY.match(line)) and m[2] == self.key and sid(m[1]) in self.stations:
                self.retries.add(sid(m[1]))

    def live(self):
        with self.lock:
            if self.snapshot and time.monotonic() - self.cached_at < 2:
                return self.snapshot
            self.snapshot = self.collect()
            self.cached_at = time.monotonic()
            return self.snapshot

    def collect(self):
        info = read(self.root / "status.json")
        dispatcher = read(self.root / "dispatch.json") if (self.root / "dispatch.json").exists() else {}
        self.scan()
        now = time.time()
        updated = datetime.fromisoformat(info["updated"]).timestamp()
        total, done = info["requested"], info["archived"]
        if (total != len(self.stations) or not 0 <= done <= total
                or info.get("conditions", {}).get(self.key, 0) != done):
            raise ValueError("Unexpected recorder totals")
        state = info["state"]
        signed = self.root / "expansion-complete.json"
        closeout = self.root / "coverage-closeout.json"
        omitted = {}
        reviews = {k for k, (_, flag) in self.verified.items() if flag}
        if state == "complete":
            state = "awaiting final signoff"
        if signed.exists() and done == total:
            signoff = read(signed)
            if signoff["verified"] == total:
                state = "complete"
                reviews = {sid(k, self.key) for k in signoff["review"]}
        elif closeout.exists() and done < total and "paus" in state:
            result = read(closeout)
            omitted = {sid(k, self.key): why for k, why in result["omitted"].items()}
            if (result["run"] != self.root.name or result["condition"] != self.key
                    or (result["requested"], result["verified"]) != (total, done)
                    or len(self.verified) != done or omitted.keys() != self.stations.keys() - self.verified.keys()):
                raise ValueError("Closeout does not match this run")
            state = "closed with omissions"
            reviews = {sid(k, self.key) for k in result["review"]}
            self.readback = done
        elif dispatcher.get("state") in ("dispatch error", "paused", "waiting for Steam",
                                     "waiting for space", "waiting for existing GTA session") and (
                datetime.fromisoformat(dispatcher["updated"]).timestamp() >= updated):
            state = dispatcher["state"]
        paused = "paus" in state or "waiting" in state or "unresolved" in state
        stale = now - updated > 180 and state != "complete" and not paused and not omitted
        active = state in ("capturing", "draining queue", "starting Story Mode", "retrying capture")
        session = info.get("current_session")
        if self.session != session:
            if session and re.fullmatch(r"session-\d+", session):
                self.batch = [k for p in read(self.root / session / "pairs.json")
                              if (k := sid(p["key"], self.key)) in self.stations]
            else:
                self.batch = []
            self.session = session
        current = sid(info.get("current_pair"), self.key) if active and not stale else None
        pending = sorted(self.retries - self.verified.keys() - omitted.keys())
        errors = {key: v for k, v in info["errors"].items()
                  if (key := sid(k, self.key)) in self.stations and key not in self.verified}
        latest = sorted(self.verified, key=lambda k: self.verified[k][0], reverse=True)
        window = min(max(0, now - info["started"]), 3600)
        bins = [0] * 12
        for key in latest:
            delta = max(0, now - self.verified[key][0])
            if delta >= 3600:
                break
            bins[11 - int(delta // 300)] += 1
        rate = sum(bins) * 3600 / window if window else 0
        regions = regional_status(self.root, self.stations, self.verified, info, self.key)
        if omitted and regions:
            regions.update(deferred=[], validation=[], excluded=[], phase="closed")
        target = total - (len(regions["excluded"]) if regions else 0)
        eta = None
        if (not stale and active and window >= 600 and sum(bins) >= 10 and
                done < target and abs(done - len(self.verified)) <= 1):
            eta = (target - done) * 3600 / rate
        try:
            free = shutil.disk_usage(self.archive).free
        except OSError:
            free = None
        return dict(
            run=self.root.name, condition=self.condition, omitted=omitted,
            now=now, state=state, stale=stale, updated=updated, start=info["started"],
            current=current, total=total, done=done, ids=latest, bins=bins, rate=rate,
            eta=eta, window=window, free=free, size=info["archived_bytes"],
            retries=pending, reviews=sorted(reviews), errors=errors, readback=self.readback,
            regions=regions,
            stopping=(self.root / "stop-after-batch").exists() and active,
            recent=[[k, self.verified[k][0]] for k in latest[:16]],
            phases=Counter(self.stations[k][1] for k in latest),
            batch=dict(total=len(self.batch), done=sum(k in self.verified for k in self.batch),
                       position=self.batch.index(current) + 1 if current in self.batch else None))

    def preview(self, key):
        with self.lock:
            if key not in self.verified:
                self.scan()
            if key not in self.verified:
                return None
        # One low-priority decoder, only on request. No thumbnail files.
        with DECODER_LOCK:
            return self._preview(key)

    @lru_cache(maxsize=4)
    def _preview(self, key):
        image = self.archive / ("station-" + key) / self.key / "panorama.jxl"
        result = subprocess.run(
            [str(self.decoder), str(image), "-", "--output_format=jpg", "--num_threads=1",
             "--jpeg_quality=82", "--downsampling=2"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=15, check=True,
            creationflags=(subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
            if os.name == "nt" else 0)
        if not result.stdout.startswith(b"\xff\xd8"):
            raise ValueError("Invalid decoder output")
        return result.stdout


class Dashboard:
    """Discover installed single-condition jobs for the same station inventory."""

    def __init__(self, root):
        self.anchor = Monitor(root)
        self.monitors = {root: self.anchor}
        self.lock = threading.Lock()

    def discover(self):
        with self.lock:
            for queue in self.anchor.root.parent.glob("static-*/queued.json"):
                root = queue.parent
                if root in self.monitors:
                    continue
                try:
                    q = read(queue)
                    if (q.get("stations") != len(self.anchor.stations)
                            or Path(q["archive"]).parent != self.anchor.archive.parent
                            or Path(q["archive"]).name != root.name):
                        continue
                    candidate = Monitor(root)
                    if (candidate.source == self.anchor.source
                            and candidate.stations == self.anchor.stations):
                        self.monitors[root] = candidate
                except SNAPSHOT_ERRORS:
                    # The dispatcher can be partway through staging a new plan.
                    continue
            return {m.key: m for m in sorted(self.monitors.values(), key=lambda m: (m.queued, m.root.name))}

    def original(self):
        # The older four-condition atlas has a separate set of station IDs.
        folder = self.anchor.root.parent / "static-20261217"
        try:
            start, info = read(folder / "started.json"), read(folder / "status.json")
            counts = info["conditions"]
            if (start["stations"] == 4256 and info["requested"] == 4 * 4256
                    and sum(counts.values()) == info["archived"]
                    and all(k in CONDITIONS and 0 <= n <= 4256 for k, n in counts.items())):
                return dict(total=4256, counts=counts)
        except SNAPSHOT_ERRORS:
            pass
        return None

    def live(self, selected, monitors):
        total = len(self.anchor.stations)
        runs, current = [], None
        for key, (clock, weather) in CONDITIONS.items():
            m = monitors.get(key)
            summary = dict(condition=[key, clock, weather], run=m.root.name if m else None,
                           total=total, done=0, state="queued" if m else "not started")
            details = None
            if m and (m.root / "status.json").exists():
                try:
                    details = m.live()
                    summary.update(done=details["done"], state="stale" if details["stale"] else details["state"])
                except SNAPSHOT_ERRORS:
                    summary.update(state="unavailable", done=None)
            if not details and m and (m.root / "dispatch.json").exists() and summary["state"] == "queued":
                try:
                    summary["state"] = read(m.root / "dispatch.json")["state"]
                except SNAPSHOT_ERRORS:
                    pass
            runs.append(summary)
            if selected == key:
                current = details or dict(
                    **summary, now=time.time(), start=None, updated=None, stale=False, current=None,
                    ids=[], recent=[], phases={}, bins=[0]*12, rate=0, eta=None, window=0, size=0,
                    free=None, regions=None, retries=[], errors={}, reviews=[], omitted={},
                    batch=dict(total=0), readback=0, stopping=False)
        return encode(dict(current, runs=runs, original=self.original()))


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
        url = urlsplit(self.path)
        path = url.path
        dashboard = self.server.dashboard
        try:
            if path in ASSETS:
                name, mime = ASSETS[path]
                return self.reply((HERE / name).read_bytes(), mime)
            query = parse_qs(url.query)
            key = query.get("weather", [self.server.default_weather])[0]
            if key not in CONDITIONS:
                return self.send_error(404)
            monitors = dashboard.discover()
            monitor = monitors.get(key)
            if path == "/api/plan":
                data = (monitor or dashboard.anchor).plan
                if monitor is None:
                    data = encode(dict(json.loads(gzip.decompress(data)), run=None, condition=[key, *CONDITIONS[key]]))
                return self.reply(data, "application/json", compressed=True)
            if path == "/api/live":
                return self.reply(dashboard.live(key, monitors), "application/json", compressed=True)
            if match := re.fullmatch(r"/preview/(\d{5})\.jpg", path):
                if monitor is None or query.get("run", [monitor.root.name])[0] != monitor.root.name:
                    return self.send_error(404)
                data = monitor.preview(match[1])
                if data is not None:
                    return self.reply(data, "image/jpeg", immutable="run" in query)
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
    parser.add_argument("--default-weather", choices=CONDITIONS)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.dashboard = Dashboard(args.job)
        server.default_weather = args.default_weather or server.dashboard.anchor.key
        server.serve_forever()
