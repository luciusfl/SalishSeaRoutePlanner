# Test results: the timing

Part of [Testing](../Testing.md): the results of the tests of [Timing](../Timing.md), in the order they were made (each with its date). Record a new result here, at the end.

**Sunrise/sunset (common.py)**
- Seattle 2026-12-16: 07:51 / 16:18 PST. 2026-06-21: 05:11 / 21:10 PDT. Both within a minute of published times.

**route.py**
- **Shilshole to Port Ludlow entrance**, 4 legs, departing 2026-12-16 08:30: ETA 3 h 37 min.
  - The Meadow Point → Point No Point leg gybes (TWA 142–164°): 11.8 nm sailed for 11.3 nm.
  - The depth check caught real problems with the hand-picked test waypoints, e.g. that leg clips Apple Cove Point.
- **Reverse direction**, departing at sunrise on 2026-12-17:
  - The upwind leg tacks: 13.8 nm sailed for 11.3 nm straight. That's a factor of 1.22, consistent with the formula at TWA ≈ 19° and beat ≈ 40.5° (1.24).
  - The wind source switched from HRRR to RRFS mid-morning, as expected for that lead time.
- **Nanaimo → Point Atkinson:** arrival after sunset was marked, and SSCOFS currents covered the whole crossing after the fix above.
- **Hood Canal Bridge crossing:** gybe pattern checked both ways, and the bridge reported once as an opening (pontoon) span.
- **Motoring rules, Shilshole → Echo Bay in three days** (planned 2026-12-18 for 19–21 Dec, light air 0–11 kn): with `--motor-below 5` the days took 6 h 39 min, 3 h 57 min and 8 h 11 min, every one arriving before sunset; with `--motor-sog 2` 9 h 42 min, 4 h 37 min and 8 h 24 min (motored 1.8, 10.0 and 4.1 nm where under sail the SOG would fall below 2 kn, a note per day), days 1 and 3 after sunset; with `--motor-sog 3` days 1 and 3 took 6 h 18 min and 7 h 42 min. The headwind rule showed in the notes as "at 5.5–6 kn" off Shilshole.

**Live test: Shilshole → Port Townsend**, planned on 2026-12-15 for 2026-12-16 08:00, 8 waypoints, ETA 13:04 (5 h 05 min). All HRRR wind, all SSCOFS currents.
- The first waypoint set failed the depth check at both ends (marina entrances below 20 ft); the start and end were moved off the entrances using NCEI grid depths, after which every leg passed.
- **Crosschecks done by hand and passed in with `--warn`/`--note`:**
  - NWS zone text: Small Craft Advisory for Admiralty Inlet (PZZ134).
  - NWS point forecast vs HRRR off Marrowstone Point: 16–23 kn g28 vs 22–34 kn g44.
  - SSCOFS vs NOAA station currents: off Bush Point they differ by more than 0.5 kn and ~30° in direction; off Marrowstone Point and Point No Point they agree.
- **Automatic warnings:** wind above 20 kn for 2.4 nm (peak 28 kn) and gusts to 37 kn were found by the script. They were listed per leg (8 lines) until merged into one line each.
- The route's wind (0.02° grid around each step) peaks lower than the HRRR point value at Marrowstone Point, so a point check where the wind is strongest is still worth doing.
- Page with the warnings box checked in a headless Edge screenshot; published as an artifact.

**Second run, same route: sailed track and static picture.** Same ETA (13:04).
- **Sailed track:** six gybing stretches came out as 2–4 gybes each, within 0.3 nm of the rhumb line. Every board passed the depth check on the first try. With all boards checked, the run took 2 min.
- **Static picture:** 1113 × 2000 px JPEG, 0.38 MB. The page is 6.0 MB.
  - Checked by extracting the picture from the page. Labels at the picture's edge were cut off ("…ay · 13:00") until they were kept inside the frame.
  - Headless Edge with scripts disabled (`--blink-settings=scriptEnabled=false`) wrote no screenshot, so the no-script view has not been seen as a whole page.

**Speed, Sequim Bay → Olympia** (the test route for timing: 41 legs, 92 nm, departing 2026-12-17 08:20, on this computer, which is old and slow; timed with cProfile and a timer per stage and per server):
- 235 s before the changes in ["Speed"](Performance.md) below; 51.8 s with the SSCOFS, prediction and depth sample caches empty (283 web requests), 39.8 s with them filled.
- Of the 51.8 s run, the web requests: NOAA tides and currents 109 requests 21.2 s, NCEI 41 requests 17.9 s, NWS point forecasts 24 requests 17.2 s, SSCOFS 75 requests 11.6 s, overlapping.
- Both runs gave the same report: ETA, 41/41 PASS, the two crossings (overhead cable 201.3 ft, gap +136.3 ft; Tacoma Narrows bridge 181.5 ft, +116.5 ft) and the anchorages.

