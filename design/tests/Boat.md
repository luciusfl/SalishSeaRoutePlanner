# Test results: the boat and its polar

Part of [Testing](../Testing.md): the results of the tests of [Boat](../Boat.md), in the order they were made (each with its date). Record a new result here, at the end.

**boat.py**, after the move to boats/:
- The Tartan 4100 file gives the same polar values as before (12 kn at 90° = 7.72 kn) and the same quick-route result.
- A boat without a polar (fixed 6 kn, beat 45°) on the same route: 6.0 kn boat speed, still gybing at 150°, and the summary in the route JSON. On 2026-12-17, the Tartan 4100 with its polar file moved away: the console line, "fixed 5 kn, beat 45° (polar Tartan 4100 Polar.xlsx not found)" in the summary, 5.0 kn at 12 kn true wind and 2.5 kn at 3 kn, and the plan's note (Shilshole → Kingston, `--no-depth`); with the file back, 12 kn at 90° = 7.72 kn again.
- The plan names the boat under the title (page, PDF and text report).
- Two boat files without boat.txt: every tool stops and asks for `--use`; `--use test` picks "Test Boat" by name prefix and writes boat.txt; `--list` marks it. Re-checked on 2026-12-17 after the move to a settings table: the same summary and polar values (12 kn at 90° = 7.72 kn).

**polar.py**
- Values at every table point match the "No-Spin 130% Table" sheet exactly (e.g. 12 kn / 90° = 7.72 kn).
- TWA below the beat angle is clamped to the beat angle, above 150° to 150°, and TWS above 20 kn uses the 20 kn values.

**A fixed speed** (`route.py --speed 5`), 2026-12-26: Shilshole → Poulsbo, 27 Dec 07:58, 12.7 nm with 24 kn of wind and 1.6 kn of foul current in Agate Passage: every step at exactly 5.00 kn, 7.9 nm sailed, 1.2 tacked, 1.1 gybed, 2.5 motored in the passes, ETA 10:50 (10:56 with the wave and headwind losses, from a boat file without a polar). With the boat file's angles at 0° and 180°: no tack or gybe, 5.00 kn toward the mark at 9° to 174° from the wind, ETA 10:43. Without `--speed`, La Conner → Spencer Spit by the version before and this one on the same forecast: the same track file, value for value; `selftest` 25 of 25, the ten sample plans 193 s, the same departures and ETAs as the run before.

**A powerboat** (`boat_type` powerboat, 12 kn, draft 3 ft, 14 ft high, 15 ft minimum depth), 2026-12-26: Shilshole → Poulsbo, 27 Dec 08:00, up to 24 kn of wind and 1.3 kn of foul current: every leg at 12.0 kn, ETA 09:04, no tack, gybe, "reef" or other word about sailing. Sidney → Nanaimo with a proposed departure: 09:55, Dodd Narrows at slack, ETA 13:34. With `--speed 7`, Shilshole → Point Hudson leaving 14:30: ETA 19:03, after sunset, no talk of motoring. `selftest` 26 of 26. The sailboat is unchanged: the ten sample plans gave the same departures, ETAs, tracks and warnings as the run before, and Spencer Spit → Bedwell Harbour by the version before and this one the same track file but for `boat.type`. The samples took 250 s against 193 s, from other load on the computer: run in turn, both versions took 17–18 s.

**A spinnaker and no polar** (the boat file with an average of 6 kn, `beat_angle_deg` 40, `max_true_wind_angle_deg` 180), 2026-12-26: Shilshole → Poulsbo, 27 Dec 08:00: tacked only inside 40° (1.2 nm, about one tack), sailed straight up to 167° from the wind, no gybe; 5.5–5.9 kn after the waves, ETA 10:21; with `--speed 6` as well 6.00 kn throughout, ETA 10:17.

**Sail configurations** in the boat file, 2026-12-26: `selftest` 27 of 27. Configuration 1 (the spreadsheet's speeds at two decimals) against the spreadsheet: Spencer Spit → Bedwell Harbour, 5 h 35 min, 2 s later on the same forecast; the ten sample plans 206 s, the same departures, tracks and depth checks, ETAs within a minute. The ten samples by the version before with the spreadsheet and by this one on the same forecast: the same departures, recommendations and warnings, boat speed within 0.004 kn at every step, ETAs within 14 s (the longest, 14 h), other departures of the window within 2 min (a rounded speed tips a step over the 2 kn motoring limit). Shilshole → Point Hudson, 27 Dec 08:00, wind from behind: configuration 1 gybes 25.9 nm at 150°, ETA 12:33; configuration 2 sails straight at up to 177° from the wind, no gybe, ETA 12:00.
