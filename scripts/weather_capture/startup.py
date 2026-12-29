"""Startup and retry policy for the matched O16W weather collector."""
from datetime import datetime
from pathlib import Path
import json
import re
import shutil
import time
import traceback


LAUNCHER = Path.home() / 'Documents/Rockstar Games/Launcher/launcher.log'
BLOCK = 'startup-block.json'
SIGN_IN = 'waiting for Rockstar sign-in (code 133)'
START_LIMIT = 180
RESERVE = 2 * 2**30
# Recent high-priority RGB/range pairs are typically 3 MiB, with a maximum
# below 6 MiB. Shorten the last sessions and check the real bytes at publication.
PAIR_BUDGET = 8 * 2**20
SPACE_PAUSE = 'paused at E: space limit'


class OfflineProfileError(RuntimeError):
    pass


class ArchiveLimit(OSError):
    """End a space-limited pass without treating a partial archive as complete."""


def available_rows(free):
    rows = (free - RESERVE) // PAIR_BUDGET
    if rows < 1:
        raise ArchiveLimit('Insufficient room for another station')
    return min(288, rows)


def check_publication(free, files):
    # Also leave room for filesystem allocation and directory entries.
    if free < RESERVE + sum(p.stat().st_size for p in files.values()) + 128 * 1024:
        raise ArchiveLimit('Publication would exceed the archive budget')


def launcher_events(path, since):
    """Read only relevant launcher events, never copy account information to the job."""
    try:
        if path.stat().st_mtime < since:
            return
        with path.open('rb') as stream:
            stream.seek(max(0, path.stat().st_size - 512 * 1024))
            for raw in stream:
                if not any(t in raw for t in (b'-scOfflineOnly', b'code 133', b'Code:', b'SetContext:',
                                              b'Application quit requested')):
                    continue
                try:
                    stamp = datetime.fromisoformat(raw[1:24].decode('ascii')).timestamp()
                except ValueError:
                    continue
                if stamp >= since:
                    yield raw
    except OSError:
        return


def offline_error(log, started):
    offline = False
    for line in launcher_events(log, started):
        if b'[startupinfo]' in line and b'-scOfflineOnly' in line:
            offline = True
        if offline and (b'offline play could not be verified (code 133)' in line or
                        re.search(rb'\[error\]\s+\* Code:\s+133\b', line)):
            return True
    return False


def launcher_refreshed(log, since):
    # An offline game can enter MainWindow even after error 133. Look for
    # the standalone sign-in UI first. Exiting it cleanly permits one probe
    # even if this launcher build doesn't log the normal transition.
    auth = False
    for line in launcher_events(log, since):
        if b'-scOfflineOnly' in line:
            return False
        if b'SetContext: Invalid -> Auth' in line:
            auth = True
        if auth and (b'SetContext: Auth -> MainWindow' in line or
                     b'Application quit requested (exit code: 0)' in line):
            return True
    return False


def blocked(root, log=LAUNCHER):
    path = root / BLOCK
    if not path.exists():
        return False
    info = json.loads(path.read_bytes())
    if launcher_refreshed(log, info['since']):
        return False
    # Allow one explicit probe if launcher versions report sign-in differently.
    request = root / 'retry-startup'
    return not (request.exists() and request.read_text(encoding='utf-8').strip() == info['session'])


def check_start(session, now, resumed, log=LAUNCHER):
    """Only time a game the recorder has identified, before it selects a row."""
    game = session/'game.json'
    if (session/'active-row.txt').exists() or (session/'.battery-pause').exists() or not game.exists():
        return
    elapsed = now - max(game.stat().st_mtime, resumed)
    if elapsed < 30:
        return
    started = json.loads((session/'launch.json').read_bytes())['time']
    if offline_error(log, started):
        raise OfflineProfileError(SIGN_IN)
    if elapsed >= START_LIMIT:
        raise RuntimeError('Story Mode did not select a station in 180 seconds')


def retry_delay(stalls, storage):
    return min(900 if storage else 60, 30 * 2**min(5, max(0, stalls-1)))


