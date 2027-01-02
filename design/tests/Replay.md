# Recorded web answers: whole plans without the internet

Part of [Testing](../Testing.md); how it works, not a list of results like the other files here. How to use it: `uv run --group test -m tools.replay` (tools/replay.py, tests/test_replay.py).

**Read this before relying on a recording.** A thinned recording holds charts and tidal currents only within about 3 nm of the box around its route (`replay.THIN_MARGIN`). Further out it holds empty chart features and currents of 0, which look like open, still water and raise no error. **When a change makes the planner look further than that from the route, record the passage again** (or raise the margin and thin the full recording again), and don't believe a pass until then. The replay watches for it (`replay.watching`): a leg checked on the NOAA chart or an SSCOFS current asked outside the area is named and fails the case. It does not see other uses of the chart answers, such as distances by water or an anchorage's fetch.

## Why
The user's idea (2026-12-31): tests must not ask the real servers, least of all Open-Meteo, whose free allowance is limited; and an outage should be tested on purpose, not waited for. The test cases of one rule bring their own made-up input; the automatic check and the sample plans ask the real servers, so their results change with every forecast. A recorded plan stands between them: the real answers, the whole program, the same result every time.

## Recording
`replay record NAME -- [route.py arguments]` makes the plan with the real servers in a process of its own and keeps:
- **Every request and answer as it went over the line** (`listening`): request line, status line, every header, the body with its chunk marks, and the time taken. It listens inside Python's http.client, which every request of the tools goes through, so nothing in common.py knows of it.
- **The clock** when the plan began, and the servers no connection could be made to.
- **The kept data the plan began with and read** (`tracked_cache`): what git holds, the path finder's tiles and the hazard list. It begins without forecasts, tide predictions, chart answers and notices, so those are asked for. The request counts are written to the computer's real `request_log.sqlite`, so Open-Meteo's allowance is kept.
- **The result expected** (`essence`): track, times, depth checks, wind, current, warnings and notes, in NAME.json, readable in a change.

Before writing, cookies and sign-ins are taken out (`cleaned`), and a recording that holds the name of this computer or its user, or git's user or address, is refused (`private_words`). `show` lists the answers that were a server's failure: a recording made during an outage replays the outage.

**Where.** `tests/recordings/`: one zip per recording, and `kept/` with the data plans begin with, each file once however many recordings use it (the largest is the station map, 3 MB). Large recordings go to `tests/recordings/local/` (`local/NAME`), which git ignores.

**Thinning** (`replay thin NAME NEW`; the user, 2026-12-31: 33 MB was too much, and much of it not needed). Only what lies outside the box around the route and 3 nm more is left out, of two kinds of answers:
- ENC Direct: a feature wholly outside becomes an empty one, `{"attributes": {}}`. Not dropped, as the planner asks for the next page by how many features came.
- SSCOFS: the values outside become 0. The length stays, and zeros take no room.
- Every request and header stays, except the stated length of a body made shorter. The copy is written only when its plan comes out the same. Shilshole → Kingston: 26 MB to 4.5, 46 of 155 answers thinned.

## Playing
`replay play NAME` makes the plan again, in a process of its own with its own `.cache` folder (the environment variable `PLANNER_CACHE`):
- **The clock** starts at the recorded time and runs on (the package time-machine), so "tomorrow", the forecast hours and the age of kept data are as they were.
- **A server on this computer** (`Server`, 127.0.0.1, a free port) sends the recorded bytes back over real connections (`only_from`), so the planner's own connections, redirects, retries, time limits and page reading run as always. A request asked twice gets its answers in the order recorded.
- **A recording from before the water level forecast** (no request for it in it) is played with `--tide-tables` (`_without`), so it need not be made again.
- **A request not recorded** is answered 404, named, and fails the case. Nothing goes to the internet: every address leads to the server here, and GDAL is given a proxy that does not exist.
- **Outages** (`play NAME SERVER=HOW`, `OUTAGES`): one server, or all, busy (503), refusing (429), answering nothing, answering a web page instead of data, closing without a word, or cutting its answer in half. After an outage the plan may ask for other things than were recorded (another hour's tide), and gets 404 for them: such a plan can lack more than the one server's data.

After a change meant to change a plan: `replay accept NAME`, and read the difference in NAME.json before committing it.

## What it does not show
- That a server has changed its answers: that is for the automatic check and the sample plans, which ask the real ones.
- Encryption, certificates, finding a server's address: left out on the way to the server here. So are the pauses between requests and before asking again.
- BlueTopo, read by GDAL over connections of its own: not recorded.
- Canadian water: no recording yet, as CHS NONNA did not answer on 2026-12-31. To be made when it does.
- The map page and the PDF: the recorded plans make neither, so no chart pictures are kept.
