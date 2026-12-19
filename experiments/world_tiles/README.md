# Instanced High geometry tiles

The [v4 landmass](LANDMASS_V4.md) updates exterior rotations and tile membership, and includes station meshes for all 4,256 centres. Training visibility is evaluated separately for each capture.

This tool builds a spatial index from the Legacy game archives and reconstructs meshes offline. The [v3 landmass](LANDMASS_V3.md) adds 152 recovered placements and daylight lamp filtering to the [v2 landmass](LANDMASS_V2.md) with shared x64c props, fragment cloth, procedural placement metadata and hourly visibility. Each published store includes its matching reader. The production collector and its installed DLL remain independent.

See the [O16W pilot measurements](BENCHMARK.md) for paired timings, the [station atlas](ATLAS.md) for the 657 surveyed tiles and the [v1 landmass](LANDMASS.md) for the original 7,800-tile base map and its validation.

The [placement recovery audit](RECOVERY.md) accounts for all 172 v2 omissions. The regional validation store and inspection-only exports are separate from the published landmass.

## Layout and query semantics

A build takes a set of seed centres and covers the union of the **128 m grid squares** touched by their 45 m horizontal discs. Each square spans the full vertical range. The reader walks the map files once per build. It stores eligible High placements across the requested squares, including off-route objects. A different centre within the covered area can use the same store.

| File | Contents |
|---|---|
| `world.json` | Map bounds, ordered instance transforms, interior parents, asset descriptors, material and rest-pose data |
| `assets.bin` | Interleaved original vertex bytes and local 16-bit triangle indices, once per archetype |
| `tiles/x_y.json` | Ordered placement IDs whose transformed bounding boxes overlap this cell |
| `textures/*.dds` | Content-addressed texture files shared across placements |
| `masks/*.u8` | Reusable alpha and height channels |
| `grass.json`, `grass.bin` | v2 procedural batch metadata and original packed records |
| `policy.json` | v2 preview hour, surface policy, time-flag source and excluded proxy assets |
| `receipt.json` | Build profile, reader hash and file checksums written by the benchmark |

A query requires every cell touched by the requested disc. It merges references in source order, runs the original map, interior and oriented object bounds checks, and transforms the intact mesh relative to the double-precision camera centre. Each placement appears once even when a building spans several cells. PLY export applies the original visibility filters, whole-triangle radius rule and compact vertex ordering. The final distance check uses double precision to match NumPy's promoted bounding-box calculation.

The fast path emits visible High PLYs with group IDs. The rich path restores source attributes, UVs, normals, materials, masks, indices and per-group transforms for GTAGeo's reference builder. Its diagnostic counts describe the replay. Use the [training exporter](../../static_geometry/TRAINING.md) for alpha-aware supervision. The plain High PLY still contains cutout carrier triangles.

The v1 comparison target is the repaired atlas built at `0913ecc`. The direct v1 PLY path uses that version's visibility rules. Use the pinned Python modules below when comparing rich exports with that archive. The v2 comparison uses a separate pass over the game archives with the current extractor at `296efe5`. Its fast PLY path accepts `--hour 0` through `--hour 23` and defaults to 11. Rich replays preserve all groups and schedules.

## Query a completed pilot

From the checkout, use the static geometry Python environment. These paths refer to the local benchmark outputs. Use the reader saved alongside the benchmark and a fresh output path. The DLL hash is pinned in the receipt.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$pilot = ".\data\static-tools\tile-pilot"
$world = "$pilot\primary\dense-1\world"
$tool = "$pilot\v2\TileTool.dll"
& $python -B -m experiments.world_tiles.query $world --tool $tool --verify --output "$pilot\my-mesh" --xyz 454.369141 -498.569733 37.4863892
~~~

Repeat `--xyz X Y Z` to share one process across several queries. The optional `--verify` checks the entire store before querying. After building, queries need the tile files and reader dependencies. They do not access the game archives.

To generate a normal GTAGeo reference from a capture record inside this footprint, use the rich path. It reads camera metadata only.

~~~powershell
$base = "E:\GTAGeo-data\road-runs\20m"
& $python -B -m experiments.world_tiles.query $world --tool $tool --output "$pilot\my-reference" --captures "$base\static-20261217\station-01630\daylight\capture.json"
~~~

## Reproduce the benchmark

The [static geometry dependencies](../../static_geometry/README.md) and a matching repaired baseline reader are required. The experiment compiles a temporary copy of `Extract.cs` with a partial class declaration alongside `World.cs`. It leaves the production project and executable unchanged. With an x64 .NET 9 SDK, run the following commands in PowerShell.

~~~powershell
$controller = Join-Path $env:LOCALAPPDATA "GTAGeo"
$worker = "$controller\meshes-20261217-repaired\worker"
$dependencies = "$worker\data\static-tools"
$game = "${env:ProgramFiles(x86)}\Steam\steamapps\common\Grand Theft Auto V"
$legacySource = "$controller\world-landmass-20261217-repaired\source\Extract.cs"
& $python -B -m experiments.world_tiles.build_reader "$pilot\new-reader" --source $legacySource
$env:GTAGEO_TILE_TOOL = "$pilot\new-reader\TileTool.dll"
& $python -B -m unittest experiments.world_tiles.test_world
$common = @("--game", $game, "--archive", "$base\meshes-20261217-repaired", "--reader", "$dependencies\MeshDetail.dll", "--tool", $env:GTAGEO_TILE_TOOL, "--controllers", $controller)
$prior = $env:PYTHONPATH
try {
    $env:PYTHONPATH = "$worker;$((Get-Location).Path)"
    & $python -P -B -m experiments.world_tiles.benchmark @common --output "$pilot\new-run" --cases dense hills urban corridor
    if ($LASTEXITCODE) { throw "Paired benchmark failed" }
    & $python -P -B -m experiments.world_tiles.check_coverage "$pilot\new-run" @common
    if ($LASTEXITCODE) { throw "Extra camera check failed" }
    & $python -P -B -m experiments.world_tiles.report "$pilot\new-run"
} finally {
    $env:PYTHONPATH = $prior
}
~~~

On O16W the build used the installed Visual Studio Roslyn compiler and x64 .NET 9 runtime. Append `--csc PATH_TO_ROSLYN_CSC_EXE --dependencies $dependencies` to the build command for this route. The benchmark uses one idle-priority reader at a time on Windows, bounds its managed heap and checks free disk space. When supplied, `--controllers` points at the two live status directories' parent. The benchmark waits between phases during game restarts or low memory. Omit it on a standalone machine.

Each trial starts from the same 32 training centres on the same local scratch disk. The order alternates between paired runs. Four additional cameras per region are queried from the completed tiles without contributing to tile selection. Output includes `jobs.json`, `extra.json`, per-station `agreement.csv`, timing and logical byte counts in `result.json`, and the reusable world. The benchmark removes temporary expanded copies. `--rounds 2` repeats the cases in the opposite order.

The separate coverage pass checks all other training cameras whose complete discs fit the selected tiles. These include the four additional cameras per trial. It uses the repaired reader in a temporary directory for any comparison mesh the live collector has yet to publish. The output `additional-cameras.csv` distinguishes these comparisons from archive checks. The primary timings exclude this extra validation.

## Scope

The placement table and asset descriptors load together. Vertex buffers are read on demand and retained for the query process. The full atlas procedure limits each replay process to a batch of stations and checkpoints results between batches. Each store covers its own grid. Expanding beyond that footprint or changing the source requires a fresh build. Geometry agreement measures fidelity to the selected archive. Camera-depth accuracy and subsequent training quality require separate evaluation.
