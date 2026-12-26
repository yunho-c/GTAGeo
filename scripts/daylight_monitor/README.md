# O16W Street View weather monitor

[Open the dashboard on O16W](http://127.0.0.1:8791/). It runs locally and refreshes every ten seconds while the tab is visible. Closing a tab stops its polling. The server has no capture controls and no scheduled startup.

Select [daylight](http://127.0.0.1:8791/?weather=daylight), [06:30 fog](http://127.0.0.1:8791/?weather=0630-foggy), [18:30 rain](http://127.0.0.1:8791/?weather=1830-rain) or [22:00 overcast](http://127.0.0.1:8791/?weather=2200-overcast). Each link selects its own progress, map, history, previews and review lists. The original 4,256-station atlas has a separate count. A weather pass with no expansion queue shows the planned network at zero verified.

After a reboot, start the monitor from the GTAGeo repository in PowerShell.

```powershell
.\scripts\daylight_monitor\start.ps1
# Optional second listener for existing links to the rain dashboard
.\scripts\daylight_monitor\start.ps1 -Port 8792 -DefaultWeather 1830-rain
```

The launcher reuses a running instance. It defaults to the neighboring GTAGeo-O16W Python environment with pywin32. To run in the foreground for troubleshooting, use the following command and press Ctrl+C to stop the monitor.

```powershell
..\GTAGeo-O16W\.venv\Scripts\python.exe -B .\scripts\daylight_monitor\server.py --port 8791
```

## Reading the dashboard

- The total comes from the recorder's archived station count. The map and phase counts use unique verification events. Retried stations leave the pending list when verification succeeds. The 64 pilot stations are part of the 18,563 total.
- The rate uses up to 60 minutes of wall time, including delays. The ETA appears after ten minutes and at least ten verifications. It estimates time to archive the remaining stations and excludes the final checksum pass.
- The last hour chart shows five-minute counts. Hover over a bar for its count. Follow station zooms to the active station, or the last verified location when idle.
- Pink crosses mark distinct crash sites, including sites verified later. Purple diamonds mark stations still queued for recovery. A cross over a diamond means both apply. The two counts can overlap.
- Click a marker to inspect its surroundings. Either count opens a station list. Choose **Map** to locate a station or its road name to open the G14W planner. **Whole map** returns to the island view.
- Drag to pan. Scroll over the map or pinch to zoom at a location. The + and − controls zoom at the centre. With keyboard focus on the map, use the arrow keys, +, − and Home. Manual navigation stops automatic following and preserves your view across refreshes.
- Orange circles show the dispatcher's 100 m horizontal radius around each crash that triggered regional deferral. Selecting a trigger highlights its circle. The scale bar updates with zoom. Recovery can include additional stations on a held road segment or awaiting validation.
- The dispatcher updates `regions.json` at batch selection. New crash locations appear with its next update. The monitor removes verified stations from the recovery count during the batch, including stations deferred for validation. A dash means the selection is unavailable.
- The arrows browse the 16 most recent verified panoramas. Latest resumes automatic updates. Station links open the G14W planner and require access to that machine.
- Final readback progress updates in groups of 500. Completion requires the recorder's `expansion-complete.json` to confirm the entire plan. Quality flags can remain after verification.
- **Closed with omissions** means all archived files passed a separate final readback and the remaining stations were set aside. The original denominator stays visible. Purple diamonds and the **Omitted stations** list show those locations and their reasons.

The service uses `%LOCALAPPDATA%\GTAGeo\static-daylight-20261219` as the reference inventory. Each refresh discovers sibling `static-*/queued.json` jobs with the same source digest, station identities, positions, phases and archive parent. Each queue must declare a single supported condition matching its station plan. The newest queue for each weather is shown. The optional original-atlas totals come from `static-20261217`.

The server accepts a `weather` key on `/api/live`, `/api/plan` and `/preview/NNNNN.jpg`. Preview URLs also include the installed run name to keep the browser cache isolated. The service uses the local JPEG XL decoder on request and keeps up to four previews in memory. The optional road outlines come from the matching local planner export. The monitor only reads captures, receipts and recorder settings.
