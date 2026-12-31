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
- The boat is described in its file in boats/: draft, air draft, depth margin for course lines, anchorage margin, pass margin, length, motor speed, and its speed (the speed table of the sail configuration in use, at the end of the file, or `avg_speed_under_sail_no_polar`). Read the active boat file before planning; its notes are part of these instructions. `uv run -m tools.boat` shows the active boat; `--list`, `--use NAME` (writes boat.txt, local only); the tools that use the boat (route, pathfinder, depth, anchorages, polar, selftest) take `--boat NAME`; lineeditor uses the active boat. Now: "boats/Tartan 4100.md" (Chance).
- A boat is a sailboat (tacking, gybing, reefing) unless its file says `boat_type` powerboat; take one for a powerboat only when the user says so (the user, 2026-12-26). A powerboat runs at `motor_speed_kn`, her cruising speed, straight along every course whatever the wind; the settings for sailing are ignored.
- Sail configurations (the user, 2026-12-26): each set of sails has its section in the boat file with a description, its speeds and how far she stays off dead downwind; `sail_configuration` names the one plans use (1: 130% genoa and main sail), `route.py --sails N` another for one plan. A configuration may have a most wind; past it the plan goes on with the sails it names for more wind, and a note says where to change. Chance has no spinnaker: her configurations 2 (spinnaker) and 3 (empty) are examples for other owners, not to plan with or suggest for her (the user, 2026-12-26).
- New boat: copy "boats/Tartan 4100.md" to boats/<Boat name>.md, change its Value column, then `uv run -m tools.boat --use "<Boat name>"`.
- "Draft", "air draft", "minimum depth" below are the boat file's; numbers in brackets are the Tartan 4100's (draft 6 ft, air draft 65 ft, minimum depth 17 ft: draft + depth margin 11 ft, anchorage margin 4 ft, pass margin 6 ft).

## Setup
- Every command runs through uv, on Windows and on a Mac alike, from the project folder: `uv run -m tools.route ...`, a one-off script with `uv run python FILE`; never plain `python` or `pip`. uv brings the right Python and the packages (pyproject.toml, the exact versions in uv.lock) by itself. "uv: command not found": instructions/Install.md. All data comes from public web services (no API keys).

