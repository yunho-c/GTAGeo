# GTA V Legacy landmass tiles

The December 17, 2026 build covers the base map in the repaired `0913ecc` profile. Every one of the **4,256 High PLYs** matched its archived SHA-256. All **48 additional locations** outside the original station grid matched independent direct extractions. The expanded store occupies **20.56 GB**. The original repaired atlas and the original station tiles remain available separately.

## Query any covered location

Run this in PowerShell from the GTAGeo checkout. It exports a 45 m High mesh at the first mountain probe, near the summit at (498, 5606, 799.887). The expected result is 77,956 triangles and a successful hash check. Queries use the saved reader and tiles offline.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$land = "$base\world-landmass-20261217-repaired"
$tool = "$land\reader\TileTool.dll"
$row = Import-Csv "$land\off-route.csv" | Where-Object area -eq "mountain" | Select-Object -First 1
$folder = Join-Path $env:TEMP ("gtageo-" + [guid]::NewGuid())
& $python -B -m experiments.world_tiles.query "$land\world" --tool $tool --output $folder --xyz $row.x_m $row.y_m $row.z_m
$file = Join-Path $folder ($row.scene + ".ply")
(Get-FileHash -Algorithm SHA256 $file).Hash -eq $row.direct_sha256
~~~

Substitute any world-space `--xyz X Y Z` in metres. Each PLY uses camera-relative coordinates. Repeat the option to share the cost of loading the placement index. All squares intersecting the query disc must be present. Add `--verify` for full file readback. Use `agreement.csv` for the original station centres and `off-route.csv` for the additional 48. The rich `--captures` path can replay source attributes and material maps. Python visibility policies depend on the checkout used for that path.

## Apply hourly visibility to a rich replay

The fast PLY path deliberately preserves the original station hashes. For the visibility rules in `296efe5`, replay the source groups and supply the time catalog. The following commands use two training capture records and a fresh destination. Only metadata is needed.

~~~powershell
$static = "$base\static-20261217"
$rich = Join-Path $env:TEMP ("gtageo-rich-" + [guid]::NewGuid())
$carwash = "$static\station-03118\daylight\capture.json"
$tunnel = "$static\station-03574\daylight\capture.json"
& $python -B -m experiments.world_tiles.query "$land\world" --tool $tool --output $rich --captures $carwash $tunnel
@'
import sys
from static_geometry import Reference
flags = "data/static-tools/coverage-check/clock/time-flags.json"
ref = Reference(sys.argv[1], time_flags=flags)
for capture in sys.argv[2:]:
    scene = ref.for_capture(capture).scene
    vertices, faces, group_ids = scene.mesh()
    print(scene.hour, scene.time_flags_source, len(faces))
'@ | & $python -B - $rich $carwash $tunnel
~~~

The two 11:00 captures produced 108,883 and 129,507 triangles. All 1,043 ordered group records matched the repaired streams. Positions, indices and group IDs matched after applying the same visibility policy to both sources at 11:00 and 03:00. The car wash shutter contributed ten faces at 03:00 and none at 11:00. Neither hour included the tunnel reflection proxy.

The local catalog contains 3,778 scheduled archetypes. See `static_geometry/TRAINING.md` for regeneration. Include the receipt, capture hour, surface policy, excluded proxy assets, time-flag source, catalog hash and export settings in downstream cache keys. The catalog can change visibility for stored groups. It cannot supply absent assets.

## What the grid covers

The 75 × 104 grid consists of 7,800 full-height 128 m squares, with X in [−4224, 5376) and Y in [−4736, 8576) metres. It includes the entire native height-map rectangle, every transformed bounding box with a known definition, and a one-square margin for camera queries. All 657 original tiles fall inside it. Empty squares in the ocean and outer margin are intentional.

| Coverage check | Result |
|---|---:|
| Tiles with at least one placement | 5,459 |
| Tiles intersecting a visible triangle at a 4 m sample | 5,324 |
| Tiles with a sample above Z = 0 | 3,490 |
| Above-zero tiles beyond the station footprint | 2,834 |
| Native 50 m height cells with nonzero maxima and sampled geometry | 22,002 / 22,002 |
| Those cells with a sample above Z = 0 | 21,518 |
| Additional cells with positive Z after triangle clipping | 116 |
| Remaining cells with only nonpositive geometry | 368 |

The surface diagnostic samples the highest eligible triangle on a 4 m grid. It includes roofs, vegetation carriers, bridges, underwater objects and occasional high-altitude props. The native height map is a coarse reference. Neither measurement is a bare-earth elevation model or a dry-land mask. Of the 484 cells without a positive sample, 454 border a zero-valued native cell. Clipping triangles to those 484 rectangles detected 116 additional positive intersections, including thin crane and bridge parts and one high-altitude object. The remaining 368 cell centres all lie in water rectangles from `common.rpf`, 349 at sea level and 19 at the inland water level of 30 m. Water rectangles can overlap shorelines.

## Fidelity and storage

The build scanned 4,319 placement maps. It stores 606,375 placements of 49,190 assets, 121,582,215 local triangles and 668,791,636 visible triangles counted across placements. The audit checked source counts per archetype, bounds and ordered membership in every square, buffer offsets, finite positions, indices, DDS references and mask sizes. The checksum pass reread all 62,124 payload files. All 25,475 assets from the station store matched in vertex and index bytes and normalized descriptors, ignoring pack offsets. All 32,238 original DDS and 6,374 original masks have matching digests in the expanded store.

Station validation regenerated every PLY from tiles and hashed both the new file and the archived original. This covered 4,021 train and 235 test locations, including 3,922 cross-tile queries and 494,762,259 triangles. The extra probes sampled 12 elevated mainland locations, 12 coastal locations, 12 separate offshore patches and 12 mainland locations at least 500 m from the surveyed grid in the distance raster. Their full query discs avoid the original tiles. Together they produced 1,569,359 triangles. These checks measure exact reproduction of the selected geometry. They used no evaluation images and make no claim about depth accuracy or training results.

