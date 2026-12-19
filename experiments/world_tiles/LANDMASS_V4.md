# Legacy landmass v4

The December 18, 2026 release is in `E:\GTAGeo-data\road-runs\20m\world-landmass-20261218-placement-v4`. It contains a self-contained tile store, a matching offline reader and 4,256 daytime High meshes. The [v3 release](LANDMASS_V3.md) and the two live station archives remain separate. Game-derived assets stay on the data drive.

## Using the release

Use `stations.csv` to look up each station's local High PLY, centre, split, counts and SHA-256. Add the centre to local vertices to recover world coordinates in metres. A face's group number refers to the corresponding rich replay at the same centre and radius. Repeated visits share the station geometry.

For a rich reference with original attributes, textures, placement metadata and other capture hours, run the offline reader from the repository root. Use a fresh output directory.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$v4 = "$base\world-landmass-20261218-placement-v4"
$captures = "$base\static-20261217"
$out = "data\v4-preview"
& $python -m experiments.world_tiles.query "$v4\world" --tool "$v4\reader\TileTool.dll" --output "$out\reference" --captures "$captures\station-00001\daylight"
& $python -m static_geometry.training "$out\reference" $captures "$out\targets" station-00001 --cell-m .1875 --stride 4 --placements "$v4\placements.json" --cross-view
~~~

The landmass and station PLYs use the corrected rotations at every location. Hourly visibility, tree alpha and lamp handling retain the v3 surface policy. Neighbor evidence depends on the actual training captures. `--cross-view` generates a filtered High PLY and aligned training targets for the requested views. Use the [training instructions](../../static_geometry/TRAINING.md#placement-and-view-corrections) for optional model masks and older references. Never propagate these camera-specific exclusions to the shared world or to evaluation scenes.

The release's `training-cameras.json` is a snapshot of eligible daylight training cameras and nearest neighbors. Of 3,979 screened cameras, 3,950 had two neighbors, 22 had one and seven had none. The training command recomputes this selection from the current capture inventory. The snapshot contains camera associations only. Precomputed evidence in `diagnostic` and `fresh-check` covers the 84 validation scenes. `fresh-direct` is a verified 24-scene reference and `targets` contains two end-to-end examples. Other view-specific targets are generated on demand.

## Coverage and checks

The upgrade changed 72,790 of 681,529 placement orientations. All 51,103 local High assets, 45,560 DDS textures, 10,883 masks, 54,016 grass batches and 23,364,174 packed procedural records were retained. The catalog covers all 64 procedural models. Rebuilding the spatial index gave 787,481 placement references in 7,800 tiles. The independent membership audit confirmed all transformed bounds, cell references and ordering.

The station export contains 537,873,090 triangles, counting overlaps. All 4,256 headers, file lengths and digests were checked. Of these files, 3,996 changed relative to v3 and 260 were byte-identical. At 24 additional training cameras the PLYs matched independent archive extraction byte for byte. The rich replay check covered 13,779 groups, 773 stream and mask files, and 5,930 textures. `world/receipt.json` has SHA-256 `9f2aef5ec8df875fbacfa0f41540be43bfeefe5485f7b5ce20a86955933aea56`.

The depth checks used zero-wind daylight training captures. They sampled every fourth row and column, excluded a three-pixel band at measured depth discontinuities and counted misses as failures. The table uses the same eligible rays before and after each change. An error exceeds 5 cm.

| Training sample | Off-edge rays | v3 errors | After rotation and cross-view filtering | Errors outside default masks | Errors outside optional model masks |
|---|---:|---:|---:|---:|---:|
| 60 diagnostic cameras | 16,773,209 | 31,603 | 24,382 | 8,598 | 8,286 |
| 24 additional cameras | 6,621,161 | 8,945 | 4,496 | 1,417 | 1,485 |

The first sample reserved all 60 targets from the witness pool. The second sampled evenly from screened stations with two witnesses, excluding the original targets and witnesses from both roles. At the 24 additional stations, rotation recovered 3,135 matches and lost 75. Cross-view filtering then recovered 1,389 more with zero losses. Nineteen cameras improved, four tied and station 02348 lost one match. Station 03697 accounted for 2,366 net recoveries. The optional model masks retained 5,511 more correct rays but exposed 68 more errors on this sample. Keep sphere masks as the default. These diagnostics do not estimate performance on the test split.

## Rebuilding from v3

Build `MeshDetail.dll` from the [extractor](../../static_geometry/extractor) and compile the matching tile tool with `python -m experiments.world_tiles.build_reader`. Use the existing Legacy installation, v3 receipt and v3 station audit. The command below creates a new directory, generates a placement catalog, updates transforms and tile membership, copies and verifies unchanged asset payloads, and exports and checks the station PLYs. The validation samples and training examples are separate from this base build.

~~~powershell
$previous = "$base\world-landmass-20261218-recovery-1c94e4b"
& $python -m experiments.world_tiles.upgrade $previous "$base\world-placement-repeat" $game "$reader\TileTool.dll" "$direct\MeshDetail.dll"
~~~
