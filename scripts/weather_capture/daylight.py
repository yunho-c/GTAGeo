"""Run the frozen O16W daylight expansion through the production static recorder."""
from collections import Counter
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
import time
import tomllib
import traceback

BASE = Path(os.environ['LOCALAPPDATA']) / 'GTAGeo'
RUN = 'static-daylight-20261219'
ROOT = BASE / RUN
PILOT = BASE / 'static-pilot64-20261218'
ARCHIVE = Path('E:/GTAGeo-data/road-runs/20m')
TASK = 'GTAGeo full daylight 18563'
INPUT = '20e75085e7bd2e730fbb1051a13a64f6ab9bd34de9df6b44d739f765bddd6cb4'
PIN = 'f42e9160bc10e8d4f4d412c767a9f15501048f0a356994951ee24cd509938a34'
COND = ['daylight','11:00','EXTRASUNNY']
N = 18563
GIB = 2**30


def require(ok, why):
    if not ok:
        raise ValueError(why)


def sha(p):
    with p.open('rb') as f:
        return hashlib.file_digest(f,'sha256').hexdigest()


def read(p):
    return json.loads(p.read_bytes())


def save(p,obj):
    tmp = p.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(obj,allow_nan=False,indent=2),encoding='utf-8')
    for i in range(8):
        try:
            tmp.replace(p)
            return
        except PermissionError:
            if i==7: raise
            time.sleep(.025*2**i)


def now():
    return datetime.now().astimezone().isoformat(timespec='seconds')


def table(p):
    with p.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))


def inventory():
    files = [ROOT/n for n in ('daylight.py','stations.json','expansion.csv','source-timing.json')]
    for d in ('runtime','controller'):
        files.extend(p for p in (ROOT/d).rglob('*') if p.is_file() and '__pycache__' not in p.parts)
    return {p.relative_to(ROOT).as_posix():sha(p) for p in sorted(files)}


def stage():
    from scipy.spatial import cKDTree
    import numpy as np
    source = Path(__file__).resolve()
    survey = source.parent.parent
    require(sha(survey/'expansion.csv')==INPUT and sha(PILOT/'installation.json')==PIN,'Survey or recorder changed')
    for name,h in read(PILOT/'installation.json')['files'].items():
        require(sha(PILOT/name)==h,'Pilot input changed '+name)
    rows=table(survey/'expansion.csv')
    require(len(rows)==N==len({r['station_id'] for r in rows}) and rows[:64]==table(PILOT/'pilot.csv')
            and rows[:772]==table(survey/'first-pass.csv'),'Proposal identity or order')
    require(not (PILOT/'started.json').exists() and not (ARCHIVE/PILOT.name).exists(),'Prior pilot needs reconciliation')
    old = {s['station_id']:s['baseline_center'] for d in ('static-20261217','osm99-20261217')
           for s in read(BASE/d/'stations.json')['stations']}
    fixed=[r for r in table(survey/'stations.csv') if r['status'] in ('verified','legacy_review','osm99_reserved')]
    require(len(old)==4355 and len(fixed)==4483 and not {r['station_id'] for r in fixed}.intersection(
        r['station_id'] for r in rows),'Prior coverage conflict')
    stations=[]
    progress=Counter()
    for i,r in enumerate(rows):
        xyz=[float(r[k]) for k in ('x','y','road_z')]
        center=xyz[:2]+[float(r['planned_eye_z'])]
        phase='pilot' if i<64 else 'regional' if i<772 else 'infill'
        run=int(r['run_number'] or 0)
        require(r['status']=='new' and r['capture_id']==r['station_id'] and (r['phase'] or 'infill')==phase
                and r['spacing_action']==('first_pass' if i<772 else 'infill')
                and all(map(math.isfinite,xyz)) and center[2]==xyz[2]+2.5, 'Invalid proposal '+str(i))
        progress[run]+=1
        stations.append(dict(station=f'station-{4356+i:05d}',station_id=r['station_id'],split='unassigned',
            xyz=xyz,baseline_center=center,center_source='planned_road_plus_2.5m',road=r['road'],track=r['track'],
            sample=int(r['sample']),phase=phase,run=run or None,position_in_run=progress[run] if run else None,
            purpose=r['run_purpose'],possible_stack=bool(int(r['possible_stack'])),near_test=float(r['all_test_xy_m'])<=100))
    for s,t in zip(stations[:64],read(PILOT/'stations.json')['stations'],strict=True):
        require(all(s[k]==v for k,v in t.items()),'Pilot mismatch')
    for actual in (False,True):
        xyz=np.array([s['baseline_center'] for s in stations]+[
            old[r['station_id']] if actual and r['station_id'] in old else
            [float(r[k]) for k in ('x','y','planned_eye_z')] for r in fixed])
        a,b=cKDTree(xyz[:,:2]).query_pairs(10,output_type='ndarray').T
        require(not np.any((a<N)&(abs(xyz[a,2]-xyz[b,2])<4)&(np.hypot(*(xyz[a,:2]-xyz[b,:2]).T)<10)),
                'Unexpected spacing conflict')
    require(not (ARCHIVE/RUN).exists(),'Archive path occupied')
    ROOT.mkdir(exist_ok=False)
    for d in ('controller','runtime'):
        shutil.copytree(PILOT/d,ROOT/d,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))
    shutil.copy2(source,ROOT/'daylight.py')
    shutil.copy2(PILOT/'source-timing.json',ROOT/'source-timing.json')
    shutil.copy2(survey/'expansion.csv',ROOT/'expansion.csv')
    save(ROOT/'stations.json',dict(source_sha256=INPUT,conditions=[COND],training_release=False,stations=stations))
    files=inventory()
    require(all(files[k]==v for k,v in read(PILOT/'installation.json')['files'].items()
                if k.startswith(('controller/','runtime/'))),'Recorder copy mismatch')
    save(ROOT/'installation.json',dict(files=files,source_recorder=PIN))
    save(ROOT/'queued.json',dict(queued=now(),run=RUN,stations=N,source_sha256=INPUT,conditions=[COND],
        training_release=False,installation_sha256=sha(ROOT/'installation.json'),archive=str(ARCHIVE/RUN)))
    print('Frozen',len(stations),'unique proposals on',ROOT)


