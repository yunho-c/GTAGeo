# Prioritizing a second Street View pass

[The offline planner](../../scripts/daylight_priority.py) orders short stretches of
road by how much nearby structure and texture is visible in the daylight capture.
It reads the existing station catalog, receipts and archive. It writes a separate
proposal and never launches the game or changes the collection queue.

## Reproduce the daylight expansion study

Use Python 3.12 with NumPy, OpenCV and SciPy. The archive reader looks for
`djxl` on PATH, under `GTAGEO_JXL_BIN`, or in the project's local libjxl
installation. The study used libjxl 0.13.0 and 4096 × 2048 panoramas.
Run from the repository root in the atlas environment.

```powershell
$run = 'static-daylight-20261219'
$options = @(
    '--job', "$env:LOCALAPPDATA\GTAGeo\$run",
    '--archive', "E:\GTAGeo-data\road-runs\20m\$run",
    '--out', 'data\coverage-20261218\priority'
)
python -B scripts/daylight_priority.py @options --mode groups
python -B scripts/daylight_priority.py @options --mode validate
python -B scripts/daylight_priority.py @options --mode confirm
python -B scripts/daylight_priority.py @options --mode report
python -B -m unittest tests.test_daylight_priority
```

The first command produces a proposed route. The next two measure image detail
at separate samples of noncentral stations. The last planner command regenerates
the reports from the cached measurements. Use `--mode all` to measure each
station's depth individually while retaining the group-based ranking. Keep the
output separate from the job and archive. Start a fresh output directory if the
archive, encoding or receipt inventory changes.

### Files

- `proposed-order.csv` lists stations in visit order. Join on `station_id`.
  The numbered folders are specific to this run. Blank `measured_score` and
  `near_fraction` indicate that only the group representative was used.
- `groups.csv` lists each group by raw rank with its representative, features,
  review flag, proposed batch and first visit. Review flags have no weight.
- `unscored.csv` preserves locations without verified daylight references for recovery.
- `summary.json` compares travel and image detail. With confirmation data and
  the job's original `expansion.csv`, `budgets.csv` compares six orders at
  five station counts. Freeway status uses road graph flags.

## Scoring and routing

Reunite pilot, regional and infill stations by track and sample. Break a stretch
at a gap exceeding two samples or 45 metres, then divide it into balanced groups
of at most ten. For each group take the middle view, choosing the later one for
an even count.

Sample the verified radial range every eight pixels from 5° below to 25° above
the horizon. Missing returns contribute zero nearby area. Compute a weighted
average of these percentile ranks across group centers.

| Weight | Depth measurement |
| ---: | --- |
| 25% | Coverage of surfaces 2–50 m away across 16 directions, saturating each sector at half full |
| 25% | Nearby surfaces with nearly constant horizontal range across about 5° of elevation |
| 30% | Depth jumps exceeding both 1.5 m and 18% of the nearer range, supported in six of seven adjacent rows within one column |
| 20% | Occupancy across six distance bands from 2 to 80 m, using the sum of the band shares minus their Euclidean norm |

The final score weights the depth score percentile at 75% and RGB file size
percentile at 25%. All centers in this study used 11:00 EXTRASUNNY, the same RGB
stitch and JPEG XL at distance 0.5 and effort 7. File size can reflect fine
texture under those conditions. Recalibrate before mixing encodings or resolutions.
Trees and industrial yards can score highly. The score measures neither landmark
uniqueness nor training accuracy.

Split the ranked groups into twenty bands of roughly equal station count. Within
each band, move to the closest available group endpoint in XYZ, reversing groups
where helpful. Simulate batches of at most 288 stations, keeping groups intact.

## O16W results on 22 December 2026

The snapshot had 18,525 verified stations across 3,080 groups, with 38 more
awaiting recovery. The proposal used 66 batches and reduced jumps over 500 m
from 2,947 to 639 relative to strict group sorting. Travel distance alone does
not establish a capture speedup.

After exploring 512 additional views, check the chosen blend on a disjoint set
of 512 noncentral views from 460 groups. Count 8 × 8 pixel cells with one or
more FAST corners at threshold 25 in the same street-facing band, resized to
2,048 pixels wide. Only center measurements influence the order. Some test
images share road groups.

| First 4,631 stations | Freeway share | Confirmation views | Mean cells with corners |
| --- | ---: | ---: | ---: |
| Structure and texture | 3.67% | 111 | 1,972 |
| Structure only | 4.62% | 117 | 1,833 |
| Highest full-frame median depth | 15.53% | 126 | 1,919 |
| Highest full-frame depth variance | 16.26% | 142 | 1,433 |
| All 18,525 stations for comparison | 18.18% | 512 | 1,654 |

The first quarter of the blended route contained more fine detail and fewer
freeways than the whole expansion. This comparison excludes the original
4,256-station atlas and unresolved stations.
