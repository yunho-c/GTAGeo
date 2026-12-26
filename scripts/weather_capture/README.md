# O16W Street View rain capture

This directory preserves the controller for the 18:30 RAIN expansion on O16W. The [weather dashboard](../daylight_monitor/README.md) tracks the separate expansion queues. Opening a dashboard or selecting a weather pass never launches a recorder.

## Capture inputs

The December 24 run used the existing local daylight installation and the [priority planner](../../experiments/daylight_priority/README.md). It used 18,525 ranked stations followed by 38 lacking daylight references. They share the same 18,563 station IDs and camera positions as the daylight expansion. The earlier 4,256-station atlas is disjoint.

The source snapshot retains the original paths and hash checks. During staging, `rain_run.py` ran from `data/coverage-20261218/o16`, with `proposed-order.csv` and `unscored.csv` in the adjacent `priority` directory. Under `%LOCALAPPDATA%\GTAGeo\static-daylight-20261219`, the dispatcher used these inputs.

| Installed path | Source |
| --- | --- |
| `daylight.py` | [Static controller and archive checks](daylight.py) |
| `daylight_regions.py` | [Regional recovery and failure accounting](../daylight_regions.py) |
| `daylight_workers_regions.py` | [Worker speed controls on AC power](daylight_workers_regions.py) |
| `yaw-test-20261221/P2/player_anchor.py` | [Hidden player placement during recovery](player_anchor.py) |

Staging copies a private runtime and controller, derives rain-specific scripts from those pinned inputs and verifies the approved timing profile. The compiled runtime, supporting evidence, station lists, media and deployment state remain on O16W. The PowerShell launcher targets the original Windows task and account. The historical queue is closed. A new pass needs its own run identity, condition, handoff and archive.

## Offline verification

The [runtime patch](static-rain.patch) applies once to a copy of the frozen `static-timing-v1` sources. It includes the hidden player guard, a one-second first-camera hold overlapping the teleport settle, and the prior stitch checkpoint after face six. The remaining camera turns retain their 150 ms wait. The 128-site speed study missed one texture threshold at station 10172. The repeat reproduced that difference and the user approved rollout with the exception recorded.

These checks use a temporary source directory and the installed job's offline queue simulation. They leave the game and Windows tasks alone.

```powershell
$python = '..\GTAGeo-O16W\.venv\Scripts\python.exe'
$env:GTAGEO_STATIC_TIMING_RUNTIME = "$env:LOCALAPPDATA\GTAGeo\static-daylight-20261219\runtime"
& $python -B -m unittest tests.test_weather_capture tests.test_daylight_regions tests.test_daylight_monitor tests.test_daylight_priority
& $python -B "$env:LOCALAPPDATA\GTAGeo\static-rain-20261224\rain_run.py" check
```

## Rain closeout

On December 26 the user chose to stop crash recovery with the original graphics settings. The [one-time closeout](close_rain_20261226.py) verified 55,578 files against receipts for 18,526 stations. It wrote a separate index, quality report, omissions CSV and `coverage-closeout.json` under `catalog/closeout-20261226` in the rain archive. The dispatcher retains the original 18,563-station plan and stop marker. Its full-coverage signoff remains absent.

The 37 omissions include 17 stations with recorder exits, 18 others in the crash-prone tunnel, one interrupted before checkpoint and one that failed stencil validation. The 68 review flags belong to archived stations and are separate from omissions.
