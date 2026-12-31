# Test results: how much of the code the tests run

Part of [Testing](../Testing.md): the coverage of the test cases, the automatic check and the sample plans, in the order they were measured. Record a new result here, at the end. Coverage says a line was run, not that its answer was checked; the broken rules below test the second.

**First measurement**, 2026-12-30 (coverage.py, not a package of the project; statements of tools/, the automatic check's own included): the 274 test cases alone 16 %, with the automatic check 57 %, with three plans (La Conner, Sidney → Bedwell, Oak day 3) 67 %. The other sample plans, the trip summaries and the profiler were not part of it, so multiday, profiles and marinas are run more than these figures say.
- By file: pdf and water 95, notices 91, gates 89, ecmarine 88, tides, wind and progress 87, route 86, boat and polar 81, currents 80, map 79, crosscheck and services 78, pathfinder 72, common 69, depth 67, magvar 56, chs 54, encupdates 51, retry 49, anchorages 43, stationmap 42, multiday and profiles 36, jobs 27, marinas 26, prime 15; crawler, lineeditor and refresh 0.
- Do the test cases notice a mistake: 28 safety rules were broken one at a time in a copy (a limit moved, a comparison turned round, a margin dropped); the cases failed on all 28.

Not run or not checked, by what a mistake would mean on the water:
1. Reading the charts: `pathfinder.chart_depths`, `_min_paint`, `noaa_polygons`, `_paint_hazards`; `chs._parse_tile_depth`, `_paint`, `_nonna_square`, `_clearance_feature`, `build_clearances`; `depth._ncei_fetch`, `_bluetopo_fetch`, `_ungraded_cells`, `build_hazards`. They were not run, or only in part, as the charts and grids of known water are kept already painted; new water runs them.
2. The pass line editor's check (`lineeditor.check`, `apply`), which writes the lines plans rely on; `route.keel_warnings` (22 of 30 statements run) and `route.pass_options` (7 of 66).
3. Data grown old: `encupdates.parse_catalog`, `common.is_fresh`, `_refresh_family`, `prune_answers`, refresh, prime; `magvar.build`.
4. Servers slow or refusing: `common.http_bytes` (57 of 92), `retry_after`, `_window_wait`, `retry.wait`.
5. The answers of code run only by plans: `currents.nearest_element`, `station_series`, `notices._nearest`, `route.bridge_lines`, `map.map_data`.
6. Marinas and anchorages as records are built (`marinas.site_facts`, `make_record`, `anchorages.build`), the crawler, the jobs.

**Chart reading**, 2026-12-30: 134 cases added (test_chart_grid.py, test_canadian_charts.py, test_depth_grids.py): 408 cases, 21 % alone instead of 16; chs 55 % by the cases alone, pathfinder and depth 39. 32 more rules broken one at a time in a copy: 31 caught, the 32nd (the order of the Canadian chart scales in the grid) after a case was added. 18 of the new cases failed on the code as it was, on three mistakes (see [Charts](Charts.md)). Of the first list above, point 1, still not run by any case: `noaa_polygons`, `chs._paint` (the land tiles), `build_clearances`, `depth._ungraded_cells`, `build_hazards`.

**The pass line editor and the water under the keel**, 2026-12-30: 36 cases added (test_keel_and_lines.py), point 2 of the first list above apart from `route.pass_options`. 12 failed on one mistake: `exception_least` knew the wording of only some findings, so an accepted exception over a US depth area or rock, any wreck or obstruction with a depth, or a shallow CHS depth grid would have kept no depth, and the tide at passing been checked on the line's own. The 19 exceptions stored then give the same depths read again.

**Work counted**, 2026-12-30 (the user asked whether the cases also find a slowdown: they did not): 8 cases (test_work_counts.py). Broken in a copy, the search without its estimate, a tile painted at every use and a tile read for every point are caught. Still only seen in the sample plans' times: slower Python code doing the same work, the wind and current reading, the PDF and the page.

**Recorded from now on** in tests/coverage.json (`tools/covered.py`), 2026-12-31: 775 cases, 27.3 % without tools/selftest.py (the figures above count it). uv's lock file names coverage.py ready-made for Windows and both kinds of Mac; run on Windows only.

**Path finder and depth check**, 2026-12-31 (the user asked for these two): 160 cases added (test_find_route.py, test_low_bridges.py, test_tiles_kept.py, test_what_a_leg_touches.py, test_chart_server.py): 935 cases, 35.2 % of the code; pathfinder 45.2 to 94.7 %, depth 44.0 to 90.1 %. No mistake found in the two tools. 60 rules broken one at a time in a copy: 47 caught at first, 59 after 12 cases were sharpened or added; the last changes no answer (a point on land asked whether it lies behind a bridge: it has no water to follow, so the answer is the same without the early return). Still not run by a case: BlueTopo's list of files read from its server, the Canadian names of waypoints, and what the two commands print.
