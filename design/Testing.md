# Testing

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md).


The automatic check (`tools/selftest.py`) and the sample plans are run in a full test pass (below). Everything else was tested by hand against the live services on 2026-12-15 and 2026-12-16, with forecasts for 2026-12-15 to 2026-12-19, unless a date is given. Forecast-based numbers will differ on any re-run; the checks below are about behavior, not exact values. Checked again by reading the code on 2026-12-16: the sunrise and sunset times, the polar value at 12 kn / 90°, the hazard list (92,524 features, 1.6 MB), the bridge and cable file (845 records, 185 with a clearance, none with a VERDAT) and the anchorage record counts below.

## Results
One file per design topic, in design/tests/. Before changing a tool, read the results files of the topics Design.md names for it (as for its design files); record each new result in the file of its topic, at the end.

| File | Results of |
|---|---|
| [tests/Boat.md](tests/Boat.md) | The boat and its polar (7 results) |
| [tests/Timing.md](tests/Timing.md) | The timing (9 results) |
| [tests/Weather.md](tests/Weather.md) | The weather sources (6 results) |
| [tests/TidesAndCurrents.md](tests/TidesAndCurrents.md) | Tides and currents (14 results) |
| [tests/Charts.md](tests/Charts.md) | Charts and depths (17 results) |
| [tests/Routing.md](tests/Routing.md) | The route finding (6 results) |
| [tests/Passes.md](tests/Passes.md) | The narrow passes and their stored lines (11 results) |
| [tests/Bridges.md](tests/Bridges.md) | Bridges and cables (6 results) |
| [tests/Checks.md](tests/Checks.md) | The checks after the timing (1 result) |
| [tests/Departure.md](tests/Departure.md) | The departure (12 results) |
| [tests/Anchorages.md](tests/Anchorages.md) | Anchorages and park buoys (7 results) |
| [tests/Marinas.md](tests/Marinas.md) | Marinas (1 result) |
| [tests/Report.md](tests/Report.md) | The report (5 results) |
| [tests/Map.md](tests/Map.md) | The map page (13 results) |
| [tests/PdfAndTrips.md](tests/PdfAndTrips.md) | The PDF and the trip of several days (13 results) |
| [tests/NoticesToMariners.md](tests/NoticesToMariners.md) | The Notices to Mariners (3 results) |
| [tests/Caching.md](tests/Caching.md) | Caching (5 results) |
| [tests/Servers.md](tests/Servers.md) | The servers (6 results) |
| [tests/BackgroundJobs.md](tests/BackgroundJobs.md) | The background jobs (6 results) |
| [tests/Performance.md](tests/Performance.md) | The run times and the sample plans under the profiler (22 results) |
| [tests/Replay.md](tests/Replay.md) | How recorded web answers work, and their limits (no results) |
| [tests/Coverage.md](tests/Coverage.md) | How much of the code the tests run, and the largest gaps |

## Not tested yet
- Lines saved from the pass line editor page into its store and read back with lineeditor.py (only the empty store was read so far).
- `--grid bluetopo` / `--grid both` within a full route (BlueTopo was tested in depth.py only).
- `--motor-below` / `--motor-speed` on a real passage (a made-up one: test_settings.py; `--motor-sog` and the headwind rule were tested on Shilshole → Echo Bay, 19–21 Dec 2026, see [tests/Timing.md](tests/Timing.md)).
- The interactive map page on a long route (only its static picture was checked).
- The map page on a phone-width screen.
- The PDF in real email apps and on a phone (only checked as a file); the PDF, and everything else, on a Mac or Linux (only Windows so far).
- A whole plan with a server that answers slowly or now and then (a single request is: test_replay.py; whole plans were made with servers that fail every time).

## Re-running the checks
**A full test pass** (the user, 2026-12-26) is the test cases, the automatic check, then every sample plan. The last two run under the sampling profiler, always and without being asked (on a Mac without it, only timed), and their times are compared with the earlier ones kept on this computer; other trials need no profiler.

