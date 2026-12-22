# Dedicated aerial survey

See [the completed 64-pair pilot](PILOT.md) for measured sharpness, timing, coverage and storage on O16W.

See [the map-wide orthomosaic and heightmap](MAPS.md) for the aligned rasters, offline viewer and rebuild commands.

This directory contains the five-view and nadir recorders, route generator, metric archive, comparison tool and north-up pilot renderer. The capture code uses the existing **O16W Windows installation** of GTA V Legacy, the direct RGB and depth runtime, the static daylight controller, and the pinned sync6 source profile on E. It builds a private copy under `%LOCALAPPDATA%/GTAGeo/aerial-pilot-20261222`. It does not patch the live daylight runtime or change the road routes.

## Completed 128 m survey · 22 December 2026

The production dataset is at `E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222`. Start with `preview.html` for five example sites. Use `catalog/frames.csv` for training or evaluation. Resolve each `directory` relative to the survey root. The original `2048/` directory contains just the first 288 nadirs. All **17,440 verified views** across **3,488 locations** are in `views/`, including those nadirs. The published files total 60.38 GB, excluding the retained originals and session evidence.

| Visit | Locations | Mean teleport and settle | Mean time through checkpoint |
| --- | ---: | ---: | ---: |
| Original nadir | 288 | 2.31 s | 2.99 s |
| Four missing obliques | 288 | 2.34 s | 4.75 s |
| All five together | 3,200 | 2.32 s | 5.53 s |

These are in-game timings on different parts of the route. The first launch through the final archive check took 7 h 03 min, including the profile change, retries, launches and background encoding. All eight interrupted locations were recovered. The first 288 nadirs passed through quality-100 JPEG before JPEG XL. The other 17,152 views used uncompressed color buffers. All depth came from the direct GPU path.

The average valid depth fraction was 99.77%. It fell below 90% in 108 views, reaching a minimum of 68.72% at station 3254 looking north. Filter on `valid` as needed and mask zero depth. See `catalog/summary.json` for timings, coverage and file sizes and `catalog/reprojection.json` for the sampled cross-view checks. The latter measure consistency across the same scene. They do not establish absolute depth accuracy.

## Flight design

The included `pilot-64.csv` fixes 32 camera locations across four blocks of 4 × 2 adjacent 128 m cells. Each location has a 60° and a 90° exposure. The second pass through each block reverses direction. The leading field of view alternates by block. The two resolution runs use the same file. Its `square_px` is the planning reference. The requested size comes from `--size` and the recorded size comes from the camera and decoded buffers.

For pitch S and full vertical FOV θ, set H = S / tan(θ / 2). The absolute camera Z is max(median surface + H, highest surface + 0.625 H), rounded up to the next centimetre. A level cell therefore spans half of the image. Tall buildings or terrain can raise the camera and make the footprint larger. The camera looks down at pitch −90°, roll 0° and yaw 0°. North is up. These are rectilinear perspective exposures. Orthographic products are computed later from axial depth.

`plan.py` reads the local 4 m V4 upper surface and both road catalogs. The positive-height mask excludes extreme offshore props and a suspended interior. The mask can omit low coastlines or contain inland water and foliage. Road counts indicate XY inclusion only. For a new output directory the planner emits the pilot and three independent land routes. Recreating the CSVs does not launch GTA.

```powershell
$py = "$HOME/GitHub/GTAGeo-O16W/.venv/Scripts/python.exe"
& $py -B scripts/aerial/plan.py data/aerial-routes-new
& $py -B scripts/aerial/run.py --build --plan scripts/aerial/pilot-64.csv --size 1024
```

The second command builds with MSBuild and prepares a fresh session. **Only `--capture` launches the recorder.** Python 3.11+ with NumPy, OpenCV with EXR, WMI and the installed recorder dependencies is required on this machine. The archive and analysis tools work separately from the game.

## Five-view production survey

Each 128 m grid location has five 2048 × 2048 perspective images with a 60° FOV. All cameras at one location share a centre. D points down with north up. N, E, S and W look toward the named direction at 35° from vertical (GTA pitch −55°). The centre ray of an oblique lands about 155 m away on flat ground at nominal altitude. **These turns reveal façades. Stereo baselines come from neighbouring grid locations.**

