# Legacy landmass v2 with shared props and hourly visibility

The December 17, 2026 build uses the static extractor from `296efe5` on the same 7,800 full-height 128 m tiles as the repaired v1 landmass. The map extent is [−4224, 5376) × [−4736, 8576) m. The new store has its own reader, receipt and validation files. The v1 landmass, 657 station tiles and expanded repaired reference remain separate.

## Offline queries

Run the following from GTAGeo in PowerShell with the static geometry Python environment and x64 .NET 9 runtime. Offline queries use the v2 store and its bundled DLLs without accessing the game installation. This example queries the car wash at 03:00 and checks the PLY against a direct extraction.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$land = "$base\world-landmass-20261217-x64c-296efe5"
$tool = "$land\reader\TileTool.dll"
$row = Import-Csv "$land\rich-checks.csv" | Where-Object { $_.area -eq "station" -and $_.number -eq "3118" }
$out = Join-Path $env:TEMP ("gtageo-night-" + [guid]::NewGuid())
& $python -B -m experiments.world_tiles.query "$land\world" --tool $tool --output $out --hour 3 --xyz $row.x_m $row.y_m $row.z_m
(Get-FileHash "$out\$($row.scene).ply" -Algorithm SHA256).Hash -eq $row.night_direct_sha256
~~~

The fast exporter accepts integer hours from 0 through 23. The default preview is 11:00. Positions are in metres relative to the query centre, with unchanged world axes. Repeat `--xyz` to batch centres at one hour. Use a fresh output per hour because filenames identify the centre. The 45 m query disc must be inside the grid. Add `--verify` to rehash all payload files.

Use a rich replay to retain UVs, normals, materials, masks, time flags, cloth and procedural placement metadata. This example reads training camera metadata and builds a reference for two stations.

~~~powershell
$rich = Join-Path $env:TEMP ("gtageo-rich-" + [guid]::NewGuid())
$static = "$base\static-20261217"
$carwash = "$static\station-03118\daylight\capture.json"
$tunnel = "$static\station-03574\daylight\capture.json"
& $python -B -m experiments.world_tiles.query "$land\world" --tool $tool --output $rich --captures $carwash $tunnel
@'
from static_geometry import Reference
import sys
reference = Reference(sys.argv[1])
for capture in sys.argv[2:]:
    scene = reference.for_capture(capture).scene
    print(scene.hour, scene.time_flags_source, len(scene.mesh()[1]))
'@ | & $python -B - $rich $carwash $tunnel
~~~

Rich queries use the capture's requested hour and the embedded schedules. Use the current GTAGeo surface reader and training exporter for alpha-aware visibility and occupancy masks. A PLY alone retains cutout carrier triangles. It also lacks the metadata to switch hours after export. Keep derived products separate by world receipt, hour, surface policy, proxy list, schedule source and export settings.

## Changes from v1

| Measure | Repaired v1 | Shared-library v2 |
|---|---:|---:|
| Map files scanned | 4,319 | 4,319 |
| HD and orphan-HD candidates | 681,549 | 681,549 |
| Candidates without definitions | 75,144 | 48 |
| Stored placements | 606,375 | 681,377 |
| Distinct assets | 49,190 | 51,070 |
| Local triangles | 121,582,215 | 123,158,737 |
| Placed triangles under each preview policy | 668,791,636 | 709,265,644 |
| DDS textures | 43,619 | 45,523 |
| Alpha and height masks | 10,703 | 10,882 |
| Logical size of the queryable store | 20.56 GB | 21.38 GB |

The store uses 21,383,211,778 logical bytes, up 821,297,898 bytes (3.99%). It occupies 21,470,078,032 bytes on the archive volume. This includes packed geometry, metadata, tile indices, the receipt, textures, masks and 373,826,784 bytes of grass records. Reports and reader software are excluded. Primary vertex and index buffers and their layout and transform descriptors matched for all 49,190 original assets. This comparison excludes new cloth groups, visibility schedules and material bindings.

