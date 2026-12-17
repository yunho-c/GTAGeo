# O16W tiled geometry pilot · December 17, 2026

**Use the tiles as a reusable source and generate station PLYs on demand.** The four tile stores took 66.6% less space than independent regional builds of the repaired reference. Rebuilding all station files as well would give up the time advantage.

## Paired measurements

Each region used 32 training cameras, the same High settings, intact fragments, base interiors, a 45 m search radius and full material maps. Each tiled build included every 128 m square touched by the camera footprints. The regions covered 35 distinct squares. Each row is one paired run. Times are elapsed seconds for the readers alone, including process startup and source archive indexing. Storage is logical decimal GB, including the shared DDS files in each regional build.

| Area | Tiles | Station reader | Tiled reader | Speedup | Station GB | Tiled GB | Saved |
|---|---:|---:|---:|---:|---:|---:|---:|
| Los Santos and Del Perro freeways | 4 | 49.00 | 21.95 | 2.23× | 1.549 | 0.433 | 72.0% |
| Wild Oats and Whispymound | 8 | 60.53 | 31.53 | 1.92× | 1.847 | 0.561 | 69.6% |
| San Andreas and Alta | 8 | 56.10 | 34.12 | 1.64× | 1.737 | 0.621 | 64.2% |
| Abattoir and Elysian Fields | 15 | 53.18 | 39.77 | 1.34× | 1.912 | 0.736 | 61.5% |
| **Total** | **35** | **218.81** | **127.37** | **1.72×** | **7.046** | **2.352** | **66.6%** |

The profiles include different derived products. The station archive holds transformed position, normal and UV buffers, source attributes and indices, per-scene masks and High PLYs. The tile store holds source attributes and local indices once per archetype with placement transforms. Its geometry buffers occupied 422 MB versus 4,335 MB. Full tile coverage raised DDS storage from 1,091 MB to 1,695 MB by including extra objects. The four independent stores count cross-region duplicates on both sides. A single global store could share more data.

## Cost by use case

| From the game archives to the requested product | Seconds | Storage |
|---|---:|---:|
| Ordinary repaired station files, including High PLYs and readback | 303.65 | 7.046 GB |
| Verified tiled stores | 144.18 | 2.352 GB |
| Verified tiled stores plus all 128 High PLYs | 152.32 | 2.910 GB |
| Verified tiled stores plus all expanded rich station files and readback | 419.48 | 9.398 GB |

Once the tiles existed, writing all 128 PLYs took **8.14 s** in four batched processes. That includes opening the tile metadata and writing the PLYs. It excludes the separate accuracy audit. A single isolated query incurs its own process startup. The 1.99× speedup to tiles plus PLYs compares two ways to deliver the same visible meshes. The regular workflow also materializes rich station files. Expanding that full representation from the cache required **275.31 s** in addition to building and checking the tile stores. The benchmark discarded those temporary expanded copies.

## Agreement

All **238 distinct camera centres** produced identical High PLY SHA-256 hashes across **28,912,150 triangles**, including 209 cameras whose footprints crossed tile boundaries. The PLY comparison covers the header, compact positions, ordered triangle indices and group IDs. The geometry counts include overlap between cameras.

| Area | Build cameras | Additional cameras | Exact PLYs | Triangles |
|---|---:|---:|---:|---:|
| Freeways | 32 | 54 | 86 | 10,085,284 |
| Hills | 32 | 13 | 45 | 6,709,546 |
| Urban | 32 | 26 | 58 | 5,473,266 |
| Industrial corridor | 32 | 17 | 49 | 6,644,054 |

The 110 additional cameras did not contribute to tile selection. They include the 16 extra queries in the paired harness. The audit used 235 published reference PLYs and three fresh, isolated builds with the same repaired reader for stations 03306–03308, which were ahead of the running collector. All comparisons used training centres. No evaluation imagery was used.

The 128 build cameras also passed rich replay checks against the reference. Position, normal and UV buffers, source vertices, indices and mask files matched by checksum. Ordered group metadata and texture IDs matched, and DDS bytes were checked against their content hashes. Replay diagnostic counters differ. The fast export regression test covers a triangle about one micrometre beyond 45 m that initially rounded onto the radius in single precision.

## Interpretation and reproduction

Both methods wrote to local SSD scratch space at idle priority while the existing capture and extraction processes ran. Each case used a fresh output directory and a separate reader process for each method. Station extraction ran first for the freeway and urban batches. Tile extraction ran first for the other two. File caches were left intact. Timers exclude waits for memory, camera selection, comparisons against the reference, cleanup and publication of the live collector's catalogue. Background activity and cache effects can change the times. These four regional builds do not establish a map-wide speedup.

The target is the repaired station archive at `0913ecc`, including its original visibility rules. This is a reconstruction check against that reference. Camera-depth accuracy and model performance require separate evaluation. A map-wide deployment still needs bounded metadata loading and incremental publication.

See [the experiment guide](README.md) for commands. The local results under `data/static-tools/tile-pilot/primary` include `benchmark.csv`, `additional-cameras.csv`, and each region's `result.json`, `agreement.csv`, camera lists and reusable `world` directory. The paired CSV lists the first 16 extra queries. The additional-camera CSV contains all 110. The matching executable and source hashes are under `data/static-tools/tile-pilot/v2`.
