"""Apply the daylight recorder's AC-only execution-speed hint to our own workers."""

import ctypes
import importlib.util
import os
import threading
from contextlib import contextmanager

from . import run


@contextmanager
def worker_speed():
    """Leave an existing power choice alone. Restore our changes on battery or exit."""
    path = run.DAY / "daylight_workers_v2.py"
    if (
        os.name != "nt"
        or not path.is_file()
        or run.digest(path)
        != ("b66d3656a49730e1e76a1b22cf1d4115adab6997cd92e0cb302a1992a52b6557")
    ):
        print("Daylight worker helper unavailable, using system scheduling", flush=True)
        yield
        return
    spec = importlib.util.spec_from_file_location("daylight_power", path)
    helper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(helper)
    stop = threading.Event()

    def watch():
        root = os.getpid()
        handles = {}
        power = (ctypes.c_ubyte * 12)()
        try:
            while not stop.is_set():
                ac = helper.power_status(ctypes.byref(power)) and power[0] == 1
                for pid, (h, _, changed) in list(handles.items()):
                    if helper.wait(h, 0) != 258 or not ac:
                        if changed and helper.wait(h, 0) == 258:
                            helper.qos(h, False)
                        helper.close(h)
                        del handles[pid]
                if ac:
                    for parent, pid, name in [
                        (None, root, "python.exe"),
                        *helper.descendants(root),
                    ]:
                        if pid in handles or (parent and parent not in handles):
                            continue
                        h = helper.open_process(0x100000 | 0x1000 | 0x200, False, pid)
                        if not h:
                            continue
                        born = helper.birth(h)
                        if (
                            not born
                            or not helper.matches(h, name)
                            or (
                                parent
                                and (
                                    born < handles[parent][1]
                                    or helper.wait(handles[parent][0], 0) != 258
                                )
                            )
                        ):
                            helper.close(h)
                            continue
                        handles[pid] = h, born, helper.qos(h, True)
                stop.wait(0.28 if ac else 3)
        finally:
            for h, _, changed in handles.values():
                if changed and helper.wait(h, 0) == 258:
                    helper.qos(h, False)
                helper.close(h)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join()
