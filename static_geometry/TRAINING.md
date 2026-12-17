# Street View training geometry

Use the intact High mesh for structural surfaces. Use the alpha-aware tracer for camera visibility. For occupancy, rasterize the solid and ignore meshes separately. The captured range remains the independent metric measurement. Keep normals, material maps and height textures for appearance and inspection. No height displacement enters these targets.

## Reflection and emissive surfaces

The [surface reader](mesh.py) excludes five specific drawables that obstruct measured surfaces in daylight. The rule matches exact asset names and preserves other emissive geometry. It applies to live raycasts, occupancy, and newly exported meshes. Raw triangle streams retain the original group IDs and all drawables.

For an existing intact archive, regenerate training targets in a new directory directly from the saved streams. No game extraction is needed. Previously written PLY, GLB, cached range maps and targets still reflect their original settings. New build profiles and `targets.json` record `excluded_proxy_assets`. Include that list along with the source receipt in downstream cache keys. Use a new reference directory for a fresh build with this filter.

## Screen RGB first

Run from the checkout with the [static geometry environment](README.md#setup). The paths below use the December 17 O16W layout. Choose new output directories for each build and audit.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$static = "$base\static-20261217"
$out = "data\training-review"
& $python -m scripts.static_rgb $static "$out\rgb" --decode-all
~~~

The scanner reads training entries in the station plan and skips absent records. It groups RGB hashes across distinct station IDs, including the first capture in each collision. With `--decode-all` it verifies every RGB file against its recorded checksum and checks every distinct decoded panorama for a repeated menu at the horizon. Without that option it only decodes duplicate clusters. The output `exclude-and-recapture.csv` identifies the station, condition, station ID and both media hashes. It leaves archived files and receipts alone.

The December 17 snapshot had 2,847 training pairs. Two RGB files accounted for 138 and 6 captures respectively. Both contained the quit prompt. Their 144 different depth files passed checksum verification. Exclude daylight stations **00664 through 00807** until replacements pass review. Other conditions at these stations need their own checks. The following and preceding daylight images had different hashes and passed the menu check.

The collector marks suspected menus and cross-station duplicates for review on new runs. On resume it reconstructs duplicate membership from receipts. Already running processes keep their loaded code. Use the separate scan for earlier batches. Recapturing to a separate location and checking both RGB and depth before publishing protects prior archive and mesh references.

## Rebuild the selected training references

The original archive lacks the omitted vertices, including some entire skinned drawables. Read the local Legacy files again. Keep a reader used by another job in its original location.

~~~powershell
$reader = "$out\reader"
dotnet build static_geometry\extractor\MeshDetail.csproj -c Release -o $reader
$stations = @("station-00864", "station-02208")
$inputs = $stations | ForEach-Object { Join-Path $static "$_\daylight" }
& $python -m static_geometry build --extractor "$reader\MeshDetail.dll" --output "$out\reference" @inputs
& $python -m static_geometry verify "$out\reference"
~~~

The reader takes the intact fragment drawable and omits damage variants and duplicate physics children. Rigid parts use the bone's absolute rest transform, including all parents, followed by entity scale, orientation and translation. Normals use the inverse transpose. A skinned part keeps its bind-space vertices after the skeleton's inverse-bind and absolute transforms cancel. Unusable fragment poses count as `unsupported_fragment_pose`. Non-fragment rigs keep the previous exclusion.

`scene.json` records `fragmentPose = intact-bind-v1`. Each recovered stream retains its raw attributes and bone palette. For `pose.kind = rigid`, multiply a homogeneous row vector by the row-major 4×4 `pose.matrix` before the entity transform. For `skin_bind` the pose transform is identity. `vertices.f32` already includes all transforms. Use the new scene's group IDs for lookups. Rebuild downstream caches keyed by the scene receipt, since a camera centre can retain its scene ID across builds.

## Export supervision

~~~powershell
& $python -m static_geometry.training "$out\reference" $static "$out\targets" station-02208 --cell-m .1875 --grid-origin 5.37634 -0.287601 -8.5338594
& $python -m static_geometry.training "$out\reference" $static "$out\targets" station-00864 --cell-m .1875 --grid-origin -11.580748 -4.4752 -8.49097733
~~~

Supply the desired cell width in metres. The sample origins place 12 m crops around a hydrant and a fence. Omit `--grid-origin` when supplying a custom voxelizer. The exporter checks the training plan, capture fingerprint, RGB duplication and menu screen, calibration, review flags and reference receipts. It rejects the original root-only archive. Outputs live under `station-XXXXX/condition`.

| Product | Intended use |
|---|---|
| `solid.ply` | Opaque surfaces and the portions of fence masks certified opaque at the requested subdivision scale. XYZ is local to the station in GTA axes. |
| `ignore.ply` | Exclude intersected cells from occupancy loss. This includes uncertain mask boundaries, canopy cards, grass and unsupported cutouts. |
| `grid.npz` | Optional 64³ boolean `occupied` and `ignore` arrays, indexed XYZ from the local lower corner. Ignore takes precedence. Unmarked cells still need visibility evidence before free-space supervision. |
| `visibility.npz` | Alpha-aware `range_m`, `group_id`, `valid_ray` and `capture_scale`, plus `eligible`, `depth_match`, `near_edge`, `masked_hit` and `geometry_confident`. |
| `targets.json` | Scene and input fingerprints, settings, overflow count and mask totals. |

Fence subdivision classifies the wrapped texel neighbourhood of each triangle using the 0.5 alpha cutoff. Clear pieces disappear. Mixed pieces subdivide until the resolution or triangle budget is reached. Remaining uncertainty belongs to the ignore mask. Fine strands below cell resolution can therefore be unknown. The visibility pass instead samples through holes. For the calibrated chain-link material it estimates texture mip level from the depth camera's focal length and projected triangle footprint. The regular reference raycaster retains its original defaults.

The default confidence mask requires a valid capture, a positive hit within 9.375 cm of the corrected range, an unmasked surface and no depth edge. The edge rule flags missing neighbours or a jump above 0.5 m in a 3×3 neighbourhood of the sampled grid. Use `--stride 1` for full-resolution masks. These masks use measured depth and belong on the supervision side. Keep an independent evaluation denominator that includes misses and disagreements.

## Pilot evidence

The comparison used zero-wind daylight **training** captures. It compares the original December 17 High reference with the repaired reader at identical camera centres and 45 m radius. Sampling every fourth row and column preserves the calibrated source pixel offset. No official test images, model training or pair-admission tests were used.

| Sample | Eligible rays | Original at 5 cm | Repaired at 5 cm | Original at 9.375 cm | Repaired at 9.375 cm |
|---|---:|---:|---:|---:|---:|
| 25 selected stations | 7,920,315 | 97.71% | 98.34% | 97.86% | 98.49% |
| 8 additional stations | 2,305,503 | 96.70% | 96.93% | 97.19% | 97.43% |

The repaired columns include the chain-link filter. The 25-station sample gained 45,352 net matches at 9.375 cm from the intact drawable alone. Camera-scale filtering added 4,661. With all mask carriers treated as opaque, 94,617 sampled rays stopped more than 0.5 m early where ordinary alpha-aware tracing on the repaired mesh matched within tolerance.

The selected station numbers were 1, 518, 863–865, 1175, 1766, 1773–1775, 1777–1779, 1806–1807, 1809, 2054, 2176–2179, 2207–2209 and 2803. For the separate check, sample every 300th station starting at 150 through 2550, excluding 750 in the corrupted interval. Rebuild each sample in a separate reference. Run the following diagnostic on each. The fixture check benefits from adjacent cameras.

~~~powershell
& $python -m experiments.mesh_detail.audit_fragments "$base\meshes-20261217" "$out\reference" $static "$out\results.csv" --stride 4 --shafts
~~~

The 25 stations contained 74 traffic-signal and 96 streetlight observations, including repeated placements across cameras. The number extending at least one metre increased from 0 to 74 and 7 to 95 respectively. One light lay at the search boundary. Separately, the shaft check used measured returns within 20 cm of each placement axis, between 1 and 4 m above its base. It kept cells supported by two or more stations and shafts with four or more distinct confirmed height bins. A world-aligned 18.75 cm grid covered 343 such cells on 19 distinct shafts. The same fixture's triangles intersected 0 of these cells before repair and 343 after repair. This is a small local diagnostic with its own crop and selection rules. It cannot establish C2 pair admission or model quality.

Across the eight additional stations, tree and grass shaders accounted for 19,095 of 23,272 premature hits at 9.375 cm. Of 59,349 total errors, 55,657 were within three full-resolution pixels of a depth change over 0.5 m, counting missing returns as zero. Preserve uncertainty in these areas. Recheck target generation, admission and latent caches in the training repository before the main campaign.
