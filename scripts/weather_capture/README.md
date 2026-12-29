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

## Matched weather passes

The [variant controller](variant.py) stages a new single-condition job from the sealed rain installation. It keeps each new job's runtime, queue, retries, archive and signoff independent. Staging and checking do not start GTA. The simulator checks the priority order, the batch limit of 288, station exclusions, retry limits, rendering flags and the first batch's condition and pose file.

Use `variant.py stage <condition> <YYYYMMDD>` for subsequent passes of this expansion. It accepts `0630-foggy`, `1830-rain` and `2200-overcast`. The historical rain controller remains frozen. Staging makes a private copy of the skip list for the new condition.

The initial exclusions include the crash-prone tunnel and recorder exits in the rain omissions. A station with at least two attributed recorder exits across prior passes is also skipped, even if a recovery eventually succeeded. New closeouts save the current pass's actual exit counts, including recoveries. Staging reads matching local and archived closeouts for the same source map. It counts each pass once and ignores inherited omissions when totaling exits. Storage errors, launcher failures and stencil validation errors do not count as station crashes.

The fog pass uses `static-foggy-20261226` and the condition `0630-foggy`. Its original 37 exclusions remain in `catalog/plan`. The pinned revision in `catalog/route-v2` adds 05162, 08493, 18851 and 19808. The revised route has 18,522 eligible stations and 41 omissions on the full 18,563-station map. Two separate validation cases remain eligible at the end. A charged failure gets at most one retry. The dashboard excludes set-aside stations from the ETA.

The installed controller runs as `variant.py tick` under the signed-in user's scheduled task. For the already started December 26 fog pass, the task uses `route-v3/variant.py tick` to preserve the original installation, its signed inputs and the exact route-v2 exclusions. Newly staged jobs use the controller at their root. The existing Steam, battery, storage, deployment and recorder locks still apply. A hold or stop marker is respected at the next batch boundary. Final readback checks each saved pair and publishes the index, quality checks, omissions and coverage report under `catalog/closeout`. An omitted station never receives a receipt.

## Space-limited 22:00 overcast pass

The December 29 queue uses a separate scheduled task and the same priority order as rain and fog. These are the one-time setup commands for O16W.

```powershell
$python = '..\GTAGeo-O16W\.venv\Scripts\python.exe'
& $python -B scripts\weather_capture\variant.py stage 2200-overcast 20261229 --after-fog
& .\scripts\weather_capture\start-overcast.ps1 -Stamp 20261229
```

The task checks every three minutes and at login. It waits for the December 26 fog dispatcher to finish its final readback, matches the local report to the E: copy and verifies the index, quality report and omissions list. The controller combines the fog exit counts with earlier crash history and saves the effective exclusions in `fog-handoff.json` locally and under `catalog/plan` before starting GTA. The [overcast dashboard](http://127.0.0.1:8791/?weather=2200-overcast) shows the wait and subsequent progress.

Only this mode replaces the 80 GiB initial capacity check. Startup needs 64 MiB above the 2 GiB E: reserve for the plan. Each batch allows up to 288 stations at 8 MiB per station above the reserve. The writer also checks the actual bytes before each transfer. At the limit the job saves `capacity-pause.json`, disables its task and keeps verified receipts and any staged files for later resumption. A space pause produces no coverage signoff.

## Story Mode startup

The [weather startup guard](startup.py) starts its three-minute timer once the recorder identifies its own GTA process. A battery hold resets the timer. Selecting the first row hands control back to normal checkpoint monitoring. Capture retries wait 30 seconds and then at most 60 seconds. Storage interruptions retain their longer backoff. A failure before a station is selected never consumes a station attempt.

On Rockstar error 133, the launcher cannot verify offline play. The guard checks for evidence from the current offline launch before leaving through the recorder's normal cleanup. The dashboard shows the sign-in requirement. The task saves `startup-block.json`, releases the recorder and waits across restarts.

Sign in to the standalone Rockstar Games Launcher on O16W and leave it open without launching GTA. Closing it after signing in reproduced error 133 after the December 27 reboot. The scheduled task checks every three minutes. A fresh sign-in window transitioning to the main window or exiting cleanly allows one offline launch attempt. If the launcher log format changes, an operator who has confirmed sign-in can place the exact blocked session name from `startup-block.json` in `retry-startup` at the job root. That request cannot release a later session's block. Neither method changes Story Mode launch flags, clears holds or bypasses verification.

An offline check of the installed fog job uses the same Python environment as above.

```powershell
& $python -B -m unittest tests.test_weather_startup tests.test_weather_capture
& $python -B "$env:LOCALAPPDATA\GTAGeo\static-foggy-20261226\route-v3\variant.py" check
```
