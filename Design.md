# Design

These notes cover how the route planner's tools work in every gory detail, why they are built this way, how they are tested, and their limitations and constraints. Every source the tools fetch, with its address and rate limits, is listed in datasources.md. The rules themselves (vessel, minimum depth, TWA limits, report format) are in AGENTS.md and, in full, in instructions/; these notes explain the code that applies them. This file is the overview; the details are in the files of the design/ folder below.

The planner is for non-commercial use only (the user, 2026-12-27); README.md tells the users so. Nothing in the code enforces it, and there is no licence file.

## Python and its packages
uv runs every command (`uv run -m tools.route`; the user, 2026-12-26), the same way on Windows and on a Mac: it fetches Python 3.13 where there is none and keeps the packages in `.venv/`, in the versions of uv.lock.
- **pyproject.toml** names the packages. `required-environments` makes uv refuse a version that is not ready-made for Windows, for Macs with Apple's processor and for Intel Macs, so nothing is compiled on a user's computer. It does not look at the Mac's system version: rasterio 1.5 needs macOS 14 or 15, so a Mac gets 1.4.1, the last one for macOS 11 on both processors. Python stays at 3.13, as that rasterio has no package for 3.14.
- **`tools/__init__.py`** stops with the right command when a tool is run by a Python without the packages.
- **Starting a process of the tools** (`jobs.python_exe`: the background jobs, the profiled runs): on Windows the environment's python.exe is a launcher that starts the real one. The real one is started directly, with `__PYVENV_LAUNCHER__` naming the environment, as py-spy cannot read the launcher and its process id is not the job's. A job started so goes on when `uv run` ends.

## Routing algorithm

Two tools share the work:
- `tools/pathfinder.py` **finds** a route: waypoints from start to end through water at least the minimum depth (see ["Path finder"](design/Routing.md)).
- `tools/route.py` **times and checks** a route: it takes the waypoints, from the path finder (`--find`) or picked by hand, checks every leg for land and depth, and works out the ETA from wind, tidal current and the polar. Where a check fails, the agent moves a waypoint or adds one around the hazard and runs it again, until every leg passes.

The numbered sections follow a plan from start to end: 1 in Routing (with Passes and Bridges), 2–5 in Timing, 6 in Checks (with Departure and Bridges), 7 and 9 in Report (the map page in Map, the PDF in PdfAndTrips), 8 in Weather.

## The design files