def run_weather(job, c, reg, sleep=time.sleep):
    """Keep the original drain, hold and station accounting at every boundary."""
    def held():
        return c.STOP.exists() or (c.ROOT/'hold').exists() or reg.shared_hold()

    stalls = 0
    while True:
        job.session, job.batch, job.retry_detail = None, [], None
        if held():
            job.status('paused after batch')
            return
        before = len(job.receipts)
        try:
            free = shutil.disk_usage(c.destination()).free
            if getattr(c, 'until_reserve', False):
                available_rows(free)
            if free < 2*c.GIB or shutil.disk_usage(c.ROOT).free < 8*c.GIB:
                raise OSError('Low space on archive or temporary drive')
            for path in list(c.READY.glob('station-*/*/capture.json')):
                job.archive(job.plan[path.parent.relative_to(c.READY).as_posix()])
            if len(job.receipts) == len(job.plan):
                return job.finish()
            if job.atlas.api().Win32_Process(Name='GTA5.exe'):
                job.status('waiting for an existing GTA session')
                sleep(30)
                continue
            job.batch = c.next_batch(job.plan, job.receipts, job.failures, job.retry)
            if not job.batch:
                return reg.closeout(job, c)
            if blocked(c.ROOT):
                job.status(SIGN_IN)
                return
            (c.ROOT/BLOCK).unlink(missing_ok=True)
            job.capture()
            stalls = 0
        except ArchiveLimit as exc:
            # capture() has already restored the deployment. A staged pair, if
            # any, stays in ready/ for normal verification on an explicit resume.
            job.session, job.batch, job.retry_detail = None, [], None
            job.status(SPACE_PAUSE)
            c.save(c.ROOT/'capacity-pause.json', dict(
                reason=str(exc), archived=len(job.receipts), reserve_bytes=RESERVE,
                requested=len(job.plan), paused=time.time()))
            c.event(f'{SPACE_PAUSE} with {len(job.receipts)} verified stations')
            return
        except Exception as exc:
            c.event(traceback.format_exc())
            # The underlying capture has already closed its owned process and
            # restored the deployment. A launcher error never spends a station retry.
            if isinstance(exc, OfflineProfileError):
                c.save(c.ROOT/BLOCK, dict(session=job.session.name, since=time.time(), reason=SIGN_IN))
                c.event('Rockstar offline verification failed (133). Sign in to the standalone launcher.')
                job.status(SIGN_IN)
                return
            storage = isinstance(exc, OSError)
            row = job.session/'active-row.txt' if job.session else None
            starting = row is not None and not row.exists()
            if row and not starting and not storage:
                index = row.read_text(encoding='utf-8-sig').strip()
                if index.isdigit() and int(index) < len(job.batch):
                    key = job.batch[int(index)]['key']
                    if key not in job.receipts:
                        job.failures[key] += 1
                        c.save(c.ROOT/'failures.json', dict(job.failures))
            gained = len(job.receipts) - before
            stalls = 0 if gained > 0 else stalls + 1
            delay = retry_delay(stalls, storage)
            state = ('waiting for local storage' if storage else
                     'retrying Story Mode startup' if starting else 'retrying capture')
            job.retry_detail = dict(delay_s=delay, retry_at=time.time()+delay,
                                    new_receipts=gained, consecutive_stalls=stalls)
            c.event(f'Retry in {delay}s after {gained} new verified receipts, {stalls} consecutive stalls')
            for _ in range(delay // 30):
                job.status(state)
                if held():
                    break
                sleep(30)


def install(c, reg, d):
    # The scheduled task checks again every three minutes. Release its lock
    # without copying runtimes, loading receipts or occupying the recorder
    # while an operator is signing in. The first blocked tick below publishes
    # the normal progress snapshot, including all current receipts.
    execute = d.execute
    def dispatch(controller, atlas, plan):
        status = c.ROOT/'status.json'
        if (c.ROOT/BLOCK).exists() and status.exists() and c.load(status)['state'] == SIGN_IN and blocked(c.ROOT):
            return
        return execute(controller, atlas, plan)
    d.execute = dispatch

    class WeatherCollection(c.Collection):
        def run(self):
            return run_weather(self, c, reg)

        def capture(self):
            self.resumed = 0
            return super().capture()

        def watch(self, session):
            if time.monotonic() - self.last < 10:
                return
            super().watch(session)
            if (session/'.battery-pause').exists():
                self.resumed = time.time()
                return
            check_start(session, time.time(), self.resumed)

    c.Collection = WeatherCollection