| Logical bytes in the expanded store | Bytes |
|---|---:|
| Geometry | 7,751,789,842 |
| Index, metadata and checksum receipt | 471,061,797 |
| 43,619 DDS textures | 9,158,740,705 |
| 10,703 masks | 3,180,321,536 |
| **Total in `world`** | **20,561,913,880** |

The station-only tiles occupy 12.41 GB. Whole-map coverage adds 8.15 GB to the size of a single store. The 179.13 GB expanded station reference is larger because it materializes overlapping scenes. The full-map store uses 88.52% fewer logical bytes with PLYs generated on demand. Keeping all three copies consumes additional disk space. Totals use decimal GB and exclude the reader, diagnostic files and temporary query products. Extraction took 1,083 seconds, hashing and readback 403 seconds, and 45 batched station queries 464 seconds excluding comparison I/O.

## Profile limitations

The profile reads the original Legacy map archives with the repaired fragment and mask handling. It omits DLC regions, runtime objects and later visibility, shared-library, cloth and grass changes. The scan counted 681,549 HD or orphan-HD candidates. Of these, 75,144 lacked definitions in this profile. The diagnostic located definitions for 75,096 in `x64c.rpf`. Of the 606,405 known candidates, 27 placements have unsupported skinned non-fragment models and three lack a drawable key. The four skinned assets are `p_mp_showerdoor_s.ydr` (22), `v_club_vusnaketank.ydr` (2), `prop_bin_14b.ydr` (2) and `p_rail_controller_s.ydr` (1). Newer extraction profiles need separate versioned stores. A plain visible PLY retains cutout carrier triangles. Use alpha-aware tracing and the training exporter for visibility and occupancy supervision.

## Evidence in the output directory

| Files | Contents |
|---|---|
| `summary.json`, `complete.json` | Results, SHA-256 hashes of reports and a checksum of the summary |
| `world/receipt.json`, `integrity.json` | Pinned profile, reader and file hashes, readback record |
| `plan.json`, `grid.json`, `tile-coverage.csv` | Source inventory, grid seeds, membership counts, sample statistics and original footprint |
| `agreement.csv`, `station-check.json`, `batches/` | Station hashes, counts and resumable checkpoints |
| `off-route.csv`, `asset-check.json` | Independent extractions and comparison with station assets |
| `hourly-replay.json` | Separate two-station visibility diagnostic, including catalog hash and policy |
| `census/`, `audit/`, `height-exceptions.csv` | Source map diagnostics, little-endian float32 surface raster, water and clipped-peak checks |

## Repeat the build

Use Python 3.12, the static geometry environment with OpenCV and the x64 .NET 9 runtime. Keep the verified per-station reference, station tiles and their original DLLs. The commands below use the O16W pinned source tree and a **new** output directory. The checker can also be compiled with an x64 .NET 9 SDK by omitting `--csc` and `--dependencies`. Use the source bytes of `0913ecc:static_geometry/extractor/Extract.cs` and the `World.cs` matching the saved reader. The diagnostic checks `x64c.rpf` separately and never adds those assets to the build.

~~~powershell
$controllers = Join-Path $env:LOCALAPPDATA "GTAGeo"
$job = "$controllers\world-landmass-20261217-repaired"
$old = "$base\world-tiles-20261217-repaired"
$archive = "$base\meshes-20261217-repaired"
$deps = "$controllers\meshes-20261217-repaired\worker\data\static-tools"
$game = "C:\Program Files (x86)\Steam\steamapps\common\Grand Theft Auto V"
$dotnet = "C:\Program Files\dotnet\x64\dotnet.exe"
$csc = "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\MSBuild\Current\Bin\Roslyn\csc.exe"
$shaders = (Resolve-Path ".\data\static-tools\.venv\Lib\site-packages\szio\gta5\Shaders.xml").Path
$repeat = "$base\landmass-repeat"
$checker = "$job\checker-repeat\LandCheck.dll"
& $python -B -m experiments.world_tiles.build_reader "$job\checker-repeat" --checker --source "$job\source\Extract.cs" --csc $csc --dependencies $deps
$common = @("--archive", $archive, "--output", $repeat, "--game", $game, "--tool", $tool, "--controllers", $controllers)
& $python -B -u -m experiments.world_tiles.landmass @common
& $dotnet $checker census $game $shaders "$repeat\census"
& $dotnet $checker audit "$repeat\world" "$repeat\census" "$repeat\audit"
& $python -B -u -m experiments.world_tiles.landmass @common --compare --batch-size 96
$pinned = New-Item -ItemType Directory -Path "$job\checker-repeat\pinned"
Copy-Item "$job\validation\static_geometry", "$job\validation\scripts" -Destination $pinned.FullName -Recurse
$prior = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$($pinned.FullName);$((Get-Location).Path)"
    & $python -P -B -u -m experiments.world_tiles.land_coverage @common --station-tiles $old --checker $checker --reader "$deps\MeshDetail.dll"
} finally {
    $env:PYTHONPATH = $prior
}
& $python -B -u -m experiments.world_tiles.land_report --output $repeat --station-tiles $old --archive $archive
~~~

The direct probe comparison requires the pinned Python `static_geometry` modules at `0913ecc`. Put their parent directory first on `PYTHONPATH` when running this step. The tiled reader and diagnostic use different entry points. The reader hash in the file receipt must match for offline replay. A stopped station comparison can resume with the same command, plan and batch size. After an interrupted world build, preserve any incomplete `.building` directory before starting a new build.
