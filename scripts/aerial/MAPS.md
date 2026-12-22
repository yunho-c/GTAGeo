# Map-wide orthomosaic and surface height

The survey root is `E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222`. Open `orthomap/index.html` to pan, zoom or compare the two layers offline. Keep `tiles/` beside the page. The viewer uses JPEG previews and reports the mean surface height of the 1 m cell under the pointer to 0.1 m. Use the GeoTIFFs for analysis.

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
