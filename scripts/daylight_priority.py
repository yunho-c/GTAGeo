"""Offline estimates of scene structure for planning a subsequent Street View pass.

Only read the daylight catalog, verification receipts and archives. Cache measurements
under a separate analysis directory. No interaction with the running capture job.
"""
import argparse
import csv
import hashlib
import json
import math
import random
import subprocess
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

if __package__:
    from . import atlas_media
else:
    import atlas_media


def read(path):
    return json.loads(path.read_bytes())


def groups(rows, max_size=10):
    """Split tracks at missing stretches, then balance pieces to avoid tiny tails."""
    tracks = defaultdict(list)
    for r in rows:
        tracks[r['track']].append(r)
    for track, track_rows in sorted(tracks.items()):
        ordered = sorted(track_rows, key=lambda r: r['sample'])
        cuts = [i for i in range(1, len(ordered))
                if ordered[i]['sample'] - ordered[i-1]['sample'] > 2
                or math.dist(ordered[i]['xyz'], ordered[i-1]['xyz']) > 45]
        for a, b in zip([0] + cuts, cuts + [len(ordered)]):
            n = math.ceil((b-a) / max_size)
            for j in range(n):
                part = ordered[a + j*(b-a)//n:a + (j+1)*(b-a)//n]
                yield f"{track}@{part[0]['sample']}", part


def features(depth):
    """Metres on a 512 x 256 equirectangular grid, zero means missing."""
    height = depth.shape[0]
    elevation = 90 - (np.arange(height) + .5) * 180 / height
    d = depth[(elevation >= -5) & (elevation < 25)]
    valid = d[d > 0]
    full = depth[depth > 0]
    # A missing ray stays in the area denominator. Large distances cannot overwhelm
    # the structure terms. The lower bound avoids counting very close obstructions.
    close = (d >= 2) & (d <= 50)
    near = close.mean()
    sectors = close.reshape(len(d), 16, -1).mean(axis=(0, 2))
    # A large horizontal depth jump with at least one local endpoint. Check
    # persistence vertically to distinguish silhouettes from speckle in foliage.
    x = np.where(d > 0, np.minimum(d, 100), 100)
    y = np.roll(x, 1, axis=1)
    small = np.minimum(x, y)
    edge = (small >= 2) & (small <= 60) & (np.abs(x-y) > np.maximum(1.5, .18*small))
    broad = edge | np.roll(edge, 1, axis=1) | np.roll(edge, -1, axis=1)
    count = np.cumsum(np.pad(broad, ((1, 0), (0, 0))), axis=0)
    persistent = edge[3:-3] & (count[7:] - count[:-7] >= 6)
    # Repeated horizontal range at higher elevations suggests an upright surface.
    horizontal = d * np.cos(np.deg2rad(elevation[(elevation >= -5) & (elevation < 25)]))[:, None]
    upright = (close[:-7] & close[7:] &
               (np.abs(horizontal[7:] - horizontal[:-7]) < .05*horizontal[7:]))
    layers = np.histogram(d, [2, 5, 10, 20, 35, 50, 80])[0] / d.size
    return dict(median_m=float(np.median(full)) if full.size else None,
                variance_m2=float(np.var(full, dtype=np.float64)) if full.size else None,
                street_median_m=float(np.median(valid)) if valid.size else None,
                street_coverage=float(valid.size/d.size), near=float(near),
                spread=float(np.minimum(sectors/.5, 1).mean()),
                transitions=float(edge.mean()), persistent=float(persistent.mean()),
                upright=float(upright.mean()), layers=float(layers.sum() - np.linalg.norm(layers)))


def sample_grid(data, decoder):
    # Decode lossless stacked millimetre planes. Subsample BEFORE converting to
    # int32, keeping memory bounded. Check the exact PGM layout emitted by djxl.
    cmd = [decoder, '-', '-', '--num_threads=3', '--output_format=pgm']
    proc = subprocess.run(cmd, input=data, capture_output=True, timeout=90,
                          creationflags=(getattr(subprocess, 'CREATE_NO_WINDOW', 0)
                                         | getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)))
    if proc.returncode:
        raise ValueError(proc.stderr.decode(errors='replace')[-400:])
    header = b'P5\n4096 4096\n65535\n'
    if not proc.stdout.startswith(header) or len(proc.stdout) != len(header)+4096*4096*2:
        raise ValueError(f"Unexpected range PGM {proc.stdout[:30]!r}")
    planes = np.frombuffer(proc.stdout, '>u2', offset=len(header)).reshape(4096, 4096)
    grid = planes[4::8, 4::8].astype(np.uint16)
    return atlas_media.unpack_range_mm(grid).astype(np.float32) / 1000


