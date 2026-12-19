# Street View training geometry

Use the intact High mesh for structural surfaces. Use the alpha-aware tracer for camera visibility. For occupancy, rasterize the solid and ignore meshes separately. The captured range remains the independent metric measurement. Keep normals, material maps and height textures for appearance and inspection. No height displacement enters these targets.

## Placement and view corrections

Current rich extractions and the [v4 landmass](../experiments/world_tiles/LANDMASS_V4.md) apply `gtageo-placement-v1` before selecting geometry. This empirical rule affects slightly tilted exterior placements with the YMAP `ALLOW_FULL_ROTATION` bit clear, tilt of at least 0.02° and both horizontal quaternion components at most 0.05 in absolute value. The corrected rotation is about world Z, with angle `sign(z) * 2 * acos(clamp(w, -1, 1))`. Interior instances keep their original rotations. The vertex transform, normals, tangent frame and placement metadata use the same pose.

For an older intact High survey, use `Reference(root, placements=catalog)` or pass `--placements` to training. The reader rotates existing groups around their pivots in memory. It checks the original pose before applying the change and skips scenes already carrying this policy. This path cannot add an object outside the earlier extraction bounds. Use a v4 tile replay to refresh those bounds. Existing saved PLYs, GLBs and projections retain their original settings. Generate a catalog from the matching Legacy installation if the packaged one is unavailable.

~~~powershell
& $dotnet "$reader\MeshDetail.dll" $game $shaders --placement-catalog "$out\placements.json"
~~~

The following example uses a verified v4 rich reference and the zero-wind collection. Use a new destination each time. The static training command also accepts `--time-flags` for older surveys.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$v4 = "$base\world-landmass-20261218-placement-v4"
& $python -m static_geometry.training "$v4\fresh-direct" "$base\static-20261217" "data\placement-review" station-00001 --cell-m .1875 --stride 4 --placements "$v4\placements.json" --cross-view
~~~

`--cross-view` selects up to two calibrated, screened zero-wind training cameras in the same condition and hour. The camera centres must be at least 2 m from the target and 3 m from one another. For 45 m surveys the maximum separation from the target is 43 m. The evidence uses the supporting cameras' measured ranges inside the shared coverage, with a three-pixel exclusion around measured edges. The target depth never votes. Unavailable witnesses leave the geometry unchanged.

A witness first checks whether at least half the rays hitting an exterior placement end over 10 cm early and at most 20% match within 5 cm. It traces those rays again with the candidate placements removed together. A positive vote requires at least five recovered matches, recovery of at least 80% of all hits and zero lost matches. A second camera can veto the exclusion with three matches covering at least 60% of its hits. The view's `visible-high.ply`, depth, solid and ignore meshes share the resulting exclusions. The world, original group IDs and other views remain intact. Include the witness capture hashes, exclusion list, placement policy and catalog digest from `targets.json` in cache keys. Keep evaluation cameras out of this process.

Add `--model-masks` with `--placements` to test terrain-aligned cylinders spanning the decoded model height and 70% of the model radius, scaled per instance. These affect uncertainty only. They never add solid plant surfaces. For custom grids use `scene.surface.instances.grid` with the catalog and `model_masks=True`, since the anchor coordinates alone omit the scale and orientation. The default remains the sphere. The new cylinders exposed more errors on the fresh validation sample despite retaining more correct samples.

## Hourly visibility and reflections

The [surface reader](mesh.py) always excludes the reflection proxies `dt1_02_rfl_proxy.ydr` and `sm_20_tun1_reflect.ydr`. The latter otherwise blocks rays into the tunnel. Other drawables follow their archetype schedules. For example, `hw1_08_emissive_e.ydr` is active from 20:00 up to 06:00. The car wash shutters are active from 02:00 up to 08:00.

Within an active drawable, the reader hides only the lamp layer with shader `emissivenight_geomnightonly.sps` from 06:00 up to 20:00. This leaves fixtures, poles and ordinary `emissivenight.sps` groups on their usual schedules. The transition hours are estimates based on the most frequent night schedule in the Legacy catalog. The captures establish the state at four times, without pinpointing either transition.