- The reader indexes `x64c.rpf` last as a fallback asset library. Its placement maps stay excluded. This recovers 75,002 placements across 1,880 added assets.
- There are 1,727 placements with cloth across 51 assets. Aliased environment cloth is stored once at rest. Rich rendering and tracing can use the two-sided cloth flag.
- The game census found 3,778 archetype schedules. The store includes 1,645 timed assets in 2,054 placements. PLY visibility follows the selected hour and excludes both reflection proxies. Rich streams retain group IDs and all schedules.
- All 54,016 procedural batches and 23,364,174 packed records matched the source scan in order and content. Rich replay selects records within the query sphere plus a 1 m uncertainty margin. They support uncertainty masks and add no solid triangles.
- Of 681,549 candidates, 48 still lack definitions. A further 121 are unsupported skinned non-fragment placements and three lack a drawable key. See `census/definition-audit.csv` and `census/unavailable.csv`. The scope is the base Legacy map and base interiors. DLC regions, runtime variants, simulated cloth motion and damaged alternatives are excluded.

## Validation

All 64,210 payload files passed SHA-256 readback. The independent structural check verified all 787,422 ordered tile references, placement bounds, asset counts, index ranges, finite positions, texture dependencies, mask sizes, schedules and packed grass data. The same 5,459 grid squares contain placements. All 22,002 native height-map cells with nonzero maxima have sampled geometry. In the 4 m top-surface survey, 21,518 of those cells have positive samples. Exact triangle clipping found an additional 116 positive intersections. The remaining 368 centres lie in mapped water rectangles. This measures geographic support. Terrain elevation and camera-depth accuracy require other checks.

The station check reads original game maps without consulting the tile index. `StationCheck.cs` compiles alongside the pinned extractor alone, scans each source map once against all centres and uses the extractor's own drawable selection, bind transforms and geometry writer. The Python mesh reader then applies the 11:00 surface policy and produces a reference hash for each PLY. The tile reader runs in separate batches and must match those hashes. The previous PLY hashes record differences between versions. No evaluation images enter these comparisons.

**All 4,256 High PLYs matched the direct v2 reference by SHA-256 and byte count.** This covers 4,021 training stations and 235 test stations, including 3,922 queries that crossed tile boundaries. The replays contained 538,197,113 triangles across 16,994,589,195 PLY bytes. Of the station queries, 3,600 selected at least one x64c placement, 745 selected cloth and 2,754 included a timed group. Selection happens before visibility filtering and triangle clipping.

### Station changes from v1

The 45 m station views gained a net 43,434,854 triangles (+8.78%). These totals count overlapping views repeatedly. The whole-world inventory above counts each placement once.

| Source of change at 11:00 | Station triangles |
|---|---:|
| Repaired v1 | 494,762,259 |
| Added x64c geometry | +43,166,646 |
| Added cloth | +909,801 |
| Hidden by hour schedule | −615,946 |
| Excluded reflection proxies | −25,647 |
| Verified v2 | 538,197,113 |

For this build, a separate pass counted triangles after the same radius test for each added group and each formerly visible group affected by the new filters. We counted excluded proxies before checking schedules to avoid counting a triangle twice. The totals reconcile at every station. See `triangle-changes.csv` and `triangle-changes.json`.

- 3,569 stations gained triangles and 478 had identical PLY hashes across versions.
- 201 stations had fewer triangles. In 157 cases the only exclusion was an hour schedule. In 27 it was a reflection proxy. Both applied in the remaining 17.
- Eight more PLYs changed with the same triangle count. Comparing their vertex and face streams confirmed identical coordinates and indices. Only group IDs changed as new groups entered the source order. Keep group references tied to the version that produced them.

### Rich replay and off-route checks