**The test cases** (`uv run --group test pytest`, tests/; the user, 2026-12-30; 2,103 in about a minute and a half, pytest): the rules one by one, each case with its own made-up input, so the answer is the same every time and at every limit. No network: `conftest.py` makes any connection beyond this computer an error, and `the_boat` is the one the answers are for, passed to what is tested. pytest is in a group of its own in pyproject.toml, so it is not fetched for planning. The safety rules came first:
- test_depth.py: the chart's depth areas, land, rocks, wrecks and soundings; the most detailed chart decides; the depth grid with a gap, a shallow point and its datum; no chart is never a pass.
- test_safe_water.py: the one rule for safe water at every depth a chart can write; and the same made-up chart, each kind of danger as a point, area or line, given to the leg check and to the path finder's grid, US and Canadian: the four must agree.
- test_chart_grid.py: the US charts painted for the path finder: every cell a shoal, land or a rock's 100 m reaches is closed, the most detailed chart decides, holes, no chart; and a real piece of chart around Blakely Rock (tests/data/, NOAA's answers cut to 30 x 30 cells, not for navigation).
- test_canadian_charts.py: the same for the Canadian charts, from objects with the service's own fields and text values, and the leg check on them; its answers kept still serve when it is down.
- test_chart_updates.py: a change in NOAA's feature counts makes the kept answers due, a layer read only since now does not; a hazard list without the obstruction lines is fetched again, not in a plan.
- test_chart_edges.py: a detailed chart laid over a coarser one, US and Canadian: it replaces the coarser only where it charts the whole cell, and the stricter counts where it ends within one.
- test_depth_grids.py: NCEI, BlueTopo and NONNA read: no value, another datum, a broken block or a server's error is never deep water.
- test_bridges_and_passes.py: the room under a bridge or cable at the tide of passing (US, Canada, lakes, floating, no tide, no clearance), the lower of chart and pilot; water in a shallow pass, an hour either side.
- test_departure.py: what rules a departure out, every limit of wind, gusts, slack and dark, safety before speed; which sunset an arrival missed.
- test_swinomish_and_deception.py: the two passes the user asked special care for, against NOAA's charts, tables and the Coast Pilot: every bridge and cable over them, the channel's 8.5 ft and the tide it needs, for other drafts and masts too, Deception Pass's slacks, flood and ebb, the pilots' cautions, and the pass south of Pass Island.
- test_proposals.py: the departure proposed and the window under the plan on a made-up passage: the fastest of equally safe ones, what is impossible passed over, days too short, timed to a pass's slack, the finished plan against its proposal.
- test_units.py: every conversion of units by its definition, there and back, and that no tool writes one out itself.
- test_shared_rules.py: rules written once and used in several places: an answer fetched page by page to its end (`common.every_page`), the box the hazards are asked for (`pathfinder._hazard_box`), the parts of a notice's area, and the station that publishes the heights needed (`tides._publishes`).
- test_pass_options.py: the ways through a shallow pass reached too late: earlier, motoring, or a night at anchor near it.
- test_gates.py: which tidal gates a track goes through, the slacks and the maximum round the passing, a station without predictions, critical passes, when each of the pilots' cautions applies.
- test_official_warnings.py: the NWS advisories and warnings by zone and time, a gale before or after she is there, the zones of known places, what is said when nothing can be read.
- test_plan_warnings.py: the plan's own warnings at their limits (wind, gusts, dark, depth, bridges, poor surveys), speed over ground, the motor below 2 kn made good and to beat sunset, tacks counted, the notes and the order of the report.
- test_refresh_cycle.py: every kept file with an age limit comes due, is fetched by something and has its fetch time in git.
- test_tides_and_currents.py: heights between the published tides, slack and strongest current, a station down or without predictions.
- test_currents.py: the model server's answer, the newest run with the hour, the nearest element, speed and set between two hours, an element fallen dry, a file or the whole server down; NOAA's and CHS's stations between two predictions, in a gap and where only slack and maximum are published (against NOAA's Tidal Current Tables), a pass's current kept in its pass, slack listed once.
- test_wind.py: the most precise model for each hour, between two hours, what is asked and counted of Open-Meteo, the wind kept from earlier plans (how old, how near), a broken store.
- test_crosscheck.py: every limit of the warnings: two forecasts that differ, wind against current, a wind that changes fast, a change of model; the NWS answer read by the hour.
- test_environment_canada.py: the border against every station and US marine zone, every Canadian anchorage and station against the official forecast areas, both sides of the lines between them, what a forecast page says, and a gale in one area only, followed to the plan and the choice of departure.
- test_tide_heights.py: the height at every hour from NOAA's and CHS's answers, datum and units, where two requests meet, every low water of a trip of days, the night's lowest tide, a failed station never replaced by another without a word, the reference levels of bridges, the minus tide note.
- test_sun.py: sunrise, sunset and civil twilight at three places on six days, within a minute of the US Naval Observatory's.
- test_anchorages.py: an hour's rating at every limit of wind, gusts and fetch, an open spot never above a sheltered one; the worst hour of the night, the depth at its lowest tide, the entrance on arrival; which boat a park buoy takes and what it helps; the way by water around land, through a narrow entrance, not through a pass the track does not take; which anchorages a plan lists; the records checked against the pilots.
- test_marinas.py: depths, radio channel, phone and fuel read from the pilots and a marina's own site (of a range the shallow end), the record made of them, and which marinas a plan lists or leaves out for the draft.
- test_multiday.py: a trip's summary: each day's figures, the night's stop and lowest tide, warnings; its PDF with every page and the right page numbers; the map pages.
- test_keel_and_lines.py: little water under the keel at the lowest tide on a leg, in US and Canadian water; a pass line drawn by hand is written only when every leg passes and the path finder goes through it, and an accepted exception keeps the shallowest depth found, read from what the checks really write.
- test_work_counts.py: how much work is done, counted instead of timed, so the same on every computer: water planned before is not painted again, nor for another boat; a tile is read once; open water is crossed without searching it. A test case never times anything: times are compared on the sample plans (tools/profiles.py).
- test_boat_file.py: every number of the Tartan's speed tables as written, between and beyond them; other owners' files; each value that can't be, or is not realistic, refused and named, in a boat file and a polar spreadsheet; real boats from a dinghy to a very large yacht are not refused.
- test_settings.py: every option of route.py arrives, nobody can change the settings, two boats and five ways to plan the same passage timed side by side give the times each has alone, each boat's own depth, and a powerboat never uses a polar.
- test_credits.py: the sources line names what a plan used and nothing else; the CHS tide notice in the licence's own words, on a plan that read its tides or currents and on no other.
- test_covered.py: the record of the coverage.
- test_replay.py: six whole plans made again from recorded web answers (Deception Pass, the Swinomish Channel, Haro Strait and Dodd Narrows among them), and 23 outages of one server or all, each of which must be named in the plan ([tests/Replay.md](tests/Replay.md)); the web code itself (`common.http_bytes`) against a server on this computer: redirects, a busy server, half an answer, no answer, an allowance used up.
- test_shelter.py: an anchorage's rating by wind and direction, a marina's depth.
- test_find_route.py: the whole path finder on made-up water, from the points given to the waypoints handed over: round shoals, the larger box, an end moved into deep water, a low bridge, a leg split where its check fails, the stored pass lines both ways, the names.
- test_low_bridges.py: which bridges and cables close the water for the mast, and whether a lagoon lies behind one.
- test_tiles_kept.py: a chart tile kept, due, painted from half the charts or with the server down; the 50 m and the pass depth only within a pass's channel; NOAA's hazard list fetched, kept and due.
- test_what_a_leg_touches.py: what a leg crosses or comes near, against a plain slow computation on random charts.
- test_chart_server.py: the chart server's answers read page by page, an error never an empty chart, the kept forms used only while their answers are; the bridges, the surveys and the depth grids' samples.
- test_pathfinder.py: the path stays in the water it is given, on random shoals, and no straight leg enters a closed cell.