def bind():
    require(Path(__file__).resolve()==ROOT/'daylight.py' and not ROOT.is_junction(),'Wrong working directory')
    q=read(ROOT/'queued.json')
    require(q['installation_sha256']==sha(ROOT/'installation.json') and read(ROOT/'installation.json')['files']==inventory()
            and sha(ROOT/'expansion.csv')==INPUT and q['run']==RUN and q['stations']==N and q['conditions']==[COND],
            'Installation or queue changed')
    sys.path[:0]=[str(ROOT/'controller/scripts'),str(ROOT/'controller/data/atlas-ops')]
    import atlas
    import run_static_atlas as c
    c.RUN,c.ROOT,c.RUNTIME=RUN,ROOT,ROOT/'runtime'
    c.READY,c.RECEIPTS,c.STOP=ROOT/'ready',ROOT/'receipts',ROOT/'stop-after-batch'
    c.storage.SUBDIR=Path('GTAGeo-data/road-runs/20m')/RUN
    os.environ['GTAGEO_ATLAS_FORMAT']='jxl'
    dest=c.destination()
    require(dest.parent.samefile(ARCHIVE) and not (ARCHIVE/RUN).is_junction() and not (ARCHIVE/RUN).is_symlink(),
            'Wrong archive')
    stations=read(ROOT/'stations.json')['stations']
    plan={s['station']+'/daylight':dict(s,key=s['station']+'/daylight',condition=COND[0],clock=COND[1],
          weather=COND[2],static_scene=True) for s in stations}
    require(len(plan)==len(stations)==len({s['station_id'] for s in stations})==N,'Wrong number of unique stations')
    original=c.next_batch
    def next_batch(plan,archived,failures,retry,limit=c.BATCH):
        batch=original(plan,archived,failures,retry,limit)
        if not batch: return batch
        return [s for s in batch if s['phase']==batch[0]['phase']]
    c.next_batch=next_batch
    return c,atlas,plan


