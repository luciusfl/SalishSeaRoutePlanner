# Data sources

Which source to use when is in AGENTS.md ("Data sources"); how the tools read each one is in Design.md.

Every source the planner uses, what it is used for, and which tool reads it. All are public, with no API key. Where a source publishes a rate limit, or one was met here, it is given with the source; how the planner keeps within it is in Design.md, under "Rate limiter" and "Open-Meteo's allowance" (Caching). Fetched data is cached in .cache/ (Design.md, "Caching"); the ENC chart queries and the SSCOFS values stay on this computer.

## Fetched by the tools

| Source | Provider | Used for | Tool | Address |
|---|---|---|---|---|
| ENC Direct (harbour, approach, coastal, general scales) | NOAA Office of Coast Survey | Depth areas, dredged areas, land, soundings, rocks, wrecks, obstructions and chart coverage for the depth check and the path finder's chart grid; land areas for distances by water, fetch and station choice; bridges and overhead cables for air-draft clearance; named sea areas for waypoint names; charted anchorage symbols and areas as a cross-check of the anchorage records; the dredged areas of the shallow passes (.cache/passes.json, written by hand). Limit (none published; observed): stopped answering this computer (connections reset) on 2026-12-17, twice: after about 260 queries over a few minutes, 8 at once, and after about 555 in 10 minutes, 306 of them in one minute; so 0.25 s apart, 8 at once | depth.py, pathfinder.py, water.py, anchorages.py | gis.charttools.noaa.gov/arcgis/rest/services/encdirect |
| ENC Maritime Chart Service | Canadian Hydrographic Service (Fisheries and Oceans Canada) | Canadian chart land and coverage, for distances by water, station choice and fetch north of the border; depth areas and hazards for the Canadian depth check and path finder; named waters and charted depths for the Canadian anchorage records; chart images under the map in Canadian waters. Limit (none published; observed): stops answering this computer for hours after a burst of a few hundred requests, so 0.5 s apart, 2 at once | chs.py, depth.py, pathfinder.py, anchorages.py, map.py | egisp.dfo-mpo.gc.ca/arcgis/rest/services/chs/ENC_MaritimeChartService/MapServer/exts/MaritimeChartService/MapServer/identify |
| Maritime Chart Service (NOAAChartDisplay) | NOAA Office of Coast Survey | Chart images under the route map and in the PDF | map.py | gis.charttools.noaa.gov/.../MCS/NOAAChartDisplay/MapServer/exts/MaritimeChartService/MapServer/export |
| DEM mosaics (DEM_all, about 3 m) | NOAA NCEI | Depth grid sampled every 25 m along legs the chart leaves undecided (default grid) | depth.py | gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/DEM_all/ImageServer |
| BlueTopo (4 m) | NOAA Office of Coast Survey (AWS open data) | Second depth grid (`--grid bluetopo` or `both`), and the grid used when NCEI fails | depth.py | noaa-ocs-nationalbathymetry-pds.s3.amazonaws.com |
| NONNA 10 (non-navigational bathymetry, 10 m) | Canadian Hydrographic Service | Depths for Canadian legs the chart leaves undecided. Limit (none published; observed): 403 Forbidden after about 430 requests in under a minute, so 1 s apart | chs.py, depth.py | nonna-geoserver.data.chs-shc.ca/geoserver/wcs |
| SSCOFS (Salish Sea and Columbia River Operational Forecast System) | NOAA CO-OPS | Surface tidal current at each step of the track, 72 h ahead (tide, river flow, wind and density) | currents.py | opendap.co-ops.nos.noaa.gov/thredds (OPeNDAP) |
| Tides & Currents data API | NOAA CO-OPS | Tide height predictions (ft above MLLW); current predictions at stations, used beyond SSCOFS's range, for the second ETA and in the crosscheck | tides.py, currents.py | api.tidesandcurrents.noaa.gov/api/prod/datagetter |
| Tides & Currents metadata API | NOAA CO-OPS | Station lists (tide and current), and datums MHHW, MHW, NAVD88 above MLLW for clearances and for converting the depth grids to MLLW | tides.py, currents.py | api.tidesandcurrents.noaa.gov/mdapi/prod/webapi |
| IWLS API | Canadian Hydrographic Service (Fisheries and Oceans Canada) | Tide heights (m above chart datum) and current predictions at Canadian stations, their station list, and the stations' published heights (HHWLT for Canadian clearances) | tides.py, currents.py | api-iwls.dfo-mpo.gc.ca/api/v1 |
| Open-Meteo forecast API | Open-Meteo, republishing NOAA NCEP models | Hourly 10 m wind and gusts at each step: HRRR (3 km), then RRFS (3 km), then GFS (0.25°), the most precise model with a value for that hour. Limit (published): 600 calls a minute, 5,000 an hour, 10,000 a day, per IP; each point a call, over 2 weeks more | wind.py | api.open-meteo.com/v1/gfs |
| Hourly point forecast (digitalDWML) | NOAA National Weather Service | Crosscheck of the model wind along the track, with wave height | crosscheck.py | forecast.weather.gov/MapClick.php |
| Marine zone forecasts | NOAA National Weather Service | Linked per zone in the plan's Marine Weather section (`--zone`) | route.py | forecast.weather.gov/shmrn.php |
| Marine forecasts | Environment Canada | Warnings in effect (gale, storm, strong wind) in the Canadian marine areas the track crosses, and links to them | ecmarine.py, route.py | weather.gc.ca/marine/forecast_e.html |
| Leaflet (npm package) | Leaflet project | Map library, inlined into the page | map.py | registry.npmjs.org/leaflet |
| Archivo web font | Google Fonts | Type on the map page (falls back to the system font) | map.py | fonts.googleapis.com |
| OpenSeaMap | OpenSeaMap project | Links for positions (waypoints, anchorages, marinas); nothing is fetched | common.py | map.openseamap.org |
| Overpass API (OpenStreetMap) | OpenStreetMap contributors (ODbL) | The marinas, boat fuel stations and dump stations, with their tags (name, position, phone, web site, VHF) | marinas.py | overpass-api.de/api/interpreter |
| US Coast Pilot 10, chapters 7 (Strait of Juan de Fuca and Georgia) and 8 (Puget Sound), PDF per chapter | NOAA Office of Coast Survey | Anchorage records (quotes, sheltered and exposed sectors, depth, bottom, cautions); marina facts; entrance, channel and passage cautions in the plan notes; bridge opening rules (read by the agent) | anchorages.py, marinas.py (text in .cache/coastpilot/) | nauticalcharts.noaa.gov/publications/coast-pilot/files/cp10/CPB10_C07_WEB.pdf, _C08_ |
| Sailing Directions PAC 201, Juan de Fuca Strait and Strait of Georgia (edition 2026/11), PDF | Canadian Hydrographic Service | Canadian anchorage records (quotes, shelter, depth, bottom, cautions); marina facts | anchorages.py, marinas.py (text in .cache/sailingdirections_pac201.json) | the link on charts.gc.ca/publications/sailingdirections-instructionsnautiques-eng.html (waves-vagues.dfo-mpo.gc.ca) |
| Mooring buoys (ArcGIS feature layer "PARKS - Mooring Buoys", owned by Washington State Parks) | Washington State Parks and Recreation Commission | Every public buoy in a Washington state park, with its position, number and park area, for the anchorages for shelter (.cache/mooring_buoys.json), fetched yearly | anchorages.py | services5.arcgis.com/4LKAHwqnBooVDUlX/arcgis/rest/services/Parks_Mooring_Buoys/FeatureServer/0 (listed on geo.wa.gov) |
| Marinas' own web sites | each marina or port | VHF channel, phone, fuel, pump-out and depth for the marina records | crawler.py, marinas.py | the site in the marina's OSM record |