They cannot show that a server has changed its answers, or that the parts work together: that is for the next two. The rule for new cases is in AGENTS.md.

**How much of the code they run** (`uv run --group test -m tools.covered`; the user, 2026-12-31; coverage.py): the share per file, against the last record, LESS when a file lost more than 1 point. Recorded in tests/coverage.json, in git as it is the same on every computer, unlike the run times. Nothing is kept when a case fails. Only the test cases, not the automatic check or the samples, which run more; tools/selftest.py is left out. A line run is not an answer checked.

**The automatic check** (`uv run -m tools.selftest`, 20 to 30 s; one check by name, `--list`): what the samples cannot show, that an answer is right and not only the same as before.
- Known answers:
  - legs over islands and shoals fail the depth check and deep ones pass (US and Canadian charts);
  - a bridge too low is gone round, the Hood Canal Bridge passed at its opening span, and no route is found where none exists;
  - a published tide and current;
  - sunrise and sunset;
  - the polar's table;
  - a beam reach's time by arithmetic;
  - a fixed speed (`--speed`) that wind and waves do not change;
  - the sail configurations (dead downwind only where it is allowed, a table that is empty, short or wrong refused, a polar spreadsheet still read; a spinnaker taken down where the wind first passes its limit);
  - shallow water the chart grades poorly surveyed or gives no grade;
  - the wind kept for when its server is down (the nearest, the newest, none past 3 days) and used again while recent;
  - a gale warning just before or after the passage;
  - wind against current as a warning or a note, never both, and its stretches and labels on the chart;
  - a warning on a trip's summary page not cut at "U.S.";
  - the NONNA licence's notice on a plan that uses that depth grid and on no other;
  - a plan's files compared with their usual sizes;
  - the age of kept data from the fetch times in git and this computer's own;
  - the minimum depth from the draft, and a contour or sounding charted at exactly that depth taken as deep enough;
  - a powerboat's cruising speed at every wind angle, without a word about sailing in her plan;
  - the choice of the departure and its reason, also when every one is ruled out;
  - the choice made again when the finished plan no longer fits it, and its warning with the plan's own times;
  - sunrise and first light tried on a day too short for the full hours, motored where needed;
  - every hour of a June day in the departure window;
  - what a Claude session opening starts again;
  - a depth grid with a gap;
  - the crossing point of a slanted cable;
  - the wording of a leg in a pass's channel;
  - a quiet plan (only the lines for the user on the console, everything in the log, an error shown);
  - a PDF with every word and link of its page (a table over several pages, a cell and a picture taller than a page, letters the main font lacks; no empty page at the end);
  - secure connections where Python finds no root certificates;
  - every tool set to print UTF-8 (`common.utf8_console`: Windows gives Python cp1252 when the output is piped, without →, − or ⚠).
