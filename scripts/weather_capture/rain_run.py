"""O16W repeat Street View capture. Stage once, check offline, then dispatch in the user session."""
from collections import Counter
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import sys
import tempfile
import tomllib

BASE = Path(os.environ['LOCALAPPDATA'])/'GTAGeo'
DAY = BASE/'static-daylight-20261219'
RUN = 'static-rain-20261224'
ROOT = BASE/RUN
ARCHIVE = Path('E:/GTAGeo-data/road-runs/20m')/RUN
TASK = 'GTAGeo full 1830 rain 18563'
MARK = 'Daylight checkpoint preserved for user-requested static-rain-20261224 at 18:30 RAIN'
COND = ['1830-rain', '18:30', 'RAIN']
N = 18563
PIN = {
    'installation.json':'6ab7496e179a45ec90f643574756343c7f9356cfb714d99c26278f29621f1ea8',
    'stations.json':'4d088f3ccdab12075513dfff0b94485ed4eeba98d57c28dac601f46455534763',
    'daylight.py':'6388be8e9ea2f97332a26fc414821012bfc66bd0ff97deef78bef3757e5ad2b9',
    'daylight_regions.py':'279083076a64f43ab5a2dcd1b58ce2caaeee2fd4094e5512a3cf471fb43889e7',
    'daylight_workers_regions.py':'531723714e21d42f6b5e22c75aee2ac2745a93f123cef24c2a927fd9bfa2a098',
    'settle-1s-sync6-v1/profile.json':'07ecb5e496363a8cca832e4fc65ddea1c86959796f1da7ee5ebd400ba7b225dc',
    'yaw-test-20261221/P2/player_anchor.py':'701f5819279d1b2770a39ad74de92f75921a270987a137f75a07ad2c1519b02e',
}
ORDER = {
    'proposed-order.csv':'575ab469664464de119169c84ec1d3d14c79676099fc7778500fb0dd717ba6a8',
    'unscored.csv':'47e48a76d265c2336f0fc33ce08366a5d39a322db1dd3bf7aa9c2ad222ad6d60',
}
EXTRAS = ['rain_run.py','rain_recovery.py','rain_workers.py','player_anchor.py',
          'profile.json',*ORDER]


