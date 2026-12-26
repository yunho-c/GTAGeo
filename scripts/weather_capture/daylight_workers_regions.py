"""Scope the Windows execution-speed hint to the active daylight workers on AC.

Does not launch or control captures. Run once per live controller. Exits when
the controller exits. Child handles are held only while those workers run.
"""
import argparse
from collections import Counter
import ctypes as ct
from ctypes import wintypes as w
from datetime import datetime
import json
import os
from pathlib import Path
import time

import win32com.client

ROOT = Path(os.environ['LOCALAPPDATA']) / 'GTAGeo/static-daylight-20261219'
K = ct.WinDLL('kernel32', use_last_error=True)


class ProcessEntry(ct.Structure):
    _fields_ = [('dwSize', w.DWORD), ('cntUsage', w.DWORD), ('pid', w.DWORD),
                ('heap', ct.c_size_t), ('mod', w.DWORD), ('threads', w.DWORD),
                ('parent', w.DWORD), ('base', w.LONG), ('flags', w.DWORD),
                ('image', w.WCHAR * 260)]


def api(name, restype, *args):
    f = getattr(K, name)
    f.argtypes, f.restype = args, restype
    return f


close = api('CloseHandle', w.BOOL, w.HANDLE)
snapshot = api('CreateToolhelp32Snapshot', w.HANDLE, w.DWORD, w.DWORD)
first = api('Process32FirstW', w.BOOL, w.HANDLE, ct.POINTER(ProcessEntry))
next_process = api('Process32NextW', w.BOOL, w.HANDLE, ct.POINTER(ProcessEntry))
open_process = api('OpenProcess', w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
wait = api('WaitForSingleObject', w.DWORD, w.HANDLE, w.DWORD)
get_info = api('GetProcessInformation', w.BOOL, w.HANDLE, ct.c_int, w.LPVOID, w.DWORD)
set_info = api('SetProcessInformation', w.BOOL, w.HANDLE, ct.c_int, w.LPVOID, w.DWORD)
power_status = api('GetSystemPowerStatus', w.BOOL, w.LPVOID)
times = api('GetProcessTimes', w.BOOL, w.HANDLE, *([w.LPVOID] * 4))
image_path = api('QueryFullProcessImageNameW', w.BOOL, w.HANDLE, w.DWORD, w.LPWSTR, ct.POINTER(w.DWORD))
allowed = {'python.exe', 'cjxl.exe', 'djxl.exe'}


def descendants(root):
    snap = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if snap in (None, w.HANDLE(-1).value):
        return
    children = {}
    try:
        e = ProcessEntry()
        e.dwSize = ct.sizeof(e)
        ok = first(snap, ct.byref(e))
        while ok:
            name = e.image.lower()
            if name in allowed:
                children.setdefault(e.parent, []).append((e.pid, name))
            ok = next_process(snap, ct.byref(e))
    finally:
        close(snap)
    queue = [root]
    for parent in queue:
        for pid, name in children.get(parent, []):
            if pid not in queue:
                queue.append(pid)
                yield parent, pid, name


def birth(h):
    values = [ct.c_uint64() for _ in range(4)]
    if not times(h, *(ct.byref(v) for v in values)):
        return None
    return values[0].value


def matches(h, name):
    buf = ct.create_unicode_buffer(1024)
    size = w.DWORD(len(buf))
    return (image_path(h, 0, buf, ct.byref(size)) and
            Path(buf.value).name.lower() == name)


def qos(h, enable):
    # ProcessPowerThrottling, version 1, EXECUTION_SPEED only. Keep timer policy.
    cfg = (w.DWORD * 3)(1, 0, 0)
    if not get_info(h, 4, ct.byref(cfg), ct.sizeof(cfg)):
        return False
    if (cfg[1] & 1) != int(not enable) or cfg[2] & 1:
        return False
    cfg[1] = (cfg[1] & ~1) | int(enable)
    return bool(set_info(h, 4, ct.byref(cfg), ct.sizeof(cfg)))


def watch(seconds):
    s = json.loads((ROOT / 'status.json').read_bytes())
    pid = int(s['pid'])
    if s['requested'] != 18563 or s['storage'] != 'O16W-E':
        raise ValueError('Unexpected source')
    control = open_process(0x100000 | 0x1000 | 0x200, False, pid)
    if not control:
        raise OSError('Controller not open')
    handles = {}
    counts = Counter()
    seen = set()
    try:
        procs = list(win32com.client.GetObject('winmgmts:').ExecQuery(
            f"SELECT CommandLine FROM Win32_Process WHERE Name='python.exe' AND ProcessId={pid}"))
        expected = tuple(f"{ROOT / name} tick" for name in ('daylight_regions.py',))
        if len(procs) != 1 or not procs[0].CommandLine.endswith(expected):
            raise ValueError('Unexpected controller')
        start = birth(control)
        if start is None or wait(control, 0) != 258:
            return
        handles[pid] = (control, start)
        print(datetime.now().isoformat(), 'Observing daylight controller', pid, flush=True)
        end = time.monotonic() + seconds if seconds else float('inf')
        report = time.monotonic() + 900
        battery = (ct.c_ubyte * 12)()
        while time.monotonic() < end and wait(control, 0) == 258:
            ac = power_status(ct.byref(battery)) and battery[0] == 1
            for p, (h, _) in list(handles.items()):
                if not ac and p in seen:
                    if qos(h, False):
                        seen.remove(p)
                if p != pid and (wait(h, 0) != 258 or (not ac and p not in seen)):
                    close(h)
                    del handles[p]
                    seen.discard(p)
            if ac:
                for parent, p, name in descendants(pid):
                    if p in handles or parent not in handles:
                        continue
                    h = open_process(0x100000 | 0x1000 | 0x200, False, p)
                    if not h:
                        continue
                    b = birth(h)
                    if not b or b < handles[parent][1] or wait(handles[parent][0], 0) != 258 or not matches(h, name):
                        close(h)
                        continue
                    handles[p] = (h, b)
                    if qos(h, True):
                        seen.add(p)
                        counts[name] += 1
                if pid not in seen and qos(control, True):
                    seen.add(pid)
                    counts['controller'] += 1
            if time.monotonic() >= report:
                print(datetime.now().isoformat(), counts, flush=True)
                report = time.monotonic() + 900
            time.sleep(.28 if ac else 3)
    finally:
        for p, (h, _) in handles.items():
            if p in seen and wait(h, 0) == 258:
                qos(h, False)
            if h != control:
                close(h)
        close(control)
        print(datetime.now().isoformat(), 'Finished', counts, flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, default=0)
    watch(parser.parse_args().seconds)
