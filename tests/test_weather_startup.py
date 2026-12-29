from collections import Counter
from datetime import datetime
import json
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.weather_capture import startup


def save(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


def load(path):
    return json.loads(path.read_bytes())


class StartupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.log = self.root/"launcher.log"
        self.session = self.root/"session-123"
        self.session.mkdir()
        self.t = datetime(2026, 1, 1, 12, 0).timestamp()
        save(self.session/"launch.json", {"time": self.t})
        save(self.session/"game.json", {"pid": 99})
        os.utime(self.session/"game.json", (self.t+15, self.t+15))
        self.log.write_text(
            "[2026-01-01 12:00:04.123] [DISPLAY] [startupinfo]     -scOfflineOnly\n"
            "[2026-01-01 12:00:12.000] [ ERROR ] [error] * Code:      133 (0x85)\n"
            "[2026-01-01 12:00:13.000] [DISPLAY] UiWindowController SetContext: Invalid -> MainWindow\n")

    def test_only_a_current_offline_launch_can_block(self):
        self.assertTrue(startup.offline_error(self.log, self.t))
        self.assertFalse(startup.offline_error(self.log, self.t+10))
        self.assertFalse(startup.offline_error(self.log, self.t+120))
        startup.check_start(self.session, self.t+40, 0, self.log)
        with self.assertRaises(startup.OfflineProfileError):
            startup.check_start(self.session, self.t+46, 0, self.log)
        (self.session/"active-row.txt").write_text("0")
        startup.check_start(self.session, self.t+800, 0, self.log)

    def test_battery_and_game_ownership_before_timing(self):
        self.log.unlink()
        pause = self.session/".battery-pause"
        pause.touch()
        startup.check_start(self.session, self.t+600, 0, self.log)
        pause.unlink()
        startup.check_start(self.session, self.t+720, self.t+600, self.log)
        with self.assertRaisesRegex(RuntimeError, "Story Mode"):
            startup.check_start(self.session, self.t+781, self.t+600, self.log)
        (self.session/"game.json").unlink()
        startup.check_start(self.session, self.t+800, 0, self.log)

    def test_block_survives_restart_until_sign_in_or_one_matching_request(self):
        save(self.root/startup.BLOCK, {"session": self.session.name, "since": self.t})
        self.assertTrue(startup.blocked(self.root, self.log))
        (self.root/"retry-startup").write_text("session-122")
        self.assertTrue(startup.blocked(self.root, self.log))
        (self.root/"retry-startup").write_text(self.session.name)
        self.assertFalse(startup.blocked(self.root, self.log))
        save(self.root/startup.BLOCK, {"session": "session-124", "since": self.t+70})
        self.assertTrue(startup.blocked(self.root, self.log))
        with self.log.open("a") as out:
            out.write("[2026-01-01 12:01:25.400] [DISPLAY] UiWindowController SetContext: Invalid -> Auth\n")
            out.write("[2026-01-01 12:01:30.400] [DISPLAY] UiWindowController SetContext: Auth -> MainWindow\n")
        self.assertFalse(startup.blocked(self.root, self.log))
        save(self.root/startup.BLOCK, {"session": "session-125", "since": self.t+130})
        self.assertTrue(startup.blocked(self.root, self.log))
        with self.log.open("a") as out:
            out.write("[2026-01-01 12:02:20.400] [DISPLAY] UiWindowController SetContext: Invalid -> Auth\n")
            out.write("[2026-01-01 12:02:30.400] [DISPLAY] Application quit requested (exit code: 0)\n")
        self.assertFalse(startup.blocked(self.root, self.log))

    def setup_loop(self):
        key = "station-10218/0630-foggy"
        c = SimpleNamespace(ROOT=self.root, STOP=self.root/"stop", READY=self.root/"ready",
                            destination=lambda: self.root, GIB=1, event=Mock(), save=save,
                            next_batch=Mock(return_value=[dict(key=key)]), load=load)
        reg = SimpleNamespace(shared_hold=lambda: False, closeout=Mock())
        job = SimpleNamespace(receipts={}, failures=Counter(), retry=set(), plan={key: {}},
                              atlas=SimpleNamespace(api=lambda: SimpleNamespace(Win32_Process=lambda **kw: [])),
                              status=Mock(), capture=Mock())
        return job, c, reg, key

    def test_offline_block_never_charges_or_relaunches(self):
        job, c, reg, key = self.setup_loop()
        def fail():
            job.session = self.session
            raise startup.OfflineProfileError()
        job.capture.side_effect = fail
        sleep = Mock(side_effect=AssertionError("unexpected sleep"))
        with patch.object(startup, "launcher_refreshed", return_value=False):
            startup.run_weather(job, c, reg, sleep)
            startup.run_weather(job, c, reg, sleep)
            self.assertEqual(job.capture.call_count, 1)
            job.status.assert_called_with(startup.SIGN_IN)
            self.assertEqual(job.failures[key], 0)
            save(c.ROOT/"status.json", {"state": startup.SIGN_IN})
            c.Collection = object
            execute = Mock()
            d = SimpleNamespace(execute=execute)
            startup.install(c, reg, d)
            d.execute(c, job.atlas, job.plan)
            execute.assert_not_called()
            (self.root/"retry-startup").write_text(self.session.name)
            d.execute(c, job.atlas, job.plan)
            execute.assert_called_once()

    def test_bounded_batches_and_exact_publication_check(self):
        reserve, pair = startup.RESERVE, startup.PAIR_BUDGET
        self.assertEqual(startup.available_rows(reserve + pair*500), 288)
        self.assertEqual(startup.available_rows(reserve + pair*4-1), 3)
        self.assertEqual(startup.available_rows(reserve + pair), 1)
        with self.assertRaises(startup.ArchiveLimit):
            startup.available_rows(reserve + pair-1)
        path = self.root/'panorama.jxl'
        path.write_bytes(b'x'*32)
        startup.check_publication(reserve + 128*1024 + 32, {'panorama.jxl':path})
        with self.assertRaises(startup.ArchiveLimit):
            startup.check_publication(reserve + 128*1024 + 31, {'panorama.jxl':path})

    def test_capacity_pause_never_charges_retries_or_signs_off(self):
        for at_boundary in (True, False):
            job,c,reg,key = self.setup_loop()
            c.until_reserve = True
            job.receipts['done'] = {}
            job.plan['done'] = {}
            def limit():
                job.session = self.session
                (job.session/'active-row.txt').write_text('0')
                raise startup.ArchiveLimit('external storage use')
            job.capture.side_effect = limit
            free = startup.RESERVE + (0 if at_boundary else 10*startup.PAIR_BUDGET)
            with patch.object(startup.shutil, 'disk_usage', return_value=SimpleNamespace(free=free)):
                startup.run_weather(job,c,reg,Mock(side_effect=AssertionError('retried')))
            self.assertEqual(job.capture.call_count, int(not at_boundary))
            job.status.assert_called_once_with(startup.SPACE_PAUSE)
            self.assertFalse(job.failures)
            reg.closeout.assert_not_called()
            pause = self.root/'capacity-pause.json'
            self.assertEqual(load(pause)['archived'],1)
            pause.unlink()

    def test_no_row_timeout_has_bounded_delay_and_honors_stop(self):
        job, c, reg, key = self.setup_loop()
        def fail():
            job.session = self.session
            raise RuntimeError("no row")
        job.capture.side_effect = fail
        waits = []
        def sleep(s):
            waits.append(s)
            if len(waits) == 8:
                c.STOP.touch()
        startup.run_weather(job, c, reg, sleep)
        self.assertEqual(job.capture.call_count, 5)
        self.assertEqual(job.failures[key], 0)
        self.assertEqual(job.status.call_args.args, ("paused after batch",))
        self.assertEqual(startup.retry_delay(36, False), 60)
        self.assertEqual(startup.retry_delay(36, True), 900)

    def test_only_real_station_errors_charge_and_storage_is_protected(self):
        for error, charged in [(RuntimeError("crash"), 1), (TimeoutError("storage"), 0)]:
            job, c, reg, key = self.setup_loop()
            (self.session/"active-row.txt").write_text("0")
            def fail():
                job.session = self.session
                raise error
            job.capture.side_effect = fail
            startup.run_weather(job, c, reg, lambda _: c.STOP.touch())
            self.assertEqual(job.failures[key], charged)
            c.STOP.unlink()

    def test_drain_and_closeout_without_starting_another_game(self):
        job, c, reg, key = self.setup_loop()
        c.next_batch.return_value = []
        startup.run_weather(job, c, reg)
        job.capture.assert_not_called()
        reg.closeout.assert_called_once_with(job, c)

    def test_progress_resets_retry_delay_and_holds_prevent_start(self):
        job, c, reg, key = self.setup_loop()
        job.plan["other"] = {}
        def fail():
            job.session = self.session
            if job.capture.call_count == 3:
                job.receipts["other"] = {}
            raise RuntimeError("no progress")
        job.capture.side_effect = fail
        delays = []
        def sleep(_):
            delays.append(job.retry_detail["delay_s"])
            if job.capture.call_count == 3:
                (self.root/"hold").touch()
        startup.run_weather(job, c, reg, sleep)
        self.assertEqual(delays, [30, 60, 60, 30])
        self.assertEqual(job.failures[key], 0)
        self.assertEqual(job.capture.call_count, 3)
        (self.root/"hold").unlink()
        reg.shared_hold = lambda: True
        startup.run_weather(job, c, reg, sleep)
        self.assertEqual(job.capture.call_count, 3)
        job.status.assert_called_with("paused after batch")