New extractions retain the High geometry, group IDs and source attributes at every hour. A group's `timeFlags` is null for ordinary archetypes. For timed archetypes, bit 0 represents midnight and bit 23 represents 23:00. Higher bits have no effect on visibility. Mesh selection, ray casts, solid and ignore surfaces all use the capture hour. The shared PLY and GLB previews use 11:00. No camera-dependent LOD switch enters supervision.

For an **older intact High reference**, generate a catalog once from the same Legacy installation with the newly compiled reader. Use a new destination filename. The following example assumes the paths from the setup and rebuild steps below, with `$game` set to the Legacy installation directory and `$existing` set to the earlier reference.

~~~powershell
dotnet "$reader\MeshDetail.dll" "$game" --time-flags "$out\time-flags.json"
& $python -m static_geometry.training $existing $static "$out\updated-targets" station-02208 --cell-m .1875 --time-flags "$out\time-flags.json"
~~~

In Python, use `Reference(root, time_flags=path)`. The catalog fills missing schedules by archetype hash in memory. Embedded metadata takes priority. Without either source, the reader knows only the five previously excluded emissive drawables and the car wash shutters by name. This fallback is incomplete. Use a catalog or fresh extraction for training.

Previously saved PLY, GLB, range maps and targets keep their original settings. Rebuild cached projections to use the new rules. Regenerate targets in a separate directory. Include the source receipt, export settings, `hour`, `time_flags_source`, `time_flags_sha256`, `surface_policy` and `excluded_proxy_assets` from `targets.json` in downstream cache keys.

## Tree alpha filtering

Under `hourly-lamps-tree-alpha-v3`, `project()` filters the alpha masks of two-sided `trees_*` materials using the estimated footprint of a native camera pixel. It uses projected triangle area, UV density, range and camera intrinsics to interpolate between averaged mip levels. The cutoff stays at 0.25. Changing the sampling stride leaves the footprint unchanged. Other cutouts retain their existing 0.5 threshold and the training wire-fence filter remains separate.

Tree cards remain in the High streams and the occupancy ignore mesh. Hits on masked surfaces and rays passing through foliage retain their uncertainty indicators. For directions without camera intrinsics, `Scene.raycast()` uses point samples. To supply a known angular footprint directly, pass `tree_footprint` to `scene.surface.reference_hits()`. For Street View this value is `static_geometry.cameras.atlas_pixel(camera)`.

Both changes work on existing rich references. Rerun the training exporter above into a fresh output path. Older pinned tile readers still produce their original fast PLYs. Use rich replay with the current Python reader for the new rules on those stores.

## Shared props and cloth

Rebuild from the game archives into a fresh reference directory for these additions. The reader indexes `x64c.rpf` after the existing archives to resolve shared prop definitions, models and textures. Placement maps still come from `x64f.rpf` through `x64u.rpf`. The build inventory includes `x64c.rpf`. The recorded `x64c_placement` count includes objects whose bounds enter the search sphere even if their origins lie outside it.

The reader also follows the intact fragment's cloth references, including the environment cloth list. An aliased drawable contributes only once. A group tagged `cloth: true` represents a separate cloth surface at rest. Reference rays and GLB materials see both sides. The indexed mesh and occupancy input retain one set of triangles. The ordinary frame can share the same shader while keeping its original culling rules. Cloth simulation and damage states are outside this static reference.

Resort fabric in `ch1_07_banner_<digits>_s.yft` also needs both sides. This exception only applies to `cloth_normal_spec.sps` on these assets. Their main drawable contains the fabric. Banner poles keep their ordinary winding.

## Grass visibility and procedural placements

Reference rays that hit `grass_fur.sps` or `grass_fur_mask.sps` make a second query through the overlay. Prefer an opaque hit in range only if it lies at most 50 cm farther along the ray and at most 5 cm away vertically. Otherwise retain the first hit. This rule uses geometry alone. The original grass triangles stay in the High mesh and the occupancy ignore mesh. For a ray through the overlay, `group_id` identifies the backing surface and `through_mask` preserves the uncertainty.

