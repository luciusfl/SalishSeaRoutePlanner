# Chance, Tartan 4100

To add your own boat: copy this file to boats/<Your boat>.md (e.g. "boats/Catalina 34.md") and change the Value column for your boat. Then make it the active boat: `uv run -m tools.boat --use "Catalina 34"`.

For a powerboat, set boat_type to powerboat and motor_speed_kn to her cruising speed. She then runs at that speed straight along every course, whatever the wind, and the settings marked "Sailing" are ignored.

## Settings

The planner reads the first two columns; the third explains them. A setting left empty keeps its default.

Boat speed comes from a polar spreadsheet (polar_filename). Without one, leave polar_filename empty: the boat then sails at avg_speed_under_sail_no_polar on every point of sail, closest to the wind at beat_angle_deg. With a polar those settings are ignored, unless its file is not found.

| Setting | Value | What it means |
|---|---|---|
| vessel_name | Chance | The boat's name, shown on the plan. |
| model | Tartan 4100 | Make and model, shown on the plan next to the name. |
| boat_type | sailboat | sailboat or powerboat. A powerboat runs at her cruising speed (motor_speed_kn) whatever the wind: no polar, no tacking or gybing. |
| length_ft | 41.25 | Length over all, in feet (12.57 m). Public mooring buoys take boats up to a length (Washington State Parks 45 ft; Parks Canada 50 ft, and 40 ft in 30–37 kn): a longer boat gets no credit for a park's buoys. Empty: not known, the buoys are counted. |
| draft_ft | 6 | How deep the boat reaches below the waterline (keel, or a powerboat's propellers), in feet. |
| air_draft_ft | 65 | Height of the highest point (the mast top) above the waterline, antennas included, in feet (20 m). Every bridge and overhead cable on the route must clear this. |
| polar_filename | Tartan 4100 Polar.xlsx | Sailing: the spreadsheet with the boat's speed table (polar diagram): the boat speed for each wind speed and wind angle. It sits in this folder. |
| polar_sheet_name | No-Spin 130% Table | Sailing: which sheet of that spreadsheet to use. This one is for sailing without a spinnaker ("No-Spin"), with a 130% genoa: a headsail whose foot reaches back past the mast, 130% of the distance from the mast to the forestay. |
| avg_speed_under_sail_no_polar | 5 | Sailing, without a polar: the average boat speed under sail in knots, the same on every point of sail. Ignored when the polar is there; used if its file is not found. |
| beat_angle_deg | 45 | Sailing, without a polar: the closest angle to the true wind she sails upwind, in degrees. Closer to the wind she tacks. (A polar has its own beat angles.) |
| light_air_kn | 6 | Sailing, without a polar: below this true wind speed in knots, the average speed is scaled down. |
| max_true_wind_angle_deg | 150 | Sailing: the deepest angle to the wind the planner sails downwind, in degrees off the bow. It never runs dead downwind for safety to reduce the risk of an accidental gybe. For a destination further downwind it gybes at this angle. |
| min_depth_ft | 20 | Every course line keeps at least this much water at chart datum (MLLW), in feet: the draft plus room for waves, chart errors and low tides. |
| anchorage_margin_ft | 4 | Anchorages for shelter need the draft plus this much water at the lowest predicted low water of the day: 6 + 4 = 10 ft. |
| pass_margin_ft | 6 | Narrow passes (the passes with a stored line: Wasp Passage, Deception Pass and the like) need the draft plus this much water at chart datum (MLLW): 6 + 6 = 12 ft, instead of the 20 ft above, on the stored line and in the channel around it (within 300 m), where rocks and shoal soundings are kept 50 m off instead of 100 m. |
| motor_speed_kn | 6 | Boat speed under motor, in knots; for a powerboat her cruising speed through the water, which the whole plan is timed at. In a narrow pass (on its line in the planner's list of passes) the planner always motors a sailboat, whatever the wind. |
| fuel_type | diesel | The engine's fuel: diesel or gasoline. (The Marinas section lists every fuel a marina sells.) |

## Speed
- The polar table covers 6–20 kn true wind speed. Below 6 kn the speeds are scaled down linearly (light air is flagged); above 20 kn the 20 kn values are used.
- The beat angle (how close to the wind she sails) comes from the polar: about 41° true wind angle.
