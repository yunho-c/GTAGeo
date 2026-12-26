"""Spatial crash deferral for O16W's static-daylight-20261219 dispatcher.

Install alongside settled_daylight.py. 'check' only simulates selection.
'tick' uses the existing dispatcher lock, receipts and capture implementation.
"""
from collections import Counter
from functools import lru_cache
from pathlib import Path
import json
import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import time
import traceback

RADIUS = 100.0
SETTLED_SHA = 'fb169676a26ae9bec0fdac82b46eaa22120866680c931829c887886af0133c4a'
WORKERS_SHA = 'b66d3656a49730e1e76a1b22cf1d4115adab6997cd92e0cb302a1992a52b6557'
FIRST_VIEW_SHA = '07ecb5e496363a8cca832e4fc65ddea1c86959796f1da7ee5ebd400ba7b225dc'
COLLECTION_SHA = '2ac6c73c7f3562a58e97bb7cd5c20229b45033e5fa3d16e1b9b1223bff3df88f'


def run_daylight(job, c, sleep=time.sleep):
    """Use the frozen collector's checks, counting only consecutive stalls for backoff."""
    stalls = 0
    hold = c.ROOT / 'hold'
    while True:
        job.session, job.batch, job.retry_detail = None, [], None
        if c.STOP.exists() or hold.exists():
            job.status('paused after batch')
            return
        before = len(job.receipts)
        try:
            if shutil.disk_usage(c.destination()).free < 2*c.GIB or shutil.disk_usage(c.ROOT).free < 8*c.GIB:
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
                job.status('unresolved pairs need review')
                return
            job.capture()
            stalls = 0
        except Exception as exc:
            c.event(traceback.format_exc())
            # A tracked validation failure has already detached its session.
            # Storage errors and rows with receipts never spend a station retry.
            if job.session and not isinstance(exc, OSError):
                row = job.session / 'active-row.txt'
                index = row.read_text(encoding='utf-8-sig').strip() if row.exists() else ''
                if index.isdigit() and int(index) < len(job.batch):
                    key = job.batch[int(index)]['key']
                    if key not in job.receipts:
                        job.failures[key] += 1
                        c.save(c.ROOT/'failures.json', dict(job.failures))
            gained = len(job.receipts) - before
            stalls = 0 if gained > 0 else stalls + 1
            delay = min(900, 30 * 2**min(5, max(0, stalls-1)))
            state = 'waiting for local storage' if isinstance(exc, OSError) else 'retrying capture'
            job.retry_detail = dict(delay_s=delay, retry_at=time.time()+delay,
                                    new_receipts=gained, consecutive_stalls=stalls)
            c.event(f'Retry in {delay}s after {gained} new verified receipts, {stalls} consecutive stalls')
            # Keep the rolling totals current and allow a requested boundary
            # to take effect while no game is running.
            for _ in range(delay // 30):
                job.status(state)
                if c.STOP.exists() or hold.exists():
                    break
                sleep(30)


class ValidationFailure(RuntimeError):
    """The publisher knows the completed pair even when GTA is on another row."""

    def __init__(self, pair, phase, error):
        self.key = pair['key']
        self.phase = phase
        super().__init__(f'{phase} failed for {self.key}: {error}')


def track_publication(publish):
    def tracked(session, output, pair, prefix, heads):
        try:
            return publish(session, output, pair, prefix, heads)
        except OSError:
            raise  # Storage interruptions never consume station retries.
        except Exception as exc:
            if str(exc) == 'Degenerate stencil readback':
                # The session normally clears scratch on exit. Retain diagnostic
                # evidence outside ready/ and outside the production archive.
                ground = session / 'ground-view-pano'
                review = session / 'rejected-stencil'
                try:
                    review.mkdir(exist_ok=True)
                    for path in ground.glob(prefix + '_*'):
                        if path.name.endswith(('_rgb.jxl', '_projection.json', '_stencil.png',
                                               '_D_rgb.jpg', '_D_depth.exr', '_static.csv')):
                            shutil.copy2(path, review/path.name)
                except OSError as copy_error:
                    exc.add_note(f'Could not retain all diagnostic files: {copy_error}')
            raise ValidationFailure(pair, 'publish', exc) from exc
    return tracked


def install_tracking(c, verifier, save):
    """Intercept only pair-specific errors. Retain native active-row crash handling."""
    verifier.publish = track_publication(verifier.publish)
    write_status = c.save_status
    failure = None
    retry_detail = None

    def status(snapshot):
        nonlocal failure
        if failure is not None and snapshot['state'] == 'retrying capture':
            snapshot.update(current_pair=failure['key'], current_session=failure['session'],
                            current_pass='daylight', validation_failure=failure)
        elif snapshot['state'] != 'retrying capture':
            failure = None
        if retry_detail is not None:
            snapshot['retry_detail'] = retry_detail
        write_status(snapshot)

    class Tracked(c.Collection):
        def run(self):
            return run_daylight(self, c)

        def status(self, state):
            nonlocal retry_detail
            retry_detail = getattr(self, 'retry_detail', None)
            try:
                return super().status(state)
            finally:
                retry_detail = None

        def archive(self, pair):
            try:
                return super().archive(pair)
            except (OSError, ValidationFailure):
                raise
            except Exception as exc:
                if not self.session:
                    raise
                raise ValidationFailure(pair, 'archive', exc) from exc

        def capture(self):
            nonlocal failure
            try:
                return super().capture()
            except ValidationFailure as exc:
                # The base capture has closed this session. Detach it so run()
                # cannot also charge the later active-row.txt. Keep the original
                # session directory, native cursor and exponential backoff.
                session, self.session = self.session, None
                if session is None or exc.key not in {p['key'] for p in self.batch}:
                    raise
                charged = exc.key not in self.receipts
                if charged:
                    self.failures[exc.key] += 1
                    save(c.ROOT/'failures.json', dict(self.failures))
                failure = dict(session=session.name, key=exc.key, phase=exc.phase,
                               charged=charged, message=str(exc))
                save(session/'validation-failure.json', failure)
                raise

    c.Collection = Tracked
    c.save_status = status


def crash_history(root, failures):
    """Count one attributed recorder exit per session, excluding other failures."""
    counts = Counter()
    # Full tracebacks are durable even after the dispatch log is rotated.
    sessions = set()
    active = None
    with (root / 'events.log').open(encoding='utf-8') as log:
        for line in log:
            m = re.match(r'^\S+ Begin (session-\d+): ', line)
            if m:
                active = m[1]
            elif line.startswith('RuntimeError: Recorder exited with '):
                m = re.search(r'[/\\](session-\d+)[/\\]logs[/\\]launcher\.log\s*$', line)
                if m:
                    sessions.add(m[1])
            elif active and line.strip() == 'RuntimeError: Game script aborted':
                sessions.add(active)
    for name in sorted(sessions):
        folder = root / name
        row = folder / 'active-row.txt'
        if not row.exists():
            continue  # startup failed before a station was selected
        index = row.read_text(encoding='utf-8-sig').strip()
        if not index.isdigit():
            continue
        pairs = json.loads((folder / 'pairs.json').read_bytes())
        if int(index) < len(pairs):
            counts[pairs[int(index)]['key']] += 1
    return counts & Counter(failures)


def regions(plan, crashes):
    """Two events within 100 m horizontally, including a repeat at one station."""
    xy = {k: plan[k]['xyz'][:2] for k in crashes}
    centers = {k for k, n in crashes.items() if n >= 2}
    keys = list(crashes)
    for i, k in enumerate(keys):
        for other in keys[:i]:
            if math.dist(xy[k], xy[other]) <= RADIUS:
                centers.update((k, other))
    area = {k for k, p in plan.items()
            if any(math.dist(p['xyz'][:2], xy[c]) <= RADIUS for c in centers)}
    return centers, area


def select(choose, rows, done, failures, retry, limit, deferred):
    # The parent expects the full plan for route lookups. Its second argument
    # is a membership filter. Never change the actual receipt map or counters.
    excluded = set(done).union(deferred)
    batch = choose(rows, excluded, failures, retry, limit)
    if batch:
        return 'ordinary', batch
    # All non-deferred work is verified or has exhausted its original retry cap.
    # Allow the original selector to handle phase, retry and tunnel ordering.
    return 'recovery', choose(rows, done, failures, retry, limit)


def tunnel_order(tunnel, counts):
    """Start between known crashes when both approaches to a stretch have failed."""
    route = sorted(tunnel, reverse=True)
    crashes = [i for i, k in enumerate(route) if counts.get(k, 0) > 0]
    # Try the middle of each untouched gap before approaching either portal.
    # Include every key. The original selector still enforces attempts and receipts.
    gaps = [(a+1, b) for a, b in zip(crashes, crashes[1:]) if b-a > 2]
    middle = []
    for start, end in sorted(gaps, key=lambda x: x[0]-x[1]):
        mid = (start+end-1)//2
        middle.extend(route[mid:end])
        middle.extend(reversed(route[start:mid]))
    included = set(middle)
    return middle + [k for k in route if k not in included]


def player_options():
    """Nearby player positions only. Camera centers always come from the immutable plan."""
    options = {5162: (5161,5163), 8284: (8285,), 8258: (8257,),
               5698: (5699,), 7865: (7866,), 8493: (8492,8494), 9664: (9665,9663),
               11495: (11494,), 18851: (18850,), 19116: (19115,19117),
               19354: (19355,19353), 19514: (19513,19515), 19808: (19809,19807),
               19978: (19977,), 20728: (20727,20729), 21693: (21692,21694)}
    for n in range(8259,8284):
        options[n] = (n-1, n+1)
    def key(i):
        return f'station-{i:05d}/daylight'
    return {key(k): tuple(map(key, v)) for k,v in options.items()}


def recovery_player(rows, done, eligible, area, attempts):
    # Only change the hidden player during final regional recovery. Try a particular
    # pairing once after GTA reached the site. Do not use a failed or pending anchor.
    for k, neighbors in player_options().items():
        if k not in area or k in done or k not in rows or eligible.get(k, 0) >= 6:
            continue
        for neighbor in neighbors:
            if (neighbor in rows and neighbor in done and (k, neighbor) not in attempts
                    and math.dist(rows[k]['xyz'], rows[neighbor]['xyz']) <= 21.1):
                return k, neighbor
    # The immediate road neighbours have been tried. P3 compared four controls
    # with a more distant hidden player, without moving the recording camera.
    # Each approach is tried at most once. Leave the last retry unused by
    # this pass. Some of the closest usable locations are on another road.
    for station, anchor in ((7865, 7954), (19116, 19132), (19354, 19698),
                            (5698, 18823), (11495, 8257), (19514, 19353),
                            (19978, 19976), (20728, 19976), (21693, 21695),
                            (8284, 8286), (8283, 8285), (8259, 8257),
                            # Other side of the intersection after the first
                            # approach failed. Both anchors have verified pairs.
                            (5698, 18824), (7865, 7876)):
        k, neighbor = (f'station-{n:05d}/daylight' for n in (station, anchor))
        if (k in rows and k in area and k not in done and 0 < eligible.get(k, 0) < 5
                and neighbor in rows and neighbor in done and (k, neighbor) not in attempts
                and math.dist(rows[k]['xyz'], rows[neighbor]['xyz']) <= 40.01):
            return k, neighbor
    return None


def reached_players(root):
    attempts = set()
    for f in root.glob('session-*/player-anchors.json'):
        if (f.parent/'active-row.txt').is_file() and (f.parent/'closed.json').is_file():
            a, = json.loads(f.read_bytes())['anchors']
            attempts.add((a['key'], a['player_station']))
    return attempts


def recovery_order(choose, rows, done, failures, retry, limit, tunnel, counts):
    """Reserve repeated recorder exits for a separate pass, without spending their retries."""
    # The full tunnel was parked after six crashes at its low-numbered entrance.
    # Keep the parent route's outside-first rule within each pass. Approach the
    # still unseen portion from the opposite end and checkpoint it before retries.
    parked = {k for k, n in counts.items() if n >= 2 and k not in done}
    ordered = {k: v for k, v in rows.items() if k not in tunnel}
    ordered.update((k, rows[k]) for k in tunnel_order(tunnel, counts))
    for skip in (parked, set()):
        batch = choose(ordered, set(done) | skip, failures, retry, limit)
        if batch:
            if batch[0]['key'] in tunnel and not failures[batch[0]['key']]:
                batch = [p for p in batch if not failures[p['key']]]
            return batch, skip
    return [], set()


class RegionalQueue:
    def __init__(self, plan, parent, directory, tunnel, save=None, recovery=None):
        self.plan = plan
        self.parent = parent
        self.root = directory
        self.tunnel = set(tunnel)
        self.save = save
        self.recovery = dict(recovery or {})
        self.player = None

    @lru_cache(maxsize=1)
    def history(self, signature):
        counts = crash_history(self.root, dict(signature))
        centers, area = regions(self.plan, counts)
        # Keep the existing route-v1 deferral for the full affected tunnel.
        if sum(n for k, n in signature if k in self.tunnel) >= 6:
            area.update(self.tunnel)
        area.update(self.recovery)
        return counts, centers, area

    def __call__(self, rows, done, failures, retry, limit=288):
        signature = tuple(sorted((k, n) for k, n in failures.items() if n))
        counts, centers, area = self.history(signature)
        # The pre-fix loop already exceeded the six-attempt threshold. Keep its
        # entire count on disk, and reserve one fresh attempt in recovery only.
        eligibility = Counter(failures)
        for key, baseline in self.recovery.items():
            if eligibility[key] < baseline:
                raise ValueError('Validation failure history regressed: ' + key)
            eligibility[key] = 5 + eligibility[key] - baseline
        phase, batch = select(self.parent, rows, done, eligibility, retry, limit, area)
        parked = set()
        self.player = None
        if (phase == 'recovery' and self.tunnel and self.tunnel <= rows.keys()
                and sum(n for k, n in signature if k in self.tunnel) >= 6):
            batch, parked = recovery_order(self.parent, rows, done, eligibility, retry,
                                           limit, self.tunnel, counts)
            if batch:
                self.player = recovery_player(rows, done, eligibility, area, reached_players(self.root))
                if self.player:
                    k, neighbor = self.player
                    # Isolate the last stitch from a possible crash on the next teleport.
                    batch = self.parent(rows, set(rows) - {k}, eligibility, retry, 1)
                    if [p['key'] for p in batch] != [k]:
                        raise ValueError('Recovery selector disagreement')
                    parked.discard(k)
        if self.save:
            pending = sorted(area.difference(done))
            self.save(self.root / 'regions.json', dict(
                controller=os.getpid(), radius_xy_m=RADIUS, crashes=counts,
                player_anchor=self.player,
                centers=sorted(centers), deferred=pending, phase=phase,
                repeat_crashes_parked=sorted(parked),
                validation_deferred=sorted(self.recovery.keys() - set(done)),
                verified_before_batch=len(done), selected=[p['key'] for p in batch]))
        return batch


def observe_workers(c, root, worker):
    """Carry over the existing AC-only speed hint when the controller changes."""
    original = c.start
    launched = False

    def start(session, atlas):
        nonlocal launched
        if not launched:
            launched = True
            try:
                log = root / f'worker-speed-{os.getpid()}-{session.name}.log'
                with log.open('xb') as out:
                    proc = subprocess.Popen(
                        [sys.executable, '-B', '-u', str(worker)], cwd=root,
                        stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                        creationflags=subprocess.CREATE_NO_WINDOW)
                c.event(f'Daylight worker observer {proc.pid} for controller {os.getpid()}: {log.name}')
            except OSError as exc:
                c.event(f'Optional daylight worker observer unavailable: {exc}')
        return original(session, atlas)

    c.start = start


def install_first_view(c, settled):
    """Use the matched B1/B2 build only on a private copy of the frozen runtime."""
    d = settled.d
    folder = d.ROOT / 'settle-1s-sync6-v1'
    manifest = folder / 'profile.json'
    d.require(d.sha(manifest) == FIRST_VIEW_SHA, 'Unrecognized first-view profile')
    profile = d.read(manifest)
    d.require(profile['previous_profile'] == d.sha(settled.PROFILE / 'profile.json')
              and profile['batch_limit'] == c.BATCH and profile['approved_for_production']
              and profile['prior'] == settled.verify_profile()['prior'],
              'Mismatched daylight baseline')
    for name, digest in {**profile['sha256'], **profile['evidence']}.items():
        d.require(d.sha(folder / name) == digest, 'First-view input changed ' + name)

    def runtime():
        # Apply once to the original runtime. The candidate already contains
        # the shared camera and actor guard from settle-v2.
        rt = c.RUNTIME
        d.require(rt.parent == d.ROOT and rt.name.startswith('runtime-exec-'),
                  'Expected private runtime')
        return settled.apply_profile(rt, profile, folder)

    c.capture_runtime = runtime
    return {'profile.json': manifest, 'DataGenerator.cs': folder / settled.MOD,
            'StaticSceneGuard.cs': folder / settled.guard.SOURCE,
            **{name: folder / name for name in profile['evidence']}}


def bind(settled, live):
    d = settled.d
    root = d.ROOT
    d.require(Path(__file__).resolve() == root / 'daylight_regions.py'
              and d.sha(root / 'settled_daylight.py') == SETTLED_SHA, 'Unexpected daylight controller')
    worker = root / 'daylight_workers_regions.py'
    prior = root / 'daylight_workers_v2.py'
    allowed = "('guarded_daylight.py', 'route_daylight.py', 'settled_daylight.py')"
    source = prior.read_text(encoding='utf-8')
    d.require(d.sha(prior) == WORKERS_SHA and source.count(allowed) == 1 and
              worker.read_text(encoding='utf-8') == source.replace(allowed, "('daylight_regions.py',)"),
              'Unexpected worker observer')
    c, atlas, plan = settled.production()
    d.require(c.BATCH == 288 and d.sha(Path(c.__file__)) == COLLECTION_SHA,
              'Unexpected batch size or collection implementation')
    profile_files = install_first_view(c, settled)
    record = root / 'validation-recovery.json'
    recovery = d.read(record)['defer'] if record.exists() else {}
    d.require(all(k in plan and isinstance(n, int) and n >= 6 for k,n in recovery.items()),
              'Invalid validation recovery list')
    queue = RegionalQueue(plan, c.next_batch, root, settled.route.STRETCH, d.save if live else None, recovery)
    c.next_batch = queue
    test = root/'yaw-test-20261221'/'P2'
    helper = test/'player_anchor.py'
    d.require(d.sha(helper) == '701f5819279d1b2770a39ad74de92f75921a270987a137f75a07ad2c1519b02e'
              and d.sha(test/'result.json') == '885c1cb62a96420c6d4ae64df2783056a0b34316841456cf821c0a16461a7f7d',
              'Player control evidence changed')
    further = test.parent/'P3'
    d.require(d.sha(further/helper.name) == d.sha(helper)
              and d.sha(further/'result.json') == 'f94b3e562117909befe84b4b919288996f44df8b0a171624d5d8073a31119c30'
              and d.sha(further/'controls-4.json') == 'c247dc52857df8e7f2c0d8c8900982e66c2a76b6c68ad3eb37c3ef5ceee60b29',
              'Extended player control evidence changed')
    spec = importlib.util.spec_from_file_location('tested_player_anchor', helper)
    player = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(player)
    prepare = c.prepare
    def prepare_session(items, runtime, **opts):
        session = prepare(items, runtime, **opts)
        if queue.player:
            k, neighbor = queue.player
            ref = c.RECEIPTS/neighbor/'receipt.json'
            d.require([p['key'] for p in items] == [k] and
                      d.read(ref)['station_id'] == plan[neighbor]['station_id']
                      and not (c.RECEIPTS/k/'receipt.json').exists(), 'Invalid recovery visit')
            original = d.sha(session/'capture-conditions.csv')
            player.prepare(session, [(k,neighbor)], plan, {neighbor})
            d.require(d.sha(session/'capture-conditions.csv') == original and
                      d.read(session/'pairs.json') == items, 'Camera or identity changed')
            if live:
                c.event(f'Hidden player at {neighbor} for {k}, camera plan unchanged')
        return session
    c.prepare = prepare_session
    if live:
        import verify_pilot_panoramas as verifier
        d.require(c.monitor.__globals__ is vars(verifier), 'Wrong publisher module')
        install_tracking(c, verifier, d.save)
        observe_workers(c, root, worker)
        send = c.send

        def publish(where, files):
            result = send(where, files)
            if where == 'catalog/plan':
                files = {**profile_files, 'daylight_regions.py': Path(__file__), worker.name: worker}
                if recovery:
                    files[record.name] = record
                send('catalog/recovery-order-v5', {**files, helper.name: helper,
                      'player-test.json': test/'result.json', 'p3-test.json': further/'result.json',
                      'p3-comparison.json': further/'controls-4.json'})
            return result

        c.send = publish
    return c, atlas, plan


def check(settled):
    """Replay the queue from existing receipts without launching or writing anything."""
    d = settled.d
    c, _, plan = bind(settled, False)
    root = d.ROOT
    done = {p.parent.relative_to(root / 'receipts').as_posix()
            for p in (root / 'receipts').glob('station-*/*/receipt.json')}
    failures = Counter(d.read(root / 'failures.json'))
    retries = {d.read(p)['pair']['key'] for p in root.glob('session-*/*-retry.json')}
    counts, centers, area = c.next_batch.history(tuple(sorted(failures.items())))
    d.require(len(plan) == 18563 and done <= plan.keys(), 'Invalid receipt inventory')
    known = {settled.route.key(i) for i in (4531, 4533, 5276, 5279, *range(8258, 8264))}
    d.require(known <= centers and set(settled.route.STRETCH) <= area, 'Missing known clusters')
    pending = area - done
    print(f'Existing {len(done)}, exits {sum(counts.values())}, centers {len(centers)}, '
          f'deferred {len(pending)}, next ordinary {len(set(plan) - done - area)}')
    print('Centers:', ' '.join(sorted(k[8:13] for k in centers)))
    print('Deferred:', ' '.join(sorted(k[8:13] for k in pending)))
    stages = Counter()
    while True:
        batch = c.next_batch(plan, done, failures, retries)
        if not batch:
            break
        keys = [p['key'] for p in batch]
        d.require(0 < len(keys) == len(set(keys)) <= c.BATCH and done.isdisjoint(keys)
                  and len({p['phase'] for p in batch}) == 1, 'Bad selection')
        ordinary = any(k not in done and k not in area and failures[k] < 6 for k in plan)
        d.require(all((k not in area) == ordinary for k in keys), 'Wrong pass or mixed batch')
        d.require(all(p['attempt'] == (2 if p['key'] in retries else 1) for p in batch),
                  'Retry marker lost')
        stages['ordinary' if ordinary else 'recovery'] += len(keys)
        done.update(keys)
    exhausted = {k for k in plan if failures[k] >= 6 and k not in done}
    d.require(done | exhausted == set(plan), 'Incomplete queue simulation')
    print(f'Simulated {dict(stages)}, total {len(done)}, exhausted {len(exhausted)}')


if __name__ == '__main__':
    import settled_daylight as settled
    if sys.argv[1:] == ['check']:
        check(settled)
    elif sys.argv[1:] == ['tick']:
        settled.d.bind = lambda: bind(settled, True)
        settled.d.main()
    else:
        raise SystemExit('Choose check or tick')