- **Bridges with a charted clearance** (Skagit Island → Echo Bay, Mon 21 Dec 2026, with the 6 ft bridge margin): La Conner highway bridge, charted 74.8 ft, MHW 9.4 ft (La Conner), tide +8.0 ft at 09:17: 70.2 ft, 5.2 ft over the 65 ft air draft; the twin highway bridges 74.8 ft, +8.3 ft at 10:16: 68.5 ft, +3.5 ft; the overhead cable beside them, charted 71.9 ft, MHW assumed: 65.6 ft, +0.6 ft; the railroad swing bridge, 8 ft closed (the pilot's, the chart 7.9 ft): 1.6 ft, the span must open, with its opening rule under the table.

**No wind data**, 2026-12-19: Sidney → Nanaimo on Sat 9 Jan 2027, three weeks out, beyond the forecasts' 16 days: the whole passage timed at 5 kn (the Tartan 4100's `avg_speed_under_sail_no_polar`), 41.7 nm in 8 h 08 min, through Iroquois and Page Passages and Dodd Narrows under motor as usual; the note "No wind data for the whole passage, as the passage lies beyond the wind forecasts (16 days): Plan again once there is a forecast." (the speed is in the one Assumptions line, not repeated), no wind warnings, crosscheck or wave note, the anchorages rated unknown. The same route on Sat 2 Jan (14 days, GFS): the wind warnings with "(GFS, 14 days ahead: low confidence)", no wave note.

**Cross-current timed** (`over_ground`), 2026-12-19: SOG = √(VMG² − cross²) + along, checked on single values (6 kn with 1 kn across 5.92 kn, 2 kn 5.66, 5 kn with 3 kn across 4.0, 4 kn with 4 kn across the 0.2 kn floor; along only 7.0 and 3.0 for 5 ± 2) and on saved routes timed both ways on the same forecast: Shilshole → Port Townsend (the sample route, Sun 20 Dec, at most 1.1 kn across) 349.6 → 350.2 min, +0.6 min; Fort Worden → Echo Bay (Mon 21 Dec, `--motor-sog 2`, at most 0.8 kn across) +1.0 min, all of it in Rosario Strait.

**No motoring notes** (`line_notes`), 2026-12-20: the notes "<pass>: N nm timed under motor at 6 kn on the straight line through the pass" and "<leg>: … where there is no room to tack or gybe" left out (the user); the Assumptions line "Motoring at 6 kn in narrow passes and where there is no room to tack; slower into a headwind" stays, and the --motor-sog note ("Motored N nm …") too. Sequim Bay → Olympia, Mon 21 Dec 08:00, `--no-wind`, end to end: ETA Tue 02:17, Point Wilson, Admiralty Inlet and Tacoma Narrows on SSCOFS, Balch and Dana Passages on their stations.

**Motoring by itself to beat sunset** (`time_legs`, `made_good_kn`, `auto_motor_note`), 2026-12-25: Oak Harbor → Nanaimo day 3 motored 8.8 nm (1 h 28 min) below 2 kn made good, noted; Sequim Bay → Port Madison (Sat 26 Dec, 20–34 kn on the nose) stayed under sail, as motoring all the way would arrive later (17:48 against 16:46); days arriving in daylight unchanged. The proposal's note for a day none of whose departures arrives before sunset now says "the least time after sunset" instead of "the fastest that arrives before sunset".

**The boat and the settings passed in** (`tools/settings.py`), 2026-12-31: the tools before and after, on the same made-up tides (NOAA's tide server was failing): the 14 sample passages and 9 plans with options (`--motor-sog`, `--time-overhead`, `--speed`, `--sails 2`, `--motor-below` with `--motor-speed`, `--night-ok`, a powerboat twice, `--no-wind`): the whole JSON the same in all 23, and the run times too; boat, polar, depth, pathfinder and anchorages on their own print the same, and so does the line editor's check of the 40 stored pass lines. One rule put right that none of them meets: when the proposed departure is the one already timed but needs more motoring, the plan is timed again with it, so its table and the departure window agree.

**`--motor-below` alone** (`route.sail`), 2026-12-31: without `--motor-speed` it did nothing, though the Assumptions said she motors; now at the boat file's motor speed, with a case that failed before.

**Through the night into the next daylight** (`missed_sunset`), 2026-12-31: Shilshole → Olympia, Fri 1 Jan 2027 09:00, little wind and foul current, arrived Sat 12:28 after 27 h 29 min; as that is before Saturday's sunset it counted as arriving in daylight, and nothing motored. Counted from the first sunset after the departure: 22.4 nm motored, ETA Fri 22:03, and the notes say so. Nine cases (test_departure.py).
