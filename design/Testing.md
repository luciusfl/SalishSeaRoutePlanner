# Testing

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md).


There is no automated test suite yet. Everything was tested by hand against the live services on 2026-12-15 and 2026-12-16, with forecasts for 2026-12-15 to 2026-12-19, unless a date is given. Forecast-based numbers will differ on any re-run; the checks below are about behavior, not exact values. Checked again by reading the code on 2026-12-16: the sunrise and sunset times, the polar value at 12 kn / 90°, the hazard list (92,524 features, 1.6 MB), the bridge and cable file (845 records, 185 with a clearance, none with a VERDAT) and the anchorage record counts below.

## Results

**boat.py**, after the move to boats/:
- The Tartan 4100 file gives the same polar values as before (12 kn at 90° = 7.72 kn) and the same quick-route result.
- A boat without a polar (fixed 6 kn, beat 45°) on the same route: 6.0 kn boat speed, still gybing at 150°, and the summary in the route JSON. On 2026-12-17, the Tartan 4100 with its polar file moved away: the console line, "fixed 5 kn, beat 45° (polar Tartan 4100 Polar.xlsx not found)" in the summary, 5.0 kn at 12 kn true wind and 2.5 kn at 3 kn, and the plan's note (Shilshole → Kingston, `--no-depth`); with the file back, 12 kn at 90° = 7.72 kn again.
- The plan names the boat under the title (page, PDF and text report).
- Two boat files without boat.txt: every tool stops and asks for `--use`; `--use test` picks "Test Boat" by name prefix and writes boat.txt; `--list` marks it. Re-checked on 2026-12-17 after the move to a settings table: the same summary and polar values (12 kn at 90° = 7.72 kn).

**polar.py**
- Values at every table point match the "No-Spin 130% Table" sheet exactly (e.g. 12 kn / 90° = 7.72 kn).
- TWA below the beat angle is clamped to the beat angle, above 150° to 150°, and TWS above 20 kn uses the 20 kn values.

**Sunrise/sunset (common.py)**
- Seattle 2026-12-16: 07:51 / 16:18 PST. 2026-06-21: 05:11 / 21:10 PDT. Both within a minute of published times.

**wind.py**
- At a point at the east end of the Strait of Juan de Fuca (48.4 N, 123.0 W) the model switched as the forecast reached further ahead: HRRR at +30 h, RRFS at +60 h, GFS at +100 h.
- Strait of Georgia (49.4 N, 123.9 W): HRRR and RRFS both have data.

**currents.py**
- **Point No Point:** SSCOFS and the NOAA station prediction differed by about 2 h in timing. Not resolved; this is the case AGENTS.md says to report (the model includes wind and river flow, and the test point was 1.9 km from the station).
- **Active Pass:** SSCOFS and the CHS station agreed in direction; speeds 0.9 vs 1.2 kn.
- **+90 h** (beyond SSCOFS): correctly fell back to the station prediction.
- **Found and fixed:** near Nanaimo, SSCOFS returned nothing because the open-water mesh is coarser than the original 2 km limit, and the Dodd Narrows station was being used instead. Fixed with the 6 km element limit and the 10 km station limit.

**tides.py**
- **Port Ludlow** (subordinate, high/low only): the interpolated curve peaks at 10.35 ft at 09:53 PST on 2026-12-16, matching NOAA's published high.
- **Seattle** (harmonic) and **Point Atkinson** (CHS) series returned.
- **Datum search** from Port Ludlow skipped stations without datums and used Whitney Point, 22 km away.

**depth.py**, test legs:

| Leg | Result | Correct? |
|---|---|---|
| Mid Puget Sound off Kingston | PASS (coastal chart, depths from 300 ft) | Yes |
| Line clipping the shore at Shilshole | FAIL: land and shoal depth areas | Yes |
| Near-shore off Kingston | FAIL; NCEI grid minimum 3.5 ft MLLW | Yes |
| Port Ludlow approach from the dock | FAIL: land, rocks | Yes |
| Across Hood Canal Bridge | Bridge found on two chart scales; pontoon span, no clearance | Yes |
| Strait of Georgia | NO CHART DATA (no NOAA chart; now checked on the CHS charts, see above) | Yes |

- At one deep point, BlueTopo and NCEI agreed within 0.7 m (−97.9 vs −98.6 m NAVD88). BlueTopo reads directly over HTTP on this machine.
- **Found and fixed:** the general chart's coarse bands made deep legs "undecided"; now decided by the most detailed covering chart. Runtime fell from ~146 s to ~35 s for a 4-leg route by running chart queries in parallel.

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

**map.py**
- **Shilshole to Port Ludlow,** 7 waypoints, departing 2026-12-16 08:30: generated in ~55 s together with the route, as a 5.8 MB page. Published as a private artifact page and checked in a headless Edge screenshot at 1280 px wide.
- **Chart base:** the NOAA ENC image showed correctly, with depths in feet.
- **Arrows:** wind arrows for a southerly pointed north, as they should. Current arrows matched the simulation's values.
- **Route display:** waypoint passing times and hourly marks (09:00–12:00) appeared, and so did the two-board patterns.
- **Found and fixed:** at the opening zoom, current arrows every 0.5 nm covered the route line, and some wind labels were hidden under neighboring arrows. Fixed by zoom-dependent thinning and labels on white backgrounds; checked again in a second screenshot.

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

**Atlas (map.py), Olympia → Desolation Sound, 2026-12-16** (244 nm, rebuilt from the saved track): an overview and 12 map pages, 19 letter pages in all, 4.3 MB PDF, 9.8 MB page, 17 s. Checked by extracting every picture from the PDF:
- The overview, first drawn from the route's tiles, was 789 px wide and printed across two pages; it now has its own chart image in the page's shape. Page 12's outline ran off its top, so its number was hidden; the overview now fits every outline.
- The map pages follow the passage and are readable: soundings, track labels, wind and current arrows.
- Sequim Bay → Olympia (92 nm) now gets an overview and 5 map pages instead of 4 slices.

