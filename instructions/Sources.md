# Data sources

Part of the project instructions (AGENTS.md points here). Read before anything about wind, currents, tides, charts or depths. Addresses and rate limits are in datasources.md.

How each source is called (web addresses, parameters, file formats) is in the scripts. This section says which source to use when.

- Guideline: prefer official sources where one exists, for data, quotes and links alike: the government's own sites (in the US *.gov: NOAA, NWS, USCG, eCFR for the regulations; in Canada *.gc.ca: CHS, DFO, Environment Canada, Justice Laws), the official pilots (US Coast Pilot, CHS Sailing Directions), and an operator's own site (a marina's or its port's). Where the same thing is published officially, link that rather than a copy: ecfr.gov, not law.cornell.edu, for the CFR. Where no official source has it, another is fine (e.g. Open-Meteo for the wind models, 48north.com and forums for local knowledge); for marina facts OpenStreetMap is the only aggregator used, not marina guides or booking sites. Where an official site refuses automated reading, a copy may be read, but the official page is the one cited and linked. Why: official sources are authoritative and current, copies go stale, and government sites carry no ads.

### Wind (tools/wind.py)
Always use the most precise model that covers the time each spot on the track is passed. Choose per spot, not per passage: a long passage can start on HRRR and end on RRFS or GFS.

| Model | Grid | Runs (UTC) | Forecast length | Data |
|---|---|---|---|---|
| HRRR | 3 km | hourly | 48 h from 00/06/12/18Z runs, 18 h from the others | numbers |
| RRFS (replaced NAM on 2026-11-03) | 3 km CONUS | hourly | 84 h from 00/06/12/18Z runs, 18 h from the others | numbers |
| GFS | 0.25° (~25 km) | 00/06/12/18Z | 384 h (16 days); hourly to 120 h, then 3-hourly | numbers |
| UW WRF | 1.33 km / 4 km | 00/12Z | about 54–60 h at 1.33 km, 84 h at 4 km (older figures, not confirmed) | map images only |

- Cutoffs are counted from the start (init) time of the newest run that has the data, not from the time of the request. New runs appear about 1.5–4 h after their init time, and the long runs come only every 6 h. From the time of a request, that works out to roughly:
  - up to ~42 h ahead: HRRR
  - ~42–78 h ahead: RRFS
  - beyond ~78 h: GFS
