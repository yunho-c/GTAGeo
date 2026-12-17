# Street View mesh atlas

The December collection uses the 4,256 verified ground camera centres from the original JPEG XL archive. The 144 source sequences contain 5,347 visits in 1,384 runs. The original 17,022 panorama records and the 17,024 planned zero-wind captures share geometry whenever their recorded centres match exactly. Two original captures at station 02651 were absent from the archived snapshot. Its daylight and rainy captures still locate its mesh.

The repaired collection lives at `E:/GTAGeo-data/road-runs/20m/meshes-20261217-repaired` on O16W. The sibling `meshes-20261217` contains the original geometry. Both use GTAGeo's [static geometry reference](README.md) format, with a 45 m search radius and High geometry. Each includes original vertex attributes, source indices, material assignments, cutout masks and shared DDS textures. Separate traced gates are available where supported. Range queries and textured GLB export work directly from the saved geometry.

The repaired reader uses intact fragment geometry, including rigid child transforms and bind-space skins. Check for `fragmentPose = intact-bind-v1` in each scene. Station paths are stable across versions because they are keyed by camera position. Invalidate downstream caches using the scene receipt hash. Face group IDs can change between versions.

For occupancy and visibility supervision use the [screened training exporter](TRAINING.md). An RGB problem does not invalidate a station's camera centre. The atlas keeps those meshes and marks static views whose RGB hashes are on the exclusion list for review.

## Repaired inventory

The December 17 checksum pass covered all 4,256 stations, 25,622 shared textures and 17,022 original capture associations. Independent checks matched all 5,347 visits, validated every High PLY header and length, and found identical station and sequence tables in both collections. The 33 overlapping pilot scenes matched all 1,186 pilot files by SHA-256.

| Across all 144 sequences | Original | Repaired |
|---|---:|---:|
| Visible High triangles | 421,067,365 | 494,762,259 |
| PLY size | 12.32 GiB | 14.56 GiB |
| All scene files and shared textures | 154.67 GiB | 166.83 GiB |
| Shared textures | 25,257 | 25,622 |

The repair added 73,694,894 triangles across 4,114 stations. The other 142 PLYs were byte-identical. Across the overlapping station surveys the reader recovered 243,233 rigid parts and 72,305 skinned parts. It reported zero unsupported fragment poses. These counts include repeat observations of the same asset. See `repair-summary.json`, `repair-comparison.csv` and `pilot-readback.csv` in the repaired directory.

The atlas uses the extractor and visibility rules at `0913ecc`. Later proxy exclusions and the additional shared-prop and cloth recovery are outside this version. Use `build-info.json` to identify the deployed reader. The [tiled comparison](../experiments/world_tiles/ATLAS.md) uses the same version.

## Original inventory

All 144 sequences have meshes, covering 4,021 training stations and 235 test stations. The December 17 readback verified 25,257 shared textures and all 4,256 meshes. The PLY files contain 421,067,365 triangles and occupy 12.32 GiB of the 154.67 GiB of scene and texture data. Neighbouring stations overlap, so this count includes repeated geometry.

All ten earlier gallery scenes matched the original geometry byte for byte.

## Finding a mesh

Start with `sequence-summary.csv`. Match its `sequence` column to `scene` in `sequences.csv` to get an ordered list of mesh paths. The coverage check compares every visit to the source catalogue, checks every High PLY header and file length, and records counts and checksums in `station-metrics.csv` and `coverage.json`.

| File | Use |
|---|---|
| `status.json` | Current progress, split counts, completed sequences and pending retries. |
| `stations.csv` | All planned station centres, splits and relative PLY paths. |
| `sequences.csv` | All planned visits in sequence order. Use scene, part, run and position_in_run together. Source frames can repeat. |
| `views.csv` | Published captures only. Match on kind, station_id and condition. The kind is atlas for the original and static for the zero-wind collection. |
| `index.json` | Authoritative scene, view and checksum index. It is published atomically after every batch. |
| `geometry-complete.json` | Written after verifying the original 4,256 centres, the 17,022 view associations and the files for every mesh. |
| `complete.json` | Written after the separate image recorder has also supplied all 17,024 verified new capture records and the mesh worker has verified the final reference. |

Review flags remain on the associated view. A changed camera centre gets its own geometry. Check the view's actual scene before using the baseline table for a new capture. The image collection runs on its own schedule, so the live view count can lag the station count.

PLY positions are local metres in GTA world axes, with Z up. Add the station's x_m, y_m and z_m to recover world coordinates. The original image archives stay unchanged. A solid PLY shows the carrier triangles of cutout materials. Use the textured export or reference raycasting for openings in foliage and fences.

From the GTAGeo checkout, use the static geometry environment to open an archived capture and export a GLB on demand. Choose a fresh destination outside the collection.

~~~python
from pathlib import Path
from static_geometry import Reference
from static_geometry.glb import export

base = Path("E:/GTAGeo-data/road-runs/20m")
ref = Reference(base / "meshes-20261217-repaired")
view = ref.for_capture(base / "jxl-d05-mm-v1/daylight/station-00001")
xyz, faces, groups = view.scene.mesh()
world = xyz.astype("float64") + view.scene.center
export(view.scene, Path("data/station-00001.glb"))
~~~

## Collection and recovery

The Windows collector uses a single writer, idle scheduling priority, a bounded .NET heap and small batches. It waits for the expected volume, memory and space and yields during active game restarts and battery pauses. It reads the new image recorder's published receipts and never changes its sessions, queues or output. The geometry pass can finish before new photography. The same worker then checks every five minutes for additional published captures.

The repaired controller directory is `%LOCALAPPDATA%/GTAGeo/meshes-20261217-repaired`. Its status and logs are available even when E is disconnected. The deployed worker is a pinned copy of the source, reader and path configuration in that directory. Before the first batch, place the RGB audit's `exclude-and-recapture.csv` there to mark matching RGB hashes for review. The training exporter independently screens the current captures. To stop the mesh worker at a batch boundary, create an empty `stop-after-batch` file in that directory. The image controller has a separate directory and control file.

To resume an interrupted job on O16W, ensure the stop file is absent, then run from this repository in PowerShell. The writer lock prevents concurrent collectors. The reader must match the existing index.

~~~powershell
$homeDir = Join-Path $env:LOCALAPPDATA 'GTAGeo/meshes-20261217-repaired'
$python = (Resolve-Path 'data/static-tools/.venv/Scripts/python.exe').Path
Push-Location (Join-Path $homeDir 'worker')
try { & $python -B -u -m scripts.run_mesh_atlas --batch-size 32 } finally { Pop-Location }
~~~

From the repository root, `python -m scripts.run_mesh_atlas --extractor PATH_TO_DLL` starts the source collector using the same interpreter and matching local installation. After `geometry-complete.json` appears, `python -m scripts.check_mesh_atlas` generates the coverage tables. Run `python -m unittest tests.test_mesh_atlas` for the synthetic collector checks.