**PDF (map.py `--pdf`)**, Port Townsend plan: 4 letter pages, 0.8 MB, about 5 s. Checked page by page: the warnings and leg table are on page 1, the map is on page 2 at full height, and the links work.
- **Found and fixed:**
  - The first print kept the screen sizes, and the leg table lost its SOG column behind a scroll bar. The print rules came before the screen rules they were meant to override, so they now come last.
  - Page 1 was half empty because the map picture didn't fit below the warnings. The leg table now goes there instead.
  - Edge wrote no file when the script checked right away (see the PDF bullet above).

**anchorages.py**
- **Extraction:** Coast Pilot chapters 7 and 8 split into 559 and 598 paragraphs, 147 of them about anchoring. 105 records: 55 anchorages, 30 small-craft, 5 temporary, 3 tug, 4 indifferent, 8 to avoid.
- **`--build`:** the first run found 21 problems (positions on land, quotes off by a hyphen, depths far from the stated ones). All were fixed in the records; the last build has none.
  - The San Juan anchorages had no grid depth until the datum search was widened (see Tides and datums). That showed Jones Island south on the island; it was moved 130 m into the bight.
- **PAC 201 (Canadian waters), 2026-12-16:** 10 chapters, 3,233 paragraphs, 322 about anchoring; parsed in about 18 s. 163 records (62 anchorages, 74 small-craft, 19 temporary, 6 indifferent, 2 to avoid), replacing the 4 Canadian records from the US Coast Pilot; 264 records in all. Every quote is found in its paragraph.
  - Placement: the first pass put many in the 2–5 m band of a cove's head (too shallow for a 6 ft draft at low water) or in 30–50 m bands; preferring 5–20 m within 600 m fixed both. Six were far from their charted name (Old House Bay, Scottie Bay, Penrose Bay, Gillies Bay among them) because the guessed position was wrong; seen on the CHS chart image and moved to the name.
  - `--build` then found 4 Canadian records in a charted depth far shallower than stated (Hope Bay, Long Harbour, Henry Bay: moved to water of the stated depth; Sooke outside the bar: no such depth to seaward within 1.2 km, left for review). NCEI answered 503 during the build, so the US grid depths came from BlueTopo; two US records (Drayton Harbor, Steilacoom) then read 0 ft at their position, which NCEI does not: corrupt BlueTopo reads returned as zeros (found on 2026-12-17, see pathfinder.py below, and fixed; the build has not been run again).
- **In the Shilshole → Desolation Sound plan** (2026-12-16, for 17 Dec 08:00): 43 anchorages offered, 34 of them Canadian (Bedwell Harbour to Hammond Bay).
- **Chart cross-check:** each of the 48 named designated areas and anchor symbols ENC Direct serves lies within 0.5 nm of a record. Port Ludlow and Mats Mats have no ACHARE in the chart display service either.
- **Depth rule, `--near` on 2026-12-16 13:00:**
  - Off Port Townsend, Mats Mats (4 ft on the grid + 1.9 ft low water) is too shallow.
  - In the San Juans, Mitchell Bay (3 ft) and Fisherman Bay (5 ft) are too shallow. Barlow Bay (11 ft + 1.5 ft) and Watmough Bay pass, with a depth note.
  - Coon Bay and Little Skookum Inlet dry and are never offered.
- **In the Port Townsend plan:** 13 offered within 5 nm, and 2 not offered (Coon Bay, Mats Mats). After the fixes below: 7 good and 6 marginal. (The rating then had three levels, good, marginal and exposed, which became great or good, acceptable, and not advised.)
  - **Found by the user:** Port Townsend off the town was rated good in 13 kn S, although the Coast Pilot gives it only fair protection from the south and a Small Craft Advisory was out. The "fair from" rule was too generous; it is now good only under 10 kn. Port Townsend off the town and Appletree Cove are now marginal.
  - **Audit that followed,** over all records:
    - **Fetch inside every "sheltered from" sector.** Three positions were outside the shelter the text describes:
      - Off the north end of Marrowstone Island was on the Admiralty Inlet side of Marrowstone Point.
      - Open Bay (Henry Island) was outside the bay, open to the W.
      - Triton Cove was outside the cove, open to the S.

      All three were moved with a search for grid depth plus short fetch in the sheltered sector, then checked for chart hazards.
    - **Wording of every source paragraph.** Birch Bay ("some protection from north") was recorded as sheltered, and is now fair from N. Appletree Cove gained fair from S. Oro Bay ("little protection") is now fair weather only, and "indifferent" anchorages follow the fair-weather rule.
    - Still flagged and accepted: single rays through a narrow entrance (Pleasant Harbor, Port Madison inner arm) or past a spit or island (Neah Bay, Port Angeles, Dungeness, Discovery Bay, McMicken Island). Point Roberts east is open to the WSW although the Coast Pilot says it protects from W and NW storms.
  - **Gusts:** the moved Marrowstone anchorage then rated good in 32 kn gusting 43. Sheltered anchorages are now marginal from 35 kn or gusts of 40.
  - Recomputed from the saved track in a minute; the full plan run took about 5 min.
  - Page 6.1 MB. Checked in a headless Edge screenshot: numbered circles on the map and in the static picture, and the anchorage table below the map. Republished as the artifact.
- **Reachable by water (Port Townsend plan):** the straight-line rule offered anchorages behind land. Port Gamble Bay (4.1 nm straight, 9.4 by water), Holmes Harbor and Off Greenbank (Whidbey Island in between; not reachable within 16 nm), Races Cove (3.3 → 5.4 nm) and others. With the distance by water and the destination rule, 13 offered became 6: Port Gamble, Races Cove, Holmes Harbor, Off Greenbank, Kilisut Harbor, the head of Port Townsend Bay and off the town are dropped (the last three are farther than the destination). Closed-entrance test: every US record against a ring of points 2.5 nm out (max 3.5 nm by water); before the land squeeze Mats Mats Bay and Fletcher Bay were closed in, after it none of 94.
- **Found and fixed:** the entrance note "needs tide ≥ −6 ft" for entrances deep at any tide (now left out), and drying bays shown with a depth sum instead of "dries".

