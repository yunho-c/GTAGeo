"""One-time readback of the stopped rain pass. Never mark the full plan complete."""
from pathlib import Path
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import csv, json, sys, math, os

root = Path(os.environ['LOCALAPPDATA']) / 'GTAGeo/static-rain-20261224'

def read(path):
    return json.loads(path.read_bytes())

def require(ok, detail):
    if not ok:
        raise ValueError(detail)

def write(path, data):
    with path.open('x',encoding='utf-8') as out:
        json.dump(data, out, ensure_ascii=False, allow_nan=False, indent=2)



def closeout():
    from scipy.spatial import cKDTree
    sys.path[:0] = [str(root), str(root / 'controller/scripts')]
    import augmentation_storage as storage
    import rain_recovery

    cond = '1830-rain'
    q = read(root/'queued.json')
    status = read(root/'status.json')
    storage.SUBDIR = Path('GTAGeo-data/road-runs/20m') / root.name
    archive = storage.root(storage.LOCAL)
    require(os.environ['COMPUTERNAME']=='O16W' and archive.samefile(q['archive']) and
            status['state']=='paused after batch' and status['archived']==18526 and
            status['requested']==18563 and (root/'stop-after-batch').exists() and
            not any((root/n).exists() for n in ('complete.json','expansion-complete.json','coverage-closeout.json')),
            'Unexpected job state')
    require(storage.checksum(root/'stations.json') == storage.checksum(archive/'catalog/plan/stations.json')
            == read(root/'started.json')['source_catalog_sha256'], 'Plan differs')
    plan={s['station']+'/'+cond:s for s in read(root/'stations.json')['stations']}
    keys=[k for k,s in plan.items() if (root/'receipts'/k/'receipt.json').is_file()]
    require(len(plan)==18563 and len(keys)==18526 and
            {k.split('/')[0] for k in keys}=={p.name for p in archive.glob('station-*')},'Inventory')
    failures=read(root/'failures.json')
    exits=rain_recovery.crash_history(root,failures)
    omitted={}
    for k in plan.keys()-set(keys):
        s=plan[k]
        reason=('recorder_exit' if exits[k] else 'crash_prone_tunnel' if s['track']=='813.248~813.260'
                else 'stencil_validation' if s['station']=='station-14234'
                else 'interrupted_before_checkpoint' if s['station']=='station-11449' else None)
        require(reason,k)
        omitted[k]=reason
    print('Omissions',Counter(omitted.values()))

    def check(k):
        s=plan[k]
        rec=read(root/'receipts'/k/'receipt.json')
        qa=read(root/'checks'/(s['station']+'.json'))
        require(rec['station_id']==s['station_id']==qa['station_id'] and rec['condition']==cond
                and rec['volume']==storage.LOCAL and rec['relative']==k and rec['split']=='unassigned'
                and set(rec['sha256'])=={'capture.json','panorama.jxl','range_m.jxl'}
                and all(qa['sha256'][f]==rec['sha256'][f] for f in ('panorama.jxl','range_m.jxl'))
                and math.dist(qa['actual'],s['baseline_center'])<=.02,k)
        storage.verify(archive/k,rec['sha256'])
        if rec['needs_review']: qa['review'].append('capture')
        return k, rec, qa

    index,checks={},[]
    with ThreadPoolExecutor(max_workers=5) as pool:
        for k,rec,qa in pool.map(check,keys):
            index[k]=rec
            checks.append(qa)
            if len(index)%2000==0: print('Verified',len(index))
    require(len(index)==18526 and sum(v['bytes'] for v in index.values())==status['archived_bytes'],'Totals')
    dups=Counter(v['sha256']['panorama.jxl'] for v in index.values())
    for qa in checks:
        if dups[qa['sha256']['panorama.jxl']]>1: qa['review'].append('duplicate RGB')
    centers=[v['actual'] for v in checks]
    for i,j in cKDTree([p[:2] for p in centers]).query_pairs(10):
        if abs(centers[i][2]-centers[j][2])<4 and math.dist(centers[i][:2],centers[j][:2])<10:
            checks[i]['review'].append('spacing with '+checks[j]['station'])
            checks[j]['review'].append('spacing with '+checks[i]['station'])
    reviews=[qa['station'] for qa in checks if qa['review']]
    require(storage.root(storage.LOCAL)==archive and status==read(root/'status.json') and
            (root/'stop-after-batch').exists(),'Job changed')
    folder=root/'closeout-20261226'
    folder.mkdir()
    write(folder/'index.json',index)
    write(folder/'quality.json',dict(decoded=len(index),review=reviews,stations=checks))
    with (folder/'omissions.csv').open('x',encoding='utf-8',newline='') as out:
        table=csv.writer(out)
        table.writerow(['station','condition','station_id','road','track','reason','recorder_exits','failures'])
        for k,reason in sorted(omitted.items()):
            p=plan[k]
            table.writerow([p['station'],cond,p['station_id'],p['road'],p['track'],reason,exits[k],failures.get(k,0)])
    report=dict(run=root.name,condition=cond,requested=len(plan),verified=len(index),full_coverage=False,
                verified_files=len(index)*3,bytes=status['archived_bytes'],stopped=status['updated'],
                finished=datetime.now().astimezone().isoformat(timespec='seconds'),review=reviews,
                omitted=dict(sorted(omitted.items())),files={p.name:storage.checksum(p) for p in folder.iterdir()})
    write(folder/'coverage-closeout.json',report)
    key='catalog/'+folder.name
    meta=storage.send(storage.LOCAL,key,{p.name:p for p in folder.iterdir()})
    storage.verify(archive/key,meta['sha256'])
    require(storage.root(storage.LOCAL)==archive,'Volume changed')
    temp = root/'coverage-closeout.tmp'
    with temp.open('xb') as out:
        out.write((folder/'coverage-closeout.json').read_bytes())
    temp.rename(root/'coverage-closeout.json')
    print('Readback passed',len(index),'review',len(reviews),'omitted',len(omitted),folder)


if __name__ == '__main__':
    closeout()