def catalog(job):
    rows = read(job/'stations.json')['stations']
    if len({r['station'] for r in rows}) != len(rows) or len({r['station_id'] for r in rows}) != len(rows):
        raise ValueError('Repeated station or station_id')
    present = {p.name for p in (job/'receipts').glob('station-*')
               if (p/'daylight'/'receipt.json').is_file()}
    return ([r for r in rows if r['station'] in present],
            [r for r in rows if r['station'] not in present])


def sampling(rows):
    representatives = [part[len(part)//2] for _, part in groups(rows)]
    population = sorted(rows, key=lambda r: r['station'])
    rng = random.Random(3325)
    rng.shuffle(population)
    centers = {r['station'] for r in representatives}
    others = [r for r in population if r['station'] not in centers]
    rng.shuffle(representatives)
    return representatives, others[:512], others[512:]


def validate_rgb(args, rows):
    """Independent detail proxy. Count occupied 8px cells to limit texture clusters."""
    import cv2
    cv2.setNumThreads(1)
    detector = cv2.FastFeatureDetector_create(threshold=25, nonmaxSuppression=True)
    cache = args.out/('rgb-confirm-v1.jsonl' if args.mode == 'confirm' else 'rgb-validation-v1.jsonl')
    saved = {}
    if cache.exists():
        saved = {r['station']: r for r in map(json.loads, cache.read_text().splitlines())}
    _, validation, remaining = sampling(rows)
    if args.mode == 'confirm':
        validation = remaining[:512]
    with cache.open('a', encoding='utf-8') as f:
        for i, row in enumerate(validation, 1):
            name = row['station']
            if name in saved:
                if saved[name]['station_id'] != row['station_id']:
                    raise ValueError('Invalid RGB cache')
                continue
            folder = args.archive/name/'daylight'
            receipt = read(args.job/'receipts'/name/'daylight'/'receipt.json')
            raw = (folder/'panorama.jxl').read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if receipt['station_id'] != row['station_id'] or receipt['sha256']['panorama.jxl'] != digest:
                raise ValueError(f'Wrong RGB receipt: {name}')
            image = atlas_media._decode(raw, 'ppm')
            if image.shape != (2048, 4096, 3):
                raise ValueError(f'Invalid RGB shape for {name}')
            band = image[round(65*2048/180):round(95*2048/180)]
            gray = cv2.cvtColor(band, cv2.COLOR_BGR2GRAY)
            gray = cv2.resize(gray, (2048, 171), interpolation=cv2.INTER_AREA)
            cells = {(int(p.pt[0])//8, int(p.pt[1])//8) for p in detector.detect(gray, None)}
            item = dict(station=name, station_id=row['station_id'], sha256=digest, corner_cells=len(cells))
            print(json.dumps(item), file=f, flush=True)
            if i % 100 == 0 or i == len(validation):
                print(f'Checked RGB {i}/{len(validation)}', flush=True)


def measurements(args, rows):
    cache = args.out/'depth-v1.jsonl'
    saved = {}
    if cache.exists():
        with cache.open(encoding='utf-8') as stream:
            for line in stream:
                r = json.loads(line)
                saved[r['station']] = r
    for row in rows:
        old = saved.get(row['station'])
        if old and old['station_id'] != row['station_id']:
            raise ValueError('Cache belongs to another run')
    if args.mode == 'report':
        return saved
    representatives, validation, remaining = sampling(rows)
    # Reserve independent, uniformly sampled noncentral visits to check how much
    # the central view says about the rest of its group.
    todo = validation + representatives
    if args.mode == 'all':
        todo += remaining
    todo = [r for r in todo if r['station'] not in saved]
    if args.limit:
        todo = todo[:args.limit]
    print(f'{len(rows)} with receipts, {len(representatives)} groups, {len(saved)} cached, {len(todo)} to measure', flush=True)
    decoder = atlas_media.tool('djxl')

    def measure(row):
        rel = Path(row['station'])/'daylight'
        receipt = read(args.job/'receipts'/rel/'receipt.json')
        if receipt['station_id'] != row['station_id'] or receipt['condition'] != 'daylight':
            raise ValueError(f'Wrong receipt: {rel}')
        folder = args.archive/rel
        raw = (folder/'range_m.jxl').read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        if digest != receipt['sha256']['range_m.jxl']:
            raise ValueError(f'Wrong depth digest: {rel}')
        grid = sample_grid(raw, decoder)
        return dict(station=row['station'], station_id=row['station_id'], sha256=digest,
                    rgb_bytes=(folder/'panorama.jxl').stat().st_size,
                    review=bool(receipt['needs_review']), **features(grid))

    started = time.monotonic()
    with cache.open('a', encoding='utf-8') as stream, ThreadPoolExecutor(max_workers=args.jobs) as pool:
        for i, r in enumerate(pool.map(measure, todo), 1):
            saved[r['station']] = r
            print(json.dumps(r, allow_nan=False), file=stream, flush=True)
            if i % 200 == 0 or i == len(todo):
                print(f'{i}/{len(todo)} in {time.monotonic()-started:.1f}s', flush=True)
    return saved


WEIGHTS = dict(spread=.25, upright=.25, persistent=.30, layers=.20)


def scores(features, reference):
    """Percentiles relative to one central panorama per road group."""
    result = {key: 0.0 for key in features}
    if not reference:
        raise ValueError('No reference views')
    for field, weight in WEIGHTS.items():
        ordered = np.sort([features[n][field] for n in reference])
        values = [f[field] for f in features.values()]
        ranks = (ordered.searchsorted(values, 'left') + ordered.searchsorted(values, 'right')) / 2
        for n, rank in zip(features, ranks):
            result[n] += 100 * weight * float(rank) / len(ordered)
    return result


def blended(features, reference, geometry):
    """Blend rank of physical structure and rank of same-encoding RGB file size."""
    def percentiles(values):
        values = np.asarray(values)
        ref = np.sort([values[i] for i in indexes])
        return 50 * (ref.searchsorted(values, 'left') + ref.searchsorted(values, 'right')) / len(ref)
    positions = {name: i for i, name in enumerate(features)}
    indexes = [positions[name] for name in reference]
    depth = percentiles([geometry[name] for name in features])
    texture = percentiles([row['rgb_bytes'] for row in features.values()])
    return dict(zip(features, .75*depth + .25*texture))


def prioritized(parts, bands=20):
    """Nearest endpoint first within successive, station-weighted priority bands."""
    buckets = defaultdict(list)
    size = sum(len(g['rows']) for g in parts)
    pos = 0
    for rank, group in enumerate(sorted(parts, key=lambda g: (-g['score'], g['id'])), 1):
        n = len(group['rows'])
        band = int(bands*(pos+n/2)/size) + 1
        buckets[band].append(dict(group, rank=rank, band=band))
        pos += n
    last = None
    for bucket in buckets.values():
        ends = np.array([r['xyz'] for g in bucket for r in (g['rows'][0], g['rows'][-1])], float)
        for _ in range(len(bucket)):
            idx = 0 if last is None else int(np.argmin(np.sum((ends-last)**2, axis=1)))
            j, reverse = divmod(idx, 2)
            ends[2*j:2*j+2] = np.inf
            group = bucket[j]
            route = group['rows'][::-1] if reverse else group['rows']
            last = np.array(route[-1]['xyz'])
            yield dict(group, rows=route)


def write_csv(path, rows, fields=None):
    with path.open('w', newline='', encoding='utf-8') as f:
        writer = csv.DictWriter(f, fieldnames=fields or list(rows[0]), extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


def route_stats(route):
    hops = [math.dist(a['xyz'], b['xyz']) for a, b in zip(route, route[1:])]
    return dict(over_500m=sum(d > 500 for d in hops),
                mean_jump_m=round(float(np.mean(hops)), 2) if hops else 0.0)


def report(args, rows, missing, saved):
    by_id = {r['station']: r for r in rows}
    representatives, validation, remaining = sampling(rows)
    ref = [r['station'] for r in representatives]
    if set(ref) - saved.keys():
        raise ValueError('Incomplete group measurements')
    saved = {k: v for k, v in saved.items() if k in by_id}
    geometry = scores(saved, ref)
    score = blended(saved, ref, geometry)
    parts = []
    for name, part in groups(rows):
        center = part[len(part)//2]['station']
        parts.append(dict(id=name, rows=part, center=center, score=score[center]))
    out = args.out
    ordered = list(prioritized(parts))
    stations, group_list, routed = [], [], []
    batch, used = 1, 0
    for i, g in enumerate(ordered, 1):
        part, center = g['rows'], g['center']
        if used + len(part) > 288:
            batch += 1
            used = 0
        common = dict(group=g['id'], center=center, group_score=round(g['score'], 4),
                      depth_score=round(geometry[center], 4),
                      group_rank=g['rank'], priority_band=g['band'], visit_group=i, batch=batch)
        group_list.append(dict(**common, count=len(part), first_visit=len(stations)+1,
                               road=by_id[center]['road'], **saved[center]))
        for r in part:
            key = r['station']
            measured = saved.get(key)
            stations.append(dict(visit=len(stations)+1, station=key, station_id=r['station_id'],
                                 road=r['road'], **common, track=r['track'], sample=r['sample'],
                                 x=r['xyz'][0], y=r['xyz'][1], z=r['xyz'][2],
                                 measured_score=round(score[key], 4) if measured else '',
                                 near_fraction=measured['near'] if measured else ''))
            routed.append(r)
            used += 1
    if len(stations) != len(rows) or {r['station'] for r in stations} != set(by_id):
        raise ValueError('Plan lost or repeated a station')
    write_csv(out/'proposed-order.csv', stations)
    write_csv(out/'groups.csv', sorted(group_list, key=lambda r: r['group_rank']))
    write_csv(out/'unscored.csv', missing, ['station', 'station_id', 'road', 'track', 'sample'])
    ranked = sorted(parts, key=lambda g: (-g['score'], g['id']))
    summary = dict(stations=len(rows), groups=len(parts), unverified=len(missing), batches=batch,
                   measured=len(saved), depth_weights=WEIGHTS, blend=dict(depth_rank=.75, rgb_size_rank=.25),
                   raw_sorted=route_stats(
                       [r for g in ranked for r in g['rows']]), proposed=route_stats(routed))
    rgb_path = out/'rgb-validation-v1.jsonl'
    if rgb_path.exists() and len(validation) >= 2:
        checks = {r['station']: r for r in map(json.loads, rgb_path.read_text().splitlines())}
        if all(r['station'] in checks and r['station'] in saved for r in validation):
            summary['exploration'] = comparison(stations, saved, checks, validation, True)
    confirm = out/'rgb-confirm-v1.jsonl'
    if confirm.exists():
        checks = {r['station']: r for r in map(json.loads, confirm.read_text().splitlines())}
        if len(remaining) >= 2 and all(r['station'] in checks for r in remaining[:512]):
            budgets = []
            expansion = args.job/'expansion.csv'
            freeway = None
            if expansion.is_file():
                with expansion.open(encoding='utf-8-sig', newline='') as f:
                    freeway = {r['station_id']: 'freeway' in r['flags'].split('|')
                               for r in csv.DictReader(f)}
            summary['confirmation'] = comparison(stations, saved, checks, remaining[:512], False,
                                                 freeway=freeway, budgets=budgets)
            if budgets:
                write_csv(out/'budgets.csv', budgets)
    (out/'summary.json').write_text(json.dumps(summary, indent=2, allow_nan=False)+'\n', encoding='utf-8')
    print(json.dumps(summary, indent=2))


def budget_rows(metric, ordered, freeway, cells):
    """Compare equal station budgets using flags from the planner's road graph."""
    for pct in (10, 25, 50, 75, 100):
        n = max(1, (len(ordered)*pct + 50)//100)
        prefix = ordered[:n]
        tested = [cells[r['station']] for r in prefix if r['station'] in cells]
        # Travel optimization can reorder the groups within the last score band.
        example = min(prefix, key=lambda r: r['group_score']) if metric == 'score' else prefix[-1]
        yield dict(order={'score': 'blend', 'depth': 'structure'}.get(metric, metric),
                   percent=pct, stations=n,
                   freeway_pct=round(100*sum(freeway[r['station_id']] for r in prefix)/n, 2),
                   checks=len(tested), mean_cells=round(sum(tested)/len(tested), 1) if tested else '',
                   example=example['center'])


def comparison(stations, saved, checks, validation, measured, *, freeway=None, budgets=None):
    from scipy.stats import spearmanr

    def correlation(x, y):
        if len(set(x)) < 2 or len(set(y)) < 2:
            return None
        return round(float(spearmanr(x, y).statistic), 3)

    visits = {r['station']: r for r in stations}
    test = [visits[r['station']] for r in validation]
    if any(r['station_id'] != checks[r['station']]['station_id'] or r['center'] == r['station'] for r in test):
        raise ValueError('Expected independently sampled noncentral panoramas')
    out = dict(held_out=len(test), groups=len({r['center'] for r in test}))
    if measured:
        out['center_vs_neighbor_score_rho'] = correlation(
            [r['group_score'] for r in test], [r['measured_score'] for r in test])
    cells = {r['station']: checks[r['station']]['corner_cells'] for r in test}
    for metric, field, sign in [('score', None, 1), ('depth', None, 1),
                                ('low_median', 'median_m', -1), ('high_variance', 'variance_m2', 1),
                                ('high_median', 'median_m', 1), ('low_variance', 'variance_m2', -1),
                                ('low_street_median', 'street_median_m', -1), ('near', 'near', 1)]:
        def priority(r):
            if metric == 'score':
                return r['group_score']
            if metric == 'depth':
                return r['depth_score']
            v = saved[r['center']][field]
            return v*sign if v is not None else -math.inf
        values = [priority(r) for r in test]
        ordered = (stations if metric == 'score'
                   else sorted(stations, key=lambda r: (-priority(r), r['visit'])))
        if freeway is not None and budgets is not None and metric not in ('low_street_median', 'near'):
            budgets.extend(budget_rows(metric, ordered, freeway, cells))
        n = max(1, (len(ordered)+2)//4)
        early = {r['station'] for r in ordered[:n]}
        late = {r['station'] for r in ordered[-n:]}
        result = dict(rgb_rho=correlation(values, list(cells.values())))
        for label, select in [('first_quarter', early), ('last_quarter', late), ('all', set(visits))]:
            keys = [r['station'] for r in test if r['station'] in select]
            if keys:
                result[label] = dict(n=len(keys), mean_corner_cells=round(float(np.mean(
                    [checks[k]['corner_cells'] for k in keys])), 1), median_corner_cells=round(
                    float(np.median([checks[k]['corner_cells'] for k in keys])), 1))
                if measured:
                    result[label]['mean_near_pct'] = round(float(np.mean([saved[k]['near']*100 for k in keys])), 1)
        out[metric] = result
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('job', 'archive', 'out'):
        parser.add_argument('--'+name, type=Path, required=True)
    parser.add_argument('--mode', choices=['groups', 'all', 'report', 'validate', 'confirm'], default='groups')
    parser.add_argument('--jobs', type=int, default=2)
    parser.add_argument('--limit', type=int)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    rows, missing = catalog(args.job)
    if args.mode in ('validate', 'confirm'):
        return validate_rgb(args, rows)
    saved = measurements(args, rows)
    if args.mode == 'report' or not args.limit:
        report(args, rows, missing, saved)


if __name__ == '__main__':
    main()
