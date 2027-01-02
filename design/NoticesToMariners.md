# Notices to Mariners (notices.py)

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md).

## What it is for
The plan's "Notices to Mariners" section lists the temporary notices that matter for this passage: a light out, a buoy missing or off station, a wreck or obstruction, a closed area, a naval exercise, dredging or construction in the water the boat passes through. No chart shows these. Permanent corrections (a buoy moved, a new wreck charted) already reach the plan through the charts' own updates (see [Caching](Caching.md), the chart updates).

**The rule** (the user's, 2026-12-19): only what matters. The weekly notices hold far too much for one trip, and a long list would be skipped, burying the one notice that counts. So the filter is strict, and the section appears only when a notice is left after it. It is on by default for now (`route.py --no-notices` leaves it out), while the user watches how many come back over a few weeks; it was meant to be off by default, asked for with "include notice to mariners" in the prompt, and may go back to that.

## Sources
Both are official and machine-readable; neither publishes a request limit (datasources.md).
- **US Coast Guard, Local Notice to Mariners data:** the Navigation Center's MSI page (navcen.uscg.gov/msi) lists GeoJSON files, one family per kind, each in pages of 1,000: aid discrepancies (federal and private aids: extinguished, missing, off station, damaged), temporary changes, hazards to navigation, bridges, marine construction, marine events, naval activity, safety zones, MSIBs, miscellaneous, and families left out (below). Each notice has its geometry (point, line or area), a title of the form "Waterway - Place/General/Kind/Subkind", a description, and begin and end dates; discrepancies carry the aid's name and a status code. Nationwide: only District 13 (`ATU` 13, the Pacific Northwest) is kept. NAVCEN updates the data every 15 minutes; its older daily XML file is retired. The page is read for the list of files each time it is fetched, as the number of pages per kind changes; a file it lists but the server lacks (404) is skipped. On 2026-12-26: the page (0.3 MB) and 35 files (6.8 MB, 6,000 notices, about 160 of them District 13); there is no file per district, and every kind but three small ones held one for District 13.
- **Canadian Coast Guard, navigational warnings (NAVWARNs):** the e-Navigation WFS layer `nis:nw_en` (e-nav.ccg-gcc.gc.ca/geoserver), listed on the e-Navigation portal, asked once for the whole region (`CA_BOX`) in GeoJSON, so one answer serves every plan (209 KB and 241 warnings on 2026-12-26, most in Vancouver Harbour and the Fraser River). Each warning has its geometry, NAVWARN number, subject, categories, area, the aid it concerns, a description, its validity (until cancelled, or a date) and a link to its own page. The NAVWARN search pages (nis.ccg-gcc.gc.ca) are for people: their exports sit behind a reCAPTCHA, so they are not used.

## The filter
`along_route(points)` takes every step's position and time and keeps a notice only if all of these hold:
1. **Near the track:** its point, line or area lies within 0.5 nm of the track (`NEAR_NM`; an area the track crosses counts as 0). A notice of several separate points, lines or areas is measured to each of them: the water between them is not part of it, nor is a hole in an area (`_parts`).
2. **In force when the boat passes:** at the time the boat is nearest to it, between its begin and end dates (a NAVWARN's `valid_until`).
3. **A kind that changes the passage.** Left out:
   - permanent and proposed changes, advance notices (they become chart corrections), corrections (an aid back in order), space operations, and the families with no notices for the region (`US_SKIP`);
   - aids reported working again, relit, repaired or renamed (`RESTORED`: on Echo Bay → Desolation Sound, Lund and Major Islet lights), and a lasting change of a light or its structure, "Light changed from …" or "Light changed to …" (`CHANGED`), unless the text says the light is out (`OUT`: unlit, extinguished, inoperative, out of service, off station, missing): on Hoskyn Channel → Calm Channel (2026-12-19) the Whiterock Passage range lights' "Light changed to square tower", which had come through when the test matched only "changed from" at the start of the text;
   - scientific equipment and subsurface moorings;
   - regattas (the user's decision: three Shilshole Bay regatta notices on Shilshole → Port Townsend) and swim events (`\bSwim`, the user's decision, 2026-12-23: a solo swim Gig Harbor → Browns Point on Sequim Bay → Olympia);
   - notices for large ships, such as Quiet Sound's voluntary slowdown for whales in Admiralty Inlet (`SKIP_TEXT`).
4. **A light's fault only in the dark:** a light extinguished, unlit, dim or replaced by a buoy matters only when the boat passes it between sunset and sunrise; a missing, damaged or off-station aid matters in daylight too.
5. **One line per notice**, however many shapes it has, in order of passing time.

## The line
One item per notice, wrapping over as many lines as it needs: passing time, the place linked to the notice's position on DeepZoom, the kind, the notice's text, whole up to 600 visible characters in all (`LINE_MAX`: 4 printed lines of the PDF, about 150 each; the user, 2026-12-23), longer ones cut at the last full sentence within it, or at a word with "…" when that sentence ends before 60 % of the room (the longest in District 13 run to about 3,000 characters), how far off the track, and the source linked:
"Thu 08:00 Strait of Juan De Fuca - Sequim Bay: The Pacific Northwest National Laboratory (PNNL) will be deploying a buoy for research activities in Sequim Bay, … The accompanying research vessel may be hailed on VHF-FM channel 16. … (0.5 nm off; USCG)".
A US title gives the place (before "/General/") and the kind (after it, parentheses and "Miscellaneous" dropped); a discrepancy code is put in words ("DAYMK MISSING/STRUCT DMGD": daymark missing, structure damaged; TRLB: temporarily replaced by a lighted buoy). A Canadian line names the aid, or else the area, and its NAVWARN number. A US line links to the MSI page, as the data gives no address for the single notice.

## In the plan
route.py starts the download with the plan, before the route is known (`Reading`, below), works the result into the plan with the other lookups after the timing (`notices_on_route`) and puts the section right after the notes: in the text report, on the map page above the map, and in the PDF ([Report](Report.md)). The section is shown only when a notice is left or a source could not be read.

## Caching and outages
- **In the background, 20 s at most** (`Reading`; the user, 2026-12-26: the notices are not essential for a recreational cruiser and must not hold up a plan). The download begins as the plan starts, US and Canada side by side, the US files 4 at a time, 0.25 s apart (37 requests, 7.4 MB, about 9 s), while the route is found and timed. `MAX_S` (20 s) after the start nothing more is asked, and the plan waits no longer. The threads are daemons, so one still waiting for a server does not hold up the end of the plan.
- **Kept 6 hours** (`KEEP_H`; the user, 2026-12-26) in `.cache/notices/` (local only, not in git), each file as it comes in: plans within that time ask nothing, and after a download cut short the next plan asks only for the missing files. Files a day past their age are deleted.
- **A source not read, or not whole,** gives one line in the section, not a warning, and the plan goes on with the notices that did come in: "US Coast Guard Local Notice to Mariners: not retrieved, as the server responded too slowly. Check them before leaving."; or "as the server answered with HTTP error 503", "as the server could not be reached", "as the server's answer could not be read" (a page such as "down for maintenance" sent as a good answer, or an MSI page that names no files: never taken for no notices, and not kept); "only partly retrieved (12 of 35 files)". No older copy is used in its place: notices go stale fast.
- **By the plan, not by the background download:** that would ask the Coast Guard every 6 hours, day and night, for notices most of which no plan reads.

## Watching it
To be filled in over the coming weeks: the number of lines per plan, and notices that slipped through or were wrongly left out, so the filter can be tuned. Known limits are in [Limitations](Limitations.md), the tests in [Testing](Testing.md).
