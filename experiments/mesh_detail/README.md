# Static mesh experiments for GTAGeo

For normal dataset processing use [GTAGeo's static geometry reference](../../static_geometry/README.md).
The experiments below use the same archive reader, ray casting, surface filters and GLB exporter.

**Start with [the direct Sollumz comparison and revised exports](QUALITY.md).** The newer experiment
tests High geometry in Blender, fixes the depth sampling position, and supplies portable GLBs, packed
Blender scenes and explicit gate openings. Its local index is [quality/RESULTS.md](../../data/mesh-probe/quality/RESULTS.md).

## Historical pilot

The measurements below used pixel-centre rays. Correcting for the capture's 4× MSAA sample
eliminated the apparent benefit of moving the rails. Keep the original rail geometry.

Use the High mesh as the depth reference. The most productive refinement in this run was tracing the opacity masks on planar chain-link gates. Keep the displaced surfaces separate for inspection.

## Results on this machine

This was an offline experiment with GTA V Legacy 1.0.3889.0, the eight existing 11:00 overcast pilot stations, and five 22:00 overcast stations chosen near single-layer height materials. No game launch or change to the capture backend is needed.

| Measurement | Result |
| --- | ---: |
| Pilot samples with valid captured range within 45 m | 2,613,459 |
| Samples intersecting a High triangle within 45 m | 2,600,213 |
| High within 5 cm of capture, including misses as failures | 2,412,572 (92.31%) |
| High within 20 cm | 2,504,460 (95.83%) |
| Three levels of subdivision on alpha-tested groups, within 5 cm | 2,412,760 (92.32%) |
| Total triangles across eight independent exports, High / cutouts | 732,977 / 6,558,865 |

The cutout pass cost about 9× the triangles for 188 net extra matches on the eight pilots. Foreground objects vary a lot. Some samples see through vegetation, while others lose a valid return. The separate targeted set contains a much better use case.

At station 02988, groups 161 and 163 are two panels of a wire gate. Tracing only their tiled diffuse alpha masks raised the share of the 19,425 original panel hits within 5 cm from **13.4% to 92.2%**. Median absolute range error went from 1.543 m to 6.23 mm. No new misses occurred there. Sampling every second pixel instead of every fourth reproduced 92.2% over 77,481 panel hits. Across the full panorama the original and traced versions scored 82.88% and 88.08%. The scene grew from 108,502 to 142,754 triangles. Two smaller checks improved from 6 to 215 matches out of 329 at station 00410 and from 1 to 27 out of 39 at 02986. The traced mesh models openings in a plane. Wire thickness and the hidden sides of solid objects remain unknown.

### Shader relief

The survey assigns one family per first mesh hit. Of 2,600,213 hits, 73.09% had a bump sampler outside the height families, 17.40% used layered terrain parallax, 0.069% used displacement (DPM), 0.002% used single-layer parallax (PXM), and 9.44% were other materials. These are sampled panorama pixels. Latitude, occlusion and the eight selected camera locations affect these shares. They do not estimate world surface area.

The following local experiments compare median absolute radial error in mm on rays shared by every variant. Lower is better. The offset control uses the area-weighted mean of the proposed displacement without its local variation.

| Station / group | Surface | Shared rays | High | Constant offset | Height texture |
| --- | --- | ---: | ---: | ---: | ---: |
| 02957 / 99 | Church wall, PXM | 3,613 | 2.59 | 8.74 | 9.82 |
| 02986 / 47 | Same wall from a second position | 820 | 6.63 | 10.19 | 10.67 |
| 02986 / 46 | Second wall, PXM | 486 | 4.88 | 29.43 | 30.55 |
| 02988 / 252 | Second wall from a second position | 814 | 4.21 | 13.49 | 15.69 |
| 00390 / 427 | Palm, DPM | 1,409 | 2.46 | 24.19 | 30.07 |
| 00390 / 420 | Palm, DPM | 689 | 2.56 | 20.87 | 29.52 |
| 04 / 0 | Palm, DPM | 657 | 4.13 | 17.47 | 18.38 |
| 00390 / 517 | Rail surface, PXM | 3,762 | 52.77 | 11.30 | 16.01 |
| 00410 / 415 | Rail surface, PXM | 1,650 | 60.91 | 12.29 | 15.74 |

The apparent −8 mm rail offset in this pilot was a sampling artifact. The newer measurements supersede it. These comparisons cannot establish the engine's exact shader equations. The local settings file showed tessellation at zero during inspection. Historical per-frame tessellation settings were unavailable.

## Inspect the saved results

Run commands from the GTAGeo root. The final local output is in **data/mesh-probe/final/**. The top-level CSV there compares the eight pilot and five targeted stations. Each condition folder contains the following files.

- **high.ply** stores indexed triangles in metres on the game world axes. Its origin is the camera centre. Add the capture's ground_center to recover world coordinates. Preserve the separate offsets when combining stations.
- **scene.json** links each face group to the source map, entity, asset, drawable LOD counts, shader, sampler names and scalar parameters. The raw streams are little-endian float32 XYZ, normal XYZ and UV0 per vertex and int32 vertex triplets per triangle. Group order and triangle counts index these streams. Binary PLYs carry a face group_id and positions. Most viewers ignore the custom group field.
- **audit.json** records coverage, the group IDs of visible opacity masks and single-layer height candidates. Group indices are local to one extraction. Check them before reusing a command with a different archive or radius.
- **traced-161-163.ply** in targeted/station-02988/2200-overcast is the recommended example. Compare it with **high.ply** from that folder. The traced gate uses the original two-sided winding and retains the surrounding geometry.
- **cutout-L3.ply** is the broad subdivision experiment. **trial-*-base.ply** and **trial-*-relief.ply** are isolated material groups. Their JSON files include misses and common-ray metrics.

### Rerun a saved experiment here

The isolated dependency directory and x64 executable already exist on this machine. The current Python environment uses x64 Python 3.12. The main capture environment was left unchanged.

~~~powershell
$work = (Resolve-Path data\mesh-probe).Path
$env:PYTHONPATH = "$work\pydeps"
$station = "$work\final\targeted\station-02988\2200-overcast"
$script = "experiments\mesh_detail\analyze.py"
.\.venv\Scripts\python.exe $script $station --export --trace 161 163
.\.venv\Scripts\python.exe $script $station --export --cutouts --levels 3
.\.venv\Scripts\python.exe $script "$work\final\targeted\station-02957\2200-overcast" --trial 99 --levels 6
.\.venv\Scripts\python.exe -m unittest experiments.mesh_detail.test_mesh -v
~~~

Analysis refreshes audit.json and the requested named outputs in the experiment folder. It never writes to the source atlas. On this host, the optional local build-local.ps1 helper uses the installed Visual Studio compiler and .NET 9 x64 runtime. The following command extracts a new region using the compiled copy.

~~~powershell
$game = "C:\Program Files (x86)\Steam\steamapps\common\Grand Theft Auto V"
$pair = "$env:USERPROFILE\Documents\GTAV\augmentation-pilot-20261211\station-02\1100-overcast"
$destination = "$work\run-$(Get-Date -Format yyyyMMdd-HHmmss)"
& "C:\Program Files\dotnet\x64\dotnet.exe" "$work\MeshDetail.dll" $game "$work\pydeps\szio\gta5\Shaders.xml" $destination 45 $pair
.\.venv\Scripts\python.exe $script "$destination\station-02\1100-overcast" --export
~~~

### Build in another checkout

Use a Windows x64 .NET 9 SDK and the GTAGeo environment with scripts/atlas_media.py, NumPy, OpenCV and panorama-projection-toolkit 0.4.0. For JPEG XL pairs the existing atlas reader also needs djxl. Install the optional dependencies in the experiment directory. The extractor uses [CodeWalker.Core 1.0.3](https://www.nuget.org/packages/CodeWalker.Core/1.0.3) for the Legacy archive reader and the shader name table from [szio 1.4.0](https://pypi.org/project/szio/1.4.0/).

~~~powershell
$work = (New-Item -ItemType Directory -Force data\mesh-probe).FullName
$env:PYTHONPATH = "$work\pydeps"
.\.venv\Scripts\python.exe -m pip install --target "$work\pydeps" --no-deps embreex==4.4.0.post1 OpenEXR==3.5.5 shapely==2.1.2 szio==1.4.0
dotnet run --project static_geometry\extractor\MeshDetail.csproj -c Release -- $game "$work\pydeps\szio\gta5\Shaders.xml" $destination 45 $pair
~~~

The extractor takes a game folder, shader table, output root, radius in metres, then one or more atlas condition directories containing capture.json. It creates a new folder per station and condition. Keep output outside the game and the capture archive.

## What this measures

- The reader scans base Legacy archives x64f through x64u. It selects HD and ORPHANHD map entities by transformed archetype bounds, then reads static High drawable geometry. No fallback to lower drawable levels. Fragments, skinned objects, interiors assembled at runtime, updated or DLC overrides and dynamic entities can be missing. Counts include unresolved candidates. This is a local exterior approximation.
- The mesh retains whole triangles whose bounding boxes intersect the search sphere. It includes opaque and alpha-test buckets, omits shadow proxies and cable shaders, and treats masked materials as solid in the baseline. Back faces are culled for camera comparison only.
- The benchmark uses raw radial range in metres, the integer cubemap sampling convention, and the six recorded camera poses. It skips overlapping seams and samples every fourth pixel on each axis by default. Valid reference returns within the radius are the denominator. Missing predictions fail the tolerance check. Error quantiles apply to matched rays. A stitched panorama may repeat source samples. These counts measure agreement with the captured renderer and cannot establish physical accuracy.
- A cutout trial subdivides indexed triangles and tests diffuse alpha at each subtriangle centroid. Tracing instead follows the repeating 50% alpha contour at the highest available resolution, simplifies outlines, clips them to the UV footprint and triangulates holes. Use tracing only on small, flat panels with a single affine UV mapping. The fit tolerance is 2 mm. Threshold, filtering, mip choice, double-sided rendering and foliage motion are approximations.
- Single-layer trials use UV0, repeated bilinear grey height samples, interpolated normals and simple midpoint subdivision. DPM uses heightScale times (sample + heightBias). PXM uses heightScale times (sample − 0.5). These uncalibrated hypotheses assume metre units. DPM UV selection is unverified. Trial rays originally hit the group first and are recast against the isolated group. Inspect all_common and per-variant misses together. Four-layer blending, normal integration and G-buffer normals are outside this experiment.