| File | What it covers |
|---|---|
| [design/Routing.md](design/Routing.md) | 1. The path finder: search area, chart grid and tiles, point hazards, the search, waypoints |
| [design/Passes.md](design/Passes.md) | Narrow passes: their channels and stored lines, how the lines are made and followed |
| [design/PassList.md](design/PassList.md) | Each pass, US and Canadian: how its line was found, what it keeps, and the passes without a line |
| [design/Bridges.md](design/Bridges.md) | Bridges and cables: closed to the path finder when too low; in the plan the clearance at passing, the margin, pilot records, opening spans |
| [design/Timing.md](design/Timing.md) | 2–5. Legs and steps, the simulation (wind, boat speed, tacking and gybing, motoring, headwind, current, waves), the three passes, the polar |
| [design/Checks.md](design/Checks.md) | 6. After the timing: room for boards, turns, current either side, minus tides, water under the keel, survey grades, tidal gates, times past midnight |
| [design/Departure.md](design/Departure.md) | The departure: the window, ways through a shallow pass, the factors, the proposed departure, sunrise and first light, daylight |
| [design/Charts.md](design/Charts.md) | The depth check (ENC Direct, grids, Canadian waters, the local chart, hazards for the whole region, depth samples) and the Canadian chart land |
| [design/TidesAndCurrents.md](design/TidesAndCurrents.md) | Choosing the source per point and hour, SSCOFS, the stations in the narrow passes, tides and datums, stations by water |
| [design/Weather.md](design/Weather.md) | 8. The crosschecks, and the Environment Canada marine forecasts |
| [design/Report.md](design/Report.md) | 7. The per-leg table, 9. the warnings and notes |
| [design/Map.md](design/Map.md) | The map page: the chart, the header and the sections, what is drawn on the map (track, arrows, labels, pass boxes) |
| [design/PdfAndTrips.md](design/PdfAndTrips.md) | The PDF, its map pictures and label placement, printing, and the summary of a trip of several days |
| [design/NoticesToMariners.md](design/NoticesToMariners.md) | The Notices to Mariners section: the US and Canadian Coast Guard sources, the filter, the line, caching and outages |
| [design/Boat.md](design/Boat.md) | The boat file |
| [design/Anchorages.md](design/Anchorages.md) | Anchorages for shelter and park buoys: the records, the rating, the depth, the distance by water, in the plan |
| [design/Marinas.md](design/Marinas.md) | Marinas: the list, the pilots, the crawler of their web sites, in the plan; other VHF channels |
| [design/Caching.md](design/Caching.md) | What is kept in `.cache/`, for how long, chart updates, the first plan |
| [design/Servers.md](design/Servers.md) | Servers: request limits, time limits, retries, slow mode, what happens when one is down |
| [design/BackgroundJobs.md](design/BackgroundJobs.md) | The background download, the refresh of data due, the setup fill, what a Claude session opening starts |
| [design/Performance.md](design/Performance.md) | What makes a plan fast on this computer |
| [design/Security.md](design/Security.md) | What the planner may do on a computer, what it sends out, and the known risks |
| [design/Limitations.md](design/Limitations.md) | Known limitations |
| [design/Testing.md](design/Testing.md) | How to test, the checks of the single tools, what the samples do not cover, what is not tested yet, and the index of the results |
| [design/tests/](design/tests/) | The test results, one file per topic above (tests/Routing.md …); and [Replay.md](design/tests/Replay.md): whole plans tested from recorded web answers, without the internet, with outages made on purpose |

## Which files describe each tool

A change to a tool can make a sentence untrue in any file that describes it: read these, then search all of design/ for every name and figure the change touches (see AGENTS.md).

| Tool | Design files |
|---|---|
| route.py | Timing, Checks, Departure, Bridges, Passes, Report, Map, PdfAndTrips, Routing, Weather, TidesAndCurrents, Anchorages, Marinas, Charts, NoticesToMariners, Caching, Servers, Performance, Limitations, Testing |
| pathfinder.py | Routing, Passes, PassList, Bridges, Caching, Performance, Limitations, Testing |
| lineeditor.py | Passes, PassList, Testing |
| depth.py | Charts, Routing, Passes, Bridges, Checks, Caching, Testing |
| safewater.py | Charts, Routing, Testing |
| chs.py | Charts, Routing, Passes, Bridges, Caching, Servers, Checks, Performance, Map, Testing |
| map.py | Map, PdfAndTrips, Report, Checks, Passes, Testing |
| pdf.py | PdfAndTrips, Map, Testing |
| multiday.py | PdfAndTrips, Map, Testing |
| tides.py | TidesAndCurrents, Checks, Bridges, Routing, Testing |
| surge.py | TidesAndCurrents, Bridges, BackgroundJobs, Caching, Security, Testing |
| currents.py | TidesAndCurrents, Caching, Servers, Testing |
| gates.py | Checks, Departure, Passes, PassList, Timing, Anchorages |
| water.py | TidesAndCurrents, Charts, Checks, Map, Caching, Performance |
| stationmap.py | TidesAndCurrents, Routing, Caching, Performance |
| wind.py | TidesAndCurrents, Caching, Servers, Testing |
| crosscheck.py | Weather |
| ecmarine.py | Weather, Testing |
| anchorages.py | Anchorages, Bridges, Passes, Report, Caching, Testing |
| marinas.py, crawler.py | Marinas, Caching, Testing |
| boat.py, polar.py | Boat, Timing, Testing |
| covered.py, profiles.py | Testing, Performance |
| replay.py | tests/Replay, Testing, Security |
| settings.py | Boat, Timing, Departure, Testing |
| magvar.py | Report |
| sun.py | Departure, Testing |
| credits.py | Report, Testing |
| encupdates.py | Caching, Testing |
| notices.py | NoticesToMariners, Report, Caching, Servers, Limitations, Testing |
| common.py, services.py, retry.py, jobs.py, prime.py, refresh.py | Caching, Servers, BackgroundJobs, Performance, and the files of the tools that call them |
| profiles.py, progress.py, selftest.py | Performance, Testing |

