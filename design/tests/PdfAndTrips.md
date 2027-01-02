# Test results: the PDF and the trip of several days

Part of [Testing](../Testing.md): the results of the tests of [PdfAndTrips](../PdfAndTrips.md), in the order they were made (each with its date). Record a new result here, at the end.

**Atlas (map.py), Olympia → Desolation Sound, 2026-12-16** (244 nm, rebuilt from the saved track): an overview and 12 map pages, 19 letter pages in all, 4.3 MB PDF, 9.8 MB page, 17 s. Checked by extracting every picture from the PDF:
- The overview, first drawn from the route's tiles, was 789 px wide and printed across two pages; it now has its own chart image in the page's shape. Page 12's outline ran off its top, so its number was hidden; the overview now fits every outline.
- The map pages follow the passage and are readable: soundings, track labels, wind and current arrows.
- Sequim Bay → Olympia (92 nm) now gets an overview and 5 map pages instead of 4 slices.

**PDF (map.py `--pdf`)**, Port Townsend plan: 4 letter pages, 0.8 MB, about 5 s. Checked page by page: the warnings and leg table are on page 1, the map is on page 2 at full height, and the links work.
- **Found and fixed:**
  - The first print kept the screen sizes, and the leg table lost its SOG column behind a scroll bar. The print rules came before the screen rules they were meant to override, so they now come last.
  - Page 1 was half empty because the map picture didn't fit below the warnings. The leg table now goes there instead.
  - Edge wrote no file when the script checked right away (see the PDF bullet above).

**Atlas of 4 pages**, 2026-12-19: Sidney → Nanaimo of Sat 9 Jan 2027 (41.7 nm, start and end 40 nm apart) rebuilt from its saved track: an overview and 4 map pages at 14 m per px (before: one picture at about 25 m per px), 9 letter pages, 80 s in slow mode; checked by extracting the pictures: the overview shows the four numbered outlines, the map pages the chart's soundings and the anchorage numbers.

**Multi-day trip page** (tools/multiday.py), 2026-12-25: Sequim Bay → Port Madison → Gig Harbor → Olympia, Sat 26 to Mon 28 Dec, each day planned with `--day N` (38, 27, 25 s), then built in 3 s: a 24-page PDF, the artifact folder and the single HTML. Night 1 Port Madison acceptable from `at_end`, lowest tide −2.6 ft at Sun 00:31 in red; night 2 the Gig Harbor marina, −1.3 ft at Mon 01:44 (to the 09:00 departure). Wind figures over 20 kn red, the thresholds ("25 kn or more") not; a Coast Pilot quote kept whole in the first sentence. In headless Edge, the single HTML opened as a file: the shown frame set to its page's height (3,593 px), day 3 picked later to 3,321 px, one scroll bar, the day page as wide as the header. Not tested: the "Trip in DeepZoom" click (the same script as a day page's, with three routes).

**Printed map pages from the kept squares** (`map._chart_stitched`), 2026-12-24: the atlas pages of the five sample days (20 pages, square levels 14.1 and 20 m/px for pages at 13.8–21.7 m/px) need 8–14 squares a plan, and every one was kept already (the background download); La Conner page 2 against its own-box picture: the same chart, a mean difference of 6 values in 255 a pixel, the stitched one with a few more place names (rendered one level finer); 0.2 s a page against 0.05 s for a kept picture. No seam visible where Echo day 1's page 2 joins four squares.

**Windy links in the PDF** (the user, 2026-12-24), Shilshole → Fort Worden rebuilt from its saved track: the PDF holds the 9 Windy links of the page (Windy 1 and 2 and Destination Forecast in Marine Weather on page 1, one per offered anchorage in the Weather column on page 7), and no DeepZoom route link.

**PDF printing without Edge's background requests** (`map.QUIET_BROWSER`), 2026-12-24: Shilshole → Port Townsend's whole page (with the printed map pages) printed again and again with the planner's command: 5 hangs in 45 prints (no PDF after 40–90 s; the others 2.2–4.0 s), in no pattern with free memory (1.4–1.8 GB free, the hangs at 1.5 and 1.6 GB). The page without its Google Fonts link: 0 of 12. With the font and Edge's background requests off: 0 of 37, the PDF the same size as with the font (2,266,578 bytes; a PDF printed without the font is smaller). Google Fonts itself answered in 0.12 s (stylesheet) and 0.15–0.3 s (font files).

**Font inside the page, 20 s wait** (`map.font_css`, `write_pdf`), 2026-12-24: the pages of Shilshole → Port Townsend (6.4 MB with the printed maps) and Fort Worden → Echo Bay (8.2 MB) load nothing from the web (no script, link, image or frame address outside the page). Their PDFs use Archivo as before (the same fonts as the PDF printed with the font from Google Fonts, 2,266,580 against 2,266,578 bytes; printed without it, Segoe UI throughout and 2,053,961 bytes). 50 prints through `write_pdf`, the two pages in turn: 49 in 2.9–3.6 s, 1 hung (Fort Worden → Echo Bay) and printed on the second try, 23.4 s in all.

**PDF without `--virtual-time-budget`** (`map.write_pdf`), 2026-12-24: Shilshole → Port Townsend's and Fort Worden → Echo Bay's pages (font inside) printed with and without it: the same PDFs (8 pages each, 2,266,580 and 2,180,648 bytes both ways, the same text and the same 5 pictures). 100 prints without it, the two pages in turn: none hung, 2.4–4.8 s (mean 3.4 s); with it, 1 of 50 had hung.

**Hangs noted in the service log** (`map.write_pdf`), 2026-12-24: a hang made for the first try (the browser call raising its timeout) gave "PDF: the browser hung, stopped after … s (try 1 of 2, hangtest.pdf)" and "PDF: printed on try 2 of 2 (hangtest.pdf)" in .cache/service_log.txt, and the PDF (2,180,648 bytes) from the second try.

**The PDF by ReportLab** (tools/pdf.py), 2026-12-26: the ten sample day plans, a trip's summary and a plan with Leg Details and Assumptions, each made from the same page by headless Edge and by ReportLab: the same number of pages in all twelve, every word and link of the page in the PDF (`lost`), 0.2–0.4 s against 2.6–3.4 s (and 0.7 s once to load the library), 19.3 MB against 23.4 MB in all. Read side by side: the same lines on nearly every page; a time range stays on one line where Edge cut it in two. The selftest's `pdf_whole` page (a table of 60 rows, a cell and a picture taller than a page, a day box over several pages, SENĆOŦEN letters, an unknown element) loses nothing. Run on Windows only.

**A trip's summary page** (tools/multiday.py, tools/pdf.py), 2026-12-26: Shilshole → Echo Bay: a gale watch for "East Entrance U.S. Waters Strait of Juan de Fuca" was cut at "U.S.", now whole; the page then just full, the gap after its last line had started an empty page (18 pages), now 17, day 1 from page 2 and day 2 from page 10 as the page says. The selftest's `pdf_whole` finds the empty page without the fix. A summary longer than a page moves the page numbers it gives.

**No empty page before the map** (`pdf.write_pdf`), 2026-12-27: with page 1 just full, the gap after its last line started an empty page 2 before the map (Sidney → Bedwell Harbour, 4 pages, now 3): gaps before a page break are dropped, as at the end of the PDF. The selftest's `pdf_whole` finds it without the fix; no empty page in the 15 sample PDFs.
