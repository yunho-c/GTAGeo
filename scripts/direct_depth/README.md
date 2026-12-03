# Direct depth capture

GTAGeoDirectDepth is a D3D11 add-on for the full add-on build of ReShade. It observes GTA Legacy's four-color-target draws with a depth attachment. For a requested frame it copies the final qualifying draw's depth/stencil texture and vertex shader constant buffer, then reads sample zero and the presented RGB image. Projection comes from the reflected `rage_matrices.gWorldViewProj` variable and that draw's viewport. Direct frames require a square viewport, a single-sample RGB back buffer, and a D24S8 or D32S8 scene depth buffer.

## Build and run on Windows

1. Check out [the ReShade v6.7.3 SDK](https://github.com/crosire/reshade/tree/v6.7.3). Set the `ReShadeSDK` environment variable to the directory containing its `include` directory.
2. Use ReShade 6.7.3 with full add-on support in the Story Mode installation, with shader effects disabled. O16W's ASI loader can load the official x64 ReShade runtime as `ReShade.asi`. The add-on must be discoverable by that runtime. Confirm registration of `GTAGeoDirectDepth` in the ReShade log.
3. Set `GenerateDepth = true`, `ExportOpenCVCameras = true` and `DirectDepthMode = "compare"` in the configuration consumed by both the launcher and the game. Run the existing script build/deploy workflow. It builds `DirectDepth.vcxproj` and places `GTAGeoDirectDepth.addon64` in the GTA directory. The native project also builds independently with MSBuild, `Configuration=Release` and `Platform=x64`.
4. Capture a station into a fresh output directory. In compare mode each of the six ground faces and the overhead view has a paired RenderDoc capture. GTAGeo checks float32 depth and stencil pixel equality, projection coefficients, and the existing direct-RGB JPEG tolerance before acknowledging the view. Paired reference captures and decoded references occupy disk space and remain available for diagnosis.
5. `DirectDepthMode = "capture"` requests direct output without reference captures. If the final qualifying draw was missed or its surface is unsupported, the normal RenderDoc path can recapture the same camera. `DirectDepthMode = "off"` selects the original pipeline and is the default. `DirectPanoramaRgb` controls the twelve diagonal RGB views separately.

The requested hardware depth is saved as a single-channel float32 perspective EXR. The metric exporter uses the captured coefficients to calculate ground range and overhead axial depth in meters. A corrupt readback or an unsuccessful paired comparison leaves its input and a failure marker for inspection.