The controller visits up to 288 locations per launch in the planner's serpentine order. Each visit uses one teleport, a 1500 ms settle with the first camera active, one frozen scene and the Street View recorder's turn check (at least three aligned frames and 150 ms on turns). Direct RGB, depth and stencil are taken together on every exposure. Two outstanding readbacks are allowed. A station marker is published only after all requested directions have drained. Two background workers encode JPEG XL while the game moves on. The daylight execution-speed hint applies to the controller and its Python and codec processes on AC only.

From the repository root, initialize a **new** catalog after the build above. For an existing survey, skip initialization and reuse its pinned build. The controller checks the route, camera assembly, dispatcher's cooperative hold, shared capture locks and storage. Use the existing signed-in offline Story Mode session. The example assumes `$holdToken` owns the daylight hold and its dispatcher has paused.

```powershell
$root = 'E:/GTAGeo-data/road-runs/20m/aerial-five-new'
& $py -B -m scripts.aerial.multi $root --initialize data/aerial-routes-new/grid-128m.csv
& $py -B -u -m scripts.aerial.multi $root --capture --hold-token $holdToken --recover-steam
```

The capture command also resumes. It adopts verified original nadirs from `2048/`, processes closed flight checkpoints and orders only missing bearings at each location. Failed locations go behind unattempted locations. The optional `--recover-steam` can restart an idle Steam client when the GTA running flag stays set after exit. Place `stop` in the survey root to request a stop at a station boundary. A closed session keeps its route, camera metadata, static scene evidence, timings and logs. After processing, the controller releases only that view's temporary BMP, device-depth EXR and stencil buffers. The existing nadir archive stays intact. After game restoration, release only the hold you own.

With just the root argument the command counts archived views. `--verify` independently rechecks media hashes, plan and measured poses, then writes `catalog/frames.csv` and `catalog/complete.json`. The capture command runs this check automatically. `status.json` counts individual views. The flight checkpoint counts locations.

### Matched lighting and weather

Open `E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-1600-overcast-20261222/preview.html` to compare 20 flights at the same 32 locations. Choose a time under **Haze A/B**, then **95% vs 100%** to compare all five weather conditions. Switching weather keeps the selected strengths and A/B order when both are available. Otherwise the viewer pairs the lowest and highest available strengths. The original 11:00 Extra Sunny survey used full suppression. Its existing `1100-extrasunny` links still open that 100% reference.

Use **Haze results** to compare regions and camera angles across all 160 poses. The filter menu narrows the table to one pair of strengths across weather conditions. Choose a row to inspect that pair at the current station. Use **All 20** for a gallery, or pick A and B for a side-by-side view or a draggable **Swipe**. Click a thumbnail for B or Shift-click for A. Use the arrow keys for stations and D, N, E, S, W for direction. The URL records the current selection.

| Clock | Weather | Atmosphere | RGB |
| --- | --- | --- | --- |
| 08:00 | CLEAR | Preserved, 50%, 90%, 95%, 100% | JXL q90 |
| 11:00 | EXTRASUNNY | 95% | JXL q90 |
| 11:00 | EXTRASUNNY | 100% | JXL distance 0.5 |
| 16:00 | OVERCAST | Preserved | JXL distance 0.5 |
| 16:00 | OVERCAST | 50%, 90%, 95%, 100% | JXL q90 |
| 17:30 | CLOUDS | Preserved, 90%, 95%, 100% | JXL q90 |
| 20:00 | RAIN | Preserved, 90%, 95%, 100% | JXL q90 |

The viewer uses 1024² JPEG previews. **Source files** opens the original 2048² RGB, depth, stencil and camera metadata. The `catalog/lighting-views.csv` index lists the 3,200 source views. The 30,400 rows in `catalog/lighting-pairs.csv` cover all 190 pairs per pose, summarized in `catalog/lighting.json`. Metrics use the original decoded pixels. Grayscale change is the mean absolute difference on an 8-bit scale. Depth agreement is the fraction of jointly valid pixels within 250 mm of one another in axial depth.

