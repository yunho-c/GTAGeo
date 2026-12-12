# GTAGeo mesh extension · prototype 01

**[Full 70-scene expansion](BATCH.md)** · [Scene measurements](batch-results/results.csv)

[Open the standalone comparison](compare.html) · [Download the four GLBs](meshes.zip) · [Verify file hashes](GLB-SHA256SUMS)

The four scenes come from the Inspector screenshots. The variant preserves the original captured-depth convex hull and adds local geometry from the wider map. All outputs are separate from the published Inspector, Explorer mesh and camera data. The browser needs WebGL 2 and JavaScript with gzip stream support. Only the links to the original Inspector need the G14W network.

Use **Screenshot pose** to compare at the rounded camera parameters shown in the screenshots. **1 / 2 / 3** switch between the existing crop, combined mesh and additions at the same pose. **Reset** fits the full extension. Drag to orbit, Shift-drag to pan or scroll to zoom. Toggle **Gaps** to see the exterior cells in orange, first on the old crop, then those still unresolved on the extension. The marker overlay shows through geometry. **Near** controls only the added Near tier. **Vegetation** affects both crops. Scores and downloads always use the complete geometry.

## Results

The first two percentage columns compare the share of recorded rays whose first mesh hit agrees with depth. Recovery counts use the [earlier coverage study](../scene-coverage/README.md) exterior cells. The classifications are those of the original crop.

| Scene | Within 20 m | All valid ranges | Exterior cells recovered | Triangles before → after |
|---|---:|---:|---:|---:|
| Alta Street · over only | 0.0 → 98.8% | 0.3 → 80.1% | 2,858 / 2,972 (96.2%) | 4,672 → 36,242 |
| Didion Drive and Gentry Lane · both | 41.1 → 76.0% | 40.6 → 72.6% | 4,182 / 5,655 (74.0%) | 319,743 → 563,628 |
| Bay City Avenue and Boulevard Del Perro · under only | 88.6 → 95.1% | 81.0 → 87.4% | 1,474 / 1,538 (95.8%) | 1,104,908 → 1,259,291 |
| Unnamed road · over only · test diagnostic | 76.3 → 85.3% | 73.1 → 81.6% | 2,403 / 4,672 (51.4%) | 620,088 → 837,610 |

| Scene | Valid rays, all ranges | Newly correct | Previously correct, now wrong | Newly too close | Added solid area with direct support¹ |
|---|---:|---:|---:|---:|---:|
| Alta Street | 8,549,223 | 6,821,907 | 303 | 253,734 | 40.1% |
| Didion Drive | 44,602,097 | 14,298,639 | 13,664 | 3,525,423 | 37.3% |
| Bay City Avenue | 156,605,751 | 9,958,986 | 27 | 587,065 | 83.3% |
| Unnamed road · test diagnostic | 87,584,640 | 7,398,965 | 385 | 473,864 | 34.3% |

¹ Estimated with 50,000 area-uniform samples per scene on the added solids only. A sample needs one projected depth match from a recorded station. The padding includes hidden sides and adjacent geometry. A correct ray on the road says little about the fraction of a nearby building that was seen.

**Review Didion Drive before scaling up.** Its Near tier accounts for 10,443 losses and 3,159,773 hits that became too close. It also yields 4,038,520 new matches. The tier attribution identifies the first added surface on those rays. Hiding it in the viewer is a visual diagnostic. Measuring a version without it would require recasting through the next surface. At Bay City the extension can supply missing road geometry, while the [northwest wall](../scene-coverage/facade.json) still has no camera in front and within range. These measurements use the same captures that define the crop. They do not establish accuracy on unseen views or revise the original under-coverage classification. The test scene is kept separate and excluded from any tuning or aggregate score.

## Construction and checks

1. Match the scene, station IDs, release hull, original file and world build against the frozen coverage study. The existing Explorer mesh was already clipped. Read the wider GTA map build `20261031023611` from G14W at `C:\Users\G14\GitHub\gta-v-map\gta-v-map-v5`. Check the source hashes, use the opaque visual triangles from HD and Near tiles and bake the plant instances with UVs and alpha cutouts.
2. Use the study's stride-one cardinal depth hits. Retain 1 m world cells with at least four valid observations and at least one within 30 m Euclidean range. Combine these into 2 m blocks and pad by one block in all directions. These are prototype settings. Subtract the old three-dimensional convex hull and clip source triangles to the remaining union of blocks. The block boundary can produce visible steps and open edges. No hole filling, new cameras, surface fitting or decimation is performed.
3. Build a separate 3D Tiles root with the unchanged original crop GLBs and the new pieces. Each added triangle has a separating plane of the old hull within 0.27 mm after float32 storage. The 1 mm test allowance covers rounding. This checks separation from the original hull. Intersections within the source map may remain. The GLB export groups solids and plants by origin, embeds dependencies and verifies every accessor byte, vertex index and triangle count. Coordinates are Inspector metres, +X east, +Y up and +Z south. The green highlight is a viewer overlay.
4. Cast all valid pixels from all four 1024 × 1024 recorded depth faces per station. Use the recorded poses and axial depth in (0.3, 80] m. Intersect the original and added geometry separately and take the nearer valid hit. Test plant cutouts at the hit UV with bilinear alpha and retry rejected hits. Count agreement within max(0.25 m, 1% of recorded axial depth). The near subset uses Euclidean range ≤20 m. Newly too close includes losses and rays previously missing or too far. Counts can overlap. The second pass with layer attribution reproduced all camera-face counts of the first pass.
5. For exterior cells use the study's original ≥4-hit cells with at least one observation within 20 m and centers more than 5 m outside the old horizontal hull. A strict majority of all recorded rays landing in a cell must agree for it to count as recovered. None passed that test before extension. This avoids counting unsupported space as recovered merely because the envelope grew.

The [receipts](receipts/) identify inputs, hashes, the addition per tile and output layers. The [audit directory](audit/) contains per-face counts, totals, area checks and camera coordinates. In each NPZ, `near` is in GTA east/north/up metres, `spill` selects exterior cells and `votes` contains the total, old matches and new matches per cell.

## Reproduce on G14W

The isolated WSL directory is `/mnt/YunhoStrgExt4/BuildRomeResults/GTAGeo_MeshExtension_20261211`. Its `variant/` holds the streamed object store and receipts. The four self-contained GLBs are in `portable/`. The build depends on the existing sibling directories `GTAGeo_SceneCoverage_20261211`, `GTAGeo_Expansion_20261211`, the archived captures and the map and alpha caches referenced by the frozen production code. The CPU run used g++ 13.3, NumPy 1.26.4, SciPy 1.15.3, OpenCV 4.11 and embreex 4.4.0.post1. Keep Python assertions enabled.

```sh
py=../GTAGeo_Expansion_20261211/venv/bin/python
g++ -std=c++17 -Wall -Wextra -O3 -fPIC -shared extension.cpp -o extension.so
"$py" -B clip.py
nice -n 10 "$py" -Bu build.py
nice -n 10 "$py" -Bu raycheck.py
nice -n 10 "$py" -Bu surfaces.py
"$py" -B pack.py
"$py" -B report.py
(cd portable && sha256sum -c ../GLB-SHA256SUMS)
```

To regenerate the local HTML and ZIP from the workspace layout, unpack the GLBs into a temporary directory under `portable/` and run `python3 -B report.py /path/to/temp` beside these scripts. It reads the local receipts, audit files and sibling coverage results. The Mac and G14W packages were independently assembled and have matching SHA-256 hashes.
