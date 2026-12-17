# Street View mesh gallery

[Open the local gallery](../../data/streetview-10/index.html) after building it. Choose **View in 3D** on a station. The gallery runs offline in a browser with WebGL 2 and gzip decompression support. Keep the collection directory together when moving it. All generated files stay under the local data directory.

The camera stays in place across mode changes. Use **1–6** to compare the same view.

| Mode | What you see |
|---|---|
| 1 · Geometry | Original indexed PLY with vertex normals computed from its triangles, under neutral lighting. |
| 2 · Authored normals | Same triangles with the extracted vertex normals. Invalid normals fall back to the computed ones. |
| 3 · Surface detail | Neutral shading with the GLB's authored normals, tangents, normal maps and cutout masks. Diffuse color is suppressed. |
| 4 · Height | Grayscale height maps, dark to light from low to high. Teal marks surfaces without a usable map. |
| 5 · Displacement | Experimental vertex offsets on a subdivided preview of the mapped surfaces. |
| 6 · Textured | GLB preview with color, normal maps and cutout masks. |

| Control | Effect |
|---|---|
| Wireframe or W | Toggle triangle edges in any mode. In Displacement the overlay follows the displaced triangles. |
| Find surface, Next surface | Inspect a mapped group close up. Distinct maps come first. |
| Mapped only | Hide surrounding geometry in Height and Displacement. Find surface enables this temporarily if other geometry blocks the target. |
| Strength, Flat, 1× | Vary displacement from −2× to +2×, restore the original geometry, or return to the trial strength. Scene peak reports the largest absolute offset in the preview. |
| Street view | Returns to the capture centre and the direction used for the Blender preview. |
| Overview | Fits the station geometry into an elevated view. |
| Drag, right-drag, scroll | Orbit, pan and zoom. On touch screens use one finger to orbit and two to pan or pinch. |
| Double-click | Focus on a triangle. Picking uses solid triangles even where a cutout is transparent. |
| R, left or right arrow, Escape | Reset the current camera, switch stations or close the viewer. The arrow keys adjust the slider when it has focus. |

Vegetation and fences can look solid in the geometry views because they show the triangles that carry the masks. Whole triangles crossing the 45 m search boundary can extend past it. Open ends are expected.

## Inspecting height and displacement

For a quick comparison, open Vinewood Blvd, press **4**, choose **Find surface**, then press **5**. Compare **Flat** and **1×** on the palm trunk. Try Integrity Way for masonry and Popular St for the rail bed. Across the ten stations, 70 material groups in nine scenes have usable single-layer grayscale height maps. Buccaneer Way has none, so both inspection modes display the authored surface and disable displacement.

The preview follows the [mesh detail experiment](../mesh_detail/analyze.py). It samples the original scalar maps bilinearly at repeating UV0 coordinates. Each vertex moves along its interpolated unit normal by `strength × heightScale × (sample − midpoint)`. The midpoint is `−heightBias` for DPM and `0.5` for PXM. Negative strength reverses the direction. At zero the viewer switches back to the original triangles and authored normals.

The generator shares edge midpoints within each indexed patch and adds finer triangles near the inspection points. Resolution varies with the triangle budget. The trial scale is uncalibrated and gaps can open at material or UV seams. Treat the relief as a visual experiment. All reference geometry, downloads, range maps and depth metrics stay unchanged.

## Update an existing gallery

Use the [static geometry Python environment](../../static_geometry/README.md#setup) and Node.js with npm. Run from the repository root. The local ten-station collection already has the required exports, station table and capture records.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
npm --prefix experiments/streetview ci
npm --prefix experiments/streetview run bundle
& $python -m experiments.streetview.gallery data\streetview-10
~~~

The generator checks station associations, source hashes, PLY vertex order and winding, then writes `index.html` and `viewer/`. Run the bundle command again after editing JavaScript. Use `--refresh` to rebuild cached preview assets after changing the encoder.

Each scene loads on selection. The browser requests the PLY, normals, height data and displacement preview separately as needed. Surface detail and Textured share a GLB preview with images limited to 768 pixels on the longest side. Height uses the full decoded scalar maps. The downloadable GLB keeps its original images. All preview data uses local scripts so the gallery works from a file URL without a server.

## Reproduce the collection

[selection.csv](selection.csv) records the ten distinct pilot stations and inspection cameras. Yaw is clockwise from GTA +Y, pitch is positive up, and focal length is in millimetres on a 36 mm sensor. An empty sun offset uses the default Blender inspection light. The original results covered 1,252,965 exported triangles with 94.72% pooled agreement within 5 cm across 47,976,297 eligible pixels. This daylight selection is separate from the foggy benchmark.

To reproduce the exports, prepare the local Legacy reader and JPEG XL decoder as described in the static geometry guide. Install the npm dependencies and bundle above. Supply a separate Python with Blender 4.5 bpy and NumPy, the static pilot root containing `station-XXXXX/daylight/capture.json` and its JPEG XL pair, and an empty output directory. The following example uses the local pilot and Blender environment used in the experiments.

~~~powershell
$pilot = "$HOME\Documents\GTAV\static-pilot-20261216"
$blender = ".\data\mesh-probe\quality\blender\Scripts\python.exe"
$output = "data\streetview-rebuild"
& $python -m experiments.streetview.collect $pilot $output --blender-python $blender
& $python -m experiments.streetview.gallery $output
~~~

The collector verifies the station IDs, distinct centres, original image checksums, pose and review flags, actor counts and stencil histograms. It builds the full-resolution reference, checks each GLB, reopens the packed Blender scenes and checks oriented triangles and packed images. The station table links each scene to the copied captures, PLY, original GLB, Blender project, render and range map. The ZIP contains named GLBs and their station mapping. Supply an alternative selection CSV with `--selection` when collecting a subset.

## Tests

The Python tests use synthetic data to check attribute alignment, height sampling, subdivision and source integrity. The browser test requires a built gallery and Playwright Chromium. It opens the local page with networking disabled and checks each scene, all six modes, wireframe, displacement and its zero setting, camera controls, navigation and a narrow screen.

~~~powershell
& $python -m unittest experiments.streetview.test_gallery
npm --prefix experiments/streetview exec -- playwright install chromium
npm --prefix experiments/streetview test -- "$((Resolve-Path data\streetview-10).Path)"
~~~