For the 33 haze pairs, local contrast is the mean grayscale standard deviation over non-overlapping 32×32 patches with at least 95% of pixels agreeing in depth. Each patch uses only those matching pixels. The viewer and `catalog/lighting-haze.csv` report the percentage change in pooled mean contrast relative to the weaker filter. In `lighting-pairs.csv`, `original_patch_std` refers to the weaker setting, including 95% when comparing 95% with 100%. Clouds, rain and reflections can change between flights even over identical terrain depths. The original Extra Sunny and unfiltered Overcast images use a different RGB compression setting.

The original 11:00 vs 16:00 results remain in `catalog/comparison.csv` and `catalog/comparison.json`. All 160 camera matrices and intrinsics matched exactly. Mean per-image grayscale standard deviation fell from 56.7 to 28.8. Depth agreement was 98.73%, ranging from 95.63% on the coast to 99.99% downtown. Offshore waves changed, and haze reduced visibility in distant oblique views.

Use a separate root for each condition. Reuse the production grid to keep every station ID, camera altitude and bearing paired with a sunny reference. The following captures all five views at the 32 unique reference cells across the coast, downtown, hillside and mountain blocks.

```powershell
$grid = 'E:/GTAGeo-data/road-runs/20m/aerial-2048-128m-20261222/catalog/grid-128m.csv'
$root = 'E:/GTAGeo-data/road-runs/20m/aerial-overcast-new'
& $py -B -m scripts.aerial.multi $root --initialize $grid --condition 16:00 OVERCAST --pilot
& $py -B -u -m scripts.aerial.multi $root --capture --hold-token $holdToken --recover-steam
```

Omit `--pilot` at initialization for the entire grid. Use `--nadir-only` at initialization if only the downward camera is needed. The catalog pins these choices for all resumed flights. The full grid file remains unchanged for a pilot. Use `catalog/frames.csv` for the selected rows and join captures on `seq` and `face`.

Without `--condition`, the original 11:00 EXTRASUNNY preset suppresses fog. Explicit conditions use a frozen 24-hour clock and keep the game's atmosphere by default. Supported weather names are `EXTRASUNNY`, `CLEAR`, `CLOUDS`, `OVERCAST`, `SMOG`, `FOGGY` and `RAIN`. The controller checks each measured time and weather against the plan before publication and captures fresh RGB, axial depth and stencil in every direction. Static-scene controls and zero wind stay enabled. LOD, moving water and streaming can still change visibility. For evaluation, keep all variants of a location in the same spatial split.

For a new filtered flight, use a separate archive root and add `--fog-suppression-pct 90` alongside `--condition 08:00 CLEAR` or another supported time and weather at initialization. The integer setting ranges from 0 (off) to 100 (full strength) and controls GTA's `INT_NO_fogALPHA` modifier. The RGB quality setting is independent. The visible reduction in haze can vary widely. The recorder reapplies the requested strength at each station and checks the active modifier index before publishing the checkpoint. The station's `.fog` record and each view's `fog_modifier` contain the requested strength and observed index.

Rebuild the viewer from two or more completed five-view surveys with the same grid and reference cells. The builder checks the survey receipts, original media hashes, camera intrinsics and transforms. It writes derived previews under `lighting/`, updates the lighting catalogs and replaces `preview.html` in the output directory. The source surveys stay intact.

