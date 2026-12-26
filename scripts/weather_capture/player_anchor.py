"""Test a nearby hidden player with the measured camera kept at its exact planned center."""
from pathlib import Path
import csv, io, math, hashlib, json

CONTROLS={16494:16493, 5212:5213, 11450:11451, 8257:8256}
TARGETS={5162:5161, 5698:5697, 7865:7864, 8493:8492, 18851:18850, 19116:19115,
         19978:19977,20728:20727,8258:8257}


def prepare(session, pairings, plan, done):
    locations=session/'render_targets.csv'
    camera=session/'capture-conditions.csv'
    evidence=hashlib.sha256(camera.read_bytes()).hexdigest()
    source=locations.read_bytes()
    rows=list(csv.reader(io.StringIO(source.decode('utf-8-sig')),delimiter=';'))
    cams=list(csv.DictReader(io.StringIO(camera.read_text(encoding='utf-8-sig')),delimiter=';'))
    if rows[0]!='setting x y z rot_x rot_y rot_z fov rendered'.split() or not (len(rows)-1==len(cams)==len(pairings)):
        raise ValueError('Unexpected render plan')
    anchors=[]
    for i,(k,anchor) in enumerate(pairings):
        p=plan[k]
        base=plan[anchor]['xyz']
        cam=cams[i]
        distance=math.dist(p['xyz'],base)
        if (anchor not in done or k==anchor or distance>40.01 or cam['prefix']!=f'urban_{i:07}'
                or list(map(float,rows[i+1][1:4]))!=p['xyz'] or
                list(map(float,(cam['camera_x'],cam['camera_y'],cam['camera_z'])))!=p['baseline_center']):
            raise ValueError('Unverified / distant anchor or unexpected camera')
        rows[i+1][1:4]=[str(x) for x in base]
        anchors.append(dict(key=k,player_station=anchor,player=base,camera=p['baseline_center'],distance=distance))
    (session/'original-render-targets.csv').write_bytes(source)
    with locations.open('w',newline='') as stream:
        csv.writer(stream,delimiter=';').writerows(rows)
    if hashlib.sha256(camera.read_bytes()).hexdigest()!=evidence:
        raise ValueError('Camera plan changed')
    (session/'player-anchors.json').write_text(json.dumps(dict(anchors=anchors,camera_sha256=evidence),indent=2))
