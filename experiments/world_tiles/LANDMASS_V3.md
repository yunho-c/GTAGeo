# Legacy landmass v3 with recovered props

The December 18, 2026 landmass uses commit `1c94e4b`, which includes the [placement recovery](RECOVERY.md) in `5408897`. The new data lives in `E:\GTAGeo-data\road-runs\20m\world-landmass-20261218-recovery-1c94e4b`. The [v2 landmass](LANDMASS_V2.md), [repaired v1](LANDMASS.md), regional study and original station references remain separate.

The release uses the existing `gtageo-world-tiles-v2` file format and the `hourly-lamps-tree-alpha-v3` surface policy. Keep each store with its own bundled reader. Key cached station products by the world receipt, policy, requested hour, proxy exclusions, time flags and export settings.

## Offline use

From GTAGeo in PowerShell, the following reads a 45 m mesh around a training station and verifies the output against the independent direct extraction.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$land = "$base\world-landmass-20261218-recovery-1c94e4b"
$row = Import-Csv "$land\agreement.csv" | Where-Object { $_.station -eq "station-01277" }
$out = Join-Path $env:TEMP ("gtageo-recovered-" + [guid]::NewGuid())
& $python -B -m experiments.world_tiles.query "$land\world" --tool "$land\reader\TileTool.dll" --hour 11 --output $out --xyz $row.x_m $row.y_m $row.z_m
(Get-FileHash "$out\$($row.scene).ply" -Algorithm SHA256).Hash -eq $row.direct_sha256
~~~

Use `--captures` with the same world and reader for [rich replay](LANDMASS_V2.md#offline-queries). The PLY contains visible High geometry and face group IDs. Normals, UVs, material maps, schedules and procedural placements are available through rich replay. Camera projection applies the [tree alpha filter](../../static_geometry/TRAINING.md#tree-alpha-filtering). The lamp rule hides only the `emissivenight_geomnightonly.sps` layer from 06:00 inclusive to 20:00 exclusive. The transition hours are estimates. Keep the [four flagged dispenser views](RECOVERY.md#daylight-depth-check) under review before occupancy training.

## Inventory and coverage

The 7,800 full-height tiles cover [−4224, 5376) × [−4736, 8576) m in 128 m squares. The 657 Street View tiles are a subset of this grid. The triangle coverage check found geometry in all 22,002 nonzero heightmap cells, including 21,518 with an above-zero sample at 4 m spacing. Exact clipping found above-zero triangles in another 116 cells. The remaining 368 contain geometry at or below zero.

| Inventory | v2 | v3 |
|---|---:|---:|
| Placements | 681,377 | 681,529 |
| Tile references | 787,422 | 787,578 |
| Unique assets | 51,070 | 51,103 |
| Local triangles | 123,158,737 | 123,231,294 |
| Placed triangles at 11:00 | 709,265,644 | 709,487,556 |
| DDS textures | 45,523 | 45,560 |
| Alpha and height masks | 10,882 | 10,883 |
| Logical bytes including receipt | 21,383,211,778 | 21,394,332,668 |

All 64,248 payload files passed SHA-256 readback. The world occupies 21,481,272,424 allocated bytes on O16W, including the receipt and excluding the reader and reports. The new version adds 11,120,890 logical bytes compared with v2.

Every original placement and its tile ordering matched v2 after removing the 152 known additions. The retained asset checks covered geometry buffers, source layouts, materials, transforms and texture bindings. All 56,405 existing image and mask files retained their hashes. All 54,016 grass batches and 23,364,174 packed records matched the archive scan.

The 152 additions include 121 standalone skinned props and 31 intact composite models. Their asset hashes matched the regional study. Four span two tiles each. Sixteen controllers link to existing map variants. Three offshore test objects and the replay editor interior remain in the inspection-only export. These categories account for all 681,549 source candidates.

## Verification

- All 4,256 High PLYs at 11:00 matched independent archive extraction in both SHA-256 and byte length. These include 4,021 training stations, 235 held-out stations and 3,922 views crossing tile boundaries. Only station coordinates and geometry were required. No evaluation imagery was used.
- The 64 full scene comparisons covered 16 training stations and 12 locations each in the mountains, on islands, on the coast and in remote inland areas. All source streams, 14,626 groups, material bindings, masks, texture digests and packed procedural batches matched the direct exports. All 128 day and night PLYs matched. Changing the hour changed 16 views.
- Station totals count overlapping views. Of the 4,256 stations, 86 gained triangles, 3,108 had fewer triangles because the night-only lamp layer was hidden at 11:00, and 1,062 were byte-identical to v2. The lamp filter affected 3,185 stations, including 77 with recovered props. Each station's measured change agreed with a separate count of the affected triangles inside the 45 m query radius. The comparison verifies consistent geometry export. It does not measure agreement with image depth or downstream reconstruction quality.

| Station geometry | Triangles |
|---|---:|
| v2 at 11:00 | 538,197,113 |
| Standalone skinned props | +148,476 |
| Intact composite models | +6,072 |
| Hidden night-only lamp faces | −474,745 |
| v3 at 11:00 | 537,876,916 |

`agreement.csv` compares the direct and tiled hashes and includes the original repaired station hashes. For the comparison with v2, use `station-deltas.csv`. It separates placement recovery from daylight visibility using the regional study's pre-filter meshes at the 138 candidate stations and the v2 hashes for the 4,118 stations outside all recovered bounds. The separate `triangle-changes.csv` diagnostic counts the two recovery methods and the night-only layer directly from groups. `recovered-placements.csv` records each new index and tile count.

The queryable files are in `world`, and the pinned binaries are in `reader`. `complete.json` contains the SHA-256 of `summary.json`, which lists the hashes for the world receipt and associated reports. The example at `example/station-01277-v3.ply` contains 309,072 triangles, a net gain of 8,744 over v2.

## Repeating the checks

Follow the [landmass build sequence](LANDMASS_V2.md#rebuild-in-a-fresh-directory) in a fresh directory using this checkout. The extractor and visibility code match `1c94e4b`. Keep `$previous` pointed at the repaired v1 landmass for the primary geometry check. For an exact comparison with the regional study, use the bundled `$land\reader\MeshDetail.dll` as `$direct`. The new inventory check requires the original v2 landmass and recovery pilot. Run it after the structural audit and run the station comparison after the tiled checks. Run both before the final `report_v2` command so that the resulting tables are included in the report hashes.

~~~powershell
$v2 = "$base\world-landmass-20261217-x64c-296efe5"
$pilot = "$base\world-recovery-20261218-172"
$comparison = @("--output", $repeat, "--previous", $v2, "--pilot", $pilot)
& $python -B -m experiments.world_tiles.recovery_audit inventory @comparison
& $python -B -m experiments.world_tiles.recovery_audit stations @comparison
~~~

The bundled direct reader is tied to the game archive inventory in `plan.json`. The offline tile reader only needs the store and its matching runtime libraries. The allocation measurement, face-count breakdown and example PLY are additional diagnostics of this release.
