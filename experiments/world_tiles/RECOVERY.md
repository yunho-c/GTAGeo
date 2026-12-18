# Recovery of the 172 remaining Legacy records

The source is the [original v2 landmass](LANDMASS_V2.md) built with extractor `296efe5`. We followed the 31 missing archetype hashes and 22 non-rendering types back to the authored files. The counts below are placements. Multiple placements can use the same drawable.

| Original status | Records | Finding | Result |
|---|---:|---|---|
| Unsupported drawable | 121 | 19 standalone skinned props | Read their authored bind positions |
| Missing definition | 31 | 14 composite types with an explicit `StartModel` | Resolve the intact model under the original placement hash |
| Missing definition | 16 | Controllers with `StartImapFile` and `EndImapFile` | Record their map links without placing either map a second time |
| Unsupported drawable | 3 | Keyless `bh1_emissive_test` drawables above the ocean | Separate inspection export |
| Missing definition | 1 | Replay editor casting interior at (0, 0, 500) m | Separate inspection export with 100 children |

## Default extraction

The two in-world repairs add **152 placements across 33 assets**. The isolated High streams have 424,331 triangles. The 11:00 PLY has 409,327 triangles after the usual bucket, mask and time filters. The source preserves 121 skinned props (307,783 triangles) and 31 intact composite placements (116,548 triangles).

A standalone skin must have a skeleton, valid inverse-bind products, a fully skinned High LOD, valid bone palettes, and four packed weights summing to 255 at each vertex. The existing `skin_bind` convention keeps vertices in authored bind coordinates. Mixed rigid and animated standalone models stay outside this change. The 19 assets had 30,000 distinct source vertex records. Across the inspection streams an independent double-precision reconstruction matched exported world coordinates to within 0.46 mm on every axis.

Composite aliases copy the intact model's bounds, drawable and texture dependencies. The map reference keeps its authored hash. Animation clips and damaged models are excluded from alias resolution. A new reader binary changes the extraction profile. Rebuild in a fresh directory and key downstream caches by the new receipt and visibility policy. Face group indices can change.

The 16 map controllers point to 715 High start-map placements. V2 already stores 714. The remaining newspaper dispenser in `gasstation_ipl_group1.ymap` is among the 121 recovered props. The previous atlas also indexes 327 placements from end maps. This work leaves map selection unchanged. The base and swap maps for `v_tunnel_hole` place almost identical geometry 0.004 mm apart. A game-state-aware consumer should select the appropriate map variant before using mutually exclusive geometry as occupancy supervision.

The resulting full **source census** counts 681,532 records with ordinary or resolved model definitions, 16 map controllers and one editor-only interior out of 681,549 candidates. The 681,532 include the three test objects with absent drawable keys. The separate replay editor export looks up the exact MLO hash in the single `dlc_replayeditor_casting.rpf` library from `patchday3ng`. The offshore export requires matching names, archive paths and sub-millimetre agreement of drawable and archetype bounds. Neither exception changes the production archive list.

## Regional validation on December 18, 2026

The local output is `E:\GTAGeo-data\road-runs\20m\world-recovery-20261218-172`. This is a regional store covering all recovered placements, with the original 7,800-tile landmass preserved. Its 172 grid cells are the union of the discs around the validation centres. The count happens to equal the number of investigated records.

- All 28,148 payload files passed SHA-256 readback. The queryable store uses 8,052,109,305 logical bytes including textures and masks.
- All 88,993 eligible v2 placements and their order were preserved. Seven more old entries have object boxes touching the grid while their source map boxes miss every selected cell and query. The normal map selection gate excludes them. All 13,810 existing asset descriptors and geometry buffers and 27,933 common textures and masks matched. The new region contains 89,145 placements and 13,843 assets.
- We bounded each recovered object by the furthest scaled corner of its local bounding box. We screened all 4,256 station centres at 45 m plus this radius and a 10 cm margin. Of those, 4,118 were outside all bounds. We rebuilt the remaining 138 stations and 152 object locations with the direct game reader and the regional tile reader. All 290 High PLY hashes and byte lengths matched at 11:00 under v2's `hourly-visibility-tunnel-v2` policy.
- Relative to the published v2 PLYs, 86 stations gained a total of 154,548 triangles and 52 were byte-identical. No compared station lost triangles. The totals count overlapping views. No evaluation imagery entered the comparison.
- All 34 full scene comparisons matched across 55,714 groups covering all 33 recovered asset types. We checked original vertex and index streams, normals, UVs, materials, masks, grass batches and the contents of 9,619 distinct DDS files against fresh direct extractions. See `rich-checks.csv`.

