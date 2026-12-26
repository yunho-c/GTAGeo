"""Offline controller tests. Never access a running game, archive or Windows task."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from scripts.daylight_regions import (
    RegionalQueue, ValidationFailure, crash_history, install_first_view, install_tracking, regions,
    recovery_order, tunnel_order, recovery_player, reached_players,
    run_daylight,
)


class ProgressRetryTests(unittest.TestCase):
    def simulate(self, steps, stop=False):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ready = root / 'ready'
            ready.mkdir()
            session = root / 'session'
            session.mkdir()
            (session / 'active-row.txt').write_text('0')
            queue = iter(steps)
            events, waits, snapshots = [], [], []
            key = 'station-99999/daylight'
            api = SimpleNamespace(Win32_Process=lambda **kwargs: [])
            job = SimpleNamespace(receipts={}, failures=Counter(), retry=set(), plan={key: {}},
                                  atlas=SimpleNamespace(api=lambda: api))

            def capture():
                step = next(queue, 'stop')
                if step == 'stop':
                    c.STOP.touch()
                    return
                job.session = session
                if step == 'storage':
                    raise OSError('drive temporarily unavailable')
                for _ in range(step):
                    job.receipts[len(job.receipts)] = True
                if stop:
                    c.STOP.touch()
                raise RuntimeError('Recorder exited')

            job.plan.update({i: {} for i in range(3000)})
            job.capture = capture
            job.status = lambda state: snapshots.append((state, job.retry_detail))
            c = SimpleNamespace(ROOT=root, READY=ready, STOP=root/'stop-after-batch', GIB=1,
                                destination=lambda: root, event=events.append, save=lambda *args: None,
                                next_batch=lambda *args: [{'key':key}])
            run_daylight(job, c, sleep=waits.append)
            self.assertEqual(snapshots[-1], ('paused after batch', None))
            details = []
            for state, detail in snapshots[:-1]:
                if not details or detail is not details[-1]:
                    details.append(detail)
            return [d['delay_s'] for d in details], sum(waits), job.failures[key]

    def test_seven_productive_exits_do_not_accumulate_delays(self):
        self.assertEqual(self.simulate([56,264,159,77,159,284,170]), ([30]*7, 210, 7))

    def test_backoff_on_stalls_and_storage_preserves_failure_budget(self):
        steps = [0,0,0,0,0,'storage','storage',4,0,0]
        delays = [30,60,120,240,480,900,900,30,30,60]
        self.assertEqual(self.simulate(steps), (delays, sum(delays), 8))

    def test_boundary_takes_effect_before_delay(self):
        self.assertEqual(self.simulate([10], stop=True), ([30], 0, 1))


class FirstViewTests(unittest.TestCase):
    def test_profile_only_applies_to_private_copies_and_pins_evidence(self):
        def require(ok, why):
            if not ok:
                raise ValueError(why)

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            d = SimpleNamespace(ROOT=root, sha=lambda p: sha256(p.read_bytes()).hexdigest(),
                                read=lambda p: json.loads(p.read_bytes()), require=require)
            prior = root / 'settle-v2'
            prior.mkdir()
            (prior / 'profile.json').write_bytes(b'previous')
            folder = root / 'settle-1s-sync6-v1'
            folder.mkdir()
            for name in ('source', 'dll', 'guard', 'score'):
                (folder / name).write_text(name)
            manifest = folder / 'profile.json'
            profile = dict(batch_limit=288, prior={'source': 'old'}, approved_for_production=True,
                           original_quality_pass=False, repeat_quality_pass=False,
                           eligible_for_rollout=False, previous_profile=d.sha(prior / 'profile.json'),
                           sha256={k:d.sha(folder / k) for k in ('source', 'dll', 'guard')},
                           evidence={'score':d.sha(folder / 'score')})
            manifest.write_text(json.dumps(profile))
            settled = SimpleNamespace(d=d, MOD='source', guard=SimpleNamespace(SOURCE='guard'),
                                      PROFILE=prior, verify_profile=lambda: dict(prior={'source':'old'}),
                                      apply_profile=lambda *args: args)
            c = SimpleNamespace(BATCH=288, RUNTIME=root / 'runtime')
            with patch('scripts.daylight_regions.FIRST_VIEW_SHA', d.sha(manifest)):
                files = install_first_view(c, settled)
                self.assertEqual(set(files), {'profile.json', 'DataGenerator.cs', 'StaticSceneGuard.cs', 'score'})
                with self.assertRaisesRegex(ValueError, 'private runtime'):
                    c.capture_runtime()
                c.RUNTIME = root / 'runtime-exec-1'
                self.assertEqual(c.capture_runtime(), (c.RUNTIME, profile, folder))
                for name in ('score', 'dll', 'profile.json'):
                    item = folder / name
                    data = item.read_bytes()
                    item.write_bytes(b'changed')
                    with self.assertRaises(ValueError):
                        install_first_view(c, settled)
                    item.write_bytes(data)
            # Independent release authority is required even for a score with good timing.
            manifest.write_text(json.dumps(dict(profile, approved_for_production=False)))
            with patch('scripts.daylight_regions.FIRST_VIEW_SHA', d.sha(manifest)):
                with self.assertRaisesRegex(ValueError, 'Mismatched daylight baseline'):
                    install_first_view(c, settled)


class RegionTests(unittest.TestCase):
    def test_tunnel_interior_after_crashes_from_both_directions(self):
        route = [str(i) for i in range(8258, 8305)]
        fails = Counter({str(i): 1 for i in range(8258, 8264)})
        self.assertEqual(tunnel_order(set(route), fails), route[::-1])
        fails.update(['8284','8283'])
        order = tunnel_order(set(route), fails)
        self.assertCountEqual(order, route)
        self.assertEqual(order[:10], [str(i) for i in range(8273, 8263, -1)])
        self.assertEqual(order[10:19], [str(i) for i in range(8274, 8283)])
        fails['8273'] += 1
        order = tunnel_order(set(route), fails)
        self.assertCountEqual(order, route)
        self.assertEqual(order[0], '8278')

    def test_player_recovery_requires_verified_nearby_pair_and_keeps_budget(self):
        first, k, other = [f'station-{i:05d}/daylight' for i in (5161,5162,5163)]
        rows = {first: dict(xyz=[0,0,0]), k: dict(xyz=[20,0,0]), other: dict(xyz=[40,0,0])}
        done, area, visits = {first, other}, {k}, set()
        failures = Counter({k: 2})
        def choose():
            return recovery_player(rows, done, failures, area, visits)
        self.assertEqual(choose(), (k, first))
        visits.add((k, first))
        self.assertEqual(choose(), (k, other))
        done.remove(other)
        self.assertIsNone(choose())
        done.add(other)
        failures[k] = 6
        self.assertIsNone(choose())
        failures[k] = 2
        rows[other]['xyz'][2] = 12
        self.assertIsNone(choose())
        self.assertEqual(failures, {k: 2})

    def test_alternate_anchor_is_last_resort_in_recovery_only(self):
        k, adjacent, cross = [f'station-{n:05d}/daylight' for n in (7865, 7866, 7954)]
        rows = {k: dict(xyz=[0,0,0]), adjacent: dict(xyz=[20,0,0]),
                cross: dict(xyz=[0,40,0])}
        done, area, attempts = {adjacent, cross}, {k}, set()
        def choose(n=4):
            return recovery_player(rows, done, {k:n}, area, attempts)
        self.assertEqual(choose(), (k, adjacent))
        attempts.add((k, adjacent))
        self.assertEqual(choose(), (k, cross))
        self.assertIsNone(choose(0))
        self.assertIsNone(choose(5))
        self.assertIsNone(choose(6))
        area.clear()
        self.assertIsNone(choose())
        area.add(k)
        done.remove(cross)
        self.assertIsNone(choose())
        done.add(cross)
        rows[cross]['xyz'][2] = 2
        self.assertIsNone(choose())
        rows[cross]['xyz'][2] = 0
        self.assertEqual(choose(), (k, cross))
        attempts.add((k, cross))
        self.assertIsNone(choose())
        attempts.remove((k, cross))
        done.add(k)
        self.assertIsNone(choose())

    def test_second_intersection_approach_requires_a_spare_attempt(self):
        for group in ((5698,5699,18823,18824), (7865,7866,7954,7876)):
            k,near,first,second = [f'station-{n:05d}/daylight' for n in group]
            rows = {k: dict(xyz=[0,0,0]), near: dict(xyz=[20,0,0]),
                    first: dict(xyz=[0,-20,0]), second: dict(xyz=[-10,24,0])}
            attempted = {(k,near),(k,first)}
            done = {near,first,second}
            self.assertEqual(recovery_player(rows,done,{k:4},{k},attempted),(k,second))
            self.assertIsNone(recovery_player(rows,done,{k:5},{k},attempted))
            self.assertIsNone(recovery_player(rows,done-{second},{k:4},{k},attempted))
            self.assertIsNone(recovery_player(rows,done|{k},{k:4},{k},attempted))
            self.assertIsNone(recovery_player(rows,done,{k:4},{k},attempted|{(k,second)}))

    def test_launcher_timeout_does_not_spend_hidden_player_option(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            f = root/'session-1'
            f.mkdir()
            (f/'player-anchors.json').write_text(json.dumps(dict(anchors=[dict(key='k',player_station='n')])))
            (f/'closed.json').touch()
            self.assertEqual(reached_players(root), set())
            (f/'active-row.txt').write_text('0')
            self.assertEqual(reached_players(root), {('k','n')})

    def test_tunnel_recovery_from_other_entrance(self):
        names = ['road', 'twice', 'x0', 'x1', 'x2', 'x3', 'limit']
        plan = {k: {'key': k} for k in names}
        tunnel = set(names[2:6])
        failures = Counter(road=1, twice=2, x0=1, x1=1, limit=6)
        done = set()
        initial = failures.copy()
        def parent(rows, skip, counts, retry, limit):
            eligible = [k for k in rows if k not in skip and counts[k] < 6]
            outside = [k for k in eligible if k not in tunnel]
            keys = sorted(outside or eligible, key=lambda k: counts[k])
            return [dict(rows[k], attempt=2 if k in retry else 1) for k in keys[:limit]]
        for expected in [['road'], ['x3', 'x2'], ['x1', 'x0'], ['twice'], []]:
            batch, parked = recovery_order(parent, plan, done, failures, {'x2'}, 3, tunnel, failures)
            self.assertEqual([p['key'] for p in batch], expected)
            self.assertEqual(parked, {'twice','limit'} if expected and 'twice' not in expected else set())
            for p in batch:
                self.assertEqual(p['attempt'], 2 if p['key']=='x2' else 1)
            done.update(expected)
        self.assertEqual(failures, initial)
        self.assertEqual(list(plan), names)
        self.assertEqual(set(names)-done, {'limit'})

    def setUp(self):
        # A and B are exactly 100 m apart in XY. C is on B's far edge.
        self.plan = {k: dict(key=k, xyz=p) for k, p in {
            'a': (0, 0, 0), 'b': (60, 80, 120), 'c': (160, 80, 0),
            'd': (160.001, 80, 0), 'e': (-100, 0, 0), 'f': (600, 0, 0)
        }.items()}

    def test_radius_and_repeated_crash(self):
        self.assertEqual(regions(self.plan, Counter('a')), (set(), set()))
        self.assertEqual(regions(self.plan, Counter('bd')), (set(), set()))
        self.assertEqual(regions(self.plan, Counter('ab')), (set('ab'), set('abce')))
        self.assertEqual(regions(self.plan, Counter('aa')), ({'a'}, set('abe')))

    def test_stencil_history_gets_one_recovery_attempt_without_mutating_totals(self):
        def parent(plan, skip, failures, retry, limit):
            return [dict(p) for k,p in plan.items() if k not in skip and failures[k] < 6][:limit]
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root/'events.log').touch()
            q = RegionalQueue(self.plan, parent, root, set(), recovery={'a':10})
            errors = Counter(a=10)
            done = set()
            def take():
                return [p['key'] for p in q(self.plan, done, errors, set())]
            self.assertEqual(take(), list('bcdef'))
            done.update('bcdef')
            self.assertEqual(take(), ['a'])
            self.assertEqual(errors, Counter(a=10))
            errors['a'] += 1
            self.assertEqual(take(), [])
            self.assertNotIn('a', done)

    def test_completed_row_wins_over_advanced_native_cursor(self):
        for phase in ('publish', 'archive', 'storage', 'exit', 'already_verified'):
            with self.subTest(phase=phase), TemporaryDirectory() as tmp:
                root = Path(tmp)
                session = root / 'session-1'
                session.mkdir()
                (session/'active-row.txt').write_text('1')
                def reject(*args):
                    if phase == 'storage':
                        raise PermissionError('locked media')
                    raise ValueError('Degenerate stencil readback')
                verifier = SimpleNamespace(publish=reject)
                written, statuses = {}, []

                class Base:
                    def capture(self):
                        if phase == 'exit':
                            raise RuntimeError('Recorder exited')
                        if phase == 'archive':
                            return self.archive(self.batch[0])
                        verifier.publish(session, root, self.batch[0], 'urban_0000000', [])
                    def archive(self, pair):
                        reject()

                c = SimpleNamespace(Collection=Base, ROOT=root, save_status=statuses.append)
                install_tracking(c, verifier, written.__setitem__)
                run = c.Collection()
                run.batch, run.session = list(self.plan.values()), session
                run.receipts = {'a':True} if phase=='already_verified' else {}
                run.failures = Counter()
                if phase in ('storage', 'exit'):
                    with self.assertRaises(PermissionError if phase=='storage' else RuntimeError) as ctx:
                        run.capture()
                    self.assertNotIsInstance(ctx.exception,ValidationFailure)
                    self.assertEqual(run.session,session)
                    self.assertEqual(written,{})
                    continue
                with self.assertRaises(ValidationFailure):
                    run.capture()
                self.assertIsNone(run.session)  # no second charge to the live cursor
                self.assertEqual((session/'active-row.txt').read_text(),'1')
                self.assertEqual(written[session/'validation-failure.json']['key'], 'a')
                self.assertEqual(run.failures,Counter() if phase=='already_verified' else Counter(a=1))
                c.save_status(dict(state='retrying capture'))
                self.assertEqual(statuses[-1]['current_pair'],'a')
                c.save_status(dict(state='capturing',current_pair='b'))
                self.assertEqual(statuses[-1]['current_pair'],'b')

    def test_restart_midrun_and_recovery(self):
        def parent(plan, skip, failures, retry, limit):
            return [dict(p, attempt=2 if k in retry else 1) for k, p in plan.items()
                    if k not in skip and failures[k] < 6][:limit]

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            log = root / 'events.log'
            log.touch()

            def record(n, key, message):
                folder = root / f'session-{n}'
                folder.mkdir()
                (folder / 'active-row.txt').write_text('0')
                (folder / 'pairs.json').write_text(json.dumps([{'key': key}]))
                with log.open('a') as f:
                    f.write(f'time Begin session-{n}: 1 from {key}\n')
                    f.write(message + f' See C:\\run\\session-{n}/logs/launcher.log\n')

            def queue():
                return RegionalQueue(self.plan, parent, root, set())

            done = {'a': 'good receipt'}
            errors = Counter('ad')
            exit_message = 'RuntimeError: Recorder exited with 0.'
            record(1, 'a', exit_message)
            record(2, 'd', 'OSError: Disk full.')
            record(3, 'd', 'ValueError: Quality warning.')
            q = queue()

            def take(selector):
                return selector(self.plan, done, errors, {'c'}, limit=2)

            self.assertEqual([p['key'] for p in take(q)], ['b', 'c'])
            record(4, 'b', exit_message)
            errors.update('b')
            self.assertEqual(crash_history(root, errors), Counter('ab'))
            self.assertEqual([p['key'] for p in take(q)], ['d', 'f'])
            self.assertEqual(take(q), take(queue()))
            self.assertEqual(done, {'a': 'good receipt'})
            done.update(d=True, f=True)
            batch = take(q)
            self.assertEqual([(p['key'], p['attempt']) for p in batch], [('b', 1), ('c', 2)])
            done.update(b=True, c=True)
            self.assertEqual([p['key'] for p in take(q)], ['e'])
            errors['e'] = 6
            self.assertEqual(take(q), [])
            self.assertNotIn('e', done)


if __name__ == '__main__':
    unittest.main()