- Servers failing, made in the run itself: the notices given up at the time limit and the reason named; a server's status believed while fresh and not after; a pass's channel painted without the Canadian charts, which must not be kept; a whole plan with every server answering 503, which must still be made and say what it lacks; the lowest tide overnight not known on a trip's summary, and an anchorage's Minus tide unknown, when the tide station gives none; a station that answers without predictions passed over for the next nearest.
- It uses the charts and predictions kept, so a first run in new water fetches them. A check compares with the median of its last 10 times (`.cache/check_times.json`, local only): SLOWER when over half as long again and by more than 2 s. A wrong answer ends it with exit code 1; a slower one is only reported.
- A new rule, or a mistake found, gets a test case in tests/ when its input can be made up, a check there when it needs the real charts, tables or a whole plan.

**The sample plans** (the user, 2026-12-25; the rule is in AGENTS.md):
1. Take the prompt from the plan's header, on a trip's summary page (`tools.map.prompt_of(pdf)`), and plan it as a user's request. The prompts name no date, only "tomorrow" or "2 days from now" (the user, 2026-12-26), so they always mean the coming days and never go out of date. A trip of several days: each day on its own with `--day N`, then tools/multiday.py.
2. Run each with `uv run -m tools.profiles --run sample-<From-To[-dayN]> -- tools.route ... --prompt "<the prompt>" --json FILE --pdf FILE --log FILE`: it records the run under py-spy, adds it to .cache/run_times.md (local only) and compares it with the last run and the median of the last 5: SLOWER when over 25 % and 5 s longer. It compares the sizes of the files written too (.cache/file_sizes.json, local only): BIGGER when over 25 % and 100 KB larger. Put a trip's days together the same way, `--run sample-<From-To> -- tools.multiday ...`. `--out FILE` keeps the profile, and `uv run -m tools.profiles FILE` shows where the time went.
3. Look for the cause of every SLOWER and BIGGER. Compare the departure, ETA, warnings and tables with the previous run's, and read the plan through (its text is in the log): a day far longer than its distance suggests, a note that contradicts the times, a via point the route only touches. A new forecast changes results too: rule it out before calling a difference harmless. After a change to tools/pdf.py or to what the page holds: `uv run -m tools.pdf --check <map page> <pdf>` on every sample.

