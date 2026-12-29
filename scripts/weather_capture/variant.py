"""Stage a matched O16W expansion from the sealed evening archive, or run its installed copy."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
import csv
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib

BASE = Path(os.environ.get('LOCALAPPDATA', '.')) / 'GTAGeo'
RAIN = BASE / 'static-rain-20261224'
DAY = BASE / 'static-daylight-20261219'
FOG = BASE / 'static-foggy-20261226'
ARCHIVE = Path('E:/GTAGeo-data/road-runs/20m')
ROUTE = Path(__file__).resolve().parent
# A revised route for an already started job leaves catalog/plan and the
# original pinned installation intact. New installations need no overlay.
ROOT = ROUTE.parent if ROUTE.name in ('route-v2', 'route-v3') else ROUTE
WEATHER = {'0630-foggy': ('06:30', 'FOGGY'), '1830-rain': ('18:30', 'RAIN'),
           '2200-overcast': ('22:00', 'OVERCAST')}
TOTAL = 18563
EXTRAS = ['variant.py', 'startup.py', 'recovery.py', 'workers.py', 'profile.json', 'omissions.json',
          'proposed-order.csv', 'unscored.csv']
PINS = {
    'installation.json': '42d9ede608d9167637d8cb97893fa2ac63acdac35d6c62c9faa297658b2a2959',
    'coverage-closeout.json': '50a6fec286034de0eb7883070997d026188d598cf08e5f21281212211f8b66b8',
    'stations.json': 'de8def3e370a83d075dfd2156865619de6d47167839b71a83b883631ef6f39a9',
    'profile.json': '07ecb5e496363a8cca832e4fc65ddea1c86959796f1da7ee5ebd400ba7b225dc',
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify(base, pins):
    for name, expected in pins.items():
        require(digest(base / name) == expected, 'Changed file ' + str(base / name))


def handoff():
    return ((DAY / 'stop-after-batch').is_file() and (RAIN / 'stop-after-batch').is_file()
            and all(read(folder / 'status.json')['state'] == 'paused after batch' for folder in (DAY, RAIN))
            and not any((folder / 'hold').exists() for folder in (BASE, DAY, RAIN)))


def crash_omissions(stations, rain_omitted, histories):
    """Use attributed exits across distinct passes, never generic failure counts."""
    skip = {k.split('/')[0]: reason for k, reason in rain_omitted.items()
            if reason in ('recorder_exit', 'crash_prone_tunnel')}
    exits = Counter()
    for condition, counts in histories:
        for key, n in counts.items():
            station, _, suffix = key.partition('/')
            require(station in stations and suffix == condition and type(n) is int and n > 0,
                    'Invalid recorder exit ' + key)
            exits[station] += n
    for station, count in exits.items():
        if count >= 2:
            skip.setdefault(station, 'recorder_exit')
    require(skip.keys() <= stations, 'Unknown prior omission')
    return skip


def prior_omissions(plan, rain):
    stations = {s['station'] for s in plan['stations']}
    history = [('daylight', read(DAY/'regions.json')['crashes']),
               ('1830-rain', read(RAIN/'regions.json')['crashes'])]
    skip = crash_omissions(stations, rain['omitted'], history)
    require(len(skip) >= 41, 'Incomplete daylight or rain crash history')
    # One report per completed run. A previously inherited omission is not
    # another crash, and an active job never changes another job's route.
    for path in sorted(BASE.glob('static-*/coverage-closeout.json')):
        if path.parent == RAIN:
            continue
        report = read(path)
        if report.get('source_sha256') != plan['source_sha256']:
            continue
        run = path.parent.name
        require(report['run'] == run and report['condition'] in WEATHER and
                report['requested'] == report['verified'] + len(report['omitted']) == len(stations) and
                report == read(ARCHIVE/run/'catalog/closeout'/path.name),
                'Invalid weather closeout ' + run)
        history.append((report['condition'], report['recorder_exits']))
    return crash_omissions(stations, rain['omitted'], history)


def fog_closed():
    """The fog dispatcher reports closed only after verifying the final catalog."""
    return ((FOG/'coverage-closeout.json').is_file() and (FOG/'dispatch.json').is_file()
            and (FOG/'status.json').is_file()
            and read(FOG/'dispatch.json')['state'] == 'closed with omissions'
            and read(FOG/'status.json')['state'] == 'paused after batch'
            and not (FOG/'hold').exists() and not (FOG/'stop-after-batch').exists())


def fog_route(plan, original):
    """Include newly confirmed crash sites without changing the queued plan."""
    report = read(FOG/'coverage-closeout.json')
    archive = ARCHIVE/FOG.name/'catalog/closeout'
    require(report == read(archive/'coverage-closeout.json')
            and report['run'] == FOG.name and report['condition'] == '0630-foggy'
            and report['source_sha256'] == read(ROOT/'queued.json')['source_sha256']
            and report['verified'] == read(FOG/'status.json')['archived']
            and report['requested'] == report['verified'] + len(report['omitted']) == len(plan)
            and report['verified_files'] == 3*report['verified']
            and set(report['files']) == {'index.json', 'quality.json', 'omissions.csv'},
            'Fog signoff mismatch')
    verify(archive, report['files'])
    history = [('daylight', read(DAY/'regions.json')['crashes']),
               ('1830-rain', read(RAIN/'regions.json')['crashes']),
               ('0630-foggy', report['recorder_exits'])]
    omitted = crash_omissions({p['station'] for p in plan.values()}, original, history)
    skip = {name+'/2200-overcast': reason for name,reason in sorted(omitted.items())}
    require(original.items() <= skip.items() and skip.keys() < plan.keys(), 'Invalid overcast exclusions')
    return dict(run=FOG.name, closeout_sha256=digest(FOG/'coverage-closeout.json'), omitted=skip)


def stage(key, stamp, after_fog=False):
    clock, weather = WEATHER[key]
    datetime.strptime(stamp, '%Y%m%d')
    run = f'static-{weather.lower()}-{stamp}'
    folder = BASE / run
    task = f'GTAGeo full {key} {TOTAL}'
    require(handoff() and not folder.exists() and not (ARCHIVE / run).exists(), 'Check existing jobs')
    if after_fog:
        require(key == '2200-overcast' and read(FOG/'queued.json')['conditions'] ==
                [['0630-foggy', '06:30', 'FOGGY']], 'Expected overcast after fog')
    verify(RAIN, PINS)
    install = read(RAIN / 'installation.json')
    verify(RAIN, {**install['files'], **install['extra']})
    prior = read(RAIN / 'coverage-closeout.json')
    require(prior == read(ARCHIVE / RAIN.name / 'catalog/closeout-20261226/coverage-closeout.json'),
            'Rain signoff changed')
    plan = read(RAIN / 'stations.json')
    if after_fog:
        require(read(FOG/'queued.json')['source_sha256'] == plan['source_sha256'], 'Different fog map')
    condition = [key, clock, weather]
    plan['conditions'] = [condition]
    skip = prior_omissions(plan, prior)
    require(len(plan['stations']) == TOTAL and len({s['station_id'] for s in plan['stations']}) == TOTAL,
            'Invalid prior plan')
    folder.mkdir()
    for sub in ('runtime', 'controller'):
        shutil.copytree(RAIN/sub, folder/sub, ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    for name in ('profile.json', 'expansion.csv', 'source-timing.json', 'proposed-order.csv', 'unscored.csv'):
        shutil.copy2(RAIN/name, folder/name)
    verify(folder, {n: h for n,h in install['files'].items() if n.startswith(('runtime/', 'controller/'))})
    shutil.copy2(__file__, folder/'variant.py')
    shutil.copy2(ROUTE/'startup.py', folder/'startup.py')
    # Only the private copies change. The deployment and hardware guards stay intact.
    src = (RAIN/'rain_base.py').read_text(encoding='utf-8')
    if after_fog:
        # Only this private, pinned dispatcher admits a partial pass. Leave a
        # 64 MiB startup margin for staging/rechecking the ~22 MiB plan.
        initial = 'shutil.disk_usage(ARCHIVE).free>=80*GIB'
        restart = 'shutil.disk_usage(ARCHIVE).free<3*GIB'
        require(src.count(initial) == src.count(restart) == 1, 'Unknown archive checks')
        src = src.replace(initial, 'shutil.disk_usage(ARCHIVE).free>=2*GIB+64*2**20')
        src = src.replace(restart, 'shutil.disk_usage(ARCHIVE).free<2*GIB+64*2**20')
        src = src.replace('N = 18563\n', 'N = 18563\nAFTER_FOG = True\n', 1)
        require('AFTER_FOG = True' in src, 'Missing handoff guard')
    src = src.replace(RAIN.name, run).replace('GTAGeo full 1830 rain 18563', task)
    src = src.replace('1830-rain', key).replace('18:30', clock).replace("'RAIN'", repr(weather))
    src = src.replace('rain_base.py', 'variant_base.py').replace('rain ', weather.lower()+' ')
    (folder/'variant_base.py').write_text(src, encoding='utf-8')
    workers = (RAIN/'rain_workers.py').read_text(encoding='utf-8')
    workers = workers.replace(RAIN.name, run).replace('rain_run.py', 'variant.py').replace('rain ',weather.lower()+' ')
    (folder/'workers.py').write_text(workers, encoding='utf-8')
    recovery = (RAIN/'rain_recovery.py').read_text(encoding='utf-8').replace('1830-rain', key)
    end = "job.status('unresolved pairs need review')\n                return"
    require(recovery.count(end) == 1, 'Unrecognized recovery loop')
    recovery = recovery.replace(end, 'return closeout(job, c)').replace('Rain worker', weather.title()+' worker')
    (folder/'recovery.py').write_text(recovery, encoding='utf-8')
    sys.path.insert(0, str(folder))
    import variant_base as d
    require((d.RUN, d.ROOT, d.TASK, d.COND) == (run, folder, task, condition), 'Dispatcher scope')
    d.save(folder/'stations.json', plan)
    d.save(folder/'omissions.json', {name+'/'+key: reason for name,reason in sorted(skip.items())})
    d.save(folder/'installation.json', dict(files=d.inventory(), extra={n:digest(folder/n) for n in EXTRAS},
                                            source=PINS, timing=install['timing']))
    (folder/'events.log').touch()
    policy = dict(after=FOG.name, reserve_bytes=2**31) if after_fog else {}
    d.save(folder/'queued.json', dict(run=run, stations=TOTAL, conditions=[condition], queued=d.now(),
             archive=str(ARCHIVE/run), source_sha256=plan['source_sha256'], training_release=False,
             installation_sha256=digest(folder/'installation.json'), priority='75% structure / 25% texture',
             prior_crash_omissions=len(skip), task=task, **policy))
    print('Staged', run, condition, 'eligible', TOTAL-len(skip), 'prior crash omissions', len(skip))


def choose_batch(original, rows, done, failures, retry, skip, deferred, limit=288):
    # Keep the shared inventory intact. Neither omissions nor retries become receipts.
    excluded = set(done) | set(skip) | {k for k,n in failures.items() if n >= 2}
    for phase, blocked in [('ordinary', excluded | deferred), ('recovery', excluded)]:
        items = original(rows, blocked, failures, retry, min(limit, 288))
        if items:
            first = items[0]
            if failures[first['key']] or first['attempt'] == 2 or first['station'] in ('station-11449','station-14234'):
                return phase, items[:1]
            return phase, [p for p in items if p['rain_batch'] == first['rain_batch']
                           and not failures[p['key']] and p['attempt'] == 1]
    return 'closed', []


def finish(job, c, d, skip, crashes):
    from scipy.spatial import cKDTree
    missing = set(job.plan) - job.receipts.keys()
    require(skip.keys() <= missing and all(job.failures[k] >= 2 for k in missing - skip.keys()),
            'Eligible captures remain')
    job.status('checking coverage and camera positions')
    omitted = dict(skip)
    for k in sorted(missing - skip.keys()):
        omitted[k] = 'recorder_exit' if crashes[k] else 'validation_failure'
    dup = Counter(r['sha256']['panorama.jxl'] for r in job.receipts.values())
    checks = []
    archive = c.destination()

    def verify_pair(key):
        pair, rec = job.plan[key], job.receipts[key]
        qa = read(ROOT/'checks'/(pair['station']+'.json'))
        require(qa['station_id'] == pair['station_id'] == rec['station_id']
                and rec['condition'] == d.COND[0] and rec['split'] == 'unassigned'
                and rec['relative'] == key and rec['volume'] == c.storage.LOCAL
                and set(rec['sha256']) == set(c.FILES)
                and all(qa['sha256'][f] == rec['sha256'][f] for f in c.atlas_media.JXL)
                and math.dist(qa['actual'], pair['baseline_center']) <= .02, 'Bad receipt '+key)
        c.storage.verify(archive/key, rec['sha256'])
        if rec['needs_review']:
            qa['review'].append('capture')
        if dup[rec['sha256']['panorama.jxl']] > 1:
            qa['review'].append('duplicate RGB')
        return qa

    job.status('verifying all receipts')
    with ThreadPoolExecutor(max_workers=4) as pool:
        for i, qa in enumerate(pool.map(verify_pair, sorted(job.receipts)), 1):
            checks.append(qa)
            if i % 500 == 0:
                c.event(f'Read back {i}/{TOTAL} pairs')
                job.status('verifying all receipts')
    centers = [p['actual'] for p in checks]
    for i,j in cKDTree([xyz[:2] for xyz in centers]).query_pairs(10):
        if abs(centers[i][2]-centers[j][2]) < 4 and math.dist(centers[i][:2], centers[j][:2]) < 10:
            checks[i]['review'].append('spacing with '+checks[j]['station'])
            checks[j]['review'].append('spacing with '+checks[i]['station'])
    require(c.destination() == archive and len(checks) + len(omitted) == TOTAL, 'Readback changed')
    review = [qa['station'] for qa in checks if qa['review']]
    folder = ROOT / 'closeout'
    folder.mkdir(exist_ok=True)
    d.save(folder/'index.json', dict(sorted(job.receipts.items())))
    d.save(folder/'quality.json', dict(decoded=len(checks), review=review, stations=checks))
    with (folder/'omissions.csv').open('w', newline='', encoding='utf-8') as stream:
        out = csv.writer(stream)
        out.writerow(['station','condition','station_id','road','reason','failures'])
        for k,why in sorted(omitted.items()):
            p = job.plan[k]
            out.writerow([p['station'],p['condition'],p['station_id'],p['road'],why,job.failures[k]])
    files = {n:folder/n for n in ('index.json','quality.json','omissions.csv')}
    summary = folder/'coverage-closeout.json'
    report = dict(run=d.RUN, condition=d.COND[0], requested=TOTAL, verified=len(checks),
                  source_sha256=read(ROOT/'queued.json')['source_sha256'],
                  recorder_exits=dict(sorted(crashes.items())),
                  verified_files=len(checks)*len(c.FILES), full_coverage=False, review=review,
                  bytes=sum(r['bytes'] for r in job.receipts.values()), omitted=omitted,
                  files={n:digest(p) for n,p in files.items()})
    if summary.exists():
        prior = read(summary)
        require(prior == dict(report, finished=prior['finished']), 'Closeout differs')
    else:
        d.save(summary, dict(report, finished=d.now()))
    c.send('catalog/closeout', dict(files, **{summary.name:summary}))
    job.status('paused after batch')
    d.save(ROOT/summary.name, read(summary))
    c.event(f'Final readback verified {len(checks)} pairs with {len(omitted)} omissions')


def load_omissions(c, plan):
    skip = read(ROUTE/'omissions.json')
    expected = read(ROOT/'queued.json')['prior_crash_omissions']
    if ROUTE != ROOT:
        revision = read(ROUTE/'revision.json')
        archive = c.destination()/'catalog'/ROUTE.name
        files = {'variant.py', 'workers.py', 'omissions.json'}
        if ROUTE.name == 'route-v3':
            files.add('startup.py')
            prior = read(archive.parent/'route-v2/revision.json')
            require(prior['installation_sha256'] == revision['installation_sha256']
                    and prior['files']['omissions.json'] == revision['files']['omissions.json'],
                    'Startup update changed prior exclusions')
        require(revision == read(archive/'revision.json')
                and revision['installation_sha256'] == digest(ROOT/'installation.json')
                and set(revision['files']) == files,
                'Invalid route revision')
        verify(ROUTE, revision['files'])
        verify(archive, revision['files'])
        original = read(ROOT/'omissions.json')
        require(len(original) == expected and original.items() <= skip.items(),
                'Original omissions changed')
        expected = revision['prior_crash_omissions']
    require(len(skip) == expected and skip.keys() < plan.keys()
            and set(skip.values()) <= {'crash_prone_tunnel', 'recorder_exit'}, 'Invalid omissions')
    return skip


def bind(d, live):
    import recovery as reg
    extras = read(ROOT/'installation.json')['extra']
    if ROOT == ROUTE:
        require(set(extras) == set(EXTRAS), 'Incomplete weather installation')
    verify(ROOT, extras)
    c, atlas, plan = d.original_bind()
    condition, clock, weather = d.COND
    require(WEATHER[condition] == (clock, weather) and tuple(d.COND) in c.CONDITIONS and
            all(k == s['station']+'/'+condition and s['clock'] == clock and s['weather'] == weather
                and s['condition'] == condition for k,s in plan.items()), 'Condition drift')
    profile = read(ROOT/'profile.json')
    require(profile['approved_for_production'] and profile['batch_limit'] == 288, 'Runtime approval')
    verify(ROOT/'runtime',profile['sha256'])
    c.BATCH = 288
    c.capture_runtime = lambda: (c.RUNTIME, profile)
    skip = load_omissions(c, plan)
    import startup
    require(Path(startup.__file__).resolve() == ROUTE/'startup.py', 'Unexpected startup policy')
    c.until_reserve = getattr(d, 'AFTER_FOG', False)
    if c.until_reserve:
        queued = read(ROOT/'queued.json')
        require(condition == '2200-overcast' and queued['after'] == FOG.name
                and queued['reserve_bytes'] == startup.RESERVE, 'Unexpected capture budget')
        frozen = ROOT/'fog-handoff.json'
        if live or frozen.exists() or fog_closed():
            require(not live or fog_closed(), 'Fog still running')
            route = fog_route(plan, skip)
            if frozen.exists():
                require(route == read(frozen), 'Fog handoff changed')
            elif live:
                require(not (ROOT/'started.json').exists(), 'Missing fog handoff')
                d.save(frozen, route)
            skip = route['omitted']
    c.omissions = skip
    late = {k for k,p in plan.items() if p['station'] in ('station-14234','station-11449')}
    original = c.next_batch
    signature, crashes, centers, area = None, Counter(), set(), set()

    def choose(rows, done, failures, retry, limit=288):
        nonlocal signature, crashes, centers, area
        current = tuple(sorted((k,n) for k,n in failures.items() if n))
        if signature != current:
            crashes = reg.crash_history(ROOT, failures)
            centers, area = reg.regions(rows, crashes)
            signature = current
        defer = area | late
        if live and c.until_reserve:
            limit = min(limit, startup.available_rows(shutil.disk_usage(c.destination()).free))
        phase, items = choose_batch(original, rows, done, failures, retry, skip, defer, limit)
        if live:
            parked = set(skip) | {k for k,n in failures.items() if n >= 2}
            d.save(ROOT/'regions.json', dict(controller=os.getpid(), crashes=crashes,
                centers=sorted(centers), radius_xy_m=reg.RADIUS, phase=phase,
                selected=[p['key'] for p in items], verified_before_batch=len(done),
                deferred=sorted(defer - set(done) - parked), excluded=sorted(parked-set(done)),
                validation_deferred=sorted(late - set(done) - parked)))
        return items

    c.next_batch = choose
    prepare = c.prepare
    def checked_prepare(items, runtime, **opts):
        require(0 < len(items) <= 288 and all(p['key'] not in skip for p in items), 'Route mismatch')
        session = prepare(items, runtime, **opts)
        with (session/'capture-conditions.csv').open(newline='') as stream:
            conditions = list(csv.reader(stream, delimiter=';'))[1:]
        for i, (item, row) in enumerate(zip(items, conditions, strict=True)):
            require(row[:3] == [f'urban_{i:07}', clock, weather] and
                    list(map(float,row[3:])) == item['baseline_center'], 'Unexpected pose or condition')
        return session
    c.prepare = checked_prepare
    if live:
        import verify_pilot_panoramas as verifier
        require(c.monitor.__globals__ is vars(verifier), 'Unexpected verifier')
        reg.shared_hold = lambda: not handoff() or (c.until_reserve and not fog_closed())
        reg.closeout = lambda job, controller: finish(job, controller, d, skip, crashes)
        reg.install_tracking(c, verifier, d.save)
        startup.install(c, reg, d)
        reg.observe_workers(c, ROOT, ROUTE/'workers.py')
        send = c.send
        def publish(key, files):
            if key == 'catalog/plan':
                names = [*extras,'variant_base.py','installation.json','queued.json']
                if c.until_reserve:
                    names.append('fog-handoff.json')
                files = {**files, **{name:ROOT/name for name in names}}
            if c.until_reserve:
                startup.check_publication(shutil.disk_usage(c.destination().parent).free, files)
            return send(key, files)
        c.send = publish
    return c, atlas, plan


def check(d):
    c, _, plan = bind(d, False)
    skipped = set(c.omissions)
    done, batches = set(), []
    while True:
        items = c.next_batch(plan, done, Counter(), set())
        if not items:
            break
        keys = {p['key'] for p in items}
        require(len(keys) == len(items) <= 288 and not keys & (done | skipped), 'Duplicate or excluded')
        require(len({p['rain_batch'] for p in items}) == 1, 'Batch boundary')
        done.update(keys)
        batches.append(items)
    require(done == plan.keys()-skipped, 'Incomplete simulation')
    require(not c.next_batch(plan, done, Counter({k: 1 for k in skipped}), skipped),
            'Prior omission re-entered recovery')
    late = {'station-14234', 'station-11449'}
    ordered = [p['key'] for batch in batches for p in batch if p['station'] not in late]
    require(ordered == [k for k,p in plan.items() if p['station'] not in late and k not in skipped],
            'Priority order changed')
    key = ordered[0]
    require(not c.next_batch(plan, done-{key}, Counter({key:2}), set()), 'Retry cap')
    retry, = c.next_batch(plan, done-{key}, Counter({key:1}), {key})
    require(retry['key'] == key and retry['attempt'] == 2, 'Lost retry')
    with tempfile.TemporaryDirectory(dir=ROOT) as temp:
        runtime = Path(temp)/'runtime'
        shutil.copytree(c.RUNTIME, runtime)
        session = c.prepare(batches[0], runtime, static_scene=True)
        cfg = tomllib.loads((session/'config.local.toml').read_text())
        g = cfg['Generation']
        require(g['WaitAfterChange']==2000 and g['PanoramaTurnSettleMs']==150 and g['Checkpoint']==1
                and all(g[k] for k in ('StaticScene','ZeroWind','MapPanoramasGroundOnly','GenerateStencil',
                                      'GenerateDepth','GenerateRGB','OverlapPanoramaReplay','OverlapStaticGroundStitch',
                                      'OverlapFixedEnvironmentSettle','DirectPanoramaRgb'))
                and d.COND[2] in cfg['Random']['WeatherTypes'] and cfg['Panorama']['AtlasFormat']=='jxl',
                'Runtime profile mismatch')
    print(d.COND,'checked',len(done),'eligible',len(skipped),'excluded',len(batches),'batches',
          'first',key,len(batches[0]),'max',max(map(len,batches)), read(ROOT/'profile.json')['name'])


def disable(task):
    subprocess.run(['schtasks.exe','/Change','/TN',task,'/Disable'], check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)


def run():
    require(os.environ.get('COMPUTERNAME') == 'O16W', 'Use O16W')
    if len(sys.argv)==4 and sys.argv[1]=='stage':
        return stage(*sys.argv[2:])
    if len(sys.argv)==5 and sys.argv[1]=='stage' and sys.argv[4]=='--after-fog':
        return stage(*sys.argv[2:4], after_fog=True)
    require(ROOT.parent == BASE and sys.argv[1:] in (['check'],['tick']), 'Use the installed job')
    if ROUTE != ROOT:
        sys.path.insert(0, str(ROOT))
    import variant_base as d
    require(d.ROOT == ROOT and read(ROOT/'queued.json')['task'] == d.TASK, 'Unexpected job')
    d.original_bind = d.bind
    if sys.argv[1]=='check':
        return check(d)
    signed = ROOT/'coverage-closeout.json'
    limited = getattr(d, 'AFTER_FOG', False)
    paused = ROOT/'capacity-pause.json'
    if not signed.exists():
        if limited:
            if paused.exists():
                return disable(d.TASK)
            if (ROOT/'hold').exists() or (ROOT/'stop-after-batch').exists():
                return d.status('paused')
            if not fog_closed():
                return d.status('waiting for fog closeout')
        if not handoff():
            return d.status('waiting for shared recorder handoff')
        d.bind = lambda: bind(d, True)
        # The frozen main() redirects both streams to a file it closes on return.
        stdout, stderr = sys.stdout, sys.stderr
        try:
            d.main()
        finally:
            sys.stdout, sys.stderr = stdout, stderr
        if limited and paused.exists():
            return disable(d.TASK)
    if signed.exists():
        report = read(signed)
        c, _, plan = bind(d, False)
        archive = c.destination()/'catalog/closeout'
        require(report == read(archive/signed.name) and report['run']==d.RUN
                and report['condition']==d.COND[0] and report['requested']==len(plan)
                and report['verified']+len(report['omitted'])==len(plan)
                and report['verified']==read(ROOT/'status.json')['archived'], 'Closeout inconsistency')
        verify(archive, report['files'])
        d.status('closed with omissions',verified=report['verified'],omitted=len(report['omitted']))
        disable(d.TASK)


if __name__ == '__main__':
    run()