- The script doesn't rely on these numbers: per hour it takes the first model in HRRR → RRFS → GFS order that has a value.
- HRRR and RRFS cover the Salish Sea on both sides of the border up to about 50.05 N at Sarah Point (HRRR's northern edge runs from 50.35 N at 123.3 W to 50.05 N at 124.85 W): Desolation Sound itself gets GFS only.
- Data comes via Open-Meteo, which republishes the NOAA model output. If Open-Meteo is down (or this computer's allowance is used up), the wind kept from an earlier plan within 5 nm is used, as out-of-date data; where none is kept, the plan is timed at the boat's average speed under sail, with a note (see Report, Warnings 4).
- UW WRF has the finest grid for the region but publishes only maps (a.atmos.washington.edu/wrfrt). Pick the regional surface-wind map that covers the route (e.g. "ps_wssfc" for Puget Sound). Within its range, use it as a crosscheck. If it differs clearly from HRRR/RRFS, report both.
- NAM was retired on 2026-11-03 and no longer has data. Do not use it.
- Crosscheck with official forecasts:
  - NWS hourly point forecast (kt, dir, gust): built-in browser on forecast.weather.gov, JS fetch('/MapClick.php?lat=..&lon=..&FcstType=digitalDWML'), parse XML. It runs stronger than the zone text.
  - NWS zone text: browser, shmrn.php?mz=pzzNNN&syn=pzz100 for each US marine zone the route crosses (e.g. pzz135 = Puget Sound and Hood Canal). WebFetch returns stale copies; api.weather.gov is blocked for WebFetch (route.py reads the zone outlines from it to find the zones crossed).
  - Canadian waters: Environment Canada marine forecast, weather.gc.ca/marine/forecast_e.html?mapID=02&siteID=NNNNN for each area the route crosses (e.g. 14305 = Strait of Georgia south of Nanaimo); route.py reads the warnings itself (tools/ecmarine.py). Read the forecast text when the warnings' period may not cover the passage.

### Tidal currents (tools/currents.py)
In a narrow tidal gate (a gate of radius 0.7 nm or less with its station in the pass: Deception Pass, Agate Passage, Rich Passage, Thatcher Pass, Dodd Narrows, the rapids …) use the station's prediction, within the gate's radius by water: measured in the pass, it times the jet better than SSCOFS, whose mesh is too coarse there (the user's decision, 2026-12-20; `route.plan_currents`). Everywhere else use SSCOFS wherever it covers the time a spot is passed; beyond that, the prediction of the station nearest by water (NOAA or CHS): the distance around the land, never across a peninsula or island (tools/water.py). One source per place: the plan never shows the two side by side (the user: the skipper can't resolve a disagreement).

| | SSCOFS model forecast | Station current predictions |
|---|---|---|
| What it is | NOAA ocean model (FVCOM) of the whole Salish Sea | Tide-only harmonic predictions at fixed stations |
| Includes | Tide + river flow + wind + water density | Astronomical tide only |
| Where | Every point on the route (~100 m mesh near shore) on both sides of the border, incl. bays with no station | Only at the stations |
| How far ahead | 72 h; runs at 03/09/15/21 UTC, available a few hours later (≈66 h from the request) | Years ahead |

- Report the current source per leg.
- Beyond SSCOFS's range, or when it is unavailable, the stations are the current source (within 10 km by water); a note then says over how many nm, that they are tide only, and to replan within 3 days of departure (likewise for wind beyond HRRR: replan within 2 days). The current source per leg is in the text report only, not on the map page. `currents --compare` shows SSCOFS beside the station for one point (for development, not in the plan).
- The script uses the SSCOFS surface layer and fetches only the model elements needed (a full forecast hour is ~210 MB).
- SSCOFS also forecasts water level, but relative to the model's own reference, not MLLW. Don't use it for depth or clearance.
- CHS current speeds are in knots: the IWLS declares its current-speed phenomenon in kn, and they match the CHS tables on tides.gc.ca (checked 2026-12-18, Active Pass).

### Tide heights (tools/tides.py)
- US waters: NOAA predictions in ft above MLLW. Subordinate stations publish only high/low times; the script interpolates between them with a cosine curve.
- Canadian waters: CHS predictions in m above chart datum (LLWLT), converted to ft. NOAA has no tide stations there.
- Tide heights come from the station nearest by water (within 20 km, else the nearest in a straight line, so labelled). Datums (MHHW, MHW, NAVD88 above MLLW) come from the nearest NOAA station by water that publishes them; many subordinate stations publish none, so the search moves outward. Tide range = MHHW − MLLW varies across the region (e.g. Seattle ≈ 11.4 ft, Port Townsend ≈ 8.5 ft).
- No station in the San Juan Islands publishes NAVD88: `datums()` searches out to 80 km (NAS Whidbey Island, Bellingham, Blaine). Offsets there are 0.3–1.0 ft, against 2.3 ft at Seattle.
- HHWLT in Canadian waters (the reference of Canadian clearances): `tides.chs_datums()`, from the nearest CHS station by water that publishes it (the CHS station metadata, ft above chart datum). route.py uses it for a crossing where the tide comes from a CHS station. Where no CHS station reachable by water publishes HHWLT, the nearest within 20 km in a straight line is used, so labelled.

### Charts and depths
Chart images (for maps):
- Primary chart source: NOAA ENC images from gis.charttools.noaa.gov (allowed host) .../arcgis/rest/services/MCS/NOAAChartDisplay/MapServer/exts/MaritimeChartService/MapServer/export?bbox=..&bboxSR=3857&imageSR=3857&size=W,H&format=png8&f=image. Python urllib; ~13 m/px; tile 2x3 for a route.
- Crosscheck with 48north.com, the US Coast Pilot guides and forums; for a marina, its own web site (no marina aggregator: OpenStreetMap is the only one used).
- US Coast Pilot 10, chapters 7 (Strait of Juan de Fuca and Georgia) and 8 (Puget Sound), and the CHS Sailing Directions PAC 201, Juan de Fuca Strait and Strait of Georgia, and PAC 202, Discovery Passage to Queen Charlotte Strait and West Coast of Vancouver Island: downloaded by tools/anchorages.py from NOAA (nauticalcharts.noaa.gov, one PDF per chapter) and from the address on the CHS Sailing Directions listing (charts.gc.ca), into .cache/pilots/ (local only, not in git; PAC 201 is about 90 MB, PAC 202 about 34 MB). Their text is in git (.cache/coastpilot/, .cache/sailingdirections_pac201.json and _pac202.json) and is checked against the source monthly (Coast Pilot, which NOAA updates weekly) and yearly (the Sailing Directions: a new edition has a new address); `python -m tools.anchorages --check-sources` checks both now, and `--build` does too. A PDF is downloaded only when its text has to be read again; to read one yourself, open it in .cache/pilots/ (after `--check-sources` on a fresh clone).
- Anchorages (tools/anchorages.py): the Coast Pilot is the source in US waters, PAC 201 in Canadian waters. Each record in .cache/anchorages.json quotes its paragraph and gives the sheltered and exposed sectors, depth, bottom, entrance depth and cautions. Positions were set by hand on the chart and checked against the depth grid (in Canada: placed at the charted name of the bay, at a charted depth that suits the stated one, and checked against the CHS chart).
  - The NOAA chart services carry only part of the anchor symbols: ENC Direct serves 8 small-craft anchor points and a few named anchorage areas, and the chart display service lacks many charted ones (e.g. Port Ludlow, Mats Mats). Use them as a cross-check, not as the list.
  - When a new Coast Pilot or Sailing Directions edition replaces the PDFs, run `--build`. Records whose quote is no longer found are listed for review.
  - Canadian anchorages come from PAC 201, which ends at Desolation Sound; PAC 202 (Discovery Islands and beyond, read since 2026-12-19) has no anchorage records yet, only its passes are being added. Their depth is the CHS chart's (above chart datum, which the CHS tide predictions share).
- Canadian waters: CHS charts (charts.gc.ca) and the CHS Sailing Directions for the area instead of the Coast Pilot. ENC Direct and BlueTopo stop at the border; NCEI coverage in Canadian waters is untested. Where no NOAA chart covers, the depth check and the path finder use the CHS charts (tools/chs.py: depth areas, soundings, rocks, wrecks and obstructions, and NONNA, the CHS depth grid, for legs the chart leaves undecided). Tested against the live service on 2026-12-18 (a few legs, and Sidney → Nanaimo); still check Canadian legs on the CHS chart. When the CHS service is down a leg there reports NO CHART DATA, and the path finder treats Canadian water as land.

Depth check, US waters (tools/depth.py), against the boat's minimum depth (20 ft = 6.1 m for the Tartan 4100).
1. NOAA chart data (ENC Direct, m below MLLW):
   - Land and depth areas (dredged areas count as depth areas, at their maintained depth) come from the most detailed chart scale whose coverage contains the whole leg. Coarser scales generalize depths (e.g. a 0–60 ft band in 300 ft of water).
   - Soundings, rocks, wrecks and obstructions within 100 m, and bridges and overhead cables crossed, come from all scales. Attributes differ between scales: e.g. Hood Canal Bridge has its clearance only on the coastal chart.
   - Fails: crosses land, crosses a depth area that is entirely under the minimum depth, a sounding under it lies within 100 m, or a rock, wreck or obstruction lies within 100 m without a known depth of at least the minimum depth.
   - Passes: every depth area crossed is at least the minimum depth and nothing above applies.
   - Undecided: it crosses a depth band that spans the minimum depth. Chart bands are coarse, e.g. 18–30 ft on harbour charts and 12–60 ft on coastal charts.
2. Undecided legs: sample a depth grid every 25 m along the whole leg. The 0.1 nm track step is too coarse for shoals. If the NCEI service fails, BlueTopo is used for the rest of the run, with a note on the leg.
   - NCEI DEM (~3 m grid): the default.
   - BlueTopo (4 m grid, NOAA's compiled bathymetry): `--grid bluetopo` or `--grid both`.
   - Both are in m above NAVD88. The script converts to MLLW using the NAVD88 − MLLW offset of the nearest tide station that publishes it (e.g. Seattle 2.34 ft).
   - Neither is a navigation product. Where they and the chart disagree, use the shallower value.
3. Add waypoints to route around any failing stretch, then re-check the new legs.
- A bridge with no charted clearance on the leg is usually an opening or pontoon span; check the Coast Pilot for opening rules.

### Artifact pages
- Can't load remote images or tiles: embed chart as data URI (Leaflet imageOverlay). Inline Leaflet from the npm tarball (registry.npmjs.org); cdnjs fails in the look check.