## Working on the tools
- The planner must work on Windows and on a Mac, without extra steps on either (the user, 2026-12-26): no path, font, program or command that only one of them has, unless the other has its own branch. A new package: `uv add NAME`, and it must be ready-made for both kinds of Mac (pyproject.toml, `required-environments`).
- Sensitive data (the user, 2026-12-27): never put personal data, passwords, API keys or tokens in code, logs, documentation, commits, test data or requests to outside services; if you find some, stop and tell the user without repeating it.
- Design.md and design/ also cover what the planner is permitted to do on a computer, and its known risks (design/Security.md).
- Security (the user, 2026-12-27): ask only for the access each step needs. For a change that adds an outside service, a permission, a download or a command that runs by itself, list its weaknesses by severity, each with a fix. Say what was not verified, and never call the design "secure".
- Reusable scripts are in tools/. Use them instead of writing new code, and improve them when they fall short. Put new reusable routines in tools/, one-off scripts in the session's scratch directory. Run from the project folder (`uv run -m tools.route --help`). Times without an offset are Pacific local time.
- When a change alters behavior described here or in instructions/, update that text in the same change.
- Before the first change to a tool in a session, read Design.md and every design file its table names for that tool (Limitations.md and Testing.md always, and the results files in design/tests/ of the same topics), and read them again after the conversation is summarized. Then search all of Design.md and design/ for every name and figure the change touches and update each place. Re-run the checks the design files list. Read datasources.md before changing anything that fetches data.
- Testing a change, or when asked for a full test pass (the user, 2026-12-26): first the test cases, `uv run --group test pytest` (seconds, no network), then `uv run -m tools.selftest` (known answers, servers failing), then plan every sample in SamplePlans/ again from its own prompt, for the coming days, one after another. Every run of a sample plan is under the sampling profiler, without being asked (the user, 2026-12-26; `uv run -m tools.profiles --run sample-<name> -- tools.route ...`), which keeps a record of its time, so a slowdown shows later too, and says when it is slower than usual; it does the same with the sizes of the PDF, map page and JSON, so a file that suddenly grows shows (the user, 2026-12-26). Other trials need no profiler. Compare the times, the file sizes and the results with the previous run, read each plan through, and explain every difference. Write to the scratch directory: the PDFs in SamplePlans/ are changed only when the user explicitly asks. For anything neither touches, run that tool's check in design/Testing.md.
- Test cases (the user, 2026-12-30): over time, make the tools easier to test, by separating and encapsulating what they do better, and keep raising the test coverage. With each change to a tool: give its rules a case in tests/, those that affect safety first; where a rule is mixed with fetching, files or the clock, move the rule into a function that is given its input, as far as the change touches it; no large rewrite only for testing. See a new case fail on the wrong behavior before relying on it.
- .cache/ is in git, except the local-only parts (.cache/enc/ chart answers and the others listed in instructions/Tools.md). Never commit .cache/enc/. Before committing refreshed cache files run `uv run -m tools.refresh --ship`, and commit .cache/fetch_cycle.json with them (it brings in the fetch times from this computer's own .cache/fetch_cycle_local.json, never committed). Don't delete the hand-written records: anchorages.json, passes.json, bridges.json, mooring_buoys.json, marinas_added.json, VHF.json.

| Script | Use |
|---|---|
| tools/route.py | The plan: `uv run -m tools.route --depart "YYYY-MM-DD HH:MM" "lat,lon,Name" ... ` (or `--date` for sunrise). Common options: `--find` (route via pathfinder), `--propose`, `--zone PZZnnn`, `--warn`, `--note`, `--prompt`, `--pdf FILE`, `--map FILE`, `--json FILE`, `--legs`, `--assumptions`, `--motor-sog 2`, `--sails N`, `--speed KN`, `--night-ok`, `--time-overhead PCT`, `--no-depth`, `--no-wind`, `--verbose`. Rebuild only the look: `uv run -m tools.map route.json --pdf plan.pdf -o map.html`. |
| tools/pathfinder.py | Finds the route on a 75 m grid of the charts keeping the minimum depth; `--build` paints due tiles. |
| tools/prime.py | Fills the chart caches (setup), as its own process (`--status` shows how it and the background download are doing); `--background` downloads the chart outlines and map pictures of the whole region slowly in the background at idle priority (`--stop` ends it); builds the station maps when a station list changed. |
| tools/lineeditor.py | Pass lines drawn by hand: `build` makes the editor page (high-resolution chart per pass, click to place waypoints), `check FILE --apply` checks the drawn lines (depth, route through) and writes them into .cache/passes.json. |
| tools/map.py, pdf.py | PDF and map page from route.py's JSON; pdf.py makes the PDF from the page (`--check map.html plan.pdf`: nothing lost). |
| tools/multiday.py | A trip of several days: the summary page, one PDF and one map page from the day plans' JSON. |
| tools/boat.py, polar.py | Active boat; polar speeds. |
| tools/wind.py, crosscheck.py, ecmarine.py | Wind (HRRR → RRFS → GFS); model vs NWS crosscheck; Environment Canada warnings. |
| tools/currents.py, tides.py, gates.py | SSCOFS / station currents; tide heights and datums; tidal gates. |
| tools/safewater.py | The one rule whether water is deep enough, for a leg and for the path finder's grid, US and Canadian charts: change it only there. |
| tools/depth.py, encupdates.py, chs.py, water.py, stationmap.py | Leg depth and clearance check; chart update check; Canadian charts; distance by water; nearest station by water, read from a map. |
| tools/anchorages.py, marinas.py, crawler.py | Anchorages and park buoys; marinas; marina web sites. |
| tools/notices.py, magvar.py, services.py, retry.py, jobs.py, refresh.py, profiles.py, selftest.py, progress.py, common.py | Notices to Mariners; magnetic variation; server limits; every retry (one in a plan; the background download waits for a server); jobs run as their own process at idle priority; the refresh of data due, which plans use as kept (the background download runs it); profiling and run times; the automatic check; what a plan says while it is made (pass it on to the user) and its log; HTTP, caching, Web Mercator (`merc`, `unmerc`), `position_link()`. |

## Area and positions
- A place name that exists in the Salish Sea and elsewhere means the Salish Sea one (Quartermaster Harbor off Vashon Island, not the one in Virginia).
- NOAA (stations, charts, BlueTopo, Coast Pilot) covers US waters only. In Canadian waters use CHS and Environment Canada. Canadian depths are above LLWLT (lower than MLLW, so a charted depth there is slightly more conservative), clearances above HHWLT.
- Every lat/lon given to the user is a DeepZoom link (`common.position_link()`): https://deepzoom.com/state?lat=DD.dddd&lng=-DDD.dddd&zoom=15#pop_html=Label&pop_lat=DD.dddd&pop_lng=-DDD.dddd, label HTML-escaped and values URL-encoded. One position per link. Opening a link replaces the reader's unsaved working trip in DeepZoom (saved trips are kept).

## Passage planning: the core rules
Every rule and exception: instructions/Planning.md.
- Find the route with `route.py --find` in US waters; give via points to choose a pass or a side of an island. Check the result on the map.
- Every course line, tack and gybe board included, keeps at least the minimum depth (17 ft) at MLLW. Add waypoints where it doesn't. In a narrow pass of .cache/passes.json (its line and 300 m around it): draft + pass margin (12 ft), 50 m from rocks and shoal soundings.
- Sailing (a powerboat: none of this line): never below max TWA (150°; with a downwind safety angle of 0, as under spinnaker, dead downwind is sailed straight): gybe at it. Upwind, tack at the beat angle. Speed = polar less wave loss, +1 min per tack or gybe. Motor in the narrow passes; elsewhere where asked (`--motor-sog KN`), and by itself when the passage would arrive after sunset: wherever the speed made good toward the mark under sail (current and tacks included) falls below 2 kn.
- Default: depart after sunrise and arrive before sunset, unless night sailing is fine. When the user asks for a departure time, plan with `--propose` (route.py turns it on by itself when the `--prompt` asks for one and gives no time).
- Air draft: clearance at passage time = charted clearance + (reference high water − tide) − 6 ft must exceed the air draft (65 ft).
- Anchorage depth: draft + anchorage margin (10 ft) at the day's lowest predicted low water.
- Minus tides: report the actual depth on legs where the tide is more than 1.0 ft below datum; only such tides are shown in the notes and in red.
- Warnings: route.py adds by itself the NWS advisories and warnings of every US marine zone the track crosses (while the boat is in it; a gale or storm warning on the whole day, up to the arrival), the Environment Canada warnings and its own findings, and lists the forecast of each zone crossed (`--zone` adds one). `--warn` only for what it can't see. Never repeat a warning as a `--note`.

## Report: the essentials
Full text: instructions/Report.md.
- Quiet (the user, 2026-12-26): while making a plan, tell the user only the progress in plain words, then the result and what they must decide; as few commands as possible, and no tool messages, checks or waypoints. Still read the whole log and make every check (instructions/Planning.md, "Quiet").
- Nautical miles for distances (also in replies), feet for depths and clearances, knots for speeds. 24-hour local time with zone; weekday on every time when a passage runs past midnight.
- Short. Order: boat, prompt (`--prompt` with the user's own words), Depart/ETA line, Warnings, Marine Weather, Notes, Notices to Mariners, Best departure window, Tidal Gates, anchorages, Marinas, Bridge Height; Leg Details only with `--legs`, Assumptions only with `--assumptions`.
- Notes give what the skipper needs to know, never how the times were worked out.
- The plan is a PDF at `plans/<From>-<To>-<YYYY-MM-DD>.pdf` (local, not in git). Write the map page with `--map FILE` to the scratch directory and publish it as an artifact. Hand over the PDF's path and the artifact link (no email tool here). When asked for the single-page HTML version too, also save the map page as `plans/<From>-<To>-<YYYY-MM-DD>.html` and hand over its path.
