# Salish Sea Route Planner

Plans sailing passages anywhere in the Salish Sea (Puget Sound, Hood Canal, Juan de Fuca, the San Juan and Gulf Islands, the Strait of Georgia to Desolation Sound). This file has the rules most tasks need. The full rules are in instructions/, and you must read the file a task needs before doing it:

| File | Read before |
|---|---|
| instructions/Planning.md | making a plan: what you do, and every passage rule (depth, minus tides, anchorages, marinas, air draft, motoring, tacks and gybes, proposed departure and the departure factors table); how route.py works each out is in design/ |
| instructions/Report.md | changing what a plan shows or how: report order, warnings, notes, departure window, tidal gates, map page, sample plans, PDF and email |
| instructions/Tools.md | using a tool's less common options, or changing a tool: every tool's commands and options and what is left to you, and what .cache/ holds (in git or local only, how long it is kept) |
| instructions/Sources.md | anything about wind, currents, tides, charts or depths: which source to use when, the models' ranges, the depth-check method |
| instructions/Install.md | installing or setting up the planner ("Install the Salish Sea Route Planner", INSTALL.md) |

## Vessel
- The boat is described in its file in boats/: draft, air draft, minimum depth for course lines, anchorage margin, pass margin, length, motor speed, and its speed (a polar spreadsheet next to the file, or `avg_speed_under_sail_no_polar`). Read the active boat file before planning; its notes are part of these instructions. `python -m tools.boat` shows the active boat; `--list`, `--use NAME` (writes boat.txt, local only); every tool takes `--boat NAME`. Now: "boats/Tartan 4100.md" (Chance).
- New boat: copy "boats/Tartan 4100.md" to boats/<Boat name>.md, change its Value column, then `python -m tools.boat --use "<Boat name>"`.
- "Draft", "air draft", "minimum depth" below are the boat file's; numbers in brackets are the Tartan 4100's (draft 6 ft, air draft 65 ft, minimum depth 20 ft, anchorage margin 4 ft, pass margin 6 ft).

## Setup
- Python 3.13 or newer with requirements.txt. Check with `python -c "import rasterio, numpy, tzdata, openpyxl, PIL, pypdf"`; if that fails, `python -m pip install -r requirements.txt`. All data comes from public web services (no API keys).

## Working on the tools
- Reusable scripts are in tools/. Use them instead of writing new code, and improve them when they fall short. Put new reusable routines in tools/, one-off scripts in the session's scratch directory. Run from the project folder (`python -m tools.route --help`). Times without an offset are Pacific local time.
- When a change alters behavior described here or in instructions/, update that text in the same change.
- Before the first change to a tool in a session, read Design.md and every design file its table names for that tool (Limitations.md and Testing.md always, and the results files in design/tests/ of the same topics), and read them again after the conversation is summarized. Then search all of Design.md and design/ for every name and figure the change touches and update each place. Re-run the checks the design files list. Read datasources.md before changing anything that fetches data.
- Testing a change: plan every sample in SamplePlans/ again from the prompt in its header ("Prompt: “…”", on the summary page of a trip of several days; read with `tools.map.prompt_of(pdf)`): the plan is made from those words, as for a user's request, and they are passed again with `--prompt`; a trip of several days day by day with `--day N`), for the coming days, each under the profiler (tools/profiles.py, see design/Testing.md) to catch a slowdown or a plan gone wrong. The output goes to the scratch directory; the samples themselves are rewritten only when asked (instructions/Report.md).
- .cache/ is in git, except the local-only parts (.cache/enc/ chart answers and the others listed in instructions/Tools.md). Never commit .cache/enc/. Commit refreshed cache files together with .cache/fetch_cycle.json. Don't delete the hand-written records: anchorages.json, passes.json, bridges.json, mooring_buoys.json, marinas_added.json, VHF.json.