def check():
    c,atlas,plan=bind()
    keys=list(plan)
    require(len(c.next_batch(plan,set(),Counter(),set()))==64 and
            c.next_batch(plan,set(keys[:64]),Counter(),set())[0]['phase']=='regional' and
            c.next_batch(plan,set(keys[:772]),Counter(),set())[0]['phase']=='infill' and
            not c.next_batch(plan,set(keys),Counter(),set()),'Batch boundaries')
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp:
        rt=Path(tmp)/'runtime'
        shutil.copytree(c.RUNTIME,rt)
        for offset in (0,64,772,N-144):
            batch=c.next_batch(plan,set(keys[:offset]),Counter(),set())
            session=c.prepare(batch,rt,static_scene=True)
            cfg=tomllib.loads((session/'config.local.toml').read_text())
            require(all(cfg['Generation'][k] for k in ('StaticScene','ZeroWind','MapPanoramasGroundOnly',
                'GenerateRGB','GenerateDepth','GenerateStencil')) and cfg['Panorama']['AtlasFormat']=='jxl'
                and len(cfg['Panorama']['PanoramaHeadings'])==18 and Path(cfg['Paths']['Data'])==session,'Config')
            require(read(session/'pairs.json')==batch,'Plan changed')
            with (session/'render_targets.csv').open(newline='') as f:
                targets=list(csv.reader(f,delimiter=';'))[1:]
            with (session/'capture-conditions.csv').open(newline='') as f:
                conditions=list(csv.reader(f,delimiter=';'))[1:]
            for i,(s,t,v) in enumerate(zip(batch,targets,conditions,strict=True)):
                require(t[0]=='urban' and list(map(float,t[1:4]))==s['xyz'] and t[-1]=='False'
                    and v[:3]==[f'urban_{i:07}',*COND[1:]] and list(map(float,v[3:]))==s['baseline_center'],'Wrong pose')
            print('Checked',batch[0]['key'],len(batch),batch[-1]['key'],batch[0]['phase'])
    ref=ARCHIVE/'static-20261217/station-00001/daylight'
    rgb,depth=c.atlas_media.read_pair(ref,read(ref/'capture.json'))
    require(rgb.shape==(2048,4096,3) and depth.shape==(2048,4096),'Reference failed')
    print('Validated frozen recorder, JXL RGB/range, volume, settings, daylight plan and retry boundaries')


def execute(c,atlas,plan):
    import numpy as np
    from scipy.spatial import cKDTree
    dest=c.destination()
    (ROOT/'checks').mkdir(exist_ok=True)
    def setup():
        started=ROOT/'started.json'
        record=dict(run=RUN,stations=N,requested=N,conditions=[COND],static_scene=True,zero_wind=True,
                    source_catalog_sha256=sha(ROOT/'stations.json'),installation_sha256=sha(ROOT/'installation.json'),
                    volume=c.storage.LOCAL,media=list(c.atlas_media.JXL),training_release=False,source_sha256=INPUT,
                    mod_sha256=sha(ROOT/'runtime/mod/bin/x64/Release/DataGeneration.dll'),
                    template_sha256=sha(ROOT/'runtime/template.toml'))
        if not started.exists():
            require(not dest.exists() or not any(dest.iterdir()),'Archive already occupied')
            require(shutil.disk_usage(ARCHIVE).free>=80*GIB,'Insufficient initial daylight capacity')
            save(started,dict(record,started=time.time()))
        require(read(started)==dict(record,started=read(started)['started']),'Daylight inputs changed')
        c.send('catalog/plan',{name:ROOT/name for name in ('started.json','stations.json','expansion.csv')})
        return plan
    c.setup=setup
    original_check=c.check
    def verify(pair,folder):
        obs=original_check(pair,folder)
        rgb,depth=c.atlas_media.read_pair(folder,obs)
        require(obs['range_positive']>0 and obs['requested_clock']==COND[1] and obs['requested_weather']==COND[2],
                'Invalid daylight sample')
        bottom=depth[-8:,::16]
        valid=bottom[bottom>0]
        nadir=float(np.median(valid)) if valid.size else None
        flags=[]
        if nadir is None or abs(nadir-2.5)>.75: flags.append('road level')
        if float(np.std(rgb[::16,::16]))<3: flags.append('low RGB variation')
        save(ROOT/'checks'/(pair['station']+'.json'),dict(station_id=pair['station_id'],station=pair['station'],
            actual=obs['ground_center'],nadir_m=nadir,sha256=obs['sha256'],review=flags))
        return obs
    c.check=verify

    class FullDaylight(c.Collection):
        def finish(self):
            require(self.receipts.keys()==plan.keys(),'Not all stations have receipts')
            self.status('checking coverage and camera positions')
            dup=Counter(r['sha256']['panorama.jxl'] for r in self.receipts.values())
            checks=[]
            for key,s in plan.items():
                receipt=self.receipts[key]
                qa=read(ROOT/'checks'/(s['station']+'.json'))
                require(qa['station_id']==s['station_id']==receipt['station_id'] and
                        receipt['condition']=='daylight' and receipt['split']=='unassigned' and
                        all(qa['sha256'][f]==receipt['sha256'][f] for f in c.atlas_media.JXL) and
                        math.dist(qa['actual'],s['baseline_center'])<=.02,'Quality record mismatch '+key)
                if receipt['needs_review']: qa['review'].append('capture')
                if dup[receipt['sha256']['panorama.jxl']]>1: qa['review'].append('duplicate RGB')
                checks.append(qa)
            centers=np.array([s['actual'] for s in checks])
            for i,j in cKDTree(centers[:,:2]).query_pairs(10):
                if abs(centers[i,2]-centers[j,2])<4 and math.dist(centers[i,:2],centers[j,:2])<10:
                    checks[i]['review'].append('spacing with '+checks[j]['station'])
                    checks[j]['review'].append('spacing with '+checks[i]['station'])
            report=dict(decoded=N,review=[q['station'] for q in checks if q['review']],stations=checks)
            save(ROOT/'quality.json',report)
            c.send('catalog/quality',{'quality.json':ROOT/'quality.json'})
            super().finish()
    c.Collection=FullDaylight
    work=ROOT/('runtime-exec-'+str(time.time_ns()))
    shutil.copytree(c.RUNTIME,work)
    c.RUNTIME=work
    c.main()


