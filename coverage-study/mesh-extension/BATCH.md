# Street View mesh extensions

[Scene measurements](batch-results/results.csv) · [GLB hashes](batch-results/GLB-SHA256SUMS) · [Viewer and archive hashes](batch-results/SHA256SUMS) · [Four-scene comparison](compare.html)

The [coverage study](../scene-coverage/README.md) identified 65 current scenes with at least 10% of nearby occupied cells beyond the captured-depth crop. We kept the unrounded cutoff and built the same [additive variant](README.md#construction-and-checks) for all 52 **Over only** and 13 **Both** scenes. Five historical scenes meet the same criterion. We evaluated these and the seven held-out test scenes separately. Bay City Avenue from the prototype is **Under only** and stays in the four-scene comparison.

## Results

First-hit agreement improved for every scene at both ranges. Percentages weight individual rays or cells equally within each row.

| Group | Over only | Both | Within 20 m | All valid ranges | Exterior cells recovered |
|---|---:|---:|---:|---:|---:|
| Train | 45 | 13 | 58.4 → 93.9% | 55.4 → 88.3% | 383,126 / 477,342 (80.3%) |
| Test, diagnostic | 7 | 0 | 62.1 → 91.8% | 57.9 → 86.5% | 42,241 / 52,899 (79.9%) |
| Historical | 3 | 2 | 57.1 → 92.0% | 55.4 → 87.8% | 35,437 / 51,022 (69.5%) |

| Group, all ranges | Valid rays | Newly correct | Lost matches | Newly too close |
|---|---:|---:|---:|---:|
| Train | 4,658,489,048 | 1,531,696,058 | 447,742 | 63,419,591 (1.36%) |
| Test, diagnostic | 459,521,869 | 131,284,037 | 42,122 | 6,246,431 (1.36%) |
| Historical | 420,691,564 | 136,322,000 | 54,837 | 4,943,292 (1.18%) |

**Review the two Didion Drive sequences first.** Sort by highest too-close rate. Within 20 m, 9.0% of rays at `20190126_124517` and 7.5% at `20190125_204755` now hit geometry too early. This includes lost matches and rays that were previously missing or too distant. Hiding Near or vegetation in the viewer changes the rendering only. The layer columns in the CSV identify which new surface intercepted the ray. They cannot predict where it would land with that layer removed.

A recovered exterior cell has a strict majority of correct first hits across all ranges. It must be a 1 m cell with at least four hits, one within 20 m, and its center more than 5 m outside the previous horizontal hull. No such cell had a majority of matches before extension. The same cameras informed construction and scoring. Better agreement here does not establish generalization to new views. **Both** still flags the original crop's observation gaps. Adding map geometry cannot supply unseen camera angles.

## Inspect the outputs

The complete run is on G14W under `/mnt/YunhoStrgExt4/BuildRomeResults/GTAGeo_MeshExtension_All_20261211`. Open `collection/index.html` locally with the adjacent `scenes/` folder. The index loads one standalone WebGL 2 page at a time. Select a scene and use **1 / 2 / 3** for the original, combined and added geometry at the same viewpoint. **Gaps** shows exterior cells that still lack a majority of correct hits. The index links to the CSV and `collection/meshes.zip`. Each detail page also exports its full GLB in Inspector metres. Only the optional links to the existing Inspector need network access. For `20190125_151039` the Inspector link uses its available MapAnything layer. The measurements use archived recorded depths throughout.

The Git branch includes the generators, the prototype, per-scene results and checksums. The full 70-scene viewer and GLB archive are separate build artifacts. The G14W directory also holds `variant/` with the isolated 3D Tiles objects and receipts, `portable/` with the GLBs and `audit/` with per-face counts, cell votes and surface checks. Nothing is promoted to the Inspector. The original crops contain 26,948,808 triangles in total. The extended meshes contain 44,145,813.

## Verification

- The 2,031 scene and station pairs represent 1,886 distinct stations. Repeated stations are evaluated against each relevant crop. The four native 1024 × 1024 faces per pair yielded 5,538,702,481 valid pixels, matching the frozen study scene by scene.
- The native Embree path and the Python reference use the same decoder, mask, first-hit thresholds and score writer. Six scenes reached the initial 64-intersection limit on transparent foliage. We reran them with a 4,096 limit. Exhaustion fails the scene. The limit never converts a traversal into a miss.
- All three overlapping prototype scenes matched their GLB hashes, per-face score records, cell votes and surface checks. Each added triangle has a separating plane from the old hull within 0.27 mm of float32 rounding. We checked 50,000 area-uniform samples per scene on added solids and verified source sample hashes against the study.
- Both installations matched the checksums of the 70 standalone scene pages, index, CSV, GLB manifest and archive. All 70 scene pages loaded via local files in Chromium. The live Inspector still returned the three original mesh identities for every one of the 160 study scenes.

## Rebuild on G14W

Use a fresh directory alongside the [frozen study](../scene-coverage/README.md) and [prototype dependencies](README.md#reproduce-on-g14w). Copy the Python, C++, shell, JS and HTML sources here with `batch-results/`. Leave the prototype's `receipts/`, `audit/` and generated packages in their own directory. Keep assertions enabled. The native audit uses the Embree 4.4.0 headers and the shared library bundled with the Python 3.12 environment's embreex wheel.

```sh
set -e
py=../GTAGeo_Expansion_20261211/venv/bin/python
g++ -std=c++17 -Wall -Wextra -O3 -fPIC -shared extension.cpp -o extension.so
"$py" -B clip.py
bash native.sh
nice -n 10 "$py" -Bu batch.py build 3
nice -n 10 "$py" -Bu batch.py surface 2
nice -n 10 "$py" -Bu batch.py rays 6
"$py" -B collection.py . collection --zip
cmp batch-results/results.csv collection/results.csv
(cd portable && sha256sum -c ../batch-results/GLB-SHA256SUMS)
(cd collection && sha256sum -c ../batch-results/SHA256SUMS)
```

Each batch command takes a worker count followed by optional scene IDs. In a run with unchanged inputs and code, repeat a command to resume from successful per-scene markers under `progress/`. Use a fresh directory when changing inputs or construction settings. The generator checks the study digest, variant identities, station counts, score totals and GLB bytes. The packaged HTML and ZIP hashes also depend on the compression implementation. Compare the uncompressed GLB hashes and CSV independently.