| Script | Use |
|---|---|
| tools/route.py | The plan: `python -m tools.route --depart "YYYY-MM-DD HH:MM" "lat,lon,Name" ... ` (or `--date` for sunrise). Common options: `--find` (route via pathfinder), `--propose`, `--zone PZZnnn`, `--warn`, `--note`, `--prompt`, `--pdf FILE`, `--map FILE`, `--json FILE`, `--legs`, `--assumptions`, `--motor-sog 2`, `--night-ok`, `--time-overhead PCT`, `--no-depth`, `--no-wind`. Rebuild only the look: `python -m tools.map route.json --pdf plan.pdf -o map.html`. |
| tools/pathfinder.py | Finds the route on a 75 m grid of the charts keeping the minimum depth; `--build` paints due tiles. |
| tools/prime.py | Fills the chart caches (setup), as its own process (`--status` shows how it and the background download are doing); `--background` downloads the chart outlines and map pictures of the whole region slowly in the background at idle priority (`--stop` ends it); builds the station maps when a station list changed. |
| tools/lineeditor.py | Pass lines drawn by hand: `build` makes the editor page (high-resolution chart per pass, click to place waypoints), `check FILE --apply` checks the drawn lines (depth, route through) and writes them into .cache/passes.json. |
| tools/map.py | PDF and map page from route.py's JSON. |
| tools/multiday.py | A trip of several days: the summary page, one PDF and one map page from the day plans' JSON. |
| tools/boat.py, polar.py | Active boat; polar speeds. |
| tools/wind.py, crosscheck.py, ecmarine.py | Wind (HRRR → RRFS → GFS); model vs NWS crosscheck; Environment Canada warnings. |
| tools/currents.py, tides.py, gates.py | SSCOFS / station currents; tide heights and datums; tidal gates. |
| tools/depth.py, encupdates.py, chs.py, water.py, stationmap.py | Leg depth and clearance check; chart update check; Canadian charts; distance by water; nearest station by water, read from a map. |
| tools/anchorages.py, marinas.py, crawler.py | Anchorages and park buoys; marinas; marina web sites. |
| tools/notices.py, magvar.py, services.py, retry.py, jobs.py, refresh.py, profiles.py, common.py | Notices to Mariners; magnetic variation; server limits; every retry (one in a plan; the background download waits for a server); jobs run as their own process at idle priority; the refresh of data due, which plans use as kept (the background download runs it); profiling; HTTP, caching, Web Mercator (`merc`, `unmerc`), `position_link()`. |

## Area and positions
- A place name that exists in the Salish Sea and elsewhere means the Salish Sea one (Quartermaster Harbor off Vashon Island, not the one in Virginia).
- NOAA (stations, charts, BlueTopo, Coast Pilot) covers US waters only. In Canadian waters use CHS and Environment Canada. Canadian depths are above LLWLT (lower than MLLW, so a charted depth there is slightly more conservative), clearances above HHWLT.
- Every lat/lon given to the user is a DeepZoom link (`common.position_link()`): https://deepzoom.com/state?lat=DD.dddd&lng=-DDD.dddd&zoom=15#pop_html=Label&pop_lat=DD.dddd&pop_lng=-DDD.dddd, label HTML-escaped and values URL-encoded. One position per link. Opening a link replaces the reader's unsaved working trip in DeepZoom (saved trips are kept).

## Passage planning: the core rules
Every rule and exception: instructions/Planning.md.
- Find the route with `route.py --find` in US waters; give via points to choose a pass or a side of an island. Check the result on the map.
- Every course line, tack and gybe board included, keeps at least the minimum depth (20 ft) at MLLW. Add waypoints where it doesn't. In a narrow pass of .cache/passes.json (its line and 300 m around it): draft + pass margin (12 ft), 50 m from rocks and shoal soundings.
- Sailing: never below max TWA (150°): gybe at it. Upwind, tack at the beat angle. Speed = polar less wave loss, +1 min per tack or gybe. Motor in the narrow passes; elsewhere where asked (`--motor-sog KN`), and by itself when the passage would arrive after sunset: wherever the speed made good toward the mark under sail (current and tacks included) falls below 2 kn.
- Default: depart after sunrise and arrive before sunset, unless night sailing is fine. When the user asks for a departure time, plan with `--propose` (route.py turns it on by itself when the `--prompt` asks for one and gives no time).
- Air draft: clearance at passage time = charted clearance + (reference high water − tide) − 6 ft must exceed the air draft (65 ft).
- Anchorage depth: draft + anchorage margin (10 ft) at the day's lowest predicted low water.
- Minus tides: report the actual depth on legs where the tide is below 0 ft; only those more than 1.0 ft below datum are shown in the notes and in red.
- Warnings: route.py adds by itself the NWS advisories and warnings of every US marine zone the track crosses (while the boat is in it), the Environment Canada warnings and its own findings, and lists the forecast of each zone crossed (`--zone` adds one). `--warn` only for what it can't see. Never repeat a warning as a `--note`.

## Report: the essentials
Full text: instructions/Report.md.
- Nautical miles for distances (also in replies), feet for depths and clearances, knots for speeds. 24-hour local time with zone; weekday on every time when a passage runs past midnight.
- Short. Order: boat, prompt (`--prompt` with the user's own words), Depart/ETA line, Warnings, Marine Weather, Notes, Notices to Mariners, Best departure window, Tidal Gates, anchorages, Marinas, Bridge Height; Leg Details only with `--legs`, Assumptions only with `--assumptions`.
- Notes give what the skipper needs to know, never how the times were worked out.
- The plan is a PDF at `plans/<From>-<To>-<YYYY-MM-DD>.pdf` (local, not in git). Write the map page with `--map FILE` to the scratch directory and publish it as an artifact. Hand over the PDF's path and the artifact link (no email tool here). When asked for the single-page HTML version too, also save the map page as `plans/<From>-<To>-<YYYY-MM-DD>.html` and hand over its path.