**chs.py (Canadian chart land)**, 2026-12-16:
- Built: 378 tiles in 7.5 min, 3 at a time, then the 36 tiles north to 50.5 N in 31 s; 725 KB in all as palette PNGs. Drawn over the CHS chart at Dodd Narrows, Gabriola Passage, Porlier Pass and Active Pass: the land follows the chart's shoreline, islets included.
- Distances by water (50 m raster): Swanson Channel → Strait of Georgia through Active Pass 3.88 nm (3.42 straight); Pylades Channel → Strait through Gabriola Passage 2.41 nm (2.11); Porlier Pass 1.33 nm (straight); Trincomali Channel → Strait of Georgia across Galiano 15.5 nm (3.9 straight); Ganges → Fulford Harbour round Saltspring 11.7 nm (5.6); Dodd Narrows closed (see ["Stations by water"](TidesAndCurrents.md)). Before the NOAA land was limited to NOAA coverage, Active Pass and Gabriola Passage were closed by the US coastal chart's rough Canadian islands.
- Stations: Ganges Harbour takes CHS Ganges (0.3 km by water), off Montague the tide from Montague Harbour (3.9 km) and the current from Active Pass (9.5 km), Plumper Sound the tide from Hope Bay (2.5 km).
- Fetch of the US records near the border (Patos, Sucia, Point Roberts) is the same as before to 0.01 nm; before the NOAA coverage rule the coarse Canadian chart put Shallow Bay and Fossil Bay on land.

**ecmarine.py**, 2026-12-17: all seven areas read, issued 04:00 PST 17 Dec; gale warnings in effect for the three Juan de Fuca areas and both Strait of Georgia areas, none for Haro Strait and Howe Sound. On Shilshole → Desolation Sound (depart 18 Dec 08:00) the track crosses Haro Strait and both Strait of Georgia areas, and the two gale warnings head the warnings with their wind text, the three areas linked under the NWS zone. The east entrance of Juan de Fuca, first matched by its box on the US side north of Port Townsend, dropped out with the boundary test. The boundary test: points either side in Juan de Fuca, Haro Strait and Boundary Pass on the right side.

**CHS current speed units**, 2026-12-18: the IWLS describes the series `wcsp1` by its phenomenon (`/api/v1/phenomena/5d690f3d38604ef9646f03fb`: "Water currents speed", `"unit": "kn"`). Against the CHS's own table for Active Pass (tides.gc.ca, station 07527, currents view, "Speed (kn)") on 19 Dec 2026, the API's events (`wcp1-events`) give the same maxima to the tenth: ebb 1.897 at 11:14 UTC (table −1.9 kn), flood 1.792 at 16:48 (1.8), ebb 4.183 at 23:14 (−4.2), flood 3.678 at 06:08 on the 20th (3.7). The table's times were an hour ahead of PST, being shown at UTC−7 (its "PT"); the planner reads the API in UTC. So the CHS speeds are knots, as used.