def status(state,**values):
    save(ROOT/'dispatch.json',dict(updated=now(),state=state,pid=os.getpid(),**values))
    print(now(),state,values,flush=True)


def tick():
    import msvcrt,win32api,win32ts
    with (ROOT/'dispatcher.lock').open('a+b') as lock:
        msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        require(win32ts.ProcessIdToSessionId(os.getpid())!=0 and win32api.GetUserName().lower()=='hocbu',
                'Use the signed-in O16W session')
        if (ROOT/'stop-after-batch').exists() or (ROOT/'hold').exists(): return status('paused')
        if not (ROOT/'expansion-complete.json').is_file():
            c,atlas,plan=bind()
            if not (ROOT/'complete.json').exists():
                if (ROOT/'status.json').exists() and read(ROOT/'status.json')['state']=='unresolved pairs need review':
                    return status('unresolved pairs need review')
                if atlas.api().Win32_Process(Name='GTA5.exe'):
                    return status('waiting for existing GTA session')
                if not atlas.api().Win32_Process(Name='steam.exe'):
                    return status('waiting for Steam')
                if shutil.disk_usage(ROOT).free<10*GIB or shutil.disk_usage(ARCHIVE).free<3*GIB:
                    return status('waiting for space')
                require(not (PILOT/'started.json').exists() and not (ARCHIVE/PILOT.name).exists(),
                        'Existing pilot needs reconciliation')
                status('dispatching',requested=N)
                execute(c,atlas,plan)
                if not (ROOT/'complete.json').exists():
                    return status(read(ROOT/'status.json')['state'])
            dest=c.destination()
            done=read(ROOT/'complete.json')
            qa=read(ROOT/'quality.json')
            require(done['verified']==qa['decoded']==N and done==read(dest/'catalog/results/verification.json')
                    and set(read(ROOT/'index.json'))==set(plan)
                    and sha(ROOT/'index.json')==sha(dest/'catalog/results/index.json')
                    and sha(ROOT/'quality.json')==sha(dest/'catalog/quality/quality.json')
                    and sha(dest/'catalog/plan/expansion.csv')==INPUT,'Final archive verification failed')
            save(ROOT/'expansion-complete.json',dict(verified=N,condition=COND,review=qa['review'],finished=now(),
                archive=str(ARCHIVE/RUN),index_sha256=sha(ROOT/'index.json'),quality_sha256=sha(ROOT/'quality.json')))
        done=read(ROOT/'expansion-complete.json')
        require(done['verified']==N,'Invalid signoff')
        status('complete',verified=N,review=len(done['review']))
        subprocess.run(['schtasks.exe','/Change','/TN',TASK,'/Disable'],check=True,
                       creationflags=subprocess.CREATE_NO_WINDOW)


def main():
    if sys.argv[1:]==['stage']: stage()
    elif sys.argv[1:]==['check']: check()
    elif sys.argv[1:]==['tick']:
        with (ROOT/'dispatch.log').open('a',encoding='utf-8',buffering=1) as log:
            sys.stdout=sys.stderr=log
            try:
                tick()
            except Exception as exc:
                traceback.print_exc()
                status('dispatch error',reason=str(exc))
                raise SystemExit(1)
    else: raise SystemExit('Choose a command')


if __name__=='__main__':
    main()