Recompile the extractor and rebuild into a **fresh reference** to collect `GrassInstanceBatches`. Some YMAPs have these batches without any ordinary entities. The rich reader stores nearby placements in `scene.json` under `grassBatches`, including a 1 m margin around the survey sphere. Each batch carries its map and archetype, bounds, scale and LOD settings, and base64-encoded 16-byte records. [grass.py](grass.py) decodes their positions relative to the camera. The records include small stones and weeds as well as grasses. Their runtime orientation, alpha coverage and density are uncertain. They supply uncertainty masks only and never contribute solid triangles or depth hits.

The default uncertainty region is a sphere of radius 0.5 m centred 0.25 m above each placement. This is a heuristic for low vegetation. `near_instance` tests the **predicted hit point**. For grids, expand the radius by half the cell diagonal and test cell centres. Apply this additional ignore mask only to cells without confirmed solid occupancy. Custom voxelizers should use `grass_positions.npy` alongside `ignore.ply` and the radius and offset in `targets.json`. A null `grass_instances` means the source reader did not survey placements. A zero means the survey found none in range.

## Zero-wind coverage checks

### Shared props and standalone cloth

This comparison used 36 daylight training cameras, every fourth row and column, calibrated 4× MSAA rays and a 45 m range limit. Both sides used the same proxy exclusions and fence filtering. The baseline used the intact fragment atlas before shared props and cloth. Misses count as failures.

| Sample | Cameras | Before at 9.375 cm | After at 9.375 cm |
|---|---:|---:|---:|
| Known omissions | 9 | 98.42% | 99.01% |
| Other diagnostic scenes | 15 | 95.44% | 95.72% |
| Separate systematic sample | 12 | 98.23% | 98.35% |
| All eligible rays | 36 | 97.13% | 97.44% |

Of 10,911,425 eligible rays, 35,045 gained a match and 1,358 lost one at 9.375 cm. At 5 cm, pooled agreement rose from 96.81% to 97.12%. The per-scene unknown archetype counts summed to 809 before and zero after. These samples do not establish map-wide coverage or test-set performance.

The nine diagnostic stations were 32, 216, 288, 1650, 1773–1775, 1809 and 2803. The other scenes were 64, 72, 80, 150, 450, 864, 1050, 1350, 1950, 2054, 2208, 2250, 2336, 2464 and 2550. The separate sample used every 200th station from 101 through 2501, omitting 701 in the excluded RGB batch.

### Follow-up visibility check

The baseline was `ce74312` with shared props, standalone cloth and five proxy exclusions. The comparison used the same zero-wind daylight training rays and fence filtering. The new rules were fixed before evaluating the 24 additional stations. Their IDs were 76, 228, 380, 532, 808, 842, 989, 1141, 1293, 1445, 1597, 1749, 1902, 2053, 2205, 2357, 2509, 2661, 2814, 2968, 3118, 3270, 3422 and 3574.

An off-edge sample lies more than three full-resolution pixels from a measured jump over 0.5 m or a missing return, with longitude wrapped. All scores include misses. No uncertainty mask changes the scoring denominator.

| Cameras | Off-edge rays | Failures at 5 cm before → after | Failures at 9.375 cm before → after |
|---|---:|---:|---:|
| Original 36 | 9,801,514 | 48,120 → 24,009 | 25,138 → 17,692 |
| Additional 24 | 6,971,695 | 28,928 → 26,681 | 14,715 → 14,595 |

Across all 60 scenes, off-edge agreement at 5 cm rose from 99.541% to 99.698%. Grass recovered 25,475 matches and lost 275. Windows recovered 628 and banners recovered 530, both with zero off-edge losses. At 9.375 cm the grass rule lost 339 matches, concentrated at stations 288, 450 and 501. Including edges, 5 cm agreement rose from 97.497% to 97.723% over 18,423,749 rays. The added sample tested the grass correction. Only the original sample exercised the window and banner exceptions.

The 60 surveys recorded 58,505 procedural placements across 27 cameras, including repeated observations. Among off-edge baseline rays with a late or absent hit and no raw triangle within 9.375 cm in 3D, 1,674 of 4,846 measured endpoints fell inside the uncertainty regions. The comparison group had 24,538 of 3,068,397 matched grass or terrain endpoints inside. This association supports the mask. It does not establish the shape of individual plants. Other residual patches include a utility pole at 808, an industrial yard at 1902 and a doorway at 2053. These are training diagnostics, with no estimate of map-wide or test performance.

