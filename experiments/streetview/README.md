# Street View mesh gallery

[Open the local gallery](../../data/streetview-10/index.html) after building it. Choose **View in 3D** on a station. The gallery runs offline in a browser with WebGL 2 and gzip decompression support. Keep the collection directory together when moving it. All generated files stay under the local data directory.

| Control | Effect |
|---|---|
| Mesh | Shows the full indexed PLY in neutral lighting, with no textures or vertex colors. |
| Wireframe | Draws triangle edges over the shaded surface. |
| Textured | Loads the GLB preview, including cutout masks and normal maps. |
| Street view | Returns to the capture centre and the direction used for the Blender preview. |
| Overview | Fits the station geometry into an elevated view. |
| Drag, right-drag, scroll | Orbit, pan and zoom. On touch screens use one finger to orbit and two to pan or pinch. |
| Double-click | Focus on a surface. The pick uses the solid mesh. |
| R, left or right arrow, Escape | Reset the current camera, switch stations or close the viewer. |

The camera stays in place across shading changes. Vegetation and fences can look solid in Mesh and Wireframe because those modes show the triangles that carry the masks. Whole triangles crossing the 45 m search boundary can extend past it. Open ends are expected.

## Update an existing gallery

Use the [static geometry Python environment](../../static_geometry/README.md#setup) and Node.js with npm. Run from the repository root. The local ten-station collection already has the required exports, station table and capture records.

~~~powershell
$python = ".\data\static-tools\.venv\Scripts\python.exe"
npm --prefix experiments/streetview ci
npm --prefix experiments/streetview run bundle
& $python -m experiments.streetview.gallery data\streetview-10
~~~

The generator checks the station associations and source mesh hashes, then writes `index.html` and `viewer/`. Run the bundle command again after editing JavaScript. Use `--refresh` to rebuild cached preview assets after changing the encoder. Preview data uses separate local scripts for the mesh and textured model so the gallery works from a file URL without a server. A scene loads on selection. Only Textured mode requests the image data. The preview limits each image to 768 pixels on its longest side. The downloadable GLB keeps its original images.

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

The Python tests use synthetic data. The browser test requires a built gallery and Playwright Chromium. It opens the local page with networking disabled and checks each scene, all three shading modes, camera controls, navigation and a narrow screen.

~~~powershell
& $python -m unittest experiments.streetview.test_gallery
npm --prefix experiments/streetview exec -- playwright install chromium
npm --prefix experiments/streetview test -- "$((Resolve-Path data\streetview-10).Path)"
~~~