```powershell
$base = 'E:/GTAGeo-data/road-runs/20m'
$sun = "$base/aerial-2048-128m-20261222"
$sun95 = "$base/aerial-2048-128m-1100-extrasunny-fogcut95-20261222"
$morning = "$base/aerial-2048-128m-0800-clear-20261222"
$morning50 = "$base/aerial-2048-128m-0800-clear-fogcut50-20261222"
$morning90 = "$base/aerial-2048-128m-0800-clear-fogcut90-20261222"
$morning95 = "$base/aerial-2048-128m-0800-clear-fogcut95-20261222"
$morning100 = "$base/aerial-2048-128m-0800-clear-fogcut100-20261222"
$overcast = "$base/aerial-2048-128m-1600-overcast-20261222"
$overcast50 = "$base/aerial-2048-128m-1600-overcast-fogcut50-20261222"
$overcast90 = "$base/aerial-2048-128m-1600-overcast-fogcut90-20261222"
$overcast95 = "$base/aerial-2048-128m-1600-overcast-fogcut95-20261222"
$overcast100 = "$base/aerial-2048-128m-1600-overcast-fogcut100-20261222"
$clouds = "$base/aerial-2048-128m-1730-clouds-20261222"
$clouds90 = "$base/aerial-2048-128m-1730-clouds-fogcut90-20261222"
$clouds95 = "$base/aerial-2048-128m-1730-clouds-fogcut95-20261222"
$clouds100 = "$base/aerial-2048-128m-1730-clouds-fogcut100-20261222"
$rain = "$base/aerial-2048-128m-2000-rain-20261222"
$rain90 = "$base/aerial-2048-128m-2000-rain-fogcut90-20261222"
$rain95 = "$base/aerial-2048-128m-2000-rain-fogcut95-20261222"
$rain100 = "$base/aerial-2048-128m-2000-rain-fogcut100-20261222"
$surveys = @($morning, $morning50, $morning90, $morning95, $morning100, $sun95, $sun,
             $overcast, $overcast50, $overcast90, $overcast95, $overcast100,
             $clouds, $clouds90, $clouds95, $clouds100, $rain, $rain90, $rain95, $rain100)
& $py -B -m scripts.aerial.lighting $overcast @surveys --workers 2
```

### Using a production view

Each `views/aerial_NNNNNNN/{D,N,E,S,W}/` directory has `rgb.jxl`, `z_m.jxl`, `stencil.png` and `capture.json`. Use the libjxl tools configured in `scripts/atlas_media.py`. New production surveys encode uncompressed BGR8 color at **JPEG XL q90, effort 7** and pin `rgb_encoding` in the catalog. Catalogs created before this setting, including the sunny survey and overcast pilot, retain their original distance 0.5 on read and resume. Original nadirs are marked `nadir-jpeg100`. Street View settings are independent.

