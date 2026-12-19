# GTAGeo static geometry reference

A reference links each camera to a local mesh in metres and, optionally, to a static range map at the camera's resolution. It reads saved GTAGeo data and a local GTA V Legacy installation offline. The original captured range stays available for evaluation. No game session, RenderDoc replay, Blender installation or changes to the live capture environment are required.

The [Street View gallery](../experiments/streetview/README.md) shows the ten unflagged daylight stations in a local Three.js viewer. Switch between the plain mesh, triangle wireframe and textured preview while keeping the same camera.

The [full Street View mesh atlas](ATLAS.md) covers the ground collection's 4,256 camera centres. Its sequence table preserves repeated visits, and its collector can attach newly verified captures while the image run continues.

The [v4 landmass](../experiments/world_tiles/LANDMASS_V4.md) includes placement corrections and a daytime High PLY for each station. See [training geometry](TRAINING.md#placement-and-view-corrections) for the older-reference upgrade, per-camera visibility and optional model-based uncertainty masks.

## Setup

Run PowerShell at the repository root with **x64 Python 3.12** and an **x64 .NET 9 SDK**. Set `Paths.GTAV` and `Paths.Data` in `config.toml`. This step creates a separate interpreter and builds the CodeWalker reader in a Git-ignored directory. On a machine with a prepared `data/static-tools` directory, skip to [Build a collection](#build-a-collection).

~~~powershell
.\.venv\Scripts\python.exe -m venv data\static-tools\.venv
$python = ".\data\static-tools\.venv\Scripts\python.exe"
& $python -m pip install -r static_geometry\requirements.txt
dotnet build static_geometry\extractor\MeshDetail.csproj -c Release -o data\static-tools
~~~

For JPEG XL range comparisons, put `djxl` on `PATH` or set `GTAGEO_JXL_BIN` to its directory. The shader table comes from the installed szio package. Use `--shaders` for a different `Shaders.xml`, `--extractor` for a different `MeshDetail.dll` and `--dotnet` for a specific x64 host. Keep all reader DLLs together. Only the extractor needs the game files.

## Build a collection

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
& $python process_metadata.py --static-geometry --plan
& $python process_metadata.py --static-geometry --output data\static-geometry --ranges --glb --trace-fences
& $python -m static_geometry verify data\static-geometry
~~~

`python -m static_geometry build` accepts the same arguments as `process_metadata.py --static-geometry`. Running `process_metadata.py` without arguments continues to create the RealityScan trajectory.

| Input | Selection and identity |
|---|---|
| No input | Use `Paths.Data/metadata.csv` if present, otherwise completed runs under `Paths.Data/street-runs`. |
| Run directory or a metadata CSV | Select the configured ground and panorama folders. The latest row for each normalized `file` wins. The run folder name and the `file` value form the key. Repeat `--folder` to select other view folders. |
| Atlas root, `station-*`, condition directory or `capture.json` | Use `station_id` and `condition`. Tagged `static_scene` captures use a distinct `static` key so they can coexist with original `atlas` captures. |
| Multiple input paths | Combine them in one index. Two different records with the same key are rejected. |

For example, to use only one station, pass its folder explicitly. Use a fresh output for a different set of build options.

~~~powershell
& $python -m static_geometry build "$atlas\station-02988" --output data\station-reference --ranges --stride 2 --glb --trace-fences
~~~

Here `$atlas` is the directory containing the numbered station folders. Both `station-*/capture.json` and `station-*/*/capture.json` work. A collection root also discovers its `daylight` and `augmentation-*` subtrees. Use `--plan` first to check the scale. Textured scenes can take hundreds of MB per centre.

| Option | Effect |
|---|---|
| `--output` | Directory for generated files. Defaults to `Paths.Data/static-geometry`. Keep it outside the game and atlas capture directories. |
| `--radius` | Search and range cutoff in metres. Defaults to 45. Choose a radius that reaches surfaces from the camera, especially for aerial views. |
| `--ranges` | Save camera-aligned radial distances and group IDs, and score any atlas inputs against their checksummed range images. |
| `--stride N` | Sample every Nth row and column from pixel (0, 0). Defaults to 1. |
| `--glb` | Add self-contained textured previews including normal maps and baked terrain layers. |
| `--trace-fences` | Also write explicit openings for complete panels of the tested planar chain-link gate material when present. |
| `--batch-size N` | Process up to N distinct centres per extractor process. Defaults to 8. |
| `--config` | Use a different GTAGeo TOML file. |

**Resume** by repeating the same command. One writer should own an output directory at a time. Each batch stages files privately and publishes the index last. A failed batch leaves earlier batches usable. `views.csv` is regenerated on a successful build. Exact camera centres share a scene. Identical calibrated cameras at that centre share a projection only within the same GTA hour. Weather and time remain separate view records. Very close positions still have separate meshes. Reuse checks the requested scene and projection hashes, input records and applicable range checksums. The collection fixes the extraction settings, reader and shader hashes, and a local inventory of archive sizes and modification times. Select a new output after changing those inputs. The inventory detects file changes through metadata. It does not hash entire game archives.

Recompile older copies of `MeshDetail.dll` before building. The extractor stores the hourly schedule of each timed archetype alongside the full High streams. [Training geometry](TRAINING.md#hourly-visibility-and-reflections) describes how to use a separate schedule catalog with existing streams.

## Read the reference

`views.csv` contains one row per view with relative paths, centre, triangle count and optional depth agreement counts. `index.json` stores the versioned associations and checksums. Copy the complete directory when relocating the reference. A reader can load mesh and range arrays with NumPy alone. Ray casting and building require the optional dependencies above.

~~~python
from static_geometry import Reference
from scripts.atlas_media import read_pair_with_geometry

ref = Reference("data/static-geometry")
# For a run, use the directory name and metadata.csv file key.
view = ref.for_view(run_directory, r"ground-view\urban_0000000")
xyz, triangles, group_id = view.scene.mesh()
world_xyz = xyz.astype("float64") + view.scene.center
group = view.scene.groups[group_id[0]]
distance_m, hit_group = view.scene.raycast([[0, 1, 0], [0, 0, -1]])

# For a panorama, supply its condition directory. The standard two-value
# read_pair() API continues to work without a geometry reference.
bgr, measured_m, view = read_pair_with_geometry(condition_directory, ref)
maps = view.ranges()  # Requires --ranges
static_m = maps["range_m"]
stride = ref.index["profile"]["stride"]
raw_m = measured_m[::stride, ::stride]
if view.entry.get("uncalibrated"):
    raise ValueError("The depth sampling position is unknown for this capture")
eligible = maps["valid_ray"] & (raw_m > 0) & (raw_m <= ref.index["profile"]["radius_m"])
corrected_m = raw_m * maps["capture_scale"]
matches = eligible & (static_m > 0) & (abs(static_m - corrected_m) <= 0.05)
print(matches.sum(), eligible.sum())
~~~

Use `ref.for_capture(condition_directory)` to skip loading the images. `view.hour` comes from the atlas `requested_clock` or a metadata CSV's `time` column. Missing clocks default to 11:00. `view.scene.mesh()`, `view.scene.raycast()` and new range maps use the selected hour. Each centre has a shared 11:00 preview in `view.folder` as `high.ply` and optionally `high.glb`. For a different hour, use the corresponding view and call `static_geometry.glb.export(view.scene, path)` with a separate output path. `view.entry["agreement"]` holds the atlas counts. `ref.verify()` checks the indexed files against the receipt hashes without reading the original captures.

### Data conventions

- `high.ply` contains the visible static High triangles before camera culling. Winding and group IDs are retained. Vertices are local to the recorded camera centre with GTA X, Y, Z axes and Z up. The GLB uses local X, Z, −Y with Y up. Blender converts it back to local Z up.
- `scene.json` maps group IDs to map, entity, source asset, shader, sampler references and vertex layout. `vertices.f32` has eight little-endian floats per vertex for local position, normal and UV0. `faces.i32` stores indexed triples. These raw buffers include hidden groups. `source.bin` retains the original interleaved attributes. Use `view.scene.attributes(i)` for those and `view.scene.indices(i)` for the group's local faces. DDS textures are shared by SHA-256.
- New rich surveys retain packed procedural placements in `scene.json` under `grassBatches`. Use `view.scene.surface.instances.anchors` for local XYZ and `.available` to distinguish an empty survey from an older reader. These placements guide uncertainty masks only.
- `range_m` is float32 radial distance. A miss or return beyond the radius has range 0 and `group_id` −1. `valid_ray` marks unambiguous camera samples, including rays without a return. The optional static maps cover the entire sampled image independently of measured depth.
- New projections include `through_mask` and `near_instance`. Reference rays can use opaque ground beneath a grass overlay. [Training geometry](TRAINING.md#grass-visibility-and-procedural-placements) describes the limits and the additional two-sided banner rule. Rebuild saved maps to apply changed visibility rules.
- Atlas rays use the six recorded depth cameras, the original integer cubemap stitch and the calibrated sample-zero offset for the tested 4× MSAA layout. Single-sample captures use the pixel centre. If all sample counts are missing, the output has centre rays, `uncalibrated=true` and no agreement score. Mixed or unsupported counts fail explicitly. `capture_scale` converts saved radial distances to the sampled rays. Agreement uses original positive ranges inside the radius, excludes ambiguous seams and counts missing predictions as failures. Review flags from the source are exposed as `needs_review` in the CSV.
- Ordinary GTAGeo images use their recorded `position`, `K` and `rotation`, Z-X-Y yaw, pitch and roll, and pixel centres. They have no atlas scale or measured-range score. The saved `Rt` can disagree with mixed-angle views. The orientation convention was checked against all 18 saved panorama camera poses.
- A newly compiled reader includes the intact High fragment drawable with rigid child transforms and checked bind-pose skins. The December 17 archive used unskinned fragment roots. Reference tracing uses mapped base interiors, two-sided tree cards, 0.25 tree alpha and 0.5 for other supported masks. Camera projections [filter tree alpha](TRAINING.md#tree-alpha-filtering) at the native pixel footprint. The night-only lamp layer is hidden from 06:00 up to 20:00. Traces stop after 32 layers. Exhausted rays count as misses. Surface height stays unchanged.
- Generic PLY readers treat the masked panels as solid. `wire.ply` and `wire.glb` are separate close-up alternatives with traced, planar openings. They infer no strand thickness. Use the masked GLB for wider views. Normal maps affect shading only.

The reader covers base Legacy archives. Dynamic objects, runtime interior choices, some vegetation, update and DLC changes, shadows, blended surfaces and decals can differ from captures. Whole triangles can extend beyond the search radius. The radius cutoff still applies to ray results. See [the underlying measurements](../experiments/mesh_detail/QUALITY.md).

For training, follow the [RGB checks, fragment rebuild and separate supervision exports](TRAINING.md). The raw High PLY includes masked carrier triangles. Voxelizing it directly can fill openings.

## Checks

~~~powershell
& $python -m unittest discover -s tests
& $python -m unittest experiments.mesh_detail.test_mesh experiments.mesh_detail.test_quality
& $python -m static_geometry verify data\static-geometry
~~~

The automated tests use synthetic geometry. For the integration check, eight held-out foggy locations reproduced the [benchmark](../experiments/mesh_detail/QUALITY.md#depth-and-visibility) counts at stride two. At full resolution 36,202,889 of 37,688,497 eligible samples were within 5 cm. These are renderer agreement measurements for the selected locations.
