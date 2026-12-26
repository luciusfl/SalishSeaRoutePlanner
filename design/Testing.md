# Testing

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md).


There is no automated test suite yet. Everything was tested by hand against the live services on 2026-12-15 and 2026-12-16, with forecasts for 2026-12-15 to 2026-12-19, unless a date is given. Forecast-based numbers will differ on any re-run; the checks below are about behavior, not exact values. Checked again by reading the code on 2026-12-16: the sunrise and sunset times, the polar value at 12 kn / 90°, the hazard list (92,524 features, 1.6 MB), the bridge and cable file (845 records, 185 with a clearance, none with a VERDAT) and the anchorage record counts below.

## Results
One file per design topic, in design/tests/. Before changing a tool, read the results files of the topics Design.md names for it (as for its design files); record each new result in the file of its topic, at the end.

| File | Results of |
|---|---|
| [tests/Boat.md](tests/Boat.md) | The boat and its polar (2 results) |
| [tests/Timing.md](tests/Timing.md) | The timing (9 results) |
| [tests/Weather.md](tests/Weather.md) | The weather sources (4 results) |
| [tests/TidesAndCurrents.md](tests/TidesAndCurrents.md) | Tides and currents (10 results) |
| [tests/Charts.md](tests/Charts.md) | Charts and depths (9 results) |
| [tests/Routing.md](tests/Routing.md) | The route finding and the passes (12 results) |
| [tests/Checks.md](tests/Checks.md) | The checks after the timing and the departure (8 results) |
| [tests/AnchoragesAndMarinas.md](tests/AnchoragesAndMarinas.md) | Anchorages and marinas (8 results) |
| [tests/Report.md](tests/Report.md) | The report, map page and PDF (24 results) |
| [tests/NoticesToMariners.md](tests/NoticesToMariners.md) | The Notices to Mariners (2 results) |
| [tests/Caching.md](tests/Caching.md) | Caching, servers and the background jobs (13 results) |
| [tests/Performance.md](tests/Performance.md) | The run times and the sample plans under the profiler (10 results) |

## Not tested yet
- Lines saved from the pass line editor page into its store and read back with lineeditor.py (only the empty store was read so far).
- `--grid bluetopo` / `--grid both` within a full route (BlueTopo was tested in depth.py only).
- `--motor-below` / `--motor-speed` on their own (`--motor-sog` and the headwind rule were tested on Shilshole → Echo Bay, 19–21 Dec 2026, see [tests/Timing.md](tests/Timing.md)).
- The interactive map page on a long route (only its static picture was checked).
- The map page on a phone-width screen.
- The PDF in real email apps and on a phone (only checked as a file); the PDF step on macOS or Linux (only Windows Edge so far).
- A server that answers slowly or now and then (only one that does not answer at all was made to fail, see "Servers down" in [tests/Caching.md](tests/Caching.md)).

## Re-running the checks
**The test plans** (the user, 2026-12-25: they replace the single test route, Sequim Bay → Olympia): every plan in SamplePlans/ (Sidney → Nanaimo, Shilshole → Port Townsend, La Conner → Spencer Spit, Shilshole → Echo Bay in two days, Oak Harbor → Nanaimo in three days, which touches most of the planner: both countries, Deception Pass, Mosquito Pass and Dodd Narrows, bridges, park buoys, minus tides, motoring), planned again from the prompt in its header ("Prompt: “…”", on a trip's summary page; `tools.map.prompt_of(pdf)`), made from those words as for a user's request, for the coming days, each day of a trip of several days on its own (`--day N`), each run under py-spy: `py-spy record --idle -r 50 -f speedscope -o <scratch>/<name>.json -- python -m tools.route ... --prompt "<the prompt>"`, then `python -m tools.profiles <name>.json --label sample-<From-To[-dayN]> --log` (.cache/run_times.md, local only). Output to the scratch folder, never over SamplePlans/. Read each plan through, not only its run time: a day taking far longer than its distance suggests, a note that contradicts the times, a via point the route only touches.

Quick smoke tests, from the project folder (each should finish without errors and show the behavior described above):

```
python -m pyflakes tools/*.py                              # after a code change: no "undefined name" (unused imports and variables are only tidying)
python -m tools.boat                                       # active boat and its settings
python -m tools.services                                   # every server's request settings, one line each
python -m tools.polar
python -m tools.wind 48.4 -123.0 --hours 3
python -m tools.currents 47.912 -122.527 --hours 4 --compare
python -m tools.tides 47.925 -122.68 --hours 6
python -m tools.depth 47.80 -122.46 47.81 -122.40          # deep water: PASS
python -m tools.depth 47.792 -122.485 47.796 -122.495      # near shore: FAIL
python -m tools.encupdates                                  # chart update check: 219 cells in the region, the latest issues
python -m tools.chs --at 48.858 -123.315                    # Active Pass: water
python -m tools.depth 48.9877 -123.5952 49.0126 -123.5901  # Porlier Pass, Canadian chart: PASS by NONNA, least 8.1 m
python -m tools.ecmarine 14305                              # Strait of Georgia south of Nanaimo: its warnings and issue time
python -m tools.marinas --near 48.1125 -122.7530             # Point Hudson: Point Hudson Marina, Port Townsend Boat Haven …
python -m tools.crawler https://www.portofbrownsville.org/  # the pages it reads: home, moorage, fuel dock, pump-outs, contact
python -m tools.anchorages --check-sources                 # Coast Pilot and PAC 201 editions; downloads only a new one
python -m tools.anchorages --near 48.10 -122.75 --time "<tomorrow> 13:00"   # 4 in Port Townsend Bay; Mats Mats is beyond 8 nm by water
python -m tools.route --depart "<tomorrow> 08:30" 47.7300,-122.4600,A 47.9150,-122.5100,B --no-depth
python -m tools.pathfinder "47.6795,-122.4115,Shilshole" "48.1125,-122.7530,Point Hudson"   # 4 waypoints, ~30.7 nm, all PASS
python -m tools.pathfinder "48.6510,-123.3960,Sidney" "49.1680,-123.9310,Nanaimo"   # Canadian charts: by Dodd Narrows on its line, ~41.8 nm, all PASS
python -m tools.pathfinder --build                          # paints every chart tile due; "24 painted" or "N already current"
python -m tools.prime --here                                # NOAA and CHS side by side, in the window; with the caches filled 0.5–1.5 min, "24 already current" (without --here it starts as its own process: --status)
python -m tools.chs --clearances                            # only when due (90 days): 260 requests, ~11 min; the Canadian bridges and cables
python -m tools.route --find --depart "<tomorrow> 08:00" "48.0625,-123.0408,John Wayne Marina" "47.0590,-122.8975,Swantown Marina" --pdf <scratch>/so.pdf   # timing test: about 1.5–2 min, both ends moved out of their pockets
```

When a tool changes, re-run its checks and update this section.