Depth uses **positive camera-axis distance**, quantized to the nearest millimetre, with zero for missing samples. JPEG XL losslessly stores vertically stacked low 16 and high 8 bit planes. Each publication decodes both JXL files, checks the color residual, compares every packed depth sample and validity bit, and checks the stencil and media hashes. The [map height tiles](MAPS.md#paired-jpeg-xl-map) use a separate signed encoding for absolute elevation.

```python
from scripts.aerial.views import read_view

bgr, z_m, stencil, camera = read_view(root / "views/aerial_0000001/N")
```

Here `root` is a Python `pathlib.Path`. For integer pixel centres `u,v` and positive depth `z`, compute `world = C + R @ (z * inv(K) @ [u,v,1])`. The first three rows of `camera_to_world` contain `[R | C]`. Camera axes are right, down, forward. World axes are east, north, up. The stored GPU projection describes the original device-depth conversion, already applied to `z_m.jxl`. For color sampled at depth pixels, use `ortho.rgb_coordinates` to account for screen-space lens distortion. Zero depth can occur over water and at the far edge of an oblique.

## Nadir pilot capture and resume

Use the signed-in Steam session with offline Story Mode available. While the daylight job remains unfinished, use its cooperative `hold` and wait for the dispatcher to report paused and the active batch to finish. Respect an existing hold. The runner checks the shared capture locks, GTA process, Steam running flag and daylight state before deployment. It never disables the scheduled task or performs an online activation. If Steam still lists the previous game after it closed, clear that state before the next launch.

Use a fresh archive root. Run the two commands separately, waiting for Steam to release GTA in between. This example uses a different destination from the measured pilot.

```powershell
$out = 'E:/GTAGeo-data/road-runs/20m/aerial-new'
& $py -B -u scripts/aerial/run.py --plan scripts/aerial/pilot-64.csv --size 1024 --capture --output $out
& $py -B -u scripts/aerial/run.py --plan scripts/aerial/pilot-64.csv --size 2048 --capture --output $out
```

The 2048 run uses [Rockstar's borderless window option](https://support.rockstargames.com/articles/2VjbVziQCiTiiVhDbmnexc/full-list-of-command-line-parameters-for-grand-theft-auto-v-on-pc) because the decorated window was clamped to 1934 × 1191 on O16W. The recorder fails on a resolution mismatch. Both runs use frozen 11 a.m. extra-sunny lighting, the static scene guard and zero wind. The 1500 ms settle includes the prepared camera's existing 1000 ms hold. The recorder captures synchronized RGB, depth and stencil with a measured camera. It drains the depth worker before publishing each `.ready` marker. It closes only the game process identified by the session PID and creation time. The atlas installer restores backed-up files after exit and preserves external changes.

Use `--first` for the 1-based starting row and `--limit` for the session length, at most 288. This supports bounded batches of any of the generated map routes. A `stop` file in the printed session directory ends the run at a station boundary. After an interruption, archive the complete checkpoints from the closed session and start a new session at the first missing row. Keep the entire plan unchanged. Conflicting captures from other sessions are rejected. Release only the hold you created after the game closes and the installation is restored.

```powershell
& $py -B scripts/aerial/archive.py $closedSession $out
& $py -B scripts/aerial/compare.py $out
& $py -B scripts/aerial/ortho.py $out --size 1024
& $py -B scripts/aerial/ortho.py $out --size 2048
& $py -B -m unittest discover -s tests -p 'test_aerial*.py'
```

## Products and interpretation

* Each resolution has a session manifest and `aerial_NNNNNNN` directories containing the original `rgb.jpg`, `stencil.png`, `z_m.exr`, and a checksummed file inventory in `capture.json`. The original camera metadata describes device depth. **The archived EXR stores positive axial metres, zero for missing samples.** It uses the per-frame GPU scale divided by device depth minus offset. World height for a nadir view equals camera Z minus axial depth.
* `comparison.csv` contains each verified pair. `comparison.json` summarizes frames by field of view and zone. The local `index.html` inspector loads original images relative to its directory. At 2× zoom, 2048 pixels display at one CSS pixel per source pixel. Camera records must agree within 1 mm and the intrinsic matrix must include the half-pixel correction when scaled. The global shift is a diagnostic from phase correlation.
* The edge test samples matched brightness transitions in common 1024 coordinates at 0.1 px intervals. It selects high-contrast, nearly monotonic edges with stable endpoints and matching midpoints. It divides each frame's median 10–90% width at 1024 by the corresponding width at 2048, then takes the median of frame ratios. The control simply enlarges 1024 with bilinear interpolation. The depth subset requires a signed jump of at least 3 m in the same direction at both resolutions, sampled 3 reference pixels either side after undoing RGB distortion. These are sharpness proxies. They do not measure the number of recovered objects or reconstruction accuracy.
* Timing fields in the capture record are cumulative milliseconds since the start of the pose. Use differences between consecutive in-session checkpoint timestamps for cadence. Launch, retries, final archive readback and mosaicking are separate.
* `ortho.py` handles complete 4 × 2 pilot blocks. The north-up output in `ortho/<size>/<zone>-<fov>` uses local metres with +Y north. PNG world files reference pixel centres. `surface_z_m.exr` is the highest observed surface. `height_span_m.exr` is highest minus lowest contributing view, with NaN for fewer than two observations. `view_count.png` records contributing views. `source.png` records the chosen RGB sequence or zero. The alpha channel in `rgb.png` marks color validity.
* A source pixel covers a local horizontal footprint bounded to two output cells on each side. The color selector prefers central, finer samples within 20 cm of the upper layer. It uses the project's two radial coefficients relative to half the rendered width for **both** FOVs. Unobserved pixels remain transparent. Vegetation, occlusion, LOD and vertical walls can cause disagreement. Inspect the masks before using these mosaics for training. Retain exact height and view provenance for evaluation separately from any coarse model input.
