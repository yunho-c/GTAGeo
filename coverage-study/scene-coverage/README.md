# Street View coverage by scene

[Scene scores and Inspector links](scenes.csv) · [Threshold checks](summary.json) · [Unrounded measurements and mesh identities](results.json) · [Northwest wall check](facade.json)

This is a first-pass screen for mismatched spatial extent. It uses the same Street View stations against two different references. The **crop** is the Captured-depth convex hull in the screenshots. The **original** is Inspector’s Ground truth mesh, already clipped by the Explorer visibility hull. Neither includes the whole game world. The capture mask supplies evidence of directly observed surfaces. Using that mask as the target would remove the very gaps we want to find.

## Counts at a provisional 10% cutoff

| Population | Reference | Well matched | Over only | Under only | Both |
|---|---|---:|---:|---:|---:|
| Current 144 | Crop | 42 | 52 | 37 | 13 |
| Current 144 | Original | 8 | 15 | 72 | 49 |
| All 160 | Crop | 51 | 55 | 39 | 15 |
| All 160 | Original | 9 | 16 | 82 | 53 |

The current roster contains 135 train and 9 test scenes with stations from the unstarred 20 m scope. The broader roster includes 16 historical sequences. The overview is excluded. The CSV preserves split and eligibility. The summary gives counts by split. These exploratory thresholds reflect the examples, which include a test scene. They have no independent validation as training or evaluation selection criteria.

## Two scores

* **Extra coverage** measures nearby Street View observations outside the reference footprint. Project every valid depth pixel from the four 1024 × 1024 cardinal faces into world space. Merge observations in 1 m cubes. Count each cube once if it has at least four valid hits in total and at least one hit within 20 m Euclidean range. Compute the fraction of these cubes whose centers lie more than 5 m outside the horizontal projection of the reference convex hull. The near limit is one nominal station spacing, to keep distant scenery from dominating. The 5 m allowance ignores small edge crossings. This is a conservative test for spill beyond the footprint. It misses absent geometry inside it. It includes vegetation visible in the captures.
* **Under-coverage** measures the fraction of solid reference area more than 10 m in 3D from the nearest depth-confirmed solid sample. Use the release’s 120,000 area-uniform samples per original mesh, retaining those within the crop for the crop denominator (2 mm plane allowance). A sample is confirmed when at least one station’s recorded depth at its projection agrees within the larger of 25 cm or 1% of axial depth. The search uses the confirmed samples on the original mesh for both references. The 10 m radius, half a station spacing, isolates broad gaps. It can bridge nearby walls. Roofs, hidden backs, range limits, occlusions, and geometry discrepancies can all contribute. Plant triangles are excluded from the target.
* Flag a direction when its share reaches 10%. Neither flag means **well matched in extent**. Both flags mean **mixed**. Each scene counts once. The scores have different denominators, so subtracting them could hide a missing façade. Neither score guarantees view quality, multi-view overlap, or detailed reconstruction accuracy.

The CSV’s `direct_pct` columns give the solid area of the depth mask divided by the corresponding reference area. The mask uses subdivisions up to 0.5 m at the classification boundary. The `two_views_pct` columns give the fraction of reference samples confirmed by two or more distinct stations. The `outside_cameras` columns count stations more than 5 m outside the corresponding footprint. Camera position is diagnostic only.

## How sensitive are the results?

At 5%, 10%, and 15% flag thresholds, 15, 42, and 72 current scenes respectively pass both extent checks on the crop. At 10%, 14 current scenes have at least one score within one percentage point of the cutoff. Using all nearby cubes with one hit produces the same category totals. Including all valid ranges for extra coverage increases the count with an over flag from 65 to 101. The `extra_30m`, `extra_all`, `gap5`, and `gap15` columns let you inspect those choices. Calibrate on separate train examples before using any cutoff to exclude data.

| Scene | Extra on crop | Gap on crop | Direct on crop | Outside cameras | Gap on original |
|---|---:|---:|---:|---:|---:|
| 20190127_165303 | 11.1% | 4.8% | 32.4% | 4/36 | 25.1% |
| 20190126_132037 | 99.8% | 0.0% | 38.2% | 3/3 | 89.1% |
| 20190126_124517 | 26.1% | 19.4% | 28.3% | 4/13 | 34.3% |
| 20190221_150216 | 4.2% | 14.4% | 38.8% | 0/55 | 38.7% |

In Alta Street (132037) the crop retains only 4.8% of original solid area. A zero broad-gap score applies to that tiny remainder. In Bay City (150216) all 55 stations use recorded panorama range. A 40 × 33 m window along the northwest wall centered at Inspector XYZ **[−1465, 56.5, 519.9] m** (+X east, +Y up, +Z south) has **0 of 290** samples directly confirmed, with 238 more than 10 m from support. Among the 23 stations on the front side of the fitted plane the shortest required cardinal-axis depth is 124.13 m. None reaches this patch under the 80 m limit. This says nothing about distant RGB visibility outside the depth limit. The window was selected manually using the supplied viewpoint and the sampled wall plane. The script checks the projected positions of three labeled camera markers.

## Provenance and reproduction

Inspector release `20261211-v1` has 4,483 distinct cameras across 5,712 scene memberships. The measurement uses captured depths only. It reads the release’s sky-filtered face cache, including recorded metric panorama range reprojected to the four faces for 1,071 stations across 34 scenes. Those reprojected pixels can repeat source values. For 49 older sequences the script decodes the archived hardware depth, projection and stencil directly. All sources use axial depth above 0.3 m and at most 80 m. The display cloud’s sampling and point cap play no role. Four older sequences with only MapAnything in their reconstruction menus still have archived camera depths and verified mesh masks.

The small output files here and on G14W have matching SHA-256 digests. All three mesh file identities per scene were checked against the live Inspector. The G14W working directory is `/mnt/YunhoStrgExt4/BuildRomeResults/GTAGeo_SceneCoverage_20261211`. It holds the per-scene cells and four example arrays. To recompute from scratch use a fresh sibling directory under BuildRomeResults, copy the scripts and hits.cpp there, then run from that directory in G14W WSL with the frozen expansion, original receipts, archives and scope available. The scripts resume by filename, so use a fresh directory for any change of inputs or method.

```sh
py=../GTAGeo_Expansion_20261211/venv/bin/python
g++ -O3 -std=c++17 -fPIC -shared hits.cpp -o hits.so
"$py" -B verify.py
nice -n 10 "$py" -B capture.py
nice -n 10 "$py" -B measure_scenes.py
"$py" -B facade.py scores/20190221_150216.npz > facade.json
"$py" -B summarize.py
```

With results.json on a machine that can reach the Inspector, run `python3 check_live.py`. To regenerate the CSV and threshold summary locally, run `python3 summarize.py`. The full-depth verification compares all four faces of one station from each input path against an independent NumPy implementation. The station sets, reference identities and sampled area fractions are checked during measurement.
