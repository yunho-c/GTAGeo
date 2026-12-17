# High mesh quality and the Sollumz comparison

The local reader matches the static High geometry retained by [Sollumz 2.9.1](https://github.com/Sollumz/Sollumz/releases/tag/v2.9.1) on all 17 tested drawables. Use the original surfaces for range, add normal maps for shading, and use geometric holes where an application needs explicit openings. The remaining errors are predominantly about scene contents and visibility. This benchmark does not establish parity for every asset, material, or game state.

## Inspect the results

Open the [local results index](../../data/mesh-probe/quality/RESULTS.md) or [station counts](../../data/mesh-probe/quality/stations.csv). All local models and game data live outside Git. Paths below are relative to `data/mesh-probe/quality/release`.

| Goal | File |
|---|---|
| Inspect the chain-link openings up close | `station-02988/2200-overcast/wire.blend` or `wire.glb` |
| Inspect the scene with its original masked panels | `station-02988/2200-overcast/layered.blend` or `high.glb` |
| Compare plain geometry | `solid.ply`, `contour_1.ply` and `contour_4.ply` in that folder |
| Inspect terrain with editable four-layer materials | `station-08/1100-overcast/layered.blend` |
| Inspect the palm, car park, road and hills | `station-04`, `station-05`, `station-07` and `station-08`, each under `1100-overcast/high.glb` |
| Inspect mapped interior geometry | `GTA5_frame4907/raw/high.glb` |
| Compare screened relief meshes | `GTA5_frame4907/raw/patch-425-2-*.ply` and `patch-425-2.json` |

The packed scenes have inspection cameras and daylight lighting. Use the matching PNGs for the Cycles renders. The original captures cover other times and weather. The GLBs use metres with local axes (X, Z, −Y). Blender restores the local Z-up frame. Add the recorded `ground_center` to local XYZ in that frame to recover world coordinates.

## Direct comparison

The [asset importer](https://github.com/Sollumz/Sollumz/blob/v2.9.1/ydr/ydrimport.py#L579-L598) ran inside Blender 4.5.18 LTS via bpy, with szio 1.4.0 and unmodified Sollumz 2.9.1. CodeWalker.Core 1.0.3 decoded the local Legacy files and produced the reference XML. This tests the two paths after the shared archive decoder. The separate capture tests check placement and visibility.

The selection includes roads, terrain, a dam, buildings, an interior rug, railings, a gate, a palm, a bush and a cedar. For one unplaced instance per YDR, the test matches each oriented index triple and shader filename, then checks each comparable corner. No proximity matching, spatial registration or mesh optimization was used.

| Check | Observation |
|---|---:|
| Source vertices and Blender vertices | 260,502 each |
| Original triangles | 196,206 |
| Oriented triangles retained in Blender and matched | 193,331 / 193,331 |
| Position and primary vertex color | 579,993 exact corners each |
| Second vertex color | 100,422 exact corners |
| UV sets 0 through 5 where present | All exact after reversing Blender's V conversion |
| Normals within 1° | 568,197 / 568,314 (99.98%) |

The remaining 2,875 source faces repeat the same unordered vertex triples. Of those, 2,848 belong to the cedar shadow proxy and 27 to vertex-color-only geometry. The raw source streams preserve them. There were 117 normal outliers, including zero-length normals and large differences on foliage. The per-file counts and maxima are in `sollumz.json`. This comparison says nothing about a shader's final lit appearance.

## Depth and visibility

The saved atlas recorded four depth samples per pixel. The capture path reads sample zero. The pilot used centre rays. A subpixel sweep supported (−2/16, −6/16) pixels for these 4× captures. Undo the old centre-ray length multiplier and rescale along the displaced ray. Keep the original valid-depth set fixed. The separate 2× RenderDoc frame uses (+4/16, +4/16). Check the capture path before applying these choices to other data. D3D11 supports [different sample patterns](https://learn.microsoft.com/en-us/windows/win32/api/d3d11/ne-d3d11-d3d11_standard_multisample_quality_levels).

Across the eight original pilots at stride four, changing just the camera model raised the solid baseline from 92.31% to 95.79% within 5 cm. The table below uses **the same corrected rays for both mesh variants** at stride two.

| Set | Valid samples | Original ≤5 cm | Preview ≤5 cm | Preview ≤20 cm | Preview misses |
|---|---:|---:|---:|---:|---:|
| Eight original pilots | 10,461,112 | 95.80% | 96.17% | 96.74% | 0.47% |
| Five height candidates | 5,885,774 | 94.16% | 96.28% | 97.06% | 0.56% |
| Two other gate poses | 2,275,893 | 92.89% | 95.21% | 96.29% | 0.65% |
| Twelve additional sites | 14,134,900 | 92.15% | 93.06% | 95.09% | 0.85% |
| Eight fresh foggy sites | 9,418,082 | 95.00% | 96.06% | 96.78% | 0.51% |
| **All 35** | **42,175,761** | **94.01%** | **95.07%** | **96.22%** | **0.63%** |

The preview gained 445,517 matches at 5 cm, improving 34 stations. Station 00750 lost five. The final eight sites were selected at 500-station intervals starting at 00250, with the preview settings fixed before scoring. Misses on this set went from 0.49% to 0.51%. On the original 27 sites, the lowest scores were 84.49% at 04201 and 85.32% at 03901. Foliage, incomplete static coverage and alternate scene states still matter.

- The original variant uses the reader's exterior static High surfaces, without fragment or interior additions, with solid masked panels. The preview includes the unskinned root parts of fragments, base interior placements, the low render-mask bit, two-sided tree surfaces and alpha cutoffs of 0.25 for trees and 0.5 for other supported masks. Only one preview ray exhausted the 32-layer limit. It counts as a miss.
- Scores use checksummed range panoramas and skip face overlaps. The denominator includes all valid original returns within 45 m. Missing and out-of-radius predictions fail. These are repeated panorama samples weighted by image sampling. The test uses the source triangles and CPU alpha rule. Individual GLB viewers have their own mip filtering.
- Static High export includes HD and ORPHANHD placements in Legacy base archives x64f through x64u. The reader uses mapped interior base entities without optional sets, and skips skinned and non-root parts, dynamic objects, updates, DLC overrides, blended geometry and decals. Whole triangles pass a bounding-box test against the radius. Cut edges, incomplete distant objects, vegetation cards and seams at terrain transitions are possible.

## Wire geometry

The fixed 02988 export was translated by the recorded difference in camera centres, without refitting. Only rays whose first solid hit was on panels 181 or 183 enter this comparison. The background is otherwise fixed.

| Pose | Panel samples | Solid | Open | Base alpha | Explicit wire | Finer wire | Filtered alpha |
|---|---:|---:|---:|---:|---:|---:|---:|
| 02988 | 77,446 | 13.47% | 86.83% | 92.08% | **92.31%** | 92.16% | 91.98% |
| 02985 | 5,763 | 4.62% | 95.19% | 83.79% | 86.10% | 84.37% | **95.19%** |
| 02984 | 2,005 | 0.15% | 89.18% | 75.26% | 77.56% | 76.06% | **89.18%** |

At close range the explicit mesh gains 0.23 percentage points over sampling the base alpha texture. Its main benefit is for geometry-only consumers such as ray tracers that ignore materials. Use filtered alpha for the two more distant views.

The explicit mesh replaces eight panel triangles with 34,260 traced triangles. It preserves both windings, UVs and separate normal frames. The whole scene grows from 132,092 to 166,344 triangles. The 4× contour grid raises that to 301,920. Near-camera wire occupancy IoU, using a 5 cm depth proxy, rises from 0.530 to 0.554 with the finer grid. Range agreement did not improve. At distance the simple area-filtered mask effectively opens the panels. Wire thickness, twists and back-side depth are unknown.

## Surface detail

**Normal maps.** Two saved D3D11 frames had four-target depth passes. Frame 2724 had no matching pass. On frames 4907 and 2053, normals from the second BGRA target agreed with depth gradients better in world space (median 2.90° and 0.36°) than in view space (83.00° and 82.95°). Raw static exterior coverage within 5 cm was 51.36% and 0.06%. Adding base interiors gave 89.31% and 87.31%. The full preview gave 90.37% and 87.31%.

The shading comparison requires a source depth hit within 5 mm, near-unit captured normals, and the same triangle at sample zero and pixel centre. On `normal_spec.sps`, applying the base RG slopes and bump strength reduced median angles from 1.67° to 0.72° on 355,550 pixels and from 8.38° to 2.65° on 195,579 pixels. Reversing green again gave 2.00° and 13.46°. On `normal_spec_detail.sps` the two-scale approximation worsened the mapped medians from 0.96° to 1.44° and 0.25° to 0.27°. Keep the detail inputs for future work.

**Height maps.** On all nine calibrated trials the original surface beat direct displacement in median radial error. At the two rail sites the baseline medians were 0.259 and 0.273 mm, the constant offsets gave 41.64 and 49.05 mm, and textured relief gave 40.68 and 51.03 mm. The earlier rail-offset hypothesis is superseded. No hull shader was bound at 24 sampled events per matching frame. This cannot determine tessellation state at every draw or show how a new tessellation-enabled capture would behave.

**Inferred geometry.** Four 257×257 patches on the wood material of frame 4907 use a screened Poisson solve with pinned edges. Patches are ranked by projected area. The first is heavily occluded, with only 6,253 of 12,952 shared samples matching the source within 5 mm. On the three unobstructed patches, screen 0.1 reduced the median normal errors from 2.94–3.38° to 2.59–2.66°. Median radial errors increased from 0.007–0.018 mm to 1.00–1.96 mm. The stronger screen avoided clipping at 8 mm and produced no inverted faces. Small renderer residuals indicate agreement with the sampled graphics pipeline. They cannot establish comparable physical accuracy.

**Materials and portability.** The rich reader follows the embedded, named, parent, HD and shared environment dictionaries. It resolved 39,744 of 39,749 sampler references across the 27-station run and two frame locations. Unresolved names remain null. The source includes original interleaved vertex bytes, placement, shader vectors and content-addressed DDS files. The [glTF tangent basis](https://github.com/KhronosGroup/glTF/blob/main/specification/2.0/Specification.adoc#meshes) uses the opposite handedness to the stored source sign with our top-left UVs. Keep vertex colors as custom shader attributes. The GLB preview bakes terrain to additional UVs and preserves the source sets. The packed Blender scenes rebuild the layers from original textures. Specular response, tints, terrain mixing, lighting, and parallax remain approximate.

All six High GLBs passed the Khronos validator with zero errors or warnings. The informational messages refer to spare UVs. Blender reimport preserved all 708,717 oriented triangles exactly and decoded all 993 packed image entries. The additional wire variant matched the tested PLY exactly and decoded 214 images. The exporter separates repeated faces to prevent Blender from removing them. It repairs invalid preview normals or tangents where necessary. Raw source bytes stay unchanged.

## Reproduce

Run PowerShell 7.3 or later from the project root. On this machine the local compiler helper, x64 runtime and isolated dependencies are already installed. The current run's untracked files are under `data/mesh-probe/quality`.

~~~powershell
$work = (Resolve-Path data\mesh-probe).Path
$env:PYTHONPATH = "$work\pydeps"
.\.venv\Scripts\python.exe -B -m unittest experiments.mesh_detail.test_mesh experiments.mesh_detail.test_quality
.\experiments\mesh_detail\benchmark.ps1 -VerifyOnly
~~~

Verification repeats the comparison against the saved reference arrays, Blender reimports, GLB validation and report generation. It also reopens the three packed scenes and checks their geometry, textures and cameras. To repeat the full capture replays, extraction, reference imports, experiments and renders, run `benchmark.ps1` without `-VerifyOnly`. It creates a new run directory. The script fixes the station list and material group indices for these local archives. Review them if changing the data. It reads saved files offline.

For another setup, use the [pilot build instructions](README.md#build-in-another-checkout) and place the compiled x64 application and dependencies at `$work\MeshDetail.dll`. The benchmark accepts explicit paths for the game, pilot, atlas, frame directory, Python, .NET runtime, work directory and output. Use a compatible GTAGeo checkout including the atlas reader, djxl, configured RenderDoc bindings and the same saved captures. The experiment also uses SciPy, Pillow and xatlas. In addition to the pilot packages, these commands reproduce the isolated tool layout used here.

~~~powershell
$tools = "$work\quality"
.\.venv\Scripts\python.exe -m pip install --target "$work\pydeps" --no-deps pillow==13.0.0 xatlas==0.0.11
uv venv --python 3.11-windows-x86_64 "$tools\blender"
uv pip install --python "$tools\blender\Scripts\python.exe" bpy==4.5.18 szio==1.4.0 numpy==1.26.4
npm.cmd install --prefix "$tools\validator" --ignore-scripts --no-audit --no-fund gltf-validator@2.0.0-dev.3.10
~~~

Extract the [official Sollumz release](https://github.com/Sollumz/Sollumz/releases/tag/v2.9.1) ZIP so that `$tools\addons\Sollumz\Sollumz\__init__.py` exists. The ZIP used here had SHA-256 `547b996073215b23f087d06a3f7f98f1353c987690bb9ba795a38a0659432e3e`. The separate bpy process uses CWXML and does not require native game import.

For an individual export, run the extractor with `--rich --fragments --interiors` after the radius. The optional `--reference=` parameter takes comma-separated YDR filenames. Then use `export_glb.py <condition-folder>` and `validate.py <run-root> --sample-zero --visible --stride 2`. New root folders for validation should contain one condition per station. A raw frame location uses `normal_audit.py` instead. See [benchmark.ps1](benchmark.ps1) for the tested commands.
