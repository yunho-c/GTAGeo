# GTAGeo coverage review

Open [coverage-review.html](coverage-review.html) in a browser with JavaScript enabled. The file includes all 160 scenes and their display samples. No build, server, login or network connection is needed for the report. Only the Inspector links require G14W.

The four examples from the screenshots appear first. The default comparison uses the captured-depth crop and 10% cutoffs on the current 144 scenes. Use the scene selector for the four examples, train, test, historical or complete set. The class counters incorporate the search and review filters. Select **Near cutoff** for scenes within one percentage point of either threshold. The score plot includes all classes in that filtered set.

Drag to rotate, Shift-drag to pan, scroll to zoom and use **Top** to judge horizontal offsets. Toggle individual layers below the view. The **NW wall** button in Bay City locates the [measured patch](../facade.json). The four example Inspector links use the rounded free-camera parameters and panoramas from the screenshots. Other links use the scene's default panorama. See the [study methods](../README.md) for measurement boundaries.

Use **Confirm** or **Relabel or note** to record a conclusion for the active reference. To work through a queue, filter to **Pending** before confirming. The bracket keys move through the list. Browser storage can be temporary or disabled for local files. Use **Export CSV** to retain your work before closing or moving the report. The export includes the generated proposal, the review at its original cutoffs, and any note. The report never writes to the Inspector or changes meshes.

## Rebuild

In the G14W study directory at `/mnt/YunhoStrgExt4/BuildRomeResults/GTAGeo_SceneCoverage_20261211`, place `spatial.py` in `report/` and run the following against the frozen study and expansion.

```sh
PYTHONPATH=. nice -n 10 ../GTAGeo_Expansion_20261211/venv/bin/python -Bu report/spatial.py
```

From the local report directory, pass the resulting `report/geometry.json` to `python3 build.py /path/to/geometry.json`. The builder reads the parent study's results and summary. It checks all 40 scope, reference and cutoff combinations at 5%, 10%, 15% and 20%.

The preview uses 36,000 random solid samples per original mesh with a deterministic seed per scene. The crop uses the corresponding subset. Depth cells are sampled separately by their over-coverage flags for the two references. Each coordinate triple occupies a little-endian 32-bit word with 11 bits east, 11 north and 10 up. All geometric tests and scores precede sampling for display and quantization. The number of visible dots varies with zoom, occlusion and layer choices. Use the measured fractions for comparisons.
