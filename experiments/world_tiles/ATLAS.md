# O16W shared geometry

The full build uses the [repaired High reference](../../static_geometry/ATLAS.md) at `0913ecc` and the tiled reader from the [regional pilot](BENCHMARK.md). Its 128 m squares cover the union of all 45 m survey footprints. The build reads centres from the verified station tables. It needs no RGB or depth images, including for the 235 test station locations.

## December 17 results

All **4,256 High PLYs** matched their repaired references byte for byte, including all 3,922 stations crossing tile boundaries. The comparison covers 4,021 training and 235 test centres, 144 sequences and 494,762,259 visible triangles. There were zero missing stations and zero mismatches. The SHA-256 comparison includes compact positions, face order, winding and group IDs. It measures fidelity to the selected reference. Camera-depth accuracy and model performance require separate evaluation.

The 657 tiles share 25,475 assets across 180,341 placements. The store includes 32,238 distinct DDS textures, covering all 25,622 in the repaired archive. Other objects in the selected squares account for the additional textures.

For the 33 training stations in the repair pilot, a separate rich replay check compared source vertices, transformed positions, normals, UVs, indices, masks and material assignments. All 19,575 ordered group records and 1,153 non-JSON scene files matched, and 5,138 distinct DDS files passed hash checks. Only the per-scene diagnostic counters were excluded from the metadata comparison. See `pilot-rich.csv` and `pilot-rich.json` alongside the full comparison.

| Representation | Logical GB | Savings relative to expanded reference |
|---|---:|---:|
| Repaired station files and shared DDS | 179.13 | — |
| Shared tiles with on-demand PLYs | 12.41 | 93.07% |
| Shared tiles plus a cache of every High PLY | 28.04 | 84.35% |

The byte totals include the tile receipt, placements, spatial index, local geometry, masks and textures. The comparison excludes controller logs, reader software, validation tables and image files. It uses decimal GB. Generated PLYs occupied 15.63 GB in aggregate and were discarded after hashing each batch. Both the full station reference and shared tiles remain on disk.

Building the shared store took 497 seconds. Checksumming and rereading it on the external drive took another 1,034 seconds. The 45 batched PLY queries took 315 seconds in total, excluding verification of both PLY files. The wall time for the entire build and comparison was 33 minutes. The station run and tile run had different background activity and did different work.

## Reconstruct a station

On O16W, use the static geometry environment from the GTAGeo checkout. This example reconstructs the Alta Street station in a fresh output directory. It reads only the shared tile store, the reader and the centre from the comparison table. Add `--verify` to check every file in the store before export.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
$base = "E:\GTAGeo-data\road-runs\20m"
$out = "$base\world-tiles-20261217-repaired"
$tool = "$out\reader\TileTool.dll"
$station = Import-Csv "$out\agreement.csv" | Where-Object station -eq "station-02208"
$folder = Join-Path $env:TEMP ("gtageo-" + [guid]::NewGuid())
& $python -B -m experiments.world_tiles.query "$out\world" --tool $tool --output $folder --xyz $station.x_m $station.y_m $station.z_m
$file = Join-Path $folder ($station.scene + ".ply")
(Get-FileHash -Algorithm SHA256 $file).Hash -eq $station.reference_sha256
~~~

For many queries, pass a batch of centres to `TileReader.ply` to share the cost of loading placements. Each process retains the assets it reads. The [rich replay path](README.md) can also reconstruct source attributes and masks. Use the matching Python modules for the original visibility rules. Later proxy exclusions, additional shared props from x64c and cloth recovery are outside the comparison profile.

## Reproduce the full comparison

The per-station reference must have passed its checksum and coverage checks. Use the matching pilot reader and its `reader.json` manifest. Building the DLL against a different extractor changes its source signature. The following command uses a new output folder on O16W. The optional `--controllers` switch enables the local capture and memory checks.

~~~powershell
$controllers = Join-Path $env:LOCALAPPDATA "GTAGeo"
$game = "${env:ProgramFiles(x86)}\Steam\steamapps\common\Grand Theft Auto V"
& $python -B -u -m experiments.world_tiles.atlas --archive "$base\meshes-20261217-repaired" --game $game --tool $tool --output "$base\tiles-repeat" --controllers $controllers --batch-size 96
~~~

The builder stages one shared store, checks the content-addressed texture names, records all file hashes in a receipt and rereads the files before publication. It checks the tile set against a second calculation of disc coverage. Each query batch generates temporary High PLYs and hashes both the reconstructed files and their archived counterparts. The reference hashes also have to match `station-metrics.csv`.

The same command can resume an interrupted comparison. It checks the saved plan, verifies the tile store, and reuses completed batches bound to that store and reference. An interruption before the store is published requires rebuilding the store. To stop at the next phase or batch boundary, create an empty `stop-after-batch` file in the output directory. Remove it before resuming.

| File | Purpose |
|---|---|
| `plan.json`, `centers.json` | Extractor inventory, reader and station table hashes, query parameters and camera centres |
| `world/receipt.json` | File checksums, tiled reader hash and source profile |
| `batches/*.json` | Completed validation checkpoints |
| `agreement.csv` | One row per station with coordinates, split, scene ID, triangle count and both PLY hashes |
| `summary.json` | Counts, mismatches, timings and byte totals |
| `complete.json` | Summary checksum published only after all PLY hashes agree |
