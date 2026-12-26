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