## Units
The plan speaks one set of units, whatever each source uses: depths, heights and clearances in feet, distances in nautical miles, speeds in knots, directions in degrees (true inside the tools, magnetic for the headings to steer). Inside the tools, positions and distances are in metres; every conversion is a named function of units.py (`feet_from_metres`, `metres_from_feet`, `nm_from_metres`, `metres_from_nm`, `knots_from_ms`, `ms_from_knots`, and `feet_as_published` for a figure that comes with its unit), and no tool writes a factor out itself, which a test case checks: a multiplication where a division belongs makes a depth in metres one in feet.

| Source | Its unit | Converted |
|---|---|---|
| NOAA ENC (ENC Direct, `.cache/enc_clearances.json`) | depths (DRVAL1, DRVAL2, soundings, VALSOU) and clearances in metres | to feet for the plan; the boat's minimum depth goes to metres for the chart tests (in `depth.check_leg` and `pathfinder.find_route`, `common.charted_m`) |
| CHS ENC (chs.py) | the same S-57 attributes, in metres | as for NOAA |
| NONNA | metres above chart datum, negative below it | depth in metres, then feet |
| NCEI DEM, BlueTopo | metres above NAVD88 | feet, then the NAVD88 − MLLW offset of the nearest tide station (in feet) |
| NOAA tide predictions and datums | feet above MLLW (asked in English units) | none |
| CHS tide predictions and station heights (HHWLT) | metres above chart datum | to feet, still above chart datum |
| SSCOFS | m/s (u, v) | knots |
| NOAA current predictions | knots | none |
| CHS current predictions | knots (the IWLS phenomenon "wcs" declares `"unit": "kn"`; checked against the CHS tables, see [tests/TidesAndCurrents](design/tests/TidesAndCurrents.md)) | none |
| Open-Meteo wind and gusts | asked in knots (`wind_speed_unit=kn`) | none |
| NWS point forecast | knots | none |
| US Coast Pilot | feet, nautical miles | the anchorage records keep feet |
| Sailing Directions PAC 201 | metres | the anchorage records hold feet, converted when the records were written; the quote keeps the metres |
| Environment Canada marine forecasts | knots | none; the warning text is quoted as issued |
| Marina records (marinas.py) | Coast Pilot feet, PAC 201 metres, web sites feet or metres as written, OSM `maxdraft` metres unless marked ft | feet, at the source's datum (MLLW in the US, chart datum in Canada) |

- **Electronic charts are always in metres.** An S-57 ENC stores depths and heights in metres whatever its paper chart shows, so the old Canadian and US charts drawn in fathoms or fathoms and feet need no special case: the planner never reads a paper chart's units.
- **Datums differ, not only units.** NOAA depths and tides are above MLLW, CHS depths and tides above chart datum (LLWLT, below MLLW); depth plus tide is only added within one datum (see ["Tides and datums"](design/TidesAndCurrents.md)).
- **The chart images under the map** are drawn by the chart services, which choose the units of the soundings shown: both are asked for feet (display parameter `DisplayDepthUnits` 2, see ["The page and its chart"](design/Map.md)), and the map credits name the units, so a "6" on the US side and a figure on the Canadian side mean the same. A Canadian image that came back in metres is named so.
