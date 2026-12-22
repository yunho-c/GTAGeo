# Map-wide orthomosaic and surface height

The survey root is `E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222`. Use [the paired JPEG XL catalog](#paired-jpeg-xl-map) for aligned RGB and metric surface tiles. The original GeoTIFFs remain available for analysis. Open `orthomap/index.html` to pan, zoom or compare the two layers offline. Keep `tiles/` beside the page. The viewer uses JPEG previews and reports the mean surface height of the 1 m cell under the pointer to 0.1 m.

For the lossy JPEG XL trial, open `orthomap/jxl/index.html`. This page compares ten locations from the source raster and the two decoded exports using lossless PNG previews. Drag any panel to pan, zoom with the wheel, or choose **Error ×8** to inspect the absolute difference in each color channel. The viewer's `samples/` directory is optional for training.

## Survey results · 22 December 2026

The surveyed cells contain 3,657,433,088 pixels at 12.5 cm. All 3,488 nadirs were used. Of 13,952 obliques, 13,951 were checked for gap recovery. Station 3's south-facing camera was skipped because all nearby gaps lay to its north.

| Product | Nadir coverage | Additional pixels from obliques | Final coverage |
| --- | ---: | ---: | ---: |
| Color | 99.684% | 9,460,765 | 99.943% |
| Height | 99.882% | 3,274,358 | 99.971% |

The measured elevations range from −12.07 to 805.15 m. Cells 695 and 746 contain the largest gaps, over a lake near X 1088 m, Y −640 m. The source views have no depth returns there. The remaining 3,486 cells each have more than 98% color coverage. Small gaps can also occur at tall structures and vegetation. Coverage quantifies the availability of measurements. Positional accuracy requires a separate check.

## Aligned products

The rasters are north-up in GTA V local metres. X increases east, Y north and Z up. Bounds are X [−3456, 4224] and Y [−3712, 7808]. Pixel (column i, row j) has centre `(−3456 + (i + 0.5) p, 7808 − (j + 0.5) p)` at pitch p. No Earth datum or EPSG code is assigned. A reader must support tiled Zstandard-compressed GeoTIFFs and BigTIFF for the large files.

| File under `orthomap/` | Pitch | Contents |
| --- | --- | --- |
| `orthomosaic.tif` | 0.125 m | 61,440 × 92,160, uint8 red, green, blue and alpha |
| `surface_z_m.tif` | 0.125 m | Float32 absolute surface elevation in metres |
| `support.tif` | 0.125 m | Two uint16 bands for dominant RGB view and number of nadir height observations |
| `orthomosaic_1m.tif` | 1 m | 7,680 × 11,520, arithmetic mean of valid colors in each 8 × 8 block and a validity alpha |
| `surface_z_m_1m.tif` | 1 m | Float32 mean of valid heights in the same block |
| `cells.csv` | 128 m | Coverage, height extrema and pixel checksums per station |
| `verified.json` | Survey | Source index hash and aggregate statistics after readback |

**The heightmap is a digital surface model.** Roofs, vegetation, bridges and other visible surfaces can contribute. The GPU can report geometry below the water surface. Negative heights are legitimate. Height is NaN for an unobserved cell. RGB alpha is 0 where no usable color was observed and 255 otherwise. A location can have measured height without color. All rasters are masked to the 3,488 planned 128 m grid cells. Coverage statistics use those cells as their denominator. The rectangular file bounds also contain unsurveyed ocean.

In the first band of `support.tif`, zero means no color. A positive value is the one-based data row in `catalog/frames.csv`, excluding the header. It encodes `(station − 1) × 5 + direction` with 1–5 for D, N, E, S, W. The RGB source is the largest-weight contributor where nadirs were blended. The second band counts all nadirs with depth support before oblique filling, including ones that disagree on elevation. Zero with a finite height indicates an oblique recovery. For matched conditioning signals, mask non-finite heights and transparent RGB separately. Spatially separate training and evaluation regions to avoid leakage from overlapping cameras.

## Construction

1. Read the verified frame index and validate pose, calibration and media digests. Project axial camera depths into neighboring map cells. Each nadir observation covers a bounded horizontal pixel footprint. The upper measured layer wins where surfaces overlap. No triangles span gaps between buildings and streets.
2. Reproject the selected surface into the calibrated color images with the survey's radial correction. Blend only contributions within 20 cm of that upper layer. Weights favor near-vertical, finer samples and taper at image edges. A 12.5 cm grid preserves the nominal nadir sampling density. Actual resolving power varies with flying height and terrain.
3. For pixels lacking color, test north, east, south and west obliques from nearby camera centres. Reject rays beyond about 50° from vertical and check the inverse projection against the original depth pixel. Existing nadir elevations stay fixed. A recovered color must agree with that elevation within 20 cm. Where height is missing, select the highest populated 20 cm interval, then favor better viewing geometry, keeping the measured floating-point height.
4. Produce the paired rasters, internal overviews and a separate 1 m aggregation. Read each survey window back from each file and compare its bytes against the pre-export checksum. Check the coordinate transforms, missing-data semantics and survey footprint.

## Read a window in Python

```python
from pathlib import Path
import numpy as np
import rasterio
from rasterio.windows import from_bounds

root = Path("E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222/orthomap")
with (
    rasterio.open(root / "orthomosaic.tif") as image,
    rasterio.open(root / "surface_z_m.tif") as surface,
):
    window = from_bounds(-128, -896, 0, -768, transform=image.transform)
    rgba = image.read(window=window)
    z = surface.read(1, window=window)
    valid = (rgba[3] != 0) & np.isfinite(z)
    transform = image.window_transform(window)
```

## Paired JPEG XL map

The default catalog is `orthomap/jxl/tiles.csv`. Each row gives the survey station, 128 m bounds, valid-pixel counts and three paths relative to `orthomap/jxl/`. Keep the root `manifest.json` and the three layer directories with this index. The optional q80 comparison and HTML previews can be omitted from a training copy.

| Column | Directory | Pixels per tile | Contents |
| --- | --- | ---: | --- |
| `rgb` | `q90/` | 1024 × 1024 | 12.5 cm RGBA, q90 RGB and exact alpha |
| `height` | `height/12.5cm/` | 1024 × 1024 | Signed surface Z in metres |
| `height_1m` | `height/1m/` | 128 × 128 | Mean valid Z in each 8 × 8 block, computed before quantization |

The 3,488 cells occupy 2.752 GB of JPEG XL image data in total. RGB accounts for 807.3 MB, detailed elevation for 1,889.8 MB, and the coarser elevation for 54.4 MB. Relative to the corresponding TIFF blocks at the same resolution, the height layers use 63.1% and 59.3% less space. The maximum storage error was 0.5 mm at both scales. RMS error was 0.0134 mm for detailed elevation and 0.2823 mm for the 1 m means. All valid and missing positions matched the source grids.

The reader needs NumPy, OpenCV and the configured `djxl` binary. It reads the JPEG XL files directly. Use the coarse layer as a lower-resolution conditioning input. Keep the color and elevation masks separate.

```python
from pathlib import Path
import numpy as np
from scripts.aerial.jxl_map import read_pair

tiles = Path("E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222/orthomap/jxl")
rgba, surface_m = read_pair(tiles, 625)
valid = (rgba[..., 3] != 0) & np.isfinite(surface_m)
_, coarse_m = read_pair(tiles, 625, coarse=True)
```

**Height encoding.** `jxl-height-mm24-v1` stores absolute GTA world Z. Round metres to the nearest integer millimetre, ties to even, then add 8,388,608. Reserve code 0 for missing samples and reject values outside ±8,388.607 m. A true elevation of 0 m has code 8,388,608. The top half of the uint16 image contains the low 16 bits, and the bottom half contains the high 8 bits. JPEG XL Modular stores these planes losslessly at effort 7. Only rounding changes elevations, by at most 0.5 mm. This bound describes storage error relative to the input, independent of the accuracy of the reconstructed surface.

For an external decoder, widen both planes to signed 32-bit integers before combining, mask code 0, then subtract the bias and divide by 1000. `scripts.aerial.jxl_height.unpack_height` takes the stacked uint16 array and returns float64 metres with NaN for missing positions. The Street View range decoder interprets the integer differently and must not be used to recover elevations.

The raster build now exports the paired catalog automatically. Pass `--tiff-only` to `scripts.aerial.rasters` for a raster-only build. To generate missing layers and validate a completed map separately, run `python -m scripts.aerial.jxl_map PATH_TO_ORTHOMAP`. Existing layers must match the original cell checksums and grid. The paired index always selects q90. To export just heights into a fresh directory, run `python -m scripts.aerial.jxl_height PATH_TO_ORTHOMAP OUTPUT_DIRECTORY`.

## JPEG XL color tiles

The full-resolution color exports are in `orthomap/jxl/q80/` and `orthomap/jxl/q90/`. Each directory is independent. Keep `tiles.csv` and `manifest.json` with the images. The manifest records the local coordinate system, grid and quality settings. The CSV maps each station to a filename, bounds in metres, valid-pixel count, quality measurements and checksums. The station number refers to the 128 m map cell. Color in that cell can come from several source cameras.

### Trial results on O16W

| Format | 3,488 cells, image data only | RGB RMSE, 8-bit | Median read per cell |
| --- | ---: | ---: | ---: |
| Original Zstandard TIFF blocks | 6,939.2 MB | Reference | 8.0 ms |
| JXL q80 | 485.7 MB | 3.93 | 17.2 ms |
| JXL q90 | 807.3 MB | 2.81 | 17.8 ms |

Sizes exclude overview levels, indexes and previews. Both JPEG XL sets preserved the original alpha masks exactly. Errors compare decoded colors with the full-resolution orthomosaic over all 3,655,345,266 valid pixels. In the 48-cell sample, mean absolute error in high-contrast grayscale transitions fell from 6.80 at q80 to 3.36 at q90. This measures image fidelity only. For detailed crops, q90 is the preferred compact copy.

The sample took one cell from each of 48 equal-frequency bins of compressed source size. It contained 2,165,615 horizontal or vertical adjacent pairs where both pixels were valid and the original grayscale difference was at least 32. The read test used two shuffled passes after warmup, returning contiguous RGBA arrays. Rasterio used four GDAL threads with the GDAL block cache disabled. Imagecodecs decoded JXL with four threads. See `jxl/comparison.json` for sample details and `jxl/validation.json` for the timings.

### Using the tiles

Each JPEG XL image covers 128 × 128 m at 1024 × 1024 pixels. RGB is lossy, with libjxl effort 7 and quality 80 or 90. The fourth channel stores an exact validity mask. Ignore RGB wherever alpha is zero. Surface heights and support bands remain in the aligned GeoTIFFs. For example, this reads a single station from the survey above and the matching surface window.

```python
import csv
from pathlib import Path
import numpy as np
import rasterio
from rasterio.windows import from_bounds
from scripts.aerial.jxl_tiles import decode

root = Path("E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222/orthomap")
folder = root / "jxl/q90"
with (folder / "tiles.csv").open(encoding="utf-8", newline="") as stream:
    row = next(r for r in csv.DictReader(stream) if r["seq"] == "625")
rgba = decode((folder / row["file"]).read_bytes())  # height, width, RGBA
bounds = [int(row[k]) for k in ("west_m", "south_m", "east_m", "north_m")]
with rasterio.open(root / "surface_z_m.tif") as surface:
    window = from_bounds(*bounds, transform=surface.transform)
    z = surface.read(1, window=window)
valid = (rgba[:, :, 3] != 0) & np.isfinite(z)
```

To repeat the color comparison separately, run the following command from the repository root in the map environment. Use a fresh output directory for a new source or encoder. The exporter reads only the source color raster and verification metadata. It checks each cell against its original pixel checksum and validates the decoded alpha, dimensions and RGB error. It then rechecks file digests before writing the final index and manifest for each quality. Omit `--quality` for the default q90 export.

```powershell
$root = 'E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222/orthomap'
& $py -B -m scripts.aerial.jxl_tiles $root "$root/jxl-new" --quality 80 90 --workers 3
```

## Rebuild

Use Python 3.12, NumPy, OpenCV, Numba, Rasterio and the libjxl tools used by `scripts/atlas_media.py`. The tested versions include NumPy 2.5.5, Numba 0.68.1 and Rasterio 1.5.2. OpenCV 4.14 supports the legacy EXR tests. The map-only workflow also works on OpenCV 5.1 without EXR. The map stages run offline without opening the game.

From the repository root, set `$py` to the Python executable in that environment. Use separate work and export paths with sufficient free space for approximately 37 GB of nadir tiles, sparse patches and the final files. Use a fresh work directory for changed projection parameters. Each stage reads the previous stage's completed files.

```powershell
$survey = 'E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222'
$work = "$survey/new-map-work"
$out = "$survey/new-orthomap"
& $py -B -m scripts.aerial.mosaic $survey $work --workers 3 --width 14
& $py -B -m scripts.aerial.oblique $survey $work --workers 4
& $py -B -m scripts.aerial.rasters $survey $work $out
& $py -B -m scripts.aerial.map_view $out
& $py -B -m unittest discover -s tests -p 'test_aerial*.py'
```

The first two stages checkpoint complete cells and donor stations. Repeating either command reuses those checkpoints. The raster stage refuses to overwrite a partial export without a completed write receipt. Use a fresh output directory in that case. The viewer can be regenerated from verified rasters alone. To test a subset, supply the same `--cells 655 656 657 658` selection to the first three commands.
