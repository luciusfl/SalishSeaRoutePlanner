# Chance, Tartan 4100

To add your own boat: copy this file to boats/<Your boat>.md (e.g. "boats/Catalina 34.md") and change the Value column for your boat. Then make it the active boat: `python -m tools.boat --use "Catalina 34"`.

## Settings

The planner reads the first two columns; the third explains them. A setting left empty keeps its default.

Boat speed comes from a polar spreadsheet (polar_filename). Without one, leave polar_filename empty: the boat then sails at avg_speed_under_sail_no_polar on every point of sail, closest to the wind at beat_angle_deg. With a polar those settings are ignored, unless its file is not found.

| Setting | Value | What it means |
|---|---|---|
| vessel_name | Chance | The boat's name, shown on the plan. |
| model | Tartan 4100 | Make and model, shown on the plan next to the name. |
| length_ft | 41.25 | Length over all, in feet (12.57 m). Public mooring buoys take boats up to a length (Washington State Parks 45 ft; Parks Canada 50 ft, and 40 ft in 30–37 kn): a longer boat gets no credit for a park's buoys. Empty: not known, the buoys are counted. |
| draft_ft | 6 | How deep the keel reaches below the waterline, in feet. |
| air_draft_ft | 65 | Height of the mast top above the waterline, antennas included, in feet (20 m). Every bridge and overhead cable on the route must clear this. |
| polar_filename | Tartan 4100 Polar.xlsx | The spreadsheet with the boat's speed table (polar diagram): the boat speed for each wind speed and wind angle. It sits in this folder. |
| polar_sheet_name | No-Spin 130% Table | Which sheet of that spreadsheet to use. This one is for sailing without a spinnaker ("No-Spin"), with a 130% genoa: a headsail whose foot reaches back past the mast, 130% of the distance from the mast to the forestay. |
| polar_speed_factor | 0.9 | The planner sails at this share of the polar's speeds: 0.9 means 10% slower. Polars are made for a clean boat in race trim; the 10% covers a cruising load, the time lost in tacks and gybes, and the polar's own inaccuracy. |
| avg_speed_under_sail_no_polar | 5 | Without a polar: the average boat speed under sail in knots, the same on every point of sail. Ignored when the polar is there; used if its file is not found. |
| beat_angle_deg | 45 | Without a polar: the closest angle to the true wind she sails upwind, in degrees. Closer to the wind she tacks. (A polar has its own beat angles.) |
| light_air_kn | 6 | Without a polar: below this true wind speed in knots, the average speed is scaled down. |
| max_true_wind_angle_deg | 150 | The deepest angle to the wind the planner sails downwind, in degrees off the bow. It never runs dead downwind for safety to reduce the risk of an accidental gybe. For a destination further downwind it gybes at this angle. |
| min_depth_ft | 20 | Every course line keeps at least this much water at chart datum (MLLW), in feet: the draft plus room for waves, chart errors and low tides. |
| anchorage_margin_ft | 4 | Anchorages for shelter need the draft plus this much water at the lowest predicted low water of the day: 6 + 4 = 10 ft. |
| pass_margin_ft | 10 | Narrow passes (Wasp Passage, Deception Pass and the like) are taken on a line checked on the chart that keeps the draft plus this much water at chart datum (MLLW): 6 + 10 = 16 ft, instead of the 20 ft above. |
| motor_speed_kn | 6 | Boat speed under motor, in knots. In a narrow pass (on its line in the planner's list of passes) the planner motors where sailing would mean tacking or gybing. |
| fuel_type | diesel | The engine's fuel: diesel or gasoline. (The Marinas section lists every fuel a marina sells.) |

## Speed
- The polar table covers 6–20 kn true wind speed. Below 6 kn the speeds are scaled down linearly (light air is flagged); above 20 kn the 20 kn values are used.
- The beat angle (how close to the wind she sails) comes from the polar: about 41° true wind angle.