### Hourly visibility and tunnel check

The same 60 daylight training scenes were scored against `a760821` with unchanged High streams, fence filtering and ray eligibility. These stations helped identify the errors, so the results are diagnostic. The 5 cm off-edge comparison recovered 15,903 matches and lost three. The tunnel at station 3574 accounted for 13,470 recoveries and one loss.

| Sample | Rays | Failures at 5 cm before → after | Failures at 9.375 cm before → after |
|---|---:|---:|---:|
| Off-edge | 16,773,209 | 50,690 → 34,790 | 32,287 → 26,970 |
| All eligible | 18,423,749 | 419,507 → 401,725 | 388,896 → 382,430 |

A separate build paired stations 1773, 2550, 2803, 3118 and 3574 with the 11:00 zero-wind captures and archived 06:30, 18:30 and 22:00 conditions. Only the 11:00 captures were zero-wind recaptures. The High vertex, face and source buffers matched the earlier extraction byte for byte. At station 3118 the shutters received 1,120 sampled hits at 06:30 and zero at the other hours. At station 2550 the 22:00 projection recovered 841 matches at 5 cm with zero losses. At stations 3118 and 3574 the schedule catalog and new extraction produced identical daylight visibility arrays, occupancy grids and solid and ignore meshes.

### Tree filtering and daylight lamp check

Compared with `296efe5`, the same 60 zero-wind daylight training scenes retained their High streams, hour catalog, wire-fence filtering and ray eligibility. The table includes all measured rays in each subset regardless of mask status.

| Sample | Rays | Failures at 5 cm before → after | Failures at 9.375 cm before → after |
|---|---:|---:|---:|
| Off-edge | 16,773,209 | 34,790 → 31,603 | 26,970 → 24,270 |
| Including edges | 18,423,749 | 401,725 → 342,650 | — |

Tree filtering recovered 3,824 off-edge matches and lost 1,231 at 5 cm. All regressions were already marked uncertain. The daylight lamp rule recovered 594 more with zero off-edge losses. The combined projection improved 51 cameras, tied eight and lost six matches at one. No neighboring camera measurements or alternative geometry levels enter the projection.

For 281 off-edge lamp rays across 17 cameras with over 10 cm between the competing surfaces, the background matched at 06:30, 11:00 and 18:30. The lamp layer matched at 22:00. Every match was within 5 mm. Only the 11:00 observations used the zero-wind recapture. These are diagnostic scenes used during development.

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
| `grass_positions.npy` | Local XYZ placement anchors when the source surveyed procedural batches. |
| `grid.npz` | Optional 64³ boolean `occupied` and `ignore` arrays, indexed XYZ from the local lower corner. `ignore` includes `instance_ignore`. Unmarked cells still need visibility evidence before free-space supervision. |
| `visibility.npz` | Alpha-aware `range_m`, `group_id`, `valid_ray` and `capture_scale`, plus `eligible`, `depth_match`, `near_edge`, `masked_hit`, `through_mask`, `near_instance` and `geometry_confident`. |
| `targets.json` | Scene and input fingerprints, settings, overflow count and mask totals. |

Fence subdivision classifies the wrapped texel neighbourhood of each triangle using the 0.5 alpha cutoff. Clear pieces disappear. Mixed pieces subdivide until the resolution or triangle budget is reached. Remaining uncertainty belongs to the ignore mask. Fine strands below cell resolution can therefore be unknown. The visibility pass instead samples through holes. For the calibrated chain-link material it estimates texture mip level from the depth camera's focal length and projected triangle footprint. The regular reference raycaster retains its original defaults.

The default confidence mask requires a valid capture, a positive hit within 9.375 cm of the corrected range, an unmasked surface and no depth edge. `through_mask` flags passage through foliage, partially covered cutout texels or a corrected grass layer. Both `through_mask` and `near_instance` exclude otherwise matching hits from `geometry_confident`. The edge rule flags missing neighbours or a jump above 0.5 m in a 3×3 neighbourhood of the sampled grid. Use `--stride 1` for full-resolution masks. These masks use measured depth and belong on the supervision side. Keep an independent evaluation denominator that includes misses and disagreements.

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
