# One-second first view for static daylight panoramas

The [first-view patch](../atlas-static-first-view.patch) applies to a private copy of the static-timing-v1 recorder with the existing hidden-player guard. It includes the shared first-camera setup from settle-v2. Use the original static-timing-v1 DataGenerator.cs as the input, even when reproducing a deployment that already has settle-v2.

On a static, map-based, ground-only panorama with an explicit center, the recorder activates the first cubemap camera immediately after native teleport and noclip restoration. The world and camera share a 1,000 ms hold. Other teleports keep the configured WaitAfterChange. The daylight template stays at 2,000 ms with 150 ms turns.

The previous panorama must still finish before the static guard runs and the scene freezes. The first view still requires three aligned frames. The camera is released on normal and exceptional exits. Each session records Stopwatch frequency and ticks for activation, end of hold, end of drain, freeze and first request in `freeze-timing.tsv`.

## O16W validation on 20 December 2026

The study covered 128 distinct previously verified sites, including all ten sites from the initial experiment. Each group followed one fixed route with 64 stations. The first group ran the two-second control first and the second group ran the one-second candidate first. The two builds differed only in the shared hold. Each capture used 18 views at 11:00 in EXTRASUNNY conditions with static-scene cleanup and zero wind.

| Measurement | 2 seconds | 1 second |
| --- | ---: | ---: |
| Verified captures | 128 | 128 |
| Median station interval, control first | 7.517 s | 7.157 s |
| Median station interval, candidate first | 7.519 s | 7.118 s |
| Pooled median station interval | 7.518 s | 7.145 s |
| Pooled mean station interval | 8.283 s | 7.669 s |
| Verified stations per hour during capture | 438 | 472 |

The candidate shortened 125 of 126 matched intervals. Median interval reduction was 4.96%, below the earlier 10% benchmark. Mean interval reduction was 7.41%. The verified rate uses elapsed time from first receipt to last within each session and excludes startup. All 80 transitions up to 35 m were faster, with a median paired saving of 0.41 s. The 39 transitions over 1 km saved a median 1.00 s. Short moves often spent part of the saved time waiting for the previous panorama.

All 256 captures verified with no retries or review flags. For each location we also compared the new two-second control with a previously verified two-second capture. The comparison used the first trial control at the ten original sites and the earlier production profile with the shared two-second settle at the remaining sites.

| Per-site averages | Two 2 s passes | 2 s against 1 s |
| --- | ---: | ---: |
| Shared-depth pixels with a range change over 1 m | 0.366% | 0.379% |
| Shared-depth pixels with any color channel changing by over 16 levels | 0.227% | 0.222% |
| Pixels whose depth validity changed | 0.00577% | 0.00561% |

All 128 sites met the image checks. The matched pairs shared at least 99.96% of valid depth samples, median absolute luminance changes never exceeded one level, and texture ratios ranged from 0.9897 to 1.0029. The largest increases in range differences involved foliage and water. The quality check passed and the separate speed target was missed. Both capture orders improved, and the pooled verified rate increased 7.9%. We recommend the shorter hold for this daylight profile.

The trial covers known-good daylight sites. It cannot rule out rare streaming problems, and it does not establish safe timing for other weather, aerial captures or locations awaiting crash recovery.

## Reproducing the recorder source

Use a private copy of the timing runtime. Keep the signed-off runtime and the game installation unchanged during verification.

```powershell
$env:GTAGEO_STATIC_TIMING_RUNTIME = "$env:LOCALAPPDATA\GTAGeo\static-daylight-20261219\runtime"
python -B -m unittest discover -s tests -p test_static_first_view.py
```

The test applies and reverses the patch in a temporary directory. It verifies both complete C# sources against their trial hashes after normalizing line endings. For the exact tested one-second profile, the two candidate sessions used the same files.

| File | SHA-256 |
| --- | --- |
| DataGenerator.cs (CRLF) | `d5f9d5bef15d59ebcb38152a0261567db8b8413615a30e837710e1052bbad7ab` |
| StaticSceneGuard.cs (CRLF) | `4ac5c472f8b0803ac427c4519f01550ea675554c94afff83293324ac41e0345a` |
| DataGeneration.dll (tested binary) | `46fdddd5a3c1cd248c23ab6dd5bba15826a3afe0aef999bd616bd52a14d5c3ef` |

The local study directory is `freeze-128-20261220` under the daylight run. Its `design.json` records the routes and reference hashes. Its `comparison.json` contains all per-site comparisons and timing samples. Use `python -B scripts/daylight_validation/freeze_128_score.py` on O16W to print a fresh comparison. It requires the closed study directories, the corresponding frozen controller and the original JXL archives on the local capture volume. The scorer reads those files without running the game. The site selection and dispatch tools are specific to the local job. No captures or compiled binaries are distributed here.