The full direct extractor matched all 64 rich replays at 16 training stations and 48 locations beyond the station grid. These include 12 checks each on mountains, coastal terrain, offshore patches and remote mainland locations. The comparison covered original buffers, normals, UVs, face order, masks, material bindings, texture digests, ordered groups, cloth, schedules and grass records. Diagnostic counters differ between the direct and tiled paths. All 128 PLYs matched at 03:00 and 11:00. Changing the hour affected 11 locations. In a separate check using capture metadata, the car wash at station 03118 had 111,089 triangles at 11:00 and 111,575 at 03:00. Station 03574 retained 129,939 triangles at both hours.

The new terrain samples changed some automatically selected probe locations. We also checked the 48 original v1 sites at 11:00, bringing the total to 53 distinct off-route locations. All 48 original sites matched direct v2 extraction. Nineteen differed from their v1 meshes. See `previous-sites.csv` for the three hashes per site. That comparison, the two capture checks in `hourly-check.json` and the reason breakdown in `census/unavailable.csv` are additional diagnostics for this build.

## Rebuild in a fresh directory

Use Python 3.12 with the static geometry dependencies, the matching extractor sources and an x64 .NET 9 SDK. For a runtime-only machine with Roslyn, supply `--csc` and `--dependencies` to the three `build_reader` commands and point `$direct` at an existing matching MeshDetail build. The archival station plan supplies camera centres. The earlier stores are used only for footprint and version comparisons. The optional `--controllers` argument points at the parent of the live O16W status directories.

~~~powershell
$game = "C:\Program Files (x86)\Steam\steamapps\common\Grand Theft Auto V"
$build = Join-Path $env:LOCALAPPDATA ("GTAGeo\validate-" + [guid]::NewGuid())
$archive = "$base\meshes-20261217-repaired"
$previous = "$base\world-landmass-20261217-repaired"
$originalTiles = "$base\world-tiles-20261217-repaired"
$repeat = "$base\world-landmass-v2-repeat"
$shaders = (Resolve-Path ".\data\static-tools\.venv\Lib\site-packages\szio\gta5\Shaders.xml").Path
dotnet build static_geometry\extractor\MeshDetail.csproj -c Release -o "$build\direct"
$direct = "$build\direct\MeshDetail.dll"
& $python -B -m experiments.world_tiles.build_reader "$build\reader"
& $python -B -m experiments.world_tiles.build_reader "$build\audit" --checker
& $python -B -m experiments.world_tiles.build_reader "$build\stations" --station-checker
$checker = "$build\audit\LandCheck.dll"
$common = @("--output", $repeat, "--archive", $archive, "--game", $game)
& $python -B -u -m experiments.world_tiles.landmass @common --tool "$build\reader\TileTool.dll" --direct $direct
dotnet $checker census $game $shaders "$repeat\census"
dotnet $checker audit "$repeat\world" "$repeat\census" "$repeat\audit"
& $python -B -u -m experiments.world_tiles.land_coverage --output $repeat --station-tiles $originalTiles --checker $checker
& $python -B -u -m experiments.world_tiles.validate_v2 direct @common --reader $direct --station-checker "$build\stations\StationCheck.dll"
& $python -B -u -m experiments.world_tiles.validate_v2 tiles @common --reader $direct
& $python -B -u -m experiments.world_tiles.validate_v2 rich @common --reader $direct
$report = @("--output", $repeat, "--archive", $archive, "--previous", $previous)
& $python -B -u -m experiments.world_tiles.report_v2 @report --primary
& $python -B -u -m experiments.world_tiles.report_v2 @report
~~~

An interrupted checksum pass can resume from the completed extraction. The direct, tiled and rich checks each reuse completed batches bound to their inputs. Inspect `summary.json` and `complete.json` after finalization. The latter records the summary hash. `agreement.csv` contains the original, new direct and new tiled station hashes. `rich-checks.csv` includes both hours, `off-route.csv` contains its off-route subset, and `primary-check.json` records the primary geometry comparison.