**NONNA** (the CHS 10 m depth grid), 2026-12-17:
- Service: WCS 2.0.1 GetCoverage on nonna-geoserver.data.chs-shc.ca, Web Mercator, 19.1 m cells there (about 12.5 m on the ground at 49 N), GeoTIFF of 100–220 KB for a 2 km box in 0.2–1.0 s. Licence: free, for non-navigational use only (CHS's open data licence and NONNA licence).
- Coverage, the share of charted water (chs.py land tiles) with a value in a 2 km box: 96–100 % in the open Strait of Georgia (off Sand Heads, mid-strait, off Ballenas, Malaspina Strait, off Grief Point), Desolation Sound, Saanich Inlet, Haro Strait off Sidney, Nanaimo Harbour, Trincomali Channel, Porlier Pass (97 %), Dodd Narrows (97 %), Malaspina Inlet and Lund; 85–91 % in Active Pass, Ganges and Montague Harbours, Sooke Basin, Burrard Inlet, Howe Sound; 63–75 % in Baynes Sound, Swanson Channel, Sechelt Inlet; under 50 % off Savary Island (48 %), Jervis Inlet entrance (38 %), western Juan de Fuca off Sooke (23 %), and off the north end of Texada Island (0.4 %).
- Against the NOAA soundings on the Canadian side of the border (US harbour, approach and coastal charts, under 40 m): 139 of 400 sampled had a NONNA value at their cell; NONNA was deeper by a median 2.5 m (10–90 %: −1.0 to +12.2 m), shallower by more than 2 m at 7, deeper by more than 2 m at 75, by up to 45 m at single points near shore. A sounding marks the shoalest spot, a 12 m cell holds one value, and the NOAA charts' Canadian side is compiled from older CHS data, so the comparison says little about either; NONNA is used only where the chart is undecided, by its shallowest value within 25 m.
- **NONNA against the CHS chart** (2026-12-18, a one-off script): 70 charted soundings under 40 m drawn at random from the CHS chart in each of six areas; NONNA refused this computer (HTTP 403) after 154 requests in 3 min, at 1 s apart, so only three areas were answered: Trincomali Channel and Ganges, Porlier Pass and Valdes Island, Nanaimo and Gabriola (193 soundings with a NONNA value at their cell; for the shallowest within 25 m, 137). At the sounding's cell NONNA agreed closely: a median +0.1 m deeper (10–90 %: −1.3 to +3.1 m), shallower by more than 2 m at 10, deeper by more than 2 m at 27, by up to 20 m (a 29 m sounding where NONNA has 49 m: a sounding marks the shoalest spot, a cell holds one value). Inside the band of the chart's depth area there at 165 of 193, shallower than it at 7, deeper at 21. As the leg check uses it, the shallowest within 25 m, NONNA was shallower than the sounding by a median 0.5 m (10–90 %: −5.7 to +0.9 m) and deeper by more than 2 m at 6 of 137: it errs to the shallow side, mostly on steep slopes near shore. A sounding under the minimum depth within 100 m fails a leg anyway, before NONNA is asked. So NONNA is kept as it is used.
- **The other three areas** (2026-12-18 evening, the same script, 70 soundings each, NONNA at 3 s apart): Bedwell Harbour and Pender, 68 with a NONNA value at their cell, a median +0.1 m deeper than the sounding; Howe Sound, 56, +0.6 m; Desolation Sound, 34, +1.5 m. Of the 158, inside the chart's band at 118, shallower than it at 6, deeper at 34. As the leg check uses it, the shallowest within 25 m, NONNA was shallower than the sounding by a median 1.5 m (Bedwell) and 2.4 m (Howe Sound), most of all on Howe Sound's steep walls (a 35 m sounding, 3 m within 25 m): it errs to the shallow side, as in the first three areas. Deeper by far at a few soundings of 0–2 m in Howe Sound (a 1.5 m sounding, NONNA 41.8 m in its 12 m cell: a rock or a drying ledge beside deep water); such a sounding fails the leg by the 100 m rule before NONNA is asked, so this does not open a leg. Desolation Sound alone again later that night (slow mode, `PLANNER_SLOWDOWN=5`: one request every 15 s, 22 requests over 5 min, none refused): 61 of 70 soundings with a NONNA value at their cell, a median +1.7 m deeper (10–90 %: −5.3 to +6.7 m), inside the chart's band at 42 of 61, shallower than it at 4, deeper at 15; the shallowest within 25 m a median 3.8 m shallower than the sounding (10–90 %: −12.6 to +0.2 m), shallower by more than 2 m at 42 of 70, as low as 0–3.5 m beside soundings of 13–27 m (50.0616, −124.7112: a 12.8 m sounding, 0.0 m within 25 m, in a 5–10 m band). Desolation Sound's shores are steep and rocky, so within 25 m NONNA there often reads the shore or a rock: it errs to the shallow side, more than in the other areas, and a leg it decides there is more often FAIL than the chart's band would make it. That is the safe side, as for the other areas, so NONNA is kept as it is used.
- After about 430 requests in under a minute NONNA answered 403 Forbidden, on 2026-12-18 after 154 in 3 min at 1 s apart, and that evening after 61 in 3 min at 3 s apart (20 a minute), the same day's 154 earlier: so its limit is not one of pace alone but looks like a total over a longer time (an hour or a day), not published. A plan asks NONNA only for Canadian legs the chart leaves undecided, a few requests.

**marinas.py and crawler.py**, 2026-12-17: 297 named marinas (162 Canadian, 135 US); 68 of the 76 web sites read. Facts in the records: phone 99 (54 from the sites), VHF 18 (7), gasoline 29 (17), diesel 25 (13), pump-out 46 (25), a depth or max draft 6. Checked by reading the sentences in `evidence`: Port of Brownsville (phone in the footer, gasoline and diesel from the fuel dock page, pump-outs), Bremerton and Port Orchard (VHF 66A, "hail us on VHF 66a"), Point Hudson (VHF 9 in OSM and on the Port of Port Townsend's site). Found and fixed on the way: a Zoom meeting ID taken as a phone; "DIESEL HEATING SYSTEMS" on a repair list taken as diesel for sale; "VHF 66a" without the word channel missed; the PAC 201 sentence "Kelvin Grove Beach Park … close north of Lions Bay Marina" and "In addition to the large Shilshole Bay Marina, …" taken as describing those marinas; "Boat Basin" matched to every boat basin; stale OSM addresses (404) left unread; head office and police numbers taken as the marina's. Plan Shilshole → Port Townsend (18 Dec 09:00, `--no-depth`): Marinas section with Shilshole (departure, VHF 17, 206-787-3006, diesel and gasoline, pump-out), Port of Kingston (VHF 65), Port Townsend Boat Haven (VHF 66A) and Point Hudson Marina (destination, VHF 9); the Corinthian Yacht Club left out; the "VHF 9" box north-west of Point Hudson over the land in the static picture (first placed against the waypoint label, at the picture's edge) and south-west of it on the Leaflet map; the table in the PDF.

**fetch_cycle.json**, 2026-12-17: 20 families, made from the per-file times of the files already there (oldest and newest of each family). After the move of the families into folders: each moved file found by its tool (datums at Seattle, HHWLT at Calamity Point, the layer ids, the variation, the Coast Pilot paragraphs, Leaflet), and `enc_layers/` set to October fetched its 4 files again in 0.6 s. With the chart layer lists set to October, the first `_layer_ids` call fetched all 4 again (1.8 s) and the family became fresh; with the chart land set to 2025, a tile was still used and the note to run `chs --build` was made. The tools that use it ran as before (chs `--at`, depth, tides, magvar, marinas `--near`).

**Coast Pilot and PAC 201 downloads**, 2026-12-17: `--check-sources` downloaded chapters 7 and 8 (edition 13 Dec 2026, 0.6 and 0.7 MB) and PAC 201 2026/11 (96 MB) and read them in 28 s; the text kept had been the Coast Pilot of 28 Sep 2025 and PAC 201 2026/08. All 264 anchorage quotes are in the new text; 12 Canadian ones a paragraph later (a paragraph added in chapters 5 and 8 of PAC 201), and 2 US ones on another page, both corrected in the records. The marina records rebuilt from the new text (`--update --no-crawl`) kept every fact; only paragraph numbers moved. A second `--check-sources` with nothing new downloads nothing.

**tides.chs_datums**, 2026-12-17: HHWLT found for Lions Gate (Calamity Point, 16.4 ft), Dodd Narrows (Boat Harbour, 13.2 ft), Swanson Channel (Village Bay, 12.4 ft), Lund (17.7 ft). A test crossing at Lions Gate (charted 200.1 ft) gave 200.1 + 16.4 − 14.8 − 3 = 198.7 ft clearance, with the MHW/HHWLT column in the text table.

**bridges.json and the shallow pass warning**, 2026-12-17: every quote of the 48 bridge records found in its paragraph when written and by `check_bridge_quotes`; every record within 80 m of its charted bridge. The Bridge Height section built from the chart entries of six bridges: Swinomish swing bridge (8 ft, MHW 7.9 ft at La Conner, the swing line with § 117.5 and Coast Pilot 7 ¶389), Ballard Bridge (29 ft above the lake level, 26.0 ft after the margin, no tide; its rush-hour rule, KJA-445, VHF 13/16, phone), Aurora bridge (72.8 ft, the chart's lower figure), Hood Canal Bridge (west opening 35 ft floating, no tide and no margin; centre opening without a clearance, with its § 117.1045 rule), Deception Pass bridge (103.7 ft, MHW), Johnson Street Bridge (16.1 ft, the pilot's east-side figure, above HHWLT, CHS tide). An opening span without a record (the lifting bridge at Chambers Creek) gets the general line. `shallow_pass_warnings` on a made-up track through Swinomish Channel: see Warnings; a track in Skagit Bay off the entrance gave none. The departure window with the channel alone (14 waypoints, Fri 18 Dec 2026, the draft changed for the test only): 6 and 9.5 ft every departure 07:57–13:00 kept, the column showing 07:59 +6.8 ft to 11:04 +9.7 ft; 13 ft only 10:00 and 11:00 kept; 18 ft none, with the warning "too shallow all day".

**Mooring buoys and the five-step rating**, 2026-12-17: `--buoys` fetched 264 State Parks buoys (one without a position, Saltwater) in 40 parks in 0.6 s, with the 6 Canadian parks 46 parks and 332 buoys; 11 tied to a pilot anchorage, 33 placed on their own, 2 not placed (Sidney Spit, Princess Louisa). `--near` off Port Townsend, Fri 18 Dec 13:00: the pilot's anchorages as before (the head of Port Townsend Bay great, off the town acceptable in 14 kn S) and Fort Flagler (good on a buoy, 3 nm fetch to the W), Fort Townsend, Fort Worden and Mystery Bay (great) as their own rows. On Shilshole → Echo Bay (18 Dec): Hope Island and Skagit Island in Skagit Bay, Clark and Matia Islands and Sucia's Snoring Bay and Ewing Cove offered as park buoys. A first build that sampled the depth grid at every buoy ran over 15 minutes with NCEI down (BlueTopo read over the web): the depth at a buoy is no longer checked.

**pathfinder.py**
- Shilshole Bay Marina → Point Hudson: 4 waypoints (off Shilshole, off Point No Point, off Marrowstone Point, Point Hudson), 30.7 nm, all legs PASS; the start moved 0.09 nm out of the marina. The same route the agent drew by hand. 36.5 s while painting its 2 tiles (38 KB each), 7.5 s after.
- John Wayne Marina (Sequim Bay) → Swantown Marina (Olympia) with `route.py --find`, departing 2026-12-17 08:00: 44 waypoints, 92.6 nm, both ends moved out of their pockets (said on the console). 1 min 35 s for the whole plan, including painting 6 tiles. The first search box (15 nm margin) found no path, as the route runs east of it past Seattle; the doubled margin did.
  - Re-run on 2026-12-16 (depart 17 Dec 08:00): the same 44 waypoints and 92.6 nm, 43 legs all PASS, the start moved 1.45 nm and the end 1.03 nm (the closed-off water said on the console), the same failed first box. 2 min 0 s with all 8 tiles painted; ETA 05:47 the next morning, longer than the daylight, so no departure window was offered; the two crossings (overhead cable 199.8 ft charted, +135.9 ft; Tacoma Narrows bridge 179.8 ft, +115.9 ft) and 18 anchorages offered.
- Friday Harbor → Roche Harbor: north around San Juan Island through Spieden Channel, 11.2 nm, 10 legs PASS.
- Anacortes (Cap Sante) → Friday Harbor: Thatcher Pass and Upright Channel, 17.6 nm, 9 legs PASS; the start moved 0.5 nm out of the marina.
- Fixed while testing: tiny legs at the start (the clearance rule ignored the first cell) and repeated waypoint names.
- Friday Harbor → Roche Harbor again on 2026-12-17, with NCEI down (BlueTopo used) and the CHS chart service refusing this computer: its tile reaches into Canada and was painted with Canadian water as land and not kept, as meant. The first run stopped on a corrupt BlueTopo read; the second gave 19 waypoints with three legs failing at −0.3 ft, where BlueTopo has 13–52 m: corrupt reads had been returned as zeros and stored (29 samples, deleted). After the fix: 9 waypoints, 11.1 nm, 8 legs all PASS, the same way round through Spieden Channel.

- Low bridges and cables (`low_crossings`), 2026-12-18, Tartan 4100 (65 ft air draft), without leg checks: Wollochet Bay → Horsehead Bay went under the Fox Island bridge (31 ft) on the Hale Passage line, 1.3 nm, both legs PASS, before the bridge was closed; now round Fox Island, 10.4 nm (the doubled box). Port Townsend Bay → Oak Bay: round Marrowstone Island, 14.3 nm; with the air draft set to 50 ft for the test, through the canal on its line, 2.3 nm. Still open: the Hood Canal Bridge (3.7 nm across, its draw span), Swinomish Channel (on its line, 27 waypoints, 10.2 nm), Agate Passage and Deception Pass on their lines. Sequim Bay → Olympia: the same 40 waypoints and 92.7 nm, both ends reconnected in the doubled box, 11 s; its box closes 13 crossings (the Fox Island, Harstine Island, Port Townsend Canal, Lake Washington, Tacoma waterway and Snohomish River bridges, cables), none on its way. `low_crossings` takes about 1.4 s for a small box.

- No-passage bridges, 2026-12-18: with the air draft set to 50 ft for the test, North → South of SR 520 found no way through (the floating bridge and its west approach closed, the western channel 41 ft under it, the eastern channel closed by the 75 m cells) and moved the end back north; before, the path crossed the floating section. A plan across the floating bridge (waypoints given) warns "no way under it … Do not pass" and its Bridge Height row says "no passage". The bridge quotes, the new one included, are all in the Coast Pilot text.

- Fixed bridges without a clearance closed, 2026-12-18: Off Keyport → the Keyport lagoon stops with "Route not possible" and the bridge's link (3.6 s); before, the end was moved 0.37 nm out. The routes above unchanged: Hood Canal Bridge 3.7 nm, Swinomish 10.2 nm, Agate Passage 4.1 nm, Deception Pass 3.1 nm, Sequim Bay → Olympia 92.7 nm and 40 waypoints (12 s), Shilshole → Point Hudson 30.7 nm and 4 waypoints, Shilshole → Poulsbo 13.0 nm on the Liberty Bay line.

**encupdates.py**, 2026-12-18: the catalogue read and 219 cells of the region kept, and 39 ENC Direct counts, in 11.8 s; the latest issues 20 Nov 2026 (US3WA1DF, US4WA1GI, US5SEAGE, US5SEAGF). The rule tried with made-up states: a cell issued 3 days ago over the box: an answer fetched before it stale, one fetched 2 days ago stale, one fetched 2 h ago current; a cell issued 20 days ago: an answer fetched 12 days ago current, 15 days ago stale; a tile painted 7.5 days after the issue stale (tiles wait 8), 6.5 days before an issue elsewhere current; anything over 90 days stale; ENC Direct's counts changed an hour ago: an answer of 2 days stale; no catalogue for 15 days (beyond its 14): 6 days current, 8 days stale; a catalogue 10 days old is still used. Shilshole → Point Hudson with the path finder afterwards: no tile repainted, no chart query, the same 4 waypoints and 30.7 nm, all PASS.

- Hammersley Inlet, 2026-12-18: Squaxin Passage → Shelton with `route.py --find` (Sat 19 Dec): 32 waypoints, 9.1 nm, on the stored line; the inlet's 24 legs one warning (charted 8 ft), the gate line with "local knowledge is required" and "considered dangerous for strangers", 4.2 nm under motor; departing 11:00 no low-water warning (high tide at passing); departing 19:00 "not passable at low water" (+0.5 ft, 8.5 ft of water for the 10 ft needed; too shallow 18:40–21:50). The Harstine Island bridge closed in the box, not on the way.

**Servers down**, 2026-12-18: each server made to fail for a whole run (a test script marks it as given up before the run, `common._host_down`, as after 3 failed connections, so every request to it fails at once), on Shilshole → Point No Point (Sat 19 Dec 09:00, 14.9 nm; with all servers ETA 15:06) and Sidney → Selby Point (6 legs):
- **Open-Meteo:** the run stopped at once with a plain message (before, a Python traceback). Now (2026-12-19) it goes on: with the wind kept from an earlier plan within 5 nm (a made-up kept series near Nanaimo, the allowance used up in slow mode: `wind_at` gave the kept wind, the warning "Out-of-date data used (fetched 2026-12-18): the wind forecasts …", "Forecast retrieved" its fetch time; the made-up file deleted after), or with none at the boat's average speed (below).
- **NOAA Tides & Currents:** the plan crashed in the second ETA (a station's current prediction raised). Now a station prediction that can't be fetched counts as none (`currents._noaa_series`, `_chs_series`: SSCOFS kept, or no current there; `tides._noaa`, `_chs`: the station skipped, the next nearest tried), and the plan gets one warning per kind (`common.data_missing`, `missing_warnings`): "Data missing: the tidal current predictions of the NOAA stations could not be fetched, as the NOAA Tides & Currents API did not answer, so this plan was made without them …". Same ETA, 15:06 (the predictions already kept on this computer were used).
- **SSCOFS** (with `--fresh`): every step takes the station predictions, with the note that SSCOFS did not answer; ETA 14:34. The console gave the reason as "list index out of range" five times (an empty list of runs); now "its list of forecast runs did not answer", once.
- **NWS point forecast** (with `--fresh`): the note then said "NWS point forecast not available for the passage (US waters only, about 7 days ahead) …"; since 2026-12-19 a site that fails or runs out of time gets "NWS point forecast did not answer in time: the model wind could not be compared with it" instead (found when slow mode used up the 60 s budget on Shilshole → Port Townsend); same ETA.
- **NCEI and BlueTopo together:** none of 40 random legs off Seattle and Kingston needed the grid (the chart decided them); by the code, a leg the chart leaves undecided keeps UNDECIDED with the reason, a warning.
- **IWLS, weather.gc.ca and NONNA together** (Canadian route): the plan in 25 s, a note per Environment Canada area to check its forecast before leaving; the CHS predictions came from those kept.

**Sample plans under the sampling profiler**, 2026-12-18 evening (py-spy, after the wave, turn and motor-headwind rules and the Assumptions section): Sidney → Nanaimo 75 s (79 s that afternoon; path finder 23 s, map and PDF 18 s), Shilshole → Port Townsend 35 s, the Echo Bay days 24, 31 and 43 s; no stage slower than before, the new speed rules not measurable.

**Speed, Sequim Bay → Olympia** (the test route for timing: 41 legs, 92 nm, departing 2026-12-17 08:20, on this computer, which is old and slow; timed with cProfile and a timer per stage and per server):
- 235 s before the changes in ["Speed"](Performance.md) below; 51.8 s with the SSCOFS, prediction and depth sample caches empty (283 web requests), 39.8 s with them filled.
- Of the 51.8 s run, the web requests: NOAA tides and currents 109 requests 21.2 s, NCEI 41 requests 17.9 s, NWS point forecasts 24 requests 17.2 s, SSCOFS 75 requests 11.6 s, overlapping.
- Both runs gave the same report: ETA, 41/41 PASS, the two crossings (overhead cable 201.3 ft, gap +136.3 ft; Tacoma Narrows bridge 181.5 ft, +116.5 ft) and the anchorages.

- **Bridges with a charted clearance** (Skagit Island → Echo Bay, Mon 21 Dec 2026, with the 6 ft bridge margin): La Conner highway bridge, charted 74.8 ft, MHW 9.4 ft (La Conner), tide +8.0 ft at 09:17: 70.2 ft, 5.2 ft over the 65 ft air draft; the twin highway bridges 74.8 ft, +8.3 ft at 10:16: 68.5 ft, +3.5 ft; the overhead cable beside them, charted 71.9 ft, MHW assumed: 65.6 ft, +0.6 ft; the railroad swing bridge, 8 ft closed (the pilot's, the chart 7.9 ft): 1.6 ft, the span must open, with its opening rule under the table.


**Notices to Mariners**, 2026-12-19 ([NoticesToMariners](NoticesToMariners.md); the notices in force that day): Shilshole → Port Townsend, Sun 20 Dec (30.7 nm): 5 within 0.5 nm, none left after the filter (three regattas, Quiet Sound's slowdown), so no section; at 5 nm, for the test, 11 lines, each one printed line in the PDF. Echo Bay (Sucia) → Desolation Sound (121 nm, at 6 kn): 2 within 0.5 nm (two lights on new towers, same character), none left. A Canadian source made to fail (404) gave one line in the section and the plan went on. First read 31 s, then 6 s from the 3-hour copies.

**Atlas of 4 pages**, 2026-12-19: Sidney → Nanaimo of Sat 9 Jan 2027 (41.7 nm, start and end 40 nm apart) rebuilt from its saved track: an overview and 4 map pages at 14 m per px (before: one picture at about 25 m per px), 9 letter pages, 80 s in slow mode; checked by extracting the pictures: the overview shows the four numbered outlines, the map pages the chart's soundings and the anchorage numbers.

**Telescope Passage and `--no-wind`**, 2026-12-19: Blind Bay → north of Telescope Passage (`--find`, slow mode): the path finder on the stored line, 19 waypoints; planned for Sun 20 Dec 10:00 with `--no-wind` (no wind forecast asked): 23 min, the note "No wind data for the whole passage, as the plan was made without the wind forecasts. Plan again with them.", 1.4 nm under motor in the pass, the stand-on note, and the warning with the planner's note on the rocks off the 70 m island and PAC 201 ¶190. The first run had no warning: a pass with only a stored line (no area, no gate) was not matched for its cautions, which hid Thulin Passage's too; now the steps on its line match it.

**False Narrows**, 2026-12-19: Pylades Channel → Percy Anchorage (slow mode): the path finder on the stored line through the narrows (32 points); planned for Mon 21 Dec 10:00 with `--no-wind`: 25 min, 2.1 nm under motor in the pass, the shallow pass warning (27 legs shallower than 20 ft, charted 2 ft at chart datum), the cautions with the planner's note "Local knowledge strongly recommended." first, the stand-on note, and the tide note (at least +12.3 ft while passing, 8.3 ft under the keel; enough water 00:20–17:30, above +8.0 ft); the departure window gives the tide at the pass for each departure. The pilot quotes check (`check_bridge_quotes`) found the ¶64 and ¶71 quotes.

**Enterprise Channel**, 2026-12-19: off Clover Point → via the channel → Haro Strait (`--find`, `--no-wind`, slow mode, Mon 21 Dec 10:00): the path finder on the stored line (without the via point it goes round Trial Islands, 2.1 nm against 2.3, as it should); 31 min, 1.8 nm under motor, the shallow pass warning (4 legs, charted 6.5 ft), the planner's note before PAC 201 ¶128, the stand-on note, the tide note (at least +10.4 ft, 10.9 ft under the keel; enough water until 16:50), and one Notice to Mariners, from the Canadian Coast Guard: a submarine cable showing above water near Harling Point, 0.2 nm off the track.

**Newcastle Island Passage**, 2026-12-19: Nanaimo Harbour (49.1650, −123.9250) → Departure Bay (`--find`, `--no-wind`, slow mode, Mon 21 Dec 10:00): the path finder on the stored line (26 waypoints, 2.8 nm in all); 31 min, 2.1 nm under motor, the shallow pass warning (23 legs, charted 6.5 ft), the three PAC 201 cautions, the stand-on note, the tide note (at least +12.6 ft, 13.1 ft under the keel; enough water until 19:30), and one Canadian Coast Guard notice (a submerged vessel 0.2 nm off the track). The start given lies on a gangway of the boat basin, so the first leg, from it to the deep water the path finder moved it to, warns of a footbridge and of the depth: the test's start, not the planner.

**Southern Hood Canal**, 2026-12-19 (the first plan there): off Seabeck → off Hoodsport → Lynch Cove, round the Great Bend (`--find`, `--no-wind`, `--zone PZZ135`, slow mode, Mon 21 Dec 08:30): 19 waypoints, 34.0 nm, 4 check rounds (one leg split in each of the first three); 6 h 30 min. Lynch Cove moved 0.11 nm into 20 ft water. One warning: the last leg, into Lynch Cove, not shown to keep 20 ft (grid minimum 18 ft MLLW, the head of the cove shoaling). The minus tide note (−2.2 to −2.5 ft at Union, Seabeck, Ayock Point and Triton Head that evening); the departure window from 08:00 to 09:00 (10:00 would arrive after sunset); four shelters (Pleasant Harbor, Triton Cove, the Potlatch and Twanoh State Park buoys, unrated without wind) and two marinas (Olympic View at the start, Hood Canal Marina 0.6 nm off).

**Whiterock Passage**, 2026-12-19: Hoskyn Channel → Calm Channel (`--find`, `--no-wind`, slow mode, Mon 21 Dec 10:00): the path finder on the stored line (40 waypoints, 3.5 nm in all); 37 min, 3.0 nm under motor, the shallow pass warning (26 legs, charted 2 ft), PAC 201 ¶35, the stand-on note and the tide note (at least +13.0 ft, 9.0 ft under the keel; enough water 00:30–18:10, above +8.0 ft). Two Canadian Coast Guard notices for the range lights ("Light changed to square tower") came through and are now left out (`CHANGED`, design/NoticesToMariners.md). The line's leg check took 95 min when the scratch check called `depth.check_leg` leg by leg without `depth.prepare_area` (about 40 NOAA chart requests per leg in slow mode, where NOAA has no chart), 37 s with it.

**No wind data**, 2026-12-19: Sidney → Nanaimo on Sat 9 Jan 2027, three weeks out, beyond the forecasts' 16 days: the whole passage timed at 5 kn (the Tartan 4100's `avg_speed_under_sail_no_polar`), 41.7 nm in 8 h 08 min, through Iroquois and Page Passages and Dodd Narrows under motor as usual; the note "No wind data for the whole passage, as the passage lies beyond the wind forecasts (16 days): Plan again once there is a forecast." (the speed is in the one Assumptions line, not repeated), no wind warnings, crosscheck or wave note, the anchorages rated unknown. The same route on Sat 2 Jan (14 days, GFS): the wind warnings with "(GFS, 14 days ahead: low confidence)", no wave note.

## Not tested yet
- `--grid bluetopo` / `--grid both` within a full route (BlueTopo was tested in depth.py only).
- `--motor-below` / `--motor-speed` on their own (`--motor-sog` and the headwind rule were tested on Shilshole → Echo Bay, 19–21 Dec 2026, see Results).
- The interactive map page on a long route (only its static picture was checked).
- The map page on a phone-width screen.
- The PDF in real email apps and on a phone (only checked as a file); the PDF step on macOS or Linux (only Windows Edge so far).
- A server that answers slowly or now and then (only one that does not answer at all was made to fail, see "Servers down" under Results).

## Re-running the checks
Quick smoke tests, from the project folder (each should finish without errors and show the behavior described above):

```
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
python -m tools.prime                                       # NOAA and CHS side by side; with the caches filled about 1.5 min, "24 already current"
python -m tools.chs --clearances                            # only when due (90 days): 260 requests, ~11 min; the Canadian bridges and cables
python -m tools.route --find --depart "<tomorrow> 08:00" "48.0625,-123.0408,John Wayne Marina" "47.0590,-122.8975,Swantown Marina" --pdf <scratch>/so.pdf   # timing test: about 1.5–2 min, both ends moved out of their pockets
```

When a tool changes, re-run its checks and update this section.

**Shelter distance by rating, near the destination kept**, 2026-12-19: Shilshole → Fort Worden (Sun 20 Dec) and Fort Worden → Echo Bay (Mon 21 Dec, `--motor-sog 2`) planned again with great 4 nm, good 3 nm, acceptable 2 nm by water (route.py `SHELTER_MAX_NM`) and without the "closer than the rest of the route" rule. Day 1: Appletree Cove and Port Townsend off the town (1.7 nm off Point Hudson, Fort Worden 1.3 nm on) offered, both acceptable; Fort Flagler buoys (acceptable, 2.2 nm) and Fort Townsend buoys (good, 3.7 nm) listed as not offered for distance; Port Madison (great, 3.9 nm off, 3.4 nm back to Shilshole) left out by the departure rule; Fort Worden itself (within 0.3 nm of the end, `AT_END_NM`) not listed. Day 2: 13 offered, from Aleck Bay to the Sucia buoys round Echo Bay; Echo Bay itself not listed; Ship Harbor (good, 3.6 nm) not offered for distance.

**Cross-current timed** (`over_ground`), 2026-12-19: SOG = √(VMG² − cross²) + along, checked on single values (6 kn with 1 kn across 5.92 kn, 2 kn 5.66, 5 kn with 3 kn across 4.0, 4 kn with 4 kn across the 0.2 kn floor; along only 7.0 and 3.0 for 5 ± 2) and on saved routes timed both ways on the same forecast: Shilshole → Port Townsend (the sample route, Sun 20 Dec, at most 1.1 kn across) 349.6 → 350.2 min, +0.6 min; Fort Worden → Echo Bay (Mon 21 Dec, `--motor-sog 2`, at most 0.8 kn across) +1.0 min, all of it in Rosario Strait.

**Pass boxes** (`pass_boxes`, `gates.slack_windows`), 2026-12-19: `slack_windows` on a made-up series (2.5 … −2.5 … 0.3 kn every 30 min) gave 00:45–01:45 and 03:21–04:00, the edges interpolated. Off Point Evans → Gig Harbor (Wed 23 Dec 10:00, `--no-wind`): one box at the Gig Harbor entrance, "Enough water (tide +2.0 ft or more): 00:50–19:20", the same span as the shallow pass note; drawn in the static picture over the land west of the entrance with its line, and on the Leaflet page (checked in headless Edge screenshots). Port Madison → Tanglewood Island (Wed 23 Dec): a box at Hale Passage (Fox Island), a narrow gate, "all day except 01:27–02:03"; none at the Tacoma Narrows (a wide gate).

**Distance by water, A\*** (`water_distance`), 2026-12-19: the anchorages' calls of six saved tracks (the four days Echo Bay → Olympia, Fort Worden → Echo Bay, Sidney → Nanaimo by Porlier Pass with the passes closed) timed one at a time with the Dijkstra search and with the A\* search: the same distance and track point for every anchorage (133 in all); 4.7 → 1.1 s, 2.1 → 0.8, 0.9 → 0.4, 0.7 → 0.7, 4.8 → 1.2, 5.1 → 0.9 s.

**Kept answers in one SQLite file per folder** (`common._answer_db`), 2026-12-19: the 28,698 NOAA chart answers, 1,337 CHS answers and 1,330 station predictions moved in, every one (count checked). Echo Bay → Fort Worden (Mon 21 Dec 08:02, `--find --no-wind --motor-sog 3.2`) under py-spy: the same report, word for word, with one shared connection (33 s) and with a connection per thread (26 s); the run before the move, with the wind forecast and a timed-out NWS forecast, took 75 s, so the two are not alike. What remains of reading the kept answers, summed over threads: the reads 11 s, unpacking 13 s, the JSON 10 s.