### Daylight depth check

The 86 changed stations include 73 training and 13 evaluation locations. Only the 73 training captures were used for range measurements. The check used the v2 alpha-aware raycaster, four-sample camera calibration and every fourth pixel on each axis. Removing the recovered groups and restoring the old group numbering reproduced the original v2 PLY hash for each of those 73 stations.

Of 21,403,938 valid range samples within 45 m, 9,565 rays intersected recovered geometry. We compared depth with and without the new groups on these rays. Recovered surfaces supplied 4,579 first hits across 40 stations. Only 12 of the 152 placements contributed a measured first hit. This limits the evidence about interiors and mission-specific variants.

| Tolerance | Newly matched | Previously matched, now missed | Net change |
|---|---:|---:|---:|
| 5 cm | 3,528 | 49 | +3,479 |
| 9.375 cm | 3,848 | 48 | +3,800 |

At 9.375 cm the two bins gained 2,801 matches with no losses. The two hanging cranes gained 911 and lost 22. The juice dispensers gained 15 and lost 26. See `daylight.csv`, `visibility-by-asset.csv` and `visibility-by-placement.csv`. A zero in the first-hit column indicates no sampled observation.

A separate full-resolution pass checked the seven training views with sampled juice dispenser hits. The three shop interiors all specify a 20 m `lodDist` for entity 27. Distances below are from the station centre to the authored object origin. These samples overlap the stride-four check above.

| Station distance | Views | First hits within 9.375 cm | Gains | Losses |
|---|---:|---:|---:|---:|
| 18.1–20.3 m | 3 | 217 / 223 | 215 | 0 |
| 25.3–35.4 m | 4 | 8 / 423 | 0 | 415 |

In the four farther views, the dispenser blocks the measured surface a median of 40–42 cm early. The same placement in `sc1_03_interior_v_shop_247_milo_.ymap` matches at two nearby stations and fails farther away. This is consistent with distance-based visibility. Seven views are insufficient to establish a general cutoff. The regional file `dispenser-visibility.csv` flags the dispenser at stations 02389, 02415, 02420 and 03030 for review before occupancy supervision. It leaves the High meshes intact.

## Inspect the results

The output directory includes `agreement.csv`, `retention-check.json`, `map-dependencies.json` and `inspection/placements.csv`. The `inspection/scenes` subfolders `intact`, `offshore` and `casting` each contain their own `scene.json` and raw streams. `high.ply` is the visible daytime preview. `source-high.ply` includes all High groups, including glass and decals. The intact inspection file contains the recovered objects alone with world origin (0, 0, 0). Use the regional reader to see them with their surroundings.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$region = "$base\world-recovery-20261218-172"
$out = Join-Path $env:TEMP ("recovery-" + [guid]::NewGuid())
& $python -B -m experiments.world_tiles.query "$region\world" --tool "$region\reader\TileTool.dll" --hour 11 --output $out --xyz -3239.47534 992.868225 13.8911238
~~~

The paired `example/station-01277-*.ply` files show the same camera before and after recovery. Both use camera-relative world axes. The regional `grid.json` contains all verified query centres.

The local `reader` directory includes the measured `TileTool.dll` for offline queries, `MeshDetail.dll` for fresh direct extractions and `Recovery.dll` for the inspection procedure below. The installed production DLL and old atlas remain unchanged.

## Repeat the inspection

Use the same game installation, matching CodeWalker dependencies and static geometry Python environment. The isolated inspection requires the original v2 membership reports and the installed casting library. Use a fresh destination. For machines with only the .NET runtime, add the Roslyn arguments described in [the reader guide](README.md).

~~~powershell
$game = "C:\Program Files (x86)\Steam\steamapps\common\Grand Theft Auto V"
$v2 = "$base\world-landmass-20261217-x64c-296efe5"
$build = Join-Path $env:LOCALAPPDATA ("GTAGeo\recovery-" + [guid]::NewGuid())
$shaders = (Resolve-Path ".\data\static-tools\.venv\Lib\site-packages\szio\gta5\Shaders.xml").Path
& $python -B -m experiments.world_tiles.build_reader "$build\tool" --recovery
dotnet "$build\tool\Recovery.dll" $game $shaders $v2 "$build\inspection"
& $python -B -m experiments.world_tiles.recovery "$build\inspection"
$env:GTAGEO_RECOVERY_ROOT = "$build\inspection"
& $python -B -m unittest experiments.world_tiles.test_recovery
~~~

These commands reproduce the placement audit and isolated meshes. A production build uses the normal direct or tile reader, which omits the offshore test assets and the casting set.