def expect(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return json.loads(path.read_bytes())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify(folder, pins):
    for f, digest in pins.items():
        expect(sha(folder/f) == digest, 'Changed input '+str(folder/f))


def table(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.DictReader(stream))


def handoff():
    return ((DAY/'stop-after-batch').is_file()
            and (DAY/'stop-after-batch').read_text(encoding='utf-8-sig').strip() == MARK
            and read(DAY/'status.json')['state']=='paused after batch'
            and not (DAY/'hold').exists())


def stage():
    priority=Path(__file__).resolve().parent.parent/'priority'
    expect(handoff() and not ROOT.exists() and not ARCHIVE.exists(),'Check handoff or existing run')
    expect(shutil.disk_usage(ARCHIVE.parent).free >= 80*2**30 and
           shutil.disk_usage(BASE).free >= 10*2**30,'Insufficient space for initial capture')
    verify(DAY, PIN)
    verify(priority, ORDER)
    files=read(DAY/'installation.json')['files']
    verify(DAY,files)
    profdir=DAY/'settle-1s-sync6-v1'
    profile=read(profdir/'profile.json')
    expect(profile['approved_for_production'] and profile['batch_limit']==288,'Wrong profile')
    verify(profdir,{**profile['sha256'],**profile['evidence']})
    verify(DAY/'runtime',profile['prior'])
    catalog=read(DAY/'stations.json')
    by_name={s['station']:s for s in catalog['stations']}
    ranked,tail=[table(priority/f) for f in ORDER]
    expect(len(ranked)==18525 and len(tail)==38 and len(by_name)==N,'Unexpected plan sizes')
    expect({r['station'] for r in ranked} == {p.name for p in (DAY/'receipts').glob('station-*')},
           'Daylight inventory changed')
    expect(set(by_name)=={r['station'] for r in ranked+tail},'Missing or duplicate visits')
    batches=Counter()
    stations=[]
    for i,row in enumerate(ranked+tail,1):
        orig=by_name[row['station']]
        expect(orig['station_id']==row['station_id'] and orig['split']=='unassigned' and
               int(row.get('visit',i))==i and orig['baseline_center']==[*orig['xyz'][:2],orig['xyz'][2]+2.5],
               'Invalid identity, order or pose')
        b=int(row.get('batch',0))
        if b:
            expect(b in (len(batches),len(batches)+1) and
                   [float(row[k]) for k in ('x','y','z')]==orig['xyz'], 'Route changed')
            batches[b]+=1
        stations.append(dict(orig, rain_visit=i, rain_batch=b, rain_group=row.get('group'),
                             daylight_reference=bool(b)))
    expect(len(batches)==66 and max(batches.values())==288 and len({s['station_id'] for s in stations})==N,
           'Batch limits or unique identity mismatch')
    original=read(BASE/'static-20261217'/'stations.json')['stations']
    expect(len(original)==4256 and {s['station_id'] for s in original}.isdisjoint(
        s['station_id'] for s in stations), 'Existing atlas overlap')
    ROOT.mkdir()
    for folder in ('runtime','controller'):
        shutil.copytree(DAY/folder,ROOT/folder,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    verify(ROOT,{k:v for k,v in files.items() if k.startswith(('controller/','runtime/'))})
    for name in profile['sha256']:
        shutil.copy2(profdir/name, ROOT/'runtime'/name)
    verify(ROOT/'runtime',profile['sha256'])
    for name in ('expansion.csv','source-timing.json'):
        shutil.copy2(DAY/name,ROOT/name)
    for name in ORDER:
        shutil.copy2(priority/name,ROOT/name)
    shutil.copy2(__file__, ROOT/'rain_run.py')
    shutil.copy2(profdir/'profile.json',ROOT/'profile.json')
    shutil.copy2(DAY/'yaw-test-20261221/P2/player_anchor.py',ROOT/'player_anchor.py')
    # Keep the sealed capture, validation, publication, singleton and final readback code.
    # Adapt the private dispatcher only. A separate manifest covers every deployment input.
    src=(DAY/'daylight.py').read_text(encoding='utf-8')
    src=src[:src.index('def stage():')]+src[src.index('def bind():'):]
    src=src[:src.index('    original=c.next_batch')]+'    return c,atlas,plan\n\n\n'+src[src.index('def execute('):]
    src=src.replace('static-daylight-20261219',RUN).replace('GTAGeo full daylight 18563',TASK)
    src=src.replace("['daylight','11:00','EXTRASUNNY']",repr(COND))
    src=src.replace("'/daylight'","'/1830-rain'").replace("receipt['condition']=='daylight'","receipt['condition']==COND[0]")
    src=src.replace('daylight.py','rain_base.py').replace('daylight ','rain ')
    src=src.replace("if sys.argv[1:]==['stage']: stage()\n    elif sys.argv[1:]==['check']: check()\n    elif", 'if')
    (ROOT/'rain_base.py').write_text(src,encoding='utf-8')
    regions=(DAY/'daylight_regions.py').read_text(encoding='utf-8')
    regions=regions[:regions.index('def install_first_view(')].replace('/daylight', '/1830-rain')
    regions=regions.replace("current_pass='daylight'", "current_pass='1830-rain'")
    regions=regions.replace('Daylight worker','Rain worker').replace('daylight worker','rain worker')
    regions=regions.replace('c.STOP.exists() or hold.exists()', 'c.STOP.exists() or hold.exists() or shared_hold()')
    (ROOT/'rain_recovery.py').write_text(regions,encoding='utf-8')
    workers=(DAY/'daylight_workers_regions.py').read_text(encoding='utf-8')
    workers=workers.replace('static-daylight-20261219',RUN).replace('daylight_regions.py','rain_run.py')
    (ROOT/'rain_workers.py').write_text(workers.replace('daylight','rain'),encoding='utf-8')
    sys.path.insert(0,str(ROOT))
    import rain_base as d
    expect((d.RUN,d.TASK,d.COND,d.ROOT)==(RUN,TASK,COND,ROOT),'Dispatcher scope')
    d.save(ROOT/'stations.json',dict(catalog,stations=stations,conditions=[COND],source_catalog=PIN['stations.json']))
    d.save(ROOT/'installation.json',dict(files=d.inventory(), extra={f:sha(ROOT/f) for f in EXTRAS},
             daylight_pins=PIN, timing=profile['name'], order=ORDER))
    d.save(ROOT/'queued.json',dict(run=RUN,stations=N,conditions=[COND],queued=d.now(),archive=str(ARCHIVE),
             installation_sha256=sha(ROOT/'installation.json'),training_release=False,
             priority='75% structure / 25% texture',unscored=len(tail),planned_batches=len(batches)))
    (ROOT/'events.log').touch()
    print('Staged',ROOT)


def bind(d, live):
    import rain_recovery as reg
    import player_anchor
    verify(ROOT, read(ROOT/'installation.json')['extra'])
    expect(d.ROOT==ROOT and d.COND==COND and d.TASK==TASK and d.RUN==RUN,'Wrong job')
    c,atlas,plan=d.original_bind()
    expect(COND in [list(cnd) for cnd in c.CONDITIONS] and c.destination().samefile(ARCHIVE.parent/RUN)
           if ARCHIVE.exists() else COND in [list(cnd) for cnd in c.CONDITIONS], 'Invalid condition or destination')
    expect(all(k==s['station']+'/1830-rain' and s['weather']=='RAIN' and s['clock']=='18:30'
               and s['condition']==COND[0] for k,s in plan.items()),'Condition drift')
    c.BATCH=288
    profile=read(ROOT/'profile.json')
    verify(ROOT/'runtime',profile['sha256'])
    c.capture_runtime=lambda: (c.RUNTIME,profile)
    original=c.next_batch
    def select(rows,done,failures,retry,limit=288):
        batch=original(rows,done,failures,retry,min(limit,288))
        if not batch:
            return []
        first=batch[0]
        if first['attempt']==2 or failures[first['key']]:
            return batch[:1]
        return [p for p in batch if p['rain_batch']==first['rain_batch'] and
                p['attempt']==1 and not failures[p['key']]]
    tunnel=[f'station-{i:05d}/1830-rain' for i in range(8258,8305)]
    expect(all(plan[k]['track']=='813.248~813.260' for k in tunnel),'Unexpected tunnel')
    unresolved={k for k,s in plan.items() if not s['daylight_reference']}
    class RainQueue(reg.RegionalQueue):
        def history(self, signature):
            counts,centers,area=super().history(signature)
            return counts,centers,area | unresolved
    queue=RainQueue(plan,select,ROOT,tunnel,d.save if live else None)
    c.next_batch=queue
    reg.shared_hold=lambda: not handoff()
    prepare=c.prepare
    def session_for(items,runtime,**opts):
        session=prepare(items,runtime,**opts)
        if queue.player:
            k,neighbor=queue.player
            expect([s['key'] for s in items]==[k] and not (c.RECEIPTS/k/'receipt.json').exists()
                   and read(c.RECEIPTS/neighbor/'receipt.json')['station_id']==plan[neighbor]['station_id'],
                   'Invalid recovery anchor')
            player_anchor.prepare(session,[(k,neighbor)],plan,{neighbor})
            c.event(f'Hidden player at {neighbor} for {k}, camera plan unchanged')
        with (session/'capture-conditions.csv').open(newline='') as stream:
            conditions=list(csv.reader(stream,delimiter=';'))[1:]
        for i,(item,row) in enumerate(zip(items,conditions,strict=True)):
            expect(row[:3]==[f'urban_{i:07}',*COND[1:]] and list(map(float,row[3:]))==item['baseline_center'],
                   'Rain pose or condition changed')
        return session
    c.prepare=session_for
    if live:
        import verify_pilot_panoramas as verifier
        expect(c.monitor.__globals__ is vars(verifier),'Unexpected verifier')
        reg.install_tracking(c,verifier,d.save)
        reg.observe_workers(c,ROOT,ROOT/'rain_workers.py')
        send=c.send
        def publish(key,files):
            if key=='catalog/plan':
                files={**files,**{n:ROOT/n for n in [*EXTRAS,'rain_base.py','installation.json','queued.json']}}
            return send(key,files)
        c.send=publish
    return c,atlas,plan


def check(d):
    c,atlas,plan=bind(d,False)
    done=set()
    calls=Counter()
    first=None
    while len(done)<N:
        items=c.next_batch(plan,done,Counter(),set())
        keys=[p['key'] for p in items]
        expect(0<len(keys)<=288 and len(keys)==len(set(keys)) and not done.intersection(keys),'Selection error')
        if first is None:
            first=items
        expect(keys==list(plan)[len(done):len(done)+len(keys)],'Priority order mismatch')
        done.update(keys)
        calls[len(items)]+=1
    expect(done==set(plan) and not c.next_batch(plan,done,Counter(),set()),'Coverage')
    key=first[0]['key']
    expect(key not in [p['key'] for p in c.next_batch(plan,set(),Counter({key:2}),set())],'Failed to defer')
    isolated=c.next_batch(plan,done-{key},Counter(),{key})
    expect(len(isolated)==1 and isolated[0]['attempt']==2,'Retry lost')
    c.next_batch.player=None
    with tempfile.TemporaryDirectory(dir=ROOT) as t:
        runtime=Path(t)/'runtime'
        shutil.copytree(c.RUNTIME,runtime)
        session=c.prepare(first,runtime,static_scene=True)
        cfg=tomllib.loads((session/'config.local.toml').read_text())
        g=cfg['Generation']
        expect(g['WaitAfterChange']==2000 and g['PanoramaTurnSettleMs']==150 and g['Checkpoint']==1
               and all(g[k] for k in ('StaticScene','ZeroWind','MapPanoramasGroundOnly','GenerateStencil',
                         'GenerateDepth','GenerateRGB','OverlapPanoramaReplay','OverlapFixedEnvironmentSettle',
                         'OverlapStaticGroundStitch','DirectPanoramaRgb'))
               and cfg['Panorama']['AtlasFormat']=='jxl' and 'RAIN' in cfg['Random']['WeatherTypes'],
               'Runtime configuration mismatch')
    old=ARCHIVE.parent/'static-20261217/station-00001/1830-rain'
    rgb,depth=c.atlas_media.read_pair(old,read(old/'capture.json'))
    expect(rgb.shape==(2048,4096,3) and depth.shape==(2048,4096),'Reference decode')
    print('Checked',len(done),'unique RAIN pairs,',sum(calls.values()),'sessions including tail, max',max(calls),
          'first',first[0]['key'],'count',len(first),'profile',read(ROOT/'profile.json')['name'])


if __name__=='__main__':
    expect(os.environ.get('COMPUTERNAME')=='O16W','Use O16W')
    if sys.argv[1:]==['stage']:
        stage()
    else:
        expect(Path(__file__).resolve()==ROOT/'rain_run.py','Expected the staged dispatcher')
        import rain_base as d
        d.original_bind=d.bind
        if sys.argv[1:]==['check']:
            check(d)
        elif sys.argv[1:]==['tick']:
            if handoff():
                d.bind=lambda:bind(d,True)
                d.main()
            else:
                d.status('waiting for shared recorder handoff')
        else:
            raise SystemExit('Use stage, check or tick')
