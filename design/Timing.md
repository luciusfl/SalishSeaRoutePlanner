# Timing the passage

Part of the planner's design notes; the overview and the index are in [Design.md](../Design.md).

## 2. Legs and steps
- **Input:** a list of waypoints and a departure time. With `--date` instead, departure is one minute after sunrise at the first waypoint.
- **Legs:** each pair of consecutive waypoints is a leg, with its great-circle distance D and initial true bearing as the course.
- **Steps:** each leg is split into steps of at most 0.1 nm. A step is represented by its midpoint; everything below is computed per step.

## 3. Simulating the passage
The clock starts at departure and runs through all steps in order. For each step:

1. **Wind:**
   - True wind speed (TWS) and direction (TWD) at the step's position, for the time the boat enters the step.
   - The position is rounded to a 0.02° grid (~2 km), so nearby steps share one lookup. The models are 3 km, so nothing is lost.
   - The value is interpolated as a vector between the two forecast hours around that time. Each hour comes from the most precise model that has it, so at a model switch the two hours can come from different models (shown as e.g. "HRRR/RRFS"). Where only one of the two hours has a value, that hour's wind is used.
2. **True wind angle:** TWA = the angle between TWD and the leg's course, 0–180°.
3. **Boat speed and VMG along the course:**
   - The beat angle comes from the polar for this TWS.
   - Which case applies:

     | Case | Condition | Boat sails at | o1, o2 |
     |---|---|---|---|
     | Sail the course | beat angle ≤ TWA ≤ 150° | TWA | — (VMG = boat speed) |
     | Tack | TWA < beat angle | beat angle | beat − TWA, beat + TWA |
     | Gybe | TWA > 150° | 150° | 30° − (180° − TWA), 30° + (180° − TWA) |

   - Boat speed = polar(sailed TWA, TWS), × (1 − the wave loss, step 5); the turns cost 1 min each instead (see ["Turns"](Checks.md) under Room for boards; it replaced a 10 % speed loss while tacking or gybing the same day). The polar is used as it stands: the boat file's former `polar_speed_factor` (0.9 on every point of sail, for overhead, inaccuracy and the turns) was retired the same day, as the calculated losses replace it; an old boat file's row is ignored (`boat.RETIRED`).
   - When tacking or gybing, the boat sails two headings at angles o1 and o2 either side of the course. Covering the straight distance D then takes sailed = D · (sin o1 + sin o2) / sin(o1 + o2), so VMG = boat speed × D / sailed. Example: TWA 19°, beat 40.5° gives o1 = 21.5°, o2 = 59.5° and a factor of 1.24, so a 6.0 kn boat makes 4.8 kn toward the mark.
   - **Motoring** replaces this only when asked: with `--motor-sog KN` (`MOTOR_SOG`, the user's rule, 2026-12-18: 2 kn), a step whose SOG under sail, the current along included (step 5), would fall below KN motors instead (`Step.slow`), so a foul current makes the boat motor as well as light air; in pass 1, with no current yet, it is judged on the wind alone, and again in passes 2 and 3 with the current. No note: the Assumptions give the threshold (the user, 2026-12-20: the Notes say nothing of how the times were worked out). **Motoring to arrive before sunset** (`sunset_motoring`, unless `--night-ok`): when the ETA falls after sunset at the destination (an arrival after midnight and before dawn counts against the evening before: Sidney → Nanaimo, Sat 19 Dec 2026, arriving Sun 02:54, got no note until 2026-12-18, as 02:54 lies before Sunday's sunset; the report's sunrise and sunset line takes the same evening), the passage is timed again with ever more motoring, the `--motor-sog` threshold found by bisection between the plan's own (0 without one) and 10 kn (motoring wherever sailing is slower) to within 0.1 kn, each try on the same waypoints and departure, and a note gives the least found: "Arriving before sunset (16:18) needs about 2.2 h of motoring (12.3 nm at 6 kn) because of light wind or foul current: motor wherever the speed over ground under sail falls below 2.7 kn; the ETA is then 15:43." (Shilshole → Greenbank, 19 Dec 2026, planned with `--motor-sog 2`: ETA 17:35; Skagit Island → Echo Bay, 21 Dec: 0.8 h, below 2.8 kn, ETA 16:13 for 16:22.) When even full motoring arrives after sunset the note says the passage is longer than the daylight. It runs in the pool with the other stages, about 7 timings. The arrival is not strictly earlier for a higher threshold (more motoring meets the tide at other times: on Shilshole → Greenbank, 19 Dec 2026, 2.5 kn gave 16:47 and 2.75 kn 14:46), so the threshold found is one that works, not always the least. With `--motor-below` and `--motor-speed`, steps with TWS under the threshold motor at the given speed. And in a narrow pass (`Step.in_pass`, `narrow_pass_at`): a step on a leg with both ends on a stored pass line (`Leg.narrow`), within 150 m of a pass's area, or within the radius of a tidal gate of at most 0.7 nm (`gates.NARROW_GATE_NM`, `gates.narrow_passes`, the list the anchorage search closes too: Rich, Agate, Balch, Dana, Pitt, Deception, the San Juan and Gulf Islands passes …; the wide gates, Admiralty Inlet, Point Wilson, Tacoma Narrows, Rosario Strait, Boundary Pass and Race Passage, are sailed) motors, whatever the wind, on the straight line between the waypoints, at `--motor-speed` or else the boat file's `motor_speed_kn` (6 kn), so it gets no boards; there is no room to tack in a channel a few hundred feet wide, and a skipper motors through a pass (the user's rule, 2026-12-18: before, a pass was motored only where sailing would tack or gybe). No note per pass: the Assumptions say the boat motors in the narrow passes (the user, 2026-12-20). **Headwind under motor** (`motor_kn`, the user's rule, 2026-12-18): wherever the boat motors (a narrow pass, no room for boards, `--motor-below`), its speed drops by a smooth share of the wind on the nose, the wind's component against the course (TWS · cos TWA, so 20 kn at 60° counts 10 kn): `headwind_speed_loss_frac_under_motor` (the user's formula, 2026-12-18, replacing a loss of 0.5 kn per full 10 kn), k · v^2.4 · v / (v + 3), saturating at 6/7 of the speed (about 1 kn left of 7 kn): 6 kn becomes 5.95 kn in 5 kn of headwind, 5.66 in 10, 5.09 in 15, 4.29 in 20, 2.54 in 30, 1.38 in 40; a wind abeam or from behind changes nothing. The sunset motoring note gives the range, to 0.1 kn ("at 5.7–6 kn").
