# Chance, Tartan 4100

To add your own boat: copy this file to boats/<Your boat>.md (e.g. "boats/Catalina 34.md") and change the Value column for your boat. Then make it the active boat: `uv run -m tools.boat --use "Catalina 34"`.

This file is also the example of how a boat file is laid out. Chance sails with Sail Configuration 1; Configurations 2 and 3 show how to add other sails.

For a powerboat, set boat_type to powerboat and motor_speed_kn to her cruising speed. She then runs at that speed straight along every course, whatever the wind, and the settings marked "Sailing" are ignored.

## Settings

The planner reads the first two columns; the third explains them. A setting left empty keeps its default, except draft_ft and air_draft_ft: the planner refuses a boat without them.

Boat speed comes from the speed table of the sail configuration chosen in sail_configuration (see "Sail configurations" at the end). Without any speed table, leave sail_configuration empty: the boat then sails at avg_speed_under_sail_no_polar on every point of sail, closest to the wind at beat_angle_deg and no deeper than 150°. With a speed table those settings are ignored.

| Setting | Value | What it means |
|---|---|---|
| vessel_name | Chance | The boat's name, shown on the plan. |
| model | Tartan 4100 | Make and model, shown on the plan next to the name. |
| boat_type | sailboat | sailboat or powerboat. A powerboat runs at her cruising speed (motor_speed_kn) whatever the wind: no speed table, no tacking or gybing. |
| length_ft | 41.25 | Length over all, in feet (12.57 m). Public mooring buoys take boats up to a length (Washington State Parks 45 ft; Parks Canada 50 ft, and 40 ft in 30–37 kn): a longer boat gets no credit for a park's buoys. Empty: not known, the buoys are counted. |
| draft_ft | 6 | How deep the boat reaches below the waterline (keel, or a powerboat's propellers), in feet. |
| air_draft_ft | 65 | Height of the highest point (the mast top) above the waterline, antennas included, in feet (20 m). Every bridge and overhead cable on the route must clear this. |
| sail_configuration | 1 | Sailing: the number of the sail configuration to plan with, from the list at the end of this file. |
| avg_speed_under_sail_no_polar | 5 | Sailing, without a speed table: the average boat speed under sail in knots, the same on every point of sail. Ignored when a sail configuration is chosen. |
| beat_angle_deg | 45 | Sailing, without a speed table: the closest angle to the true wind she sails upwind, in degrees. Closer to the wind she tacks. (A speed table has its own beat angles.) |
| light_air_kn | 6 | Sailing, without a speed table: below this true wind speed in knots, the average speed is scaled down. |
| depth_margin_ft | 11 | Every course line keeps the draft plus this much water at chart datum (MLLW), in feet: 6 + 11 = 17 ft. The 11 ft are 5 for the lowest tide recorded, 1 for the error of a tide prediction, 4 for the error of the chart, and 1 to spare. |
| anchorage_margin_ft | 4 | Anchorages for shelter need the draft plus this much water at the lowest predicted low water of the day: 6 + 4 = 10 ft. |
| pass_margin_ft | 6 | Narrow passes (the passes with a stored line: Wasp Passage, Deception Pass and the like) need the draft plus this much water at chart datum (MLLW): 6 + 6 = 12 ft, instead of the 17 ft above, on the stored line and in the channel around it (within 300 m), where rocks and shoal soundings are kept 50 m off instead of 100 m. |
| motor_speed_kn | 6 | Boat speed under motor, in knots; for a powerboat her cruising speed through the water, which the whole plan is timed at. In a narrow pass (on its line in the planner's list of passes) the planner always motors a sailboat, whatever the wind. |
| fuel_type | diesel | The engine's fuel: diesel or gasoline. (The Marinas section lists every fuel a marina sells.) |

## Sail configurations

How fast she sails with each set of sails. The setting sail_configuration above says which one a plan uses; you can also ask for another one for a single plan ("Use sail configuration 2").

How to read the tables:
- Each column is a true wind speed; each row is an angle to the true wind (0° is straight into the wind, 90° from the side, 180° from behind). The numbers are the boat's speed through the water, in knots.
- Beat angle: the closest she sails to the wind. For a destination closer to the wind than that, she tacks. Beat speed: her speed at that angle.
- downwind_safety_angle_deg: how far she stays away from dead downwind, in degrees, against an accidental gybe. 30 means no deeper than 150° to the wind: for a destination further downwind she gybes back and forth. 0 means she may sail dead downwind, straight for the destination.
- max_true_wind_kn and max_gust_kn (optional): the most wind, and the strongest gusts, these sails are used in. Where the forecast goes over either, the plan changes to the sails named in sail_configuration_above, for the rest of the passage, and a note says where to change. Without them there is no limit. The 15 and 20 kn for the spinnaker are a cautious value for a small crew; your sailmaker's limit comes first.
- Between the columns and rows the planner takes the values in between. Below 6 kn of wind it scales the speeds down; above 20 kn it uses the 20 kn column.

**Keep this layout, or the planner can't read the speeds:**
- Each set of sails has its own heading, exactly "Sail Configuration" and a number, with nothing after it: "### Sail Configuration 4". Each number is used once.
- The first line under the heading describes the sails in your own words. It is shown on the plan.
- Then come the two tables. Don't rename "Setting", the settings under it, "True wind angle", "Beat angle" or "Beat speed".
- In the speed table you may change the numbers, and add or remove wind speeds (columns) and angles (rows). Wind speeds grow from left to right, and every row in use has a number in each column.
- The angles must reach as deep as she may sail: 150° with a safety angle of 30, 180° with 0.
- To add a set of sails, fill in Sail Configuration 3 or copy a whole section and give it the next number. A section with an empty speed table is ignored.

### Sail Configuration 1

130% genoa and main sail, no spinnaker.

| Setting | Value |
|---|---|
| downwind_safety_angle_deg | 30 |

| True wind angle | 6 kn | 8 kn | 10 kn | 12 kn | 14 kn | 16 kn | 20 kn |
|---|---|---|---|---|---|---|---|
| Beat angle | 44° | 41.5° | 41.1° | 40.3° | 39.1° | 38.5° | 38.5° |
| Beat speed | 4.69 | 5.53 | 6.28 | 6.66 | 6.85 | 6.98 | 7.02 |
| 52° | 5.20 | 6.18 | 6.97 | 7.37 | 7.56 | 7.68 | 7.72 |
| 60° | 5.46 | 6.46 | 7.17 | 7.53 | 7.74 | 7.88 | 8.01 |
| 75° | 5.64 | 6.66 | 7.29 | 7.65 | 7.93 | 8.18 | 8.38 |
| 90° | 5.53 | 6.58 | 7.31 | 7.72 | 8.06 | 8.35 | 8.72 |
| 110° | 5.05 | 6.12 | 6.99 | 7.48 | 7.84 | 8.32 | 9.08 |
| 120° | 4.74 | 5.88 | 6.79 | 7.34 | 7.67 | 8.20 | 8.85 |
| 135° | 4.19 | 5.31 | 6.27 | 6.96 | 7.35 | 7.89 | 8.48 |
| 150° | 3.57 | 4.59 | 5.43 | 6.16 | 6.73 | 7.43 | 8.36 |

Where the numbers come from: an estimate, worked out from the racing certificates named under Sail Configuration 2, for the smaller genoa and for sailing without a spinnaker. Not measured on this boat.

### Sail Configuration 2

130% genoa and main sail upwind; spinnaker and main sail downwind.

An example for boats with a spinnaker: Chance does not carry one.

| Setting | Value |
|---|---|
| downwind_safety_angle_deg | 0 |
| max_true_wind_kn | 15 |
| max_gust_kn | 20 |
| sail_configuration_above | 1 |

| True wind angle | 6 kn | 8 kn | 10 kn | 12 kn | 14 kn | 16 kn | 20 kn |
|---|---|---|---|---|---|---|---|
| Beat angle | 44° | 41.5° | 41.1° | 40.3° | 39.1° | 38.5° | 38.5° |
| Beat speed | 4.69 | 5.53 | 6.28 | 6.66 | 6.85 | 6.98 | 7.02 |
| 52° | 5.20 | 6.18 | 6.97 | 7.37 | 7.56 | 7.68 | 7.72 |
| 60° | 5.46 | 6.46 | 7.17 | 7.53 | 7.74 | 7.88 | 8.01 |
| 75° | 5.64 | 6.66 | 7.29 | 7.65 | 7.93 | 8.18 | 8.38 |
| 90° | 5.53 | 6.58 | 7.31 | 7.72 | 8.06 | 8.35 | 8.72 |
| 110° | 5.73 | 6.92 | 7.62 | 8.00 | 8.35 | 8.68 | 9.14 |
| 120° | 5.55 | 6.70 | 7.49 | 7.94 | 8.35 | 8.74 | 9.45 |
| 135° | 4.98 | 6.12 | 7.08 | 7.66 | 8.09 | 8.51 | 9.31 |
| 150° | 4.36 | 5.32 | 6.39 | 7.03 | 7.51 | 7.86 | 8.46 |
| 180° | 3.12 | 3.72 | 5.01 | 5.77 | 6.35 | 6.90 | 7.88 |

Where the numbers come from: the middle value of 5 racing certificates (ORC) of Tartan 4100s, by [Telltale Sailing](https://telltaleapp.ca/polars/model/tartan-4100), 14 Dec 2026. Not measured on this boat. Changed for this boat:
- Beat speed and 52° to 90°: as in Sail Configuration 1, for the 130% genoa (the certificates' genoas are taken to be about 155%).
- 150° in 6 to 14 kn: the source gives no value; its best downwind speed (at 147° to 150°) is used.
- 180°: an estimate, the source gives none. The fall in speed toward dead downwind is carried on from the two deepest angles known.

### Sail Configuration 3

Not filled in yet. Describe the sails here, for example: 100% jib and main sail.

| Setting | Value |
|---|---|
| downwind_safety_angle_deg |  |

| True wind angle | 6 kn | 8 kn | 10 kn | 12 kn | 14 kn | 16 kn | 20 kn |
|---|---|---|---|---|---|---|---|
| Beat angle |  |  |  |  |  |  |  |
| Beat speed |  |  |  |  |  |  |  |
| 52° |  |  |  |  |  |  |  |
| 60° |  |  |  |  |  |  |  |
| 75° |  |  |  |  |  |  |  |
| 90° |  |  |  |  |  |  |  |
| 110° |  |  |  |  |  |  |  |
| 120° |  |  |  |  |  |  |  |
| 135° |  |  |  |  |  |  |  |
| 150° |  |  |  |  |  |  |  |
