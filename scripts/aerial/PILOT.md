# Aerial pilot results · O16W · 22 December 2026

**Use 2048² at 60° for urban and residential coverage.** A uniform 2048² survey makes sense if the extra storage is available. A 1024² pass remains useful for terrain where the sharpness difference was small. The four blocks sample deliberately different scenes. Their average is not weighted by land area.

The pilot captured all 64 poses twice, with RGB, axial depth, stencil, calibration and scene metadata. The archive is in `E:/GTAGeo-data/road-runs/20m/aerial-pilot-20261222`. Open `index.html` there to compare the originals at the same scale. Pose 27 shows roof edges, road arrows and parking lines. The CSV and JSON files give per-pair results and aggregate measurements. The recorder did not start a map-wide survey.

## How much sharper?

| Block | Poses | Matched edge samples | Sharpness ratio | Samples across ≥3 m depth steps | Sharpness ratio there |
|---|---:|---:|---:|---:|---:|
| Coast | 16 | 12,807 | 1.16× | 2,315 | 1.35× |
| Downtown | 16 | 26,631 | 1.25× | 8,138 | 1.61× |
| Hillside | 16 | 18,192 | 1.15× | 3,654 | 1.41× |
| Mountain | 16 | 6,179 | 1.04× | 1,630 | 1.07× |
| All | 64 | 63,809 | 1.15× | 15,737 | 1.35× |

The ratio is the median across poses of the 1024 edge width divided by the 2048 width in common coordinates. Larger means sharper. Median widths were 2.37 and 2.05 reference pixels across all edges. At 63 of 64 poses, native 2048 improved median edge sharpness. A bilinear enlargement of the 1024 image produced a median ratio of 0.97×. The matched-edge test favors strong transitions already visible at both sizes. It cannot count newly visible features or establish downstream reconstruction accuracy. Depth discontinuities include trees and other structures as well as buildings.

All measured camera pairs passed the pose and half-pixel intrinsic checks. The largest estimated global RGB shift was 0.17 reference pixels. The median fraction of shared valid depth pixels agreeing within 1 m was 97.75% after averaging each high-resolution 2 × 2 patch. This is cross-resolution consistency. Neither depth map is an independent ground truth.

## Speed and storage

| Measurement | 1024² | 2048² |
|---|---:|---:|
| Mean interval between saved frames | 2.758 s | 3.357 s |
| Median interval | 2.756 s | 3.246 s |
| 90th percentile | 3.063 s | 3.941 s |
| Throughput during capture | 1,305/h | 1,072/h |
| First to last frame, 63 intervals | 173.7 s | 211.5 s |
| Start to first frame | 97.8 s | 85.5 s |
| Successful launch through closure | 277.4 s | 302.4 s |
| Approximate archive write duration | 16 s | 52 s |
| 64 archived frame directories | 250.5 MB | 884.0 MB |
| 3,488 frame directories at pilot sizes | 13.7 GB | 48.2 GB |

Rendering four times as many pixels took 21.7% longer per checkpoint and used 3.53× the archived frame storage. Capture intervals include moving, settling, GPU readback and decoder completion. Archive durations are estimated from file creation timestamps. The 2048 archive overlapped part of the 1024 map processing. Storage uses decimal units and excludes raw sessions, summaries and maps. Raw views for the two runs took 334 MB and 1.32 GB. Retaining all high-resolution raw sessions on C would need about 72 GB for the planned map. Move verified sessions to a larger volume between batches.

At the measured mixed-FOV cadence, 3,488 poses would take about 2.67 or 3.25 hours of continuous capture. With a 10% allowance for re-flights and 120 seconds for each of 14 sessions, the estimates rise to 3.41 or 4.04 hours. These estimates exclude postprocessing and prolonged interruptions. Replaying the observed archive costs serially would add roughly 15 or 47 minutes for 3,488 frames.

The low-resolution pass ran first. Each resolution used one successful session and the same route, with a 1500 ms settle. Two failed offline activation attempts and a rejected 1934 × 1191 window preceded the high-resolution pass. Steam was restarted between launches when its running flag stayed set. A separate unmodified Story Mode activation and a borderless 2048 window resolved these issues. All captures ran offline. The timings describe these successful runs on this host, with possible cache, window mode and background load effects.

## Camera and map checks

Each block covers a 512 × 256 m rectangle. Both resolutions use a 128 m pitch. On level terrain the footprint is 256 m square and the nominal sample pitch is 25 cm or 12.5 cm. The actual median of frame-level depth divided by focal length was 26.05 cm or 13.03 cm. Raising cameras for tall structures made downtown substantially coarser. At 2048² the downtown median was 19.95 cm at 60° and 28.76 cm at 90°.

| Pilot maps | Valid color | At least two views | Overlap with >1 m height spread |
|---|---:|---:|---:|
| 1024² at 60° | 97.79% | 81.48% | 7.38% |
| 1024² at 90° | 96.81% | 78.14% | 8.06% |
| 2048² at 60° | 97.79% | 81.33% | 6.75% |
| 2048² at 90° | 96.73% | 77.89% | 7.25% |

Values average the four blocks equally. Height spread is computed among overlapping cells only and can include true occlusion. The north-up previews retain transparent gaps and source IDs. Higher resolution alone did little to change coverage. Revisit occluded sites with offset views if those gaps matter. Near edges and vertical surfaces inspect the per-pixel masks before using the maps as conditioning data.

The radial correction was checked against depth discontinuities on 16 alternating downtown and hillside frames at each resolution. Scaling the existing screen-space correction from −0.2 to 1.8 in 0.1 increments gave the strongest mean RGB gradient at scale 1.0 for both FOVs and resolutions. This is a local alignment check. The original JPEGs are unchanged.