4. **Current:**
   - The current at the step for the time the boat is at its midpoint.
   - Split into the component along the course, speed × cos(set − course), and across it, speed × sin(set − course). The boat points up into the cross component to hold the line (the heading in the Leg Details, see [Report](Report.md)), which costs it speed along the course (the user's rule, 2026-12-19; before, the cross component was taken as absorbed by steering for free).
5. **SOG and time:**
   - SOG = √(VMG² − cross²) + current along, but at least 0.2 kn (`over_ground`); a cross-current as strong as the boat or stronger gives the 0.2 kn. That floor keeps the clock moving where current beats the boat; such legs are flagged. The loss is small where the current runs along the channel: 1 kn across costs a 6 kn boat 1.4 %, 2 kn 6 %, 3 kn across a 5 kn boat 20 %. On the Shilshole → Port Townsend sample route (Sun 20 Dec 2026, at most 1.1 kn across) it added 0.6 min; on Fort Worden → Echo Bay by Rosario Strait (Mon 21 Dec, at most 0.8 kn across) 1.0 min. On a tacking stretch it is applied to the VMG, the speed made good toward the mark, a simplification as rough as the boards' timing.
   - The step takes dist / SOG hours, and the clock advances by that much. With `--time-overhead PCT` (an easy pace) it takes PCT % longer: dist / SOG × (1 + PCT / 100). As the boat then meets each stretch later, with another current there, the passage as a whole grows by a little more or less than PCT % (10 % on a 2 h Puget Sound test: 2 h 04 min → 2 h 14 min, +8 %). Every timing follows it: the departure window, the gates and the anchorage turn-offs; the Assumptions say so.
   - **Waves under sail** (`sailing_wave_speed_loss`, `Step.wave`, `wave_note`; the user's formula, 2026-12-18, replacing a rule of 10 % more time when tacking in more than 15 kn): every step under sail (reaching, tacking, gybing) has its boat speed cut by the share the waves take, at the TWA sailed (the beat angle when tacking, 150° when gybing). The waves are estimated for the wind over a fixed fetch of 5 nm (a fetch-limited significant height from the wind speed), running with the wind; the loss sets in smoothly above 5 kn of wind, is largest into the waves (a direction factor of 0.35 following to 1 head-on) and saturates at 35 %. On a beat (40°): 0.7 % in 8 kn, 2.3 % in 10, 6.9 % in 15, 11 % in 20, 15 % in 25, 19 % in 30; at 90° about three quarters of that, at 150° under half. The 1 min per tack or gybe applies on top. Motored steps are not slowed by it (the headwind rule under motor applies). No note (the user, 2026-12-20: the Notes say nothing of how the times were worked out; the Assumptions give the wave loss). It is in every timing, so the departure window follows it. The fetch is fixed, not measured toward the wind, so in a sheltered bay the loss is overstated and in the open Strait in a long blow understated.

## 4. Three passes
Passage times depend on the current, and the current depends on the passage times. So the whole simulation runs three times:
- **Pass 1** uses no current, giving first-estimate times.
- **Before pass 2**, currents for every step are looked up at pass 1's times, in one batch. That keeps the SSCOFS requests few: one per forecast file, not one per step.
- **Before pass 3**, they are looked up again at pass 2's times.

The third pass refines the times once more; how much the times still change between passes hasn't been measured yet. The final pass's times give the waypoint times and the ETA (the end of the last step).

Wind doesn't need this: it's looked up during each pass at that pass's times, because one batched download covers all hours.

## 5. Polar lookup (polar.py)
The boat's polar spreadsheet (from its boat file); numbers here are the Tartan 4100's.
- **Within one TWS column:** speed is linear in TWA, starting at that column's beat angle and beat speed, through the table rows 52°–150°.
- **Between columns:** linear in TWS between the two neighboring columns (6, 8, 10, 12, 14, 16, 20 kn).
- **Outside the table:** TWA is clamped to beat angle … 150°. Below 6 kn TWS, the 6 kn speeds are scaled down in proportion (flagged as light air). Above 20 kn, the 20 kn values are used.
- **Fixed speed** (a boat file without a polar): the same speed at every TWA from the beat angle (default 45°) to the max TWA, scaled down linearly below the light-air wind speed (default 6 kn). Tacking and gybing work as with a polar.