## In the project

| Source | Provider | Used for | Tool |
|---|---|---|---|
| Boat polar spreadsheet | Boat owner (boats/) | Boat speed by true wind angle and speed | polar.py |
| Sunrise and sunset | NOAA solar calculation, computed locally (about 1–2 min) | Default departure and the daylight warnings | common.py |

## Read by the agent, not scripted

| Source | Provider | Used for |
|---|---|---|
| Marine zone forecast text (shmrn.php) | NOAA National Weather Service | Advisories and warnings (Small Craft Advisory, Gale Warning) per zone at passage time, passed with `--warn` |
| UW WRF (1.33 km and 4 km), map images | University of Washington Atmospheric Sciences | Crosscheck of the wind models within its range |
| CHS charts and Sailing Directions | Canadian Hydrographic Service | Canadian bridges and overhead cables, and Canadian legs until the scripted check has been tested (the land, depths, named waters and anchorage depths are scripted: chs.py; the PAC 201 anchorages: anchorages.py; HHWLT: tides.py) |
| 48north.com, forums | various | Local knowledge of entrances and channels |
| 33 CFR 161.12 Table 1 (eCFR, ecfr.gov) | US Coast Guard | The vessel traffic service channels and areas in VHF.json |
| Park rules and regulations, Moorage rules; Boat moorage (parks.wa.gov/about-us/rules-and-safety/park-rules-and-regulations, parks.wa.gov/boat-moorage) | Washington State Parks | The buoy limits in mooring_buoys.json: boats up to 45 ft, no rafting, 3 nights, fees 13:00–08:00; Saltwater State Park day use only |
| Park pages and sitemap (parks.wa.gov/find-parks/state-parks/<park>, parks.wa.gov/sitemap.xml; robots.txt allows them) | Washington State Parks | Each park's own page in mooring_buoys.json (`url`), linked from "Washington State Parks" in the plan; the addresses taken from the sitemap, each checked to answer (33 pages, 2 s apart, 2026-12-17). Kept by the yearly rebuild |
| Marine park pages (bcparks.ca: Montague Harbour, Plumper Cove, Princess Louisa and the parks without buoys) | BC Parks | The Canadian park buoys in mooring_buoys.json, written by hand |
| Boating page and bulletins of the Gulf Islands National Park Reserve (parks.canada.ca/pn-np/bc/gulf/activ/navigation-de-plaisance-boating) | Parks Canada | Sidney Spit, Beaumont and Reef Harbour buoys and their limits (15 m under 30 kn, 12 m in 30–37 kn; one vessel per buoy) in mooring_buoys.json |
| 33 CFR 117, drawbridge operation regulations (cited and linked at ecfr.gov; read from the annual edition on govinfo.gov, www.govinfo.gov/content/pkg/CFR-2025-title33-vol1/xml/CFR-2025-title33-vol1-part117.xml, because ecfr.gov redirects automated readers to a block page) | US Coast Guard (Government Publishing Office) | The opening rules of the bridges in bridges.json |