**Covered by none of them,** so checked on their own when a change touches them:
- the background work: the background download, the chart fill, the refresh, the crawler, the pass line editor;
- other waters: Hood Canal south of Quilcene, the outer coast, north of Desolation Sound;
- other requests: `--motor-sog`, `--time-overhead`, `--legs`, another boat;
- rare cases, met only when the day's tide and weather bring them: no departure possible, a bridge too low all day.

The checks of the single tools, from the project folder (each should finish without errors and show the behavior described above):

```
uv run pyflakes tools/*.py                              # after a code change: no "undefined name" (unused imports and variables are only tidying)
uv run -m tools.boat                                       # active boat and its settings
uv run -m tools.services                                   # every server's request settings, one line each
uv run -m tools.polar
uv run -m tools.wind 48.4 -123.0 --hours 3
uv run -m tools.currents 47.912 -122.527 --hours 4 --compare
uv run -m tools.tides 47.925 -122.68 --hours 6
uv run -m tools.depth 47.80 -122.46 47.81 -122.40          # deep water: PASS
uv run -m tools.depth 47.792 -122.485 47.796 -122.495      # near shore: FAIL
uv run -m tools.encupdates                                  # chart update check: 219 cells in the region, the latest issues
uv run -m tools.chs --at 48.858 -123.315                    # Active Pass: water
uv run -m tools.depth 48.9877 -123.5952 49.0126 -123.5901  # Porlier Pass, Canadian chart: PASS by NONNA, least 8.1 m
uv run -m tools.ecmarine 14305                              # Strait of Georgia south of Nanaimo: its warnings and issue time
uv run -m tools.marinas --near 48.1125 -122.7530             # Point Hudson: Point Hudson Marina, Port Townsend Boat Haven …
uv run -m tools.crawler https://www.portofbrownsville.org/  # the pages it reads: home, moorage, fuel dock, pump-outs, contact
uv run -m tools.anchorages --check-sources                 # Coast Pilot and PAC 201 editions; downloads only a new one
uv run -m tools.anchorages --near 48.10 -122.75 --time "<tomorrow> 13:00"   # 4 in Port Townsend Bay; Mats Mats is beyond 8 nm by water
uv run -m tools.route --depart "<tomorrow> 08:30" 47.7300,-122.4600,A 47.9150,-122.5100,B --no-depth
uv run -m tools.pathfinder "47.6795,-122.4115,Shilshole" "48.1125,-122.7530,Point Hudson"   # 4 waypoints, ~30.7 nm, all PASS
uv run -m tools.pathfinder "48.6510,-123.3960,Sidney" "49.1680,-123.9310,Nanaimo"   # Canadian charts: by Dodd Narrows on its line, ~41.8 nm, all PASS
uv run -m tools.pathfinder --build                          # paints every chart tile due; "24 painted" or "N already current"
uv run -m tools.prime --here                                # NOAA and CHS side by side, in the window; with the caches filled 0.5–1.5 min, "24 already current" (without --here it starts as its own process: --status)
uv run -m tools.chs --clearances                            # only when due (90 days): 260 requests, ~11 min; the Canadian bridges and cables
uv run -m tools.route --find --depart "<tomorrow> 08:00" "48.0625,-123.0408,John Wayne Marina" "47.0590,-122.8975,Swantown Marina" --pdf <scratch>/so.pdf   # timing test: about 1.5–2 min, both ends moved out of their pockets
```

When a tool changes, re-run its checks and update this section.
