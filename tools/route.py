"""Route time / ETA calculation per instructions/Planning.md.

Steps along each leg every STEP_NM. At each step, wind (tools.wind) and current (tools.currents)
are taken for the position and the time the boat gets there, then:
  - TWA inside the beat angle: tack at the beat angle (zig-zag formula below)
  - TWA beyond 150 deg (180 less the sails' downwind safety angle): gybe at it; never when that angle is 0
  - otherwise: sail the course at the polar speed
  boat speed = polar, less the wave loss; 1 min per tack or gybe;  zig-zag: sailed = D(sin o1 + sin o2)/sin(o1 + o2), VMG = bs x D/sailed
  SOG = sqrt(VMG² − cross-current²) + current component along the course
A powerboat (tools.boat, boat_type) runs at her cruising speed along the course instead, whatever the wind and waves.
Three passes, so currents are looked up at the corrected passage times.

Then per leg: depth check (tools.depth) of the leg and, where it tacks or gybes, of every board of
the sailed track; minus-tide and bridge/cable clearance at passage time (tools.tides); sunrise/sunset.

CLI:
  uv run -m tools.route --depart "2026-12-17 08:30" 47.6803,-122.4100,Shilshole 47.9260,-122.6830,"Port Ludlow"
  uv run -m tools.route --date 2026-12-17 route.json      (depart at sunrise; JSON: {"waypoints": [...]})
Options: --json out.json (track and legs, for a map), --pdf plan.pdf (the plan to keep and
  email), --map out.html (the interactive map page, for the artifact page), --no-depth,
  --motor-below KN --motor-speed KN, --motor-sog KN (motor where the speed made good under sail would fall below KN; 2 kn by itself when the passage would arrive after sunset), --night-ok,
  --time-overhead PCT (every step takes PCT % longer: an easy pace; the ETA, departure window, gates
  and anchorage turn-offs all use the slower timing),
  --warn TEXT (repeatable; official advisories, crosscheck findings: listed first, above the table),
  --note TEXT (repeatable; extra notes after the leg notes),
  --zone PZZnnn (repeatable; the NWS zones the track crosses are found from their outlines (nws_zone_outlines) and linked in the "Marine Weather" section under the warnings; this adds another; the Environment Canada areas crossed are added there, with their warnings),
  --shelter NM (anchorages for shelter at most NM off the track by water, default 4; 0 = none)
  --marinas NM (marinas within NM of the track by water, with the departure and destination marinas; default 2; 0 = none)
  --find (find the route first with tools.pathfinder: the points given are start, via points, end)
  --no-crosscheck (skip tools.crosscheck: model vs NWS point forecast, SSCOFS vs stations,
  wind against tide, wind shifts; on by default, findings go to warnings and notes)
  --fresh (fetch every forecast again; else NWS and SSCOFS catalog answers younger than 30 min and wind younger than 1 to 3 h are reused)
  --sails N (plan with another sail configuration of the boat file)
  --speed KN (ignore the polar: KN through the water all the way, whatever the wind and waves)
  --no-window (skip the Best departure window: the hourly departures of the day, each simulated again)
  --no-notices (leave out the Notices to Mariners on the track: on by default for now)
  --tide-tables (tide heights from the tide tables alone, without NOAA's forecast of water above or below them)
  --no-wind (ask no wind forecast: the whole passage timed at the boat's average speed under sail, as a plan
  beyond the forecasts; for tests, and plans far ahead)
  --verbose (everything on the console; without it the console gets the progress in plain words and the
  result, and all the rest, the plan as text included, goes to a log file: --log FILE, default a new one in
  .cache/plan_logs/. With neither --pdf nor --map the plan as text is on the console too)
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path

from . import crosscheck
from . import currents as cur_mod
from . import depth as depth_mod
from . import progress
from . import tides as tide_mod
from . import water
from . import wind as wind_mod
from .common import (clock, clock_span, set_trip, LOCAL_TZ, angle_diff, bearing_deg, destination, distance_m,
                     local_str, now_utc, position_link, parse_time, points_along, utf8_console, M_PER_DEG_LAT)
from .units import feet_as_published, metres_from_nm, ms_from_knots, nm_from_metres
from . import boat as boat_mod
from . import common
from . import settings
from . import surge
from .polar import load as load_polar
from .settings import Settings
from .sun import sun_times

STEP_NM = 0.1
PASSES = 3
MIN_SOG = 0.2              # kn; below this the boat makes no real progress
STRONG_WIND_KN = 20.0      # top of the polar table; above it the 20 kn values are used
GUST_WARN_KN = 25.0
LANE_NM = 0.5             # sailed track: boards cross the rhumb line, up to this far either side
LANE_FALLBACKS_NM = (0.3, 0.15)   # narrower lanes tried where the boards of a wider one are blocked
SHORE_NM = 0.15           # a lane leaning away from a near shore reaches this far toward it
LANE_OVER = 0.25          # boards may reach this share past the lane's edge before another cycle of boards is added
MIN_ZIG_NM = 0.5          # shorter tack/gybe stretches are drawn straight
SIDE_NM = 0.5             # the current either side of a tack/gybe stretch: this far off the rhumb line
SIDE_SAMPLE_NM = 1.0      # one comparison every this far along the stretch
SIDE_KN = 0.3             # a side whose current is this much better on average gets a note
SHELTER_NM = 4.0          # anchorages for shelter: at most this far off the track (see SHELTER_MAX_NM)
MARINA_NM = 3.0           # marinas along the way: this far off the track by water
SHELTER_HOURS = 12        # wind over the stay is checked for this long from arrival
KIND = {"small_craft": "small craft", "temporary": "temporary", "tug": "tugs, temporary", "indifferent": "indifferent",
        "buoys": "public mooring buoys"}


@dataclass
class Waypoint:
    lat: float
    lon: float
    name: str = ""


@dataclass
class Step:
    lat: float
    lon: float
    t: datetime                   # time at the start of the step (UTC)
    dist_nm: float
    tws: float = 0.0
    twd: float = 0.0              # wind FROM
    gust: float | None = None     # kn
    wind_model: str = ""
    twa: float = 0.0              # |angle| between wind and course
    mode: str = "sail"            # sail / tack / gybe / motor
    sail_twa: float = 0.0         # TWA actually sailed
    factor: float = 1.0           # sailed distance / straight distance
    boat_kn: float = 0.0
    vmg: float = 0.0
    cur_along: float = 0.0
    cur_speed: float | None = None    # full current at the step, kn
    cur_set: float | None = None      # direction the current flows toward
    cur_source: str = ""
    sog: float = 0.0
    dt_h: float = 0.0
    in_pass: str = ""            # the narrow pass the step lies in: motored there on the straight line
    slow: bool = False           # motored because under sail its speed made good would fall below --motor-sog (or AUTO_MOTOR_SOG)
    no_room: bool = False        # no room for the boards there (every lane crosses shallow water or land): motor
    sails: int = 0               # the sail configuration of the boat file she is timed with (0: none)
    wave: float = 0.0            # share of the boat speed under sail lost to the waves (sailing_wave_speed_loss)
    turns: float = 0.0           # tacks or gybes on the step (turns_per_nm × dist), each TURN_MIN minutes


@dataclass
class Leg:
    a: Waypoint
    b: Waypoint
    course: float
    dist_nm: float
    steps: list[Step] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    depth: dict | None = None
    zigzag: list[dict] = field(default_factory=list)   # sailed track of each tack/gybe stretch
    crossings: list[dict] = field(default_factory=list)  # bridges and overhead cables crossed (depth.py)
    narrow: str = ""              # the pass whose stored line the leg runs on: motor there, not tack or gybe

    @property
    def start(self) -> datetime:
        return self.steps[0].t

    @property
    def end(self) -> datetime:
        s = self.steps[-1]
        return s.t + timedelta(hours=s.dt_h)


# ================================================================ boat model

def headwind_speed_loss_frac_under_motor(tws_kt: float, k: float = 3e-4, p: float = 2.40, cap: float = 6.0 / 7.0,
                                         v_onset: float = 3.0, onset_pow: float = 1.0) -> float:
    """Smooth fractional speed loss under motor for a headwind of tws_kt (the user's rule, 2026-12-18): slightly
    more drag in light wind, and at most cap (6/7: about 1 kn left of 7 kn) in strong wind."""
    v = max(0.0, tws_kt)
    if v == 0.0:
        return 0.0
    onset = (v / (v + v_onset)) ** onset_pow
    raw = k * (v ** p) * onset
    return cap * (1.0 - math.exp(-raw / cap))


def motor_kn(boat: boat_mod.Boat, base: float, tws: float, twa: float) -> float:
    """Speed under motor: the cruising speed less the share headwind_speed_loss_frac_under_motor gives for the
    wind's component against the course (tws·cos TWA); a wind abeam or from behind changes nothing."""
    if boat.constant:
        return base
    head = tws * math.cos(math.radians(twa)) if twa < 90 else 0.0
    return base * (1.0 - headwind_speed_loss_frac_under_motor(head))


TURN_MIN = 1.0            # each tack or gybe costs this many minutes (the user's rule, 2026-12-18) ...
TURN_LANE_NM = 0.5        # ... counted for boards reaching this far either side of the rhumb line


def turns_per_nm(mode: str, twa: float, sail_twa: float) -> float:
    """Tacks or gybes per nm along the course, for boards reaching TURN_LANE_NM either side of the rhumb
    line: one cycle (out to one side, across, back to the line) covers 2 · lane · (cot o1 + cot o2) along
    the course and has 2 turns, o1 and o2 the headings' angles off the course. 0 when not tacking or gybing."""
    if mode == "tack":
        o1, o2 = sail_twa - twa, sail_twa + twa
    elif mode == "gybe":
        o1, o2 = twa - sail_twa, 360.0 - sail_twa - twa
    else:
        return 0.0
    if o1 <= 0.5 or o2 <= 0.5:                  # the course is (almost) laid: no turns
        return 0.0
    along = 2 * TURN_LANE_NM * (1 / math.tan(math.radians(o1)) + 1 / math.tan(math.radians(o2)))
    return 2.0 / along


def sailing_wave_speed_loss(wind_speed_kt: float, twa_deg: float, k: float = 0.30, cap: float = 0.35) -> float:
    """Fractional sailing speed loss due to waves (the user's rule, 2026-12-18), 0 to cap. Assumes a fixed
    fetch of 5 nm, waves running with the wind, the loss setting in smoothly above 5 kn of wind; TWA 0 is
    straight into the waves, 180 following waves; at most 35 %."""
    U = ms_from_knots(max(0.0, wind_speed_kt))         # the full wind speed makes the waves, m/s
    F = metres_from_nm(5.0) / 1000                     # fixed fetch: 5 nm, in km
    Ua = 0.71 * U ** 1.23                              # fetch-limited wave estimate
    Hs = 0.01616 * Ua * math.sqrt(F)
    activation = 1.0 - math.exp(-(max(0.0, wind_speed_kt - 5.0) / 5.0) ** 2)
    direction_factor = 0.35 + 0.65 * (1.0 + math.cos(math.radians(twa_deg))) / 2.0
    raw = k * Hs ** 1.5 * direction_factor * activation
    return cap * (1.0 - math.exp(-raw / cap))


def wave_loss(boat: boat_mod.Boat, tws: float, twa: float) -> float:
    """The share of the boat speed lost to the waves; none at a fixed speed (--speed)."""
    return 0.0 if boat.constant else sailing_wave_speed_loss(tws, twa)


def _no_wind_extent(legs) -> str:
    """"all" when no step of the passage has wind data, "part" when some have none, else ""."""
    nw = [s.wind_model == NO_WIND for l in legs for s in l.steps]
    return "all" if nw and all(nw) else "part" if any(nw) else ""


def no_wind_kn(boat: boat_mod.Boat, polar=None) -> float:
    """The boat speed where there is no wind data: the boat file's avg_speed_under_sail_no_polar, or
    without it the polar's beam reach in 10 kn."""
    return boat.avg_speed_under_sail_no_polar or (polar or load_polar(boat)).speed(90, 10)


def sail(cfg: Settings, polar, tws: float, twd: float, course: float):
    """(mode, sail_twa, factor, boat_kn, vmg) for one step; under sail the boat speed less the waves' share
    (wave_loss at the TWA sailed)."""
    twa = abs(angle_diff(twd, course))
    b = cfg.boat
    if b.power:                                  # straight along the course at her cruising speed
        return "motor", twa, 1.0, b.motor_speed_kn, b.motor_speed_kn
    if cfg.motor_below is not None and tws < cfg.motor_below:
        ms = motor_kn(b, cfg.motor_speed_kn, tws, twa)
        return "motor", twa, 1.0, ms, ms
    max_twa = polar.max_twa
    beat = polar.beat_angle(tws)
    if twa < beat:
        o1, o2, mode, a = beat - twa, beat + twa, "tack", beat
    elif twa > max_twa:
        g, psi = 180 - max_twa, 180 - twa
        o1, o2, mode, a = g - psi, g + psi, "gybe", max_twa
    else:
        bs = polar.speed(twa, tws) * (1.0 - wave_loss(b, tws, twa))
        return "sail", twa, 1.0, bs, bs
    r1, r2 = math.radians(o1), math.radians(o2)
    factor = (math.sin(r1) + math.sin(r2)) / math.sin(r1 + r2)
    bs = polar.speed(a, tws) * (1.0 - wave_loss(b, tws, a))
    return mode, a, factor, bs, bs / factor


# ================================================================ simulation

def build_legs(wps: list[Waypoint]) -> list[Leg]:
    legs = []
    for a, b in zip(wps, wps[1:]):
        d = nm_from_metres(distance_m(a.lat, a.lon, b.lat, b.lon))
        leg = Leg(a, b, bearing_deg(a.lat, a.lon, b.lat, b.lon), d)
        leg.narrow = next((p["name"] for p in pass_records() if p.get("line") and _on_line(a.lat, a.lon, p)
                           and _on_line(b.lat, b.lon, p)), "")
        pts = points_along(a.lat, a.lon, b.lat, b.lon, metres_from_nm(STEP_NM))
        for (la0, lo0), (la1, lo1) in zip(pts, pts[1:]):
            leg.steps.append(Step((la0 + la1) / 2, (lo0 + lo1) / 2, None,
                                  nm_from_metres(distance_m(la0, lo0, la1, lo1))))
        for s in leg.steps:
            s.in_pass = leg.narrow or narrow_pass_at(s.lat, s.lon)
            s.no_room = _step_key(s) in NO_ROOM
        legs.append(leg)
    return legs


NO_ROOM: set[tuple[float, float]] = set()   # steps (by position) where the boards found no room: motored, in every timing


def _step_key(s) -> tuple[float, float]:
    return round(s.lat, 5), round(s.lon, 5)


def narrow_pass_at(lat: float, lon: float) -> str:
    """The narrow pass of passes.json the point lies in (gates.narrow_passes): within PASS_NEAR_M of its
    area, or within the radius of a narrow tidal gate's station (straight line), else "". There the boat
    motors, on the straight line between the waypoints."""
    from .gates import narrow_passes
    ps = narrow_passes()
    for p in ps:
        if "areas" in p and _near_area(lat, lon, p["areas"], PASS_NEAR_M):
            return p["name"]
    for p in ps:
        if "radius_m" in p and distance_m(lat, lon, p["lat"], p["lon"]) <= p["radius_m"]:
            return p["name"]
    return ""


NO_WIND = "none"          # the wind model of a step with no wind data: timed at the boat's average speed under sail
AUTO_MOTOR_SOG = 2.0      # without --motor-sog or --night-ok: a passage that would arrive after sunset motors below this (the user's rule, 2026-12-25)


def over_ground(vmg: float, c, course: float) -> float:
    """Speed over ground along the course: the boat points up into the cross-current to hold the
    line, so only sqrt(vmg² − cross²) of its speed goes along it, plus the current along the course
    (the user's rule, 2026-12-19). A cross-current as strong as the boat or stronger: it can't hold
    the line, MIN_SOG (flagged as the current stronger than the boat)."""
    if not c:
        return max(vmg, MIN_SOG)
    rel = math.radians(c.set_deg - course)
    cross = abs(c.speed_kn * math.sin(rel))
    if cross >= vmg:
        return MIN_SOG
    return max(math.sqrt(vmg * vmg - cross * cross) + c.speed_kn * math.cos(rel), MIN_SOG)


def _step_current(s):
    """The current a step was timed with, for over_ground (None if none)."""
    if s.cur_speed is None:
        return None
    return cur_mod.Current(time=s.t, speed_kn=s.cur_speed, set_deg=s.cur_set, source=s.cur_source)


def plan_currents(queries: list[tuple[float, float, datetime]]) -> list:
    """The current the plan is timed with at each (lat, lon, time): in a narrow tidal gate (within its
    radius of the station, by water; gates.narrow_stations) the station's prediction, measured in the
    pass; everywhere else SSCOFS, the station nearest by water as its backup (currents.currents_at). None in such
    a gate when its station gives no prediction: SSCOFS gives a fraction of the jet there (Dodd Narrows 0.4 kn for 3.8)."""
    out: list = [None] * len(queries)
    rest = []
    for k, (la, lo, t) in enumerate(queries):
        g = cur_mod.pass_station(la, lo)
        if g is not None:
            out[k] = cur_mod.station_value(g[0], t)
        else:
            rest.append(k)
    for k, c in zip(rest, cur_mod.currents_at([queries[k] for k in rest]) if rest else []):
        out[k] = c
    return out


def made_good_kn(s) -> float:
    """A step's speed made good toward the mark under sail: its speed over ground along the course (VMG +
    current), with the time of the tacks or gybes it needs (TURN_MIN each) taken off; the test for
    motoring (the user's rule, 2026-12-25: tacking at 3 kn over ground can make good less than 2 kn)."""
    h = s.dist_nm / s.sog + turns_per_nm(s.mode, s.twa, s.sail_twa) * s.dist_nm * TURN_MIN / 60
    return s.dist_nm / h if h > 0 else s.sog


def missed_sunset(depart: datetime, end: datetime, lat: float, lon: float) -> datetime | None:
    """The sunset an arrival at `end` (at lat, lon) comes after: the first since the departure, also when she sails
    through the night into the next daylight; for a departure after sunset, the arrival day's, or the evening
    before's for an arrival before dawn. None when it arrives in daylight."""
    first = sun_times(lat, lon, depart.astimezone(LOCAL_TZ).date()).sunset
    if depart < first:
        return first if end > first else None
    day = end.astimezone(LOCAL_TZ).date()
    sun = sun_times(lat, lon, day)
    srise, sset = sun.sunrise, sun.sunset
    if end < srise:
        sset = sun_times(lat, lon, day - timedelta(days=1)).sunset
    return sset if end > sset else None


def time_legs(cfg: Settings, legs: list[Leg], depart: datetime, current_fn=None) -> None:
    """simulate(), and when the passage would arrive after sunset (no --motor-sog, no --night-ok) again,
    motoring wherever the speed made good under sail would fall below AUTO_MOTOR_SOG (the user's rule,
    2026-12-25; auto_sog). Kept when it arrives earlier (before sunset, or less of it in the dark)."""
    simulate(cfg, legs, depart, current_fn)
    if cfg.motor_sog or cfg.night_ok or not legs or cfg.boat.power:
        return
    end = legs[-1].end
    if missed_sunset(depart, end, legs[-1].b.lat, legs[-1].b.lon) is None:
        return
    simulate(cfg, legs, depart, current_fn, motor_sog=auto_sog(cfg))
    if legs[-1].end >= end:                       # motoring gains nothing: under sail, as it was
        simulate(cfg, legs, depart, current_fn)


def auto_sog(cfg: Settings) -> float:
    """The speed made good under sail below which time_legs motors to beat sunset."""
    return max(AUTO_MOTOR_SOG, cfg.daylight_sog)


def auto_motored(cfg: Settings, legs) -> bool:
    """Whether time_legs motored this passage to beat sunset."""
    return not cfg.motor_sog and any(s.slow for l in legs for s in l.steps)


def simulate(cfg: Settings, legs: list[Leg], depart: datetime, current_fn=None, motor_sog: float | None = None) -> None:
    """current_fn([(lat, lon, time)]) -> currents; default plan_currents (the station in a narrow tidal
    gate, SSCOFS elsewhere, the stations as its backup).
    motor_sog: motor where the speed made good under sail would fall below it (default cfg.motor_sog, --motor-sog).
    Sails with a most wind (boat.Sails.too_much) come down where the forecast first passes it, for the rest of the
    passage: the sails for more wind from there."""
    sog_floor = cfg.motor_sog if motor_sog is None else motor_sog
    current_fn = current_fn or plan_currents
    b = cfg.boat
    full = above = load_polar(b)
    if b.sails and b.sails.sail_configuration_above:
        above = load_polar(b, b.sail_configurations[b.sails.sail_configuration_above])
    under_way = "motor" if b.power else "sail"
    steps = [s for leg in legs for s in leg.steps]
    wind_mod.fetch(sorted({wind_mod.grid(s.lat, s.lon) for s in steps}))
    currents = [None] * len(steps)
    for p in range(PASSES):
        t = depart
        i = 0
        polar, sails = full, b.sails
        for leg in legs:
            for s in leg.steps:
                s.t = t
                w = wind_mod.wind_at(*wind_mod.grid(s.lat, s.lon), t)
                if w is None:     # no wind data (beyond the forecasts, or none from Open-Meteo nor kept)
                    sp = no_wind_kn(b, polar)
                    s.tws, s.twd, s.gust, s.wind_model = 0.0, (leg.course + 90) % 360, None, NO_WIND
                    s.mode, s.sail_twa, s.factor, s.boat_kn, s.vmg = under_way, 90.0, 1.0, sp, sp
                else:
                    s.tws, s.twd, s.gust, s.wind_model = w.speed_kn, w.dir_from, w.gust_kn, w.model
                    if sails and sails.too_much(s.tws, s.gust):
                        polar, sails = above, b.sail_configurations[sails.sail_configuration_above]
                    s.mode, s.sail_twa, s.factor, s.boat_kn, s.vmg = sail(cfg, polar, s.tws, s.twd, leg.course)
                if s.in_pass or (s.no_room and s.mode in ("tack", "gybe")):   # a narrow pass, or no room: motor, no boards
                    ms = motor_kn(b, cfg.motor_speed_kn, s.tws,
                                  abs(angle_diff(s.twd, leg.course)))
                    s.mode, s.factor, s.boat_kn, s.vmg = "motor", 1.0, ms, ms
                s.sails = sails.number if sails else 0
                s.twa = abs(angle_diff(s.twd, leg.course))
                c = currents[i]
                s.cur_along = cur_mod.along_course(c, leg.course) if c else 0.0
                s.cur_speed, s.cur_set = (c.speed_kn, c.set_deg) if c else (None, None)
                s.cur_source = c.source if c else ("pending" if p == 0 else "none")
                s.sog = over_ground(s.vmg, c, leg.course)
                s.slow = False
                if sog_floor and s.mode != "motor" and made_good_kn(s) < sog_floor:   # too slow under sail: motor
                    ms = motor_kn(b, cfg.motor_speed_kn, s.tws, s.twa)
                    if (sog := over_ground(ms, c, leg.course)) > made_good_kn(s):   # not where she sails faster
                        s.mode, s.factor, s.boat_kn, s.vmg, s.slow, s.sog = "motor", 1.0, ms, ms, True, sog
                s.wave = wave_loss(b, s.tws, s.sail_twa) if s.mode != "motor" else 0.0
                s.turns = turns_per_nm(s.mode, s.twa, s.sail_twa) * s.dist_nm
                s.dt_h = s.dist_nm / s.sog * (1 + cfg.time_overhead) + s.turns * TURN_MIN / 60
                t += timedelta(hours=s.dt_h)
                i += 1
        if p < PASSES - 1:
            currents = current_fn([(s.lat, s.lon, s.t + timedelta(hours=s.dt_h / 2)) for s in steps])


# ================================================================ checks

def _headings(zig: list[Step], course: float):
    """(h1, h2, o1, o2) for tack/gybe steps: the two headings (wind and sailed TWA averaged by distance)
    and their offsets from the course in radians; None if they don't straddle the course."""
    twd = common.mean_dir((s.twd, s.dist_nm) for s in zig)
    a = sum(s.sail_twa * s.dist_nm for s in zig) / sum(s.dist_nm for s in zig)
    h1, h2 = (twd + a) % 360, (twd - a) % 360
    o1, o2 = abs(math.radians(angle_diff(h1, course))), abs(math.radians(angle_diff(h2, course)))
    if o1 + o2 <= 0 or o1 + o2 >= math.pi:
        return None
    return h1, h2, o1, o2


def _runs(leg: Leg) -> list[tuple[float, float, list[Step]]]:
    """Contiguous tack/gybe stretches of a leg: (start nm, end nm, steps)."""
    out, cum, cur, start = [], 0.0, [], 0.0
    for s in leg.steps + [None]:
        if s is not None and s.mode in ("tack", "gybe"):
            if not cur:
                start = cum
            cur.append(s)
        elif cur:
            out.append((start, cum, cur))
            cur = []
        if s is not None:
            cum += s.dist_nm
    merged = []                 # a short gap sailed straight between two stretches joins them
    for r in out:
        if merged and r[0] - merged[-1][1] < MIN_ZIG_NM:
            merged[-1] = (merged[-1][0], r[1], merged[-1][2] + r[2])
        else:
            merged.append(r)
    return [r for r in merged if r[1] - r[0] >= MIN_ZIG_NM]


def _zig_path(p0, run_nm: float, hf, hs, of, os_, ef: float, es: float, p1) -> tuple[list[list[float]], int]:
    """Boards alternating hf/hs from p0 to p1, the first on hf: they cross the rhumb line and reach ef nm
    to hf's side of it and es nm to hs's side (a lane that leans to one side when ef != es).
    Total length on each heading is that of the two-board pattern, so the sailed distance is the same.
    Returns the points and the number of tacks/gybes."""
    bf = run_nm * math.sin(os_) / math.sin(of + os_)
    bs = run_nm * math.sin(of) / math.sin(of + os_)
    cross = bf * math.sin(of)                   # how far hf's boards take the boat across, in all
    m = max(1, math.ceil(cross / (ef + es) - LANE_OVER))
    k = cross / (m * (ef + es))                 # at most 1 + LANE_OVER: the boards reach the lane's edge or a little past
    span = (ef + es) * k
    seq = ([(hf, ef * k / math.sin(of))] + [(hs, span / math.sin(os_)), (hf, span / math.sin(of))] * (m - 1)
           + [(hs, span / math.sin(os_)), (hf, es * k / math.sin(of))])
    assert abs(sum(d for _, d in seq[::2]) - bf) < 1e-6 and abs(sum(d for _, d in seq[1::2]) - bs) < 1e-6
    pts, (la, lo) = [list(p0)], p0
    for h, d in seq:
        la, lo = destination(la, lo, h, metres_from_nm(d))
        pts.append([la, lo])
    pts[-1] = list(p1)          # rounding of the path ends exactly at the end of the piece
    return pts, len(seq) - 1


def _lanes() -> list[tuple[float, float]]:
    """The lanes tried for a piece, widest first: (extent on h1's side, on h2's side) in nm. Each width
    centred, then leaning to either side (the other side SHORE_NM), where the shore is near on one side."""
    out = []
    for w in sorted({LANE_NM, *(x for x in LANE_FALLBACKS_NM if x < LANE_NM)}, reverse=True):
        out.append((w, w))
        if w > SHORE_NM:
            out += [(w, SHORE_NM), (SHORE_NM, w)]
    return out


def zigzag(boat: boat_mod.Boat, leg: Leg, grid: str | None) -> None:
    """Sailed track for each tack/gybe stretch, in pieces of one cycle of boards in the widest lane (out to
    one side, across to the other, back to the rhumb line: 2 LANE_NM x (cot o1 + cot o2) along the course),
    so the boards of a piece run their full length and those of the next carry on in line. Each piece gets
    the first lane of _lanes() whose boards all pass the depth check (h1 first, then h2 first), so a tight
    spot narrows its own piece only. Without grid the widest lane, unchecked. A piece with no clear lane is
    kept blocked (plan() motors it)."""
    mid, cum = {}, 0.0
    for s in leg.steps:
        mid[id(s)] = cum + s.dist_nm / 2
        cum += s.dist_nm
    for start, end, steps in _runs(leg):
        hd_all = _headings(steps, leg.course)
        if not hd_all:
            continue
        what = "tack" if any(s.mode == "tack" for s in steps) else "gybe"
        cycle = 2 * LANE_NM * (1 / math.tan(hd_all[2]) + 1 / math.tan(hd_all[3]))
        n = max(1, round((end - start) / cycle))
        for k in range(n):
            ps, pe = start + (end - start) * k / n, start + (end - start) * (k + 1) / n
            own = [s for s in steps if ps - 1e-6 <= mid[id(s)] <= pe + 1e-6]
            h1, h2, o1, o2 = (own and _headings(own, leg.course)) or hd_all
            p0 = destination(leg.a.lat, leg.a.lon, leg.course, metres_from_nm(ps))
            p1 = destination(leg.a.lat, leg.a.lon, leg.course, metres_from_nm(pe)) if pe < leg.dist_nm - 1e-6 \
                else (leg.b.lat, leg.b.lon)
            tries = [t for e1, e2 in _lanes() for t in ((h1, h2, o1, o2, e1, e2), (h2, h1, o2, o1, e2, e1))]
            first = z = None
            for a1, a2, q1, q2, e1, e2 in tries if grid else tries[:1]:
                path, turns = _zig_path(p0, pe - ps, a1, a2, q1, q2, e1, e2, p1)
                blocked, why = [], []
                if grid:
                    for i, (pa, pb) in enumerate(zip(path, path[1:])):
                        r = depth_mod.check_leg(pa[0], pa[1], pb[0], pb[1], boat, grid)
                        if r.status in ("FAIL", "UNDECIDED"):
                            blocked.append(i)
                            link = position_link(pa[0], pa[1], "Board start")
                            why.append(f"board {i + 1} ([start]({link})): {r.summary()}")
                            break               # this lane is out: no need to check the rest of its boards
                # only how many: the board headings depend on shifts no forecast can place
                label = f"{turns} {what}{'s' if turns != 1 else ''}"
                z = {"path": path, "label": label, "turns": turns, "lane_nm": max(e1, e2),
                     "lane": [e1, e2], "first": round(a1) % 360,
                     "run_nm": [round(ps, 4), round(pe, 4)], "stretch": [round(start, 4), round(end, 4)],
                     "checked": bool(grid), "clear": not blocked if grid else None, "blocked": blocked, "why": why}
                first = first or z
                if not blocked:
                    break
            leg.zigzag.append(z if not z["blocked"] else first)
        # no note: the map and the leg table show the track; a piece with no room for boards is motored (plan())


def check(boat: boat_mod.Boat, leg: Leg, grid: str) -> None:
    r = depth_mod.check_leg(leg.a.lat, leg.a.lon, leg.b.lat, leg.b.lon, boat, grid)
    leg.depth = {"status": r.status, "reasons": r.reasons, "grid_min_ft": r.grid_min_ft_mllw,
                 "grid_min_at": list(r.grid_min_at) if r.grid_min_at else None,
                 "chart": r.decision_chart, "summary": r.summary(), "need_ft": r.need_ft}
    # FAIL / UNDECIDED: a warning (warnings()), not a note as well
    # NO CHART DATA (Canadian chart service down, or outside every chart): one note for the route

    mid = leg.steps[len(leg.steps) // 2]
    tide = tide_mod.depth_tide(mid.lat, mid.lon, mid.t)
    if tide and tide.datum == "MLLW" and tide.height_ft < MINUS_TIDE_FT:   # less deep: no note
        leg.notes.append(f"Minus tide {tide.height_ft:.1f} ft at {local_str(mid.t)}: depths {abs(tide.height_ft):.1f} ft "
                         f"less than charted" + (f" (grid minimum {r.grid_min_ft_mllw + tide.height_ft:.1f} ft)"
                                                 if r.grid_min_ft_mllw is not None else ""))
    for c in r.clearances:                     # the table is built for the whole route: bridge_table()
        f = c.get("frac")
        f = 0.5 if f is None else f
        leg.crossings.append({**c, "lat": leg.a.lat + f * (leg.b.lat - leg.a.lat),
                              "lon": leg.a.lon + f * (leg.b.lon - leg.a.lon)})


MERGE_M = 300          # crossings of the same type closer than this are one structure (several chart scales)
COARSE_MERGE_M = 1000   # ... and a general chart's (1:600,000 or smaller) copy without a clearance: drawn up to this far out of place


def _general_chart(scale: str | None) -> bool:
    """Whether a crossing comes from ENC Direct's general scale (depth.SCALES; 1:600,000 or smaller)."""
    return (scale or "").removeprefix("enc_") == "general"


def _join_general_copies(groups: list[list[dict]]) -> list[list[dict]]:
    """A crossing charted on a general chart only, without a clearance, joined to the nearest of its type that a
    more detailed chart gives a clearance within COARSE_MERGE_M: the same structure drawn out of place (the
    Tacoma Narrows bridge, 460 m). A second real bridge there would be on the detailed chart itself."""
    out = [g for g in groups if not all(c["clearance_ft"] is None and _general_chart(c["chart"]) for c in g)]
    for g in (g for g in groups if g not in out):
        near = [(distance_m(g[0]["lat"], g[0]["lon"], c["lat"], c["lon"]), h) for h in out for c in h
                if c["type"] == g[0]["type"] and c["clearance_ft"] is not None and not _general_chart(c["chart"])]
        d, h = min(near, key=lambda x: x[0], default=(math.inf, None))
        if d <= COARSE_MERGE_M:
            h += g
        else:
            out.append(g)
    return out


def bridge_table(boat: boat_mod.Boat, legs) -> list[dict]:
    """Every bridge and overhead cable on the route, once each: the same structure on several chart
    scales (positions within MERGE_M) is merged, keeping the lowest charted clearance; entries
    without a clearance are dropped where another scale charts one. A bridge's record in
    .cache/bridges.json (the pilots) adds the pilot's clearance, of which the lower is used, and its
    reference. Clearance at passage time = clearance + (MHW − predicted tide) − tides.BRIDGE_MARGIN_FT (6 ft:
    the water has stood +3 ft above the prediction, and 3 ft for swell and the chart's error), MHW assumed as the reference where no record states
    one (the ENC gives no vertical datum), from the nearest tide station by water; in Canadian waters
    (a CHS tide station nearest) HHWLT, the Canadian charts' reference, and the CHS tide above chart
    datum; above the locks (reference "lake") clearance − the margin, no tide; a floating bridge the
    clearance less the 3 ft for swell and the chart; gap = clearance − air draft."""
    air = boat.air_draft_ft
    steps = [(s, l) for l in legs for s in l.steps]
    groups: list[list[dict]] = []
    for l in legs:
        for c in l.crossings:
            for g in groups:
                if g[0]["type"] == c["type"] and distance_m(g[0]["lat"], g[0]["lon"], c["lat"], c["lon"]) < MERGE_M:
                    g.append(c)
                    break
            else:
                groups.append([c])
    groups = _join_general_copies(groups)
    records = bridge_records()
    rows = []
    for g in groups:
        charted = [c for c in g if c["clearance_ft"] is not None]
        best = min(charted, key=lambda c: c["clearance_ft"]) if charted else g[0]
        name = next((c["name"] for c in g if c["name"]), None)
        cats = [c["category"] for c in g if c["category"]]   # an opening span wins over another scale's word
        cat = next((c for c in cats if _opens(c)), cats[0] if cats else None)
        blocked = _no_passage_record(records, g) if best["type"] == "bridge" else None
        rec = blocked or (_bridge_record(records, g) if best["type"] == "bridge" else None)
        # the chart's clearance and the pilot's: the lower one (the safer value)
        figures = [x for x in (best["clearance_ft"], rec and rec.get("closed_ft")) if x is not None]
        low = min(figures) if figures else None
        # the lower figure as its source published it (m on the Canadian charts and in PAC 201)
        if low is not None and rec and rec.get("closed_ft") == low:
            src = published(rec.get("closed"))
        elif low is not None and best.get("clearance_m") is not None:
            src = f"{best['clearance_m']:g} m"
        else:
            src = ""
        ref = (rec or {}).get("reference", "MHW")
        s, leg = min(steps, key=lambda sl: distance_m(sl[0].lat, sl[0].lon, best["lat"], best["lon"]))
        row = {"type": best["type"], "name": (rec or {}).get("name") or name, "category": cat, "lat": best["lat"], "lon": best["lon"],
               "time": s.t, "leg": f"{leg.a.name or 'start'} → {leg.b.name or 'end'}", "charted_ft": low, "charted_src": src,
               "chart": best["chart"], "ref": None, "ref_ft": None, "tide_ft": None, "tide_station": None, "forecast_ft": 0.0,
               "clearance_ft": None, "margin_ft": tide_mod.BRIDGE_MARGIN_FT, "air_ft": air, "gap_ft": None,
               "status": "NOT CHARTED"}
        if blocked:
            # no way under it (a pontoon with no opening, a low approach, a gangway): bridges.json no_passage
            row.update(status="NO PASSAGE", why=blocked["no_passage"])
        elif low is None and "pontoon" in (cat or ""):   # crossed beside its opening span
            row.update(status="NO PASSAGE", why="floating pontoons; go through the opening span")
        elif low is not None and ref == "floating":
            # a floating bridge: the same clearance at every tide (Hood Canal Bridge)
            clear = low - tide_mod.SWELL_CHART_FT    # no tide, but swell and the chart's error still count
            row.update(ref="floating", margin_ft=tide_mod.SWELL_CHART_FT, clearance_ft=round(clear, 1),
                       gap_ft=round(clear - air, 1), status="OK" if clear > air else "TOO LOW")
        elif low is not None and ref == "lake":
            # above the Ballard Locks: clearance above the lakes' mean level, no tide; the margin kept
            clear = low - tide_mod.BRIDGE_MARGIN_FT
            row.update(ref="lake level", clearance_ft=round(clear, 1), gap_ft=round(clear - air, 1),
                       status="OK" if clear > air else "TOO LOW")
        elif low is not None:
            tide = tide_mod.clearance_tide(best["lat"], best["lon"], s.t)
            if tide and tide.datum != "MLLW":
                # Canadian waters: clearance above HHWLT, the CHS tide above chart datum, both from CHS
                try:
                    dat = tide_mod.bridge_datum(best["lat"], best["lon"], "HHWLT")
                    clear = low + dat["HHWLT"] - tide.height_ft - tide_mod.BRIDGE_MARGIN_FT
                    row.update(ref="HHWLT", ref_ft=dat["HHWLT"], ref_station=dat["station"],
                               tide_ft=round(tide.height_ft, 1), tide_station=tide.station,
                               clearance_ft=round(clear, 1), gap_ft=round(clear - air, 1),
                               status="OK" if clear > air else "TOO LOW")
                except (LookupError, *common.SERVER_DOWN):
                    row["status"] = "BY HAND"
            elif not tide:
                row["status"] = "BY HAND"
            else:
                try:
                    dat = tide_mod.bridge_datum(best["lat"], best["lon"], "MHW")
                    clear = low + dat["MHW"] - tide.height_ft - tide_mod.BRIDGE_MARGIN_FT
                    row.update(ref="MHW" if rec else "MHW (assumed)", ref_ft=dat["MHW"], ref_station=dat["station"],
                               tide_ft=round(tide.height_ft, 1), tide_station=tide.station, forecast_ft=round(tide.forecast_ft, 1),
                               clearance_ft=round(clear, 1), gap_ft=round(clear - air, 1),
                               status="OK" if clear > air else "TOO LOW")
                except (LookupError, *common.SERVER_DOWN):
                    row["status"] = "BY HAND"
        opens = row["type"] == "bridge" and row["status"] != "NO PASSAGE" and (_opens(cat) or _opens((rec or {}).get("kind")))
        row["remark"] = opening_remark(row, rec) if opens else None
        rows.append(row)
    rows.sort(key=lambda r: r["time"])
    return rows


OPENING = ("bascule", "swing", "lift", "opening", "draw")    # words of a span that opens (chart CATBRG, pilot kind)
BRIDGE_MATCH_M = 300                                          # a bridges.json record within this of a charted crossing is its record


def _opens(category: str | None) -> bool:
    return any(w in (category or "").lower() for w in OPENING)


_bridges: list | None = None


def bridge_records() -> list[dict]:
    """The hand-written bridge records of .cache/bridges.json (the pilots and 33 CFR 117); [] if unreadable."""
    global _bridges
    if _bridges is None:
        _bridges = [dict(r) for r in common.records("bridges")]   # copies: the feet are added to them
        for r in _bridges:                     # the pilot's figure as published ({value, unit}); feet worked out here
            for k in ("closed", "open"):
                if isinstance(r.get(k), dict):
                    r[f"{k}_ft"] = round(as_ft(r[k]), 1)
    return _bridges


def as_ft(figure: dict) -> float:
    """A published height {"value", "unit": "ft" or "m"} in feet."""
    return feet_as_published(figure["value"], figure["unit"])


def published(figure: dict | None) -> str:
    """The height as its source publishes it, for a metric one beside the feet: "8.5 m"; "" for feet."""
    return f"{figure['value']:g} m" if figure and figure.get("unit") == "m" else ""


def _bridge_record(records: list[dict], group: list[dict]) -> dict | None:
    """The record nearest to any chart entry of the crossing, within BRIDGE_MATCH_M."""
    best = None
    for r in records:
        for la, lo in r["at"]:
            for c in group:
                d = distance_m(la, lo, c["lat"], c["lon"])
                if d <= BRIDGE_MATCH_M and (best is None or d < best[0]):
                    best = (d, r)
    return best[1] if best else None


NO_PASSAGE_M = 3000                                           # a no_passage record: its chart name within this of a point


def _no_passage_record(records: list[dict], group: list[dict]) -> dict | None:
    """The bridges.json record of a structure with no way under it (no_passage), matched by the chart's
    name of the crossing (chart_name) within NO_PASSAGE_M of one of the record's points: a long
    pontoon bridge is crossed anywhere along its length, so position alone can't match it."""
    for r in records:
        if r.get("no_passage") and any(c["name"] == r.get("chart_name") and any(
                distance_m(la, lo, c["lat"], c["lon"]) <= NO_PASSAGE_M for la, lo in r["at"]) for c in group):
            return r
    return None


def opening_remark(r: dict, rec: dict | None) -> str:
    """The line under the Bridge Height table for an opening span: from its bridges.json record the
    kind of span, how it normally stands, its opening rule (33 CFR 117, linked), the tender and the
    pilot paragraph; without a record, the Coast Pilot in general."""
    label = bridge_name(r)
    if not rec:
        kind = r["category"] or "opening bridge"
        return (f"{label}{'' if kind.lower() in label.lower() else f' ({kind})'}, {r['leg']}: an opening span; "
                "no record in bridges.json: see the Coast Pilot for its opening rules.")
    head = (f"{rec['kind']} span" + (f", {rec['closed_ft']:g} ft closed" if rec.get("closed_ft") is not None else "")
            + (f", {rec['open_ft']:g} ft open" if rec.get("open_ft") is not None else "")
            + (f", {rec['normally']}" if rec.get("normally") else ""))
    sentences = [head]
    if c := rec.get("cfr"):
        sentences.append(f"{c['rule'].rstrip('.')} ([{c['section']}]({c['url']}))")
    if t := rec.get("tender"):
        call = ", ".join(x for x in (f"call sign {t['call_sign']}" if t.get("call_sign") else "",
                                     f"VHF {'/'.join(t['vhf'])}" + (f", works {t['works']}" if t.get("works") else "") if t.get("vhf") else "",
                                     f"phone {t['phone']}" if t.get("phone") else "") if x)
        sentences.append(f"bridge tender: {call}")
    if rec.get("note"):
        sentences.append(rec["note"])
    s = rec["sources"][0]
    where = (f"{s['doc']}, chapter {s['chapter'].split('-')[-1]}, paragraph {s['para']}" if s["doc"].startswith("PAC")
             else f"Coast Pilot 7, chapter {s['chapter']}, paragraph {s['para']}")
    return f"{label}, {r['leg']}: " + " ".join(x[0].upper() + x[1:] + "." for x in sentences) + f" ({where})"


PASS_SOON_H = 1      # a pass whose water falls short within this many hours of passing is a warning too
PASS_NEAR_M = 150    # a track step this close to a pass's area is in the pass (steps are 185 m apart, a channel 30 m wide)


def _near_area(lat: float, lon: float, areas: list, max_m: float) -> bool:
    """True if the point lies in one of the polygons (Esri rings of [lon, lat]) or within max_m of an edge."""
    from .common import point_in_rings
    box = _boxes.get(id(areas))
    if box is None:                                # the areas' extent, to skip points far from them at once
        xs = [x for a in areas for ring in a for x, _ in ring]
        ys = [y for a in areas for ring in a for _, y in ring]
        box = _boxes[id(areas)] = (min(ys), min(xs), max(ys), max(xs))
    pad = max_m / M_PER_DEG_LAT
    if not (box[0] - pad <= lat <= box[2] + pad
            and box[1] - pad / max(0.1, math.cos(math.radians(lat))) <= lon <= box[3] + pad / max(0.1, math.cos(math.radians(lat)))):
        return False
    return any(point_in_rings(lat, lon, a) or common.off_rings_m(lat, lon, a) <= max_m for a in areas)


_boxes: dict = {}          # id(areas) → (south, west, north, east), for _near_area


def line_legs(boat: boat_mod.Boat, legs) -> dict:
    """The legs on the stored line of a narrow pass (a passes.json line with line_depth_ft, both ends on
    it) that the boat may take there (line_depth_ft at least draft + pass margin, as the path finder
    opens it): {pass name: (record, legs)}. These are checked against the line's depth, not the
    minimum depth."""
    need = boat.pass_depth_ft
    out = {}
    for l in legs:
        p = next((p for p in pass_records() if p.get("line") and "least_depth_ft" not in p
                  and p.get("line_depth_ft", 0) >= need
                  and _on_line(l.a.lat, l.a.lon, p) and _on_line(l.b.lat, l.b.lon, p)), None)
        if p:
            out.setdefault(p["name"], (p, []))[1].append(l)
    return out


def _kn_range(kns: list[float]) -> str:
    """"6 kn", or "5.5–6 kn" where a headwind slowed the boat under motor (motor_kn)."""
    lo, hi = round(min(kns), 1), round(max(kns), 1)
    return f"{hi:g} kn" if lo == hi else f"{lo:g}–{hi:g} kn"


SUNSET_SOG_MAX = 10.0      # the highest threshold tried: above any SOG under sail, so motoring everywhere
SUNSET_SOG_STEP = 0.1      # the threshold found to within this


def sunset_motoring(cfg: Settings, wps, legs, depart) -> dict | None:
    """When the passage arrives after sunset (at the destination; missed_sunset), the least motoring
    in light air that brings it in before sunset: the lowest --motor-sog threshold (to 0.1 kn, bisection,
    each try timed again on the same waypoints) whose ETA is at or before sunset. {sog, hours, nm, kn,
    arrive, sunset}, or {possible: False, arrive, sunset} when even motoring wherever sailing is slower
    than motoring arrives after it; None when the plan already arrives before sunset, and for a powerboat."""
    if cfg.boat.power:
        return None
    sset = missed_sunset(depart, legs[-1].end, wps[-1].lat, wps[-1].lon)
    if sset is None:
        return None

    def run(thr):
        alt = build_legs(wps)
        simulate(cfg, alt, depart, motor_sog=thr)
        return alt

    try:
        hi_legs = run(SUNSET_SOG_MAX)
        if hi_legs[-1].end > sset:
            sun = sun_times(wps[-1].lat, wps[-1].lon, sset.astimezone(LOCAL_TZ).date())
            return {"possible": False, "arrive": hi_legs[-1].end, "sunset": sset,
                    "longer": hi_legs[-1].end - depart >= sun.sunset - sun.sunrise,     # than the daylight, even motoring
                    "no_gain": not any(s.slow for l in hi_legs for s in l.steps)}   # nowhere faster than sailing
        lo, hi = (auto_sog(cfg) if auto_motored(cfg, legs) else cfg.motor_sog), SUNSET_SOG_MAX
        while hi - lo > SUNSET_SOG_STEP:
            mid = (lo + hi) / 2
            alt = run(mid)
            if alt[-1].end <= sset:
                hi, hi_legs = mid, alt
            else:
                lo = mid
    except SystemExit:                          # beyond the forecast
        return None
    ss = [s for l in hi_legs for s in l.steps if s.slow]
    return {"sog": math.ceil(hi * 10) / 10, "hours": sum(s.dt_h for s in ss), "nm": sum(s.dist_nm for s in ss),
            "kn": _kn_range([s.boat_kn for s in ss]) if ss else "", "arrive": hi_legs[-1].end, "sunset": sset}


def sunset_motoring_note(r: dict | None) -> list[str]:
    """The note for sunset_motoring's answer."""
    if not r:
        return []
    if r.get("possible") is False:
        if r.get("no_gain"):
            return [f"Motoring does not bring the boat in before sunset ({clock(r['sunset'])}): it is nowhere faster "
                    "than sailing."]
        return [f"Even motoring wherever sailing is slower, the boat arrives at {clock(r['arrive'])}, after "
                f"sunset ({clock(r['sunset'])})" + (": this passage is longer than the daylight." if r["longer"] else ".")]
    return [f"Arriving before sunset ({clock(r['sunset'])}) needs about {r['hours']:.1f} h of motoring "
            f"({r['nm']:.1f} nm at {r['kn']}) because of light wind or foul current: motor wherever the speed made good "
            f"under sail falls below {r['sog']:g} kn; the ETA is then {clock(r['arrive'])}."]


def sail_change_note(boat: boat_mod.Boat, legs) -> list[str]:
    """The note when her sails must come down for the wind on the way (simulate): where, by when, why, and the
    sails the times are for from there."""
    steps = [(l, s) for l in legs for s in l.steps]
    k = next((k for k, (_, s) in enumerate(steps) if boat.sails and s.sails and s.sails != boat.sails.number), None)
    if k is None:
        return []
    l, s = steps[k]
    why, new = boat.sails.too_much(s.tws, s.gust), boat.sail_configurations[s.sails].description
    if k == 0:
        return [f"Too much wind for the sails asked for ({why} from the start): the times are for {new}."]
    return [f"Change sails by {clock(s.t)}, {l.a.name or 'start'} → {l.b.name or 'end'}: {why} from there. The times "
            f"after that are for {new}, also when the wind eases again."]


def auto_motor_note(cfg: Settings, legs) -> list[str]:
    """The note when time_legs motored the passage to beat sunset: the skipper starts the engine there."""
    if not auto_motored(cfg, legs):
        return []
    f = run_figures(cfg, legs)["slow"]
    late = missed_sunset(legs[0].start, legs[-1].end, legs[-1].b.lat, legs[-1].b.lon)
    why = "to arrive before sunset" if late is None else "to arrive earlier (still after sunset)"
    return [f"Motoring assumed {why}: {f['nm']:.1f} nm ({_dur(f['h'] * 60)}, {f['where']}) at {f['kn']}, wherever "
            + ("sailing is slower." if auto_sog(cfg) >= SUNSET_SOG_MAX else
               f"sailing would make good less than {auto_sog(cfg):g} kn toward the mark.")]


def turn_count(legs) -> dict:
    """{"tack": n, "gybe": m}: the turns the passage needs at TURN_LANE_NM boards, so not more than a skipper
    would make. Stretches of one mode less than MIN_ZIG_NM apart are one (the wind angle hovering around
    the beat angle makes many small ones); a stretch shorter than MIN_ZIG_NM has none (pinched or footed);
    each stretch's turns rounded (a course almost laid needs none), at least one of a mode it sails at all."""
    count = {"tack": 0, "gybe": 0}
    runs = []                                   # [mode, nm, turns, nm since it ended]
    for s in (s for l in legs for s in l.steps):
        m = s.mode if s.mode in count else None
        for r in runs:
            if r[0] != m:
                r[3] += s.dist_nm
        if m is None:
            continue
        last = next((r for r in reversed(runs) if r[0] == m), None)
        if last is not None and last[3] < MIN_ZIG_NM:
            last[1] += s.dist_nm; last[2] += s.turns; last[3] = 0.0
        else:
            runs.append([m, s.dist_nm, s.turns, 0.0])
    for m, nm, t, _ in runs:
        if nm >= MIN_ZIG_NM:
            count[m] += round(t)
    for m in count:                             # tacking or gybing somewhere: at least one turn
        if not count[m] and any(r[0] == m and r[1] >= MIN_ZIG_NM for r in runs):
            count[m] = 1
    return count


def _where(legs, pick) -> str:
    """"A → B" for the one leg whose steps pick() marks, else "between A and Z"; "" when none."""
    ls = [l for l in legs if any(pick(s) for s in l.steps)]
    if not ls:
        return ""
    a, b = ls[0], ls[-1]
    return (f"{a.a.name or 'start'} → {a.b.name or 'end'}" if a is b else
            f"between {a.a.name or 'start'} and {b.b.name or 'end'}")


def run_figures(cfg: Settings, legs) -> dict:
    """This passage's own figures for the Assumptions: turns, the time the waves cost, the miles motored."""
    out = {"turns": turn_count(legs)}
    extra, top = 0.0, None                      # the waves' time: against the SOG without their loss
    for l in legs:
        for s in l.steps:
            if s.wave <= 0 or s.mode == "motor":
                continue
            calm = over_ground(s.vmg / (1.0 - s.wave), _step_current(s), l.course)
            extra += s.dt_h - s.turns * TURN_MIN / 60 - s.dist_nm / calm * (1 + cfg.time_overhead)
            if top is None or s.wave > top[0]:
                top = (s.wave, l, s)
    out["wave_min"], out["wave_top"] = extra * 60, top
    for key, pick in (("pass", lambda s: bool(s.in_pass)), ("no_room", lambda s: s.no_room and not s.in_pass),
                      ("slow", lambda s: s.slow and not s.in_pass and not s.no_room)):
        ss = [s for l in legs for s in l.steps if pick(s)]
        out[key] = {"nm": sum(s.dist_nm for s in ss), "h": sum(s.dt_h for s in ss), "where": _where(legs, pick),
                    "kn": _kn_range([s.boat_kn for s in ss]) if ss else "",
                    "names": list(dict.fromkeys(s.in_pass for s in ss if s.in_pass))}
    out["overhead_min"] = sum((s.dt_h - s.turns * TURN_MIN / 60) * cfg.time_overhead / (1 + cfg.time_overhead)
                              for l in legs for s in l.steps) * 60
    return out


def assumptions(cfg: Settings, shelter_nm: float = SHELTER_NM, no_wind: str = "", legs=None) -> list[str]:
    """The plan's Assumptions section, at the very end, only when asked (--assumptions): what the times and
    checks take for granted, in full, with this run's own settings (boat file, --motor-sog, --time-overhead,
    --motor-below) and, given the legs, this passage's figures (turns, the waves' time, the miles motored)."""
    b = cfg.boat
    pol = load_polar(b)
    motor = cfg.motor_speed_kn
    fig = run_figures(cfg, legs) if legs else None
    if b.power:
        out = [f"A powerboat: {motor:g} kn through the water all the way, straight along every course, whatever the "
               "wind and waves; nothing taken off for a head sea."]
        return out + _common_assumptions(cfg, fig, "cruising speed and current give", shelter_nm)
    if b.has_polar and not b.polar_missing:
        table = (f"the speed table of {b.sails.name} ({b.sails.description})" if b.sails else
                 f"the polar ({Path(b.polar_filename).name}, {b.polar_sheet_name})")
        beats = [pol.beat_angle(t) for t in range(6, 21, 2)]
        beat = f"{min(beats):.0f}–{max(beats):.0f}°"
        speed = (f"Boat speed from {table}, interpolated in true wind "
                 "angle and speed, for the forecast wind where and when the boat passes each 0.1 nm step; below "
                 "the polar's lightest wind its speeds scaled down in proportion, above its strongest wind held at "
                 "those values. No other allowance on the polar's speeds than the losses below.")
    elif b.constant:
        beat = f"{b.beat_angle_deg:g}°"
        speed = (f"Boat speed a fixed {b.avg_speed_under_sail_no_polar:g} kn through the water, under sail and under motor, as asked: "
                 "whatever the wind, without a polar, and nothing taken off for waves or a headwind.")
    else:
        beat = f"{b.beat_angle_deg:g}°"
        speed = f"Boat speed {b.avg_speed_under_sail_no_polar:g} kn under sail on every point of sail (no polar)."
    mx = f"{b.max_true_wind_angle_deg:g}°"
    turn = (f"Upwind inside the beat angle the boat tacks at {beat} true wind angle; "
            + ("downwind it sails straight for the mark, dead downwind too, without gybing. " if b.max_true_wind_angle_deg >= 180 else
               f"deeper than {mx} it gybes at {mx} (never dead downwind). ") +
            f"Timed by the distance made good toward the mark. Each tack or gybe costs "
            f"{TURN_MIN:g} min, counted for boards reaching {TURN_LANE_NM:g} nm either side of the rhumb line; "
            f"a stretch shorter than {MIN_ZIG_NM:g} nm is sailed straight.")
    if fig:
        c = fig["turns"]
        n = c["tack"] + c["gybe"]
        what = " and ".join(f"{k} {w}{'s' if k > 1 else ''}" for k, w in ((c["tack"], "tack"), (c["gybe"], "gybe")) if k)
        turn += f" This passage: about {what}, about {round(n * TURN_MIN)} min." if n else " This passage: no tacks or gybes."
    w = sailing_wave_speed_loss
    wave = ("Waves slow the boat under sail: waves raised by the wind over a fixed fetch of 5 nm and running with it, "
            f"setting in above 5 kn of wind, most when sailing into them, at most 35%: on a beat about "
            f"{w(10, 41):.0%} in 10 kn, {w(15, 41):.0%} in 15 kn, {w(20, 41):.0%} in 20 kn; on a broad reach "
            f"{w(20, 135):.0%} in 20 kn.")
    if fig and fig["wave_top"] and fig["wave_min"] >= 0.5:
        lw, l, st = fig["wave_top"]
        wave += (f" This passage: up to {lw:.0%} ({l.a.name or 'start'} → {l.b.name or 'end'}, {st.tws:.0f} kn at "
                 f"{st.sail_twa:.0f}° true wind angle), about {round(fig['wave_min'])} min in all.")
    out = [speed, turn] + ([] if b.constant else [wave])
    if b.sails and b.sails.sail_configuration_above:
        s, new = b.sails, b.sail_configurations[b.sails.sail_configuration_above]
        most = " or ".join(x for x in (f"{s.max_true_wind_kn:g} kn of wind" if s.max_true_wind_kn is not None else "",
                                       f"gusts of {s.max_gust_kn:g} kn" if s.max_gust_kn is not None else "") if x)
        deep = new.downwind_safety_angle_deg
        out.append(f"{s.name} is used up to {most}. Where the forecast first passes that, {new.name} ({new.description}) "
                   "to the end of the passage, " + (f"gybing at {180 - deep:g}°." if deep else "dead downwind too."))
    if no_wind == "all":           # no wind anywhere: the polar, the turns and the waves don't come into it
        out = [f"No wind data: {no_wind_kn(b, pol):g} kn under sail, constant, without tacks, gybes or waves."]
    elif no_wind:
        out.append(f"No wind data: {no_wind_kn(b, pol):g} kn under sail, constant, without tacks, gybes or waves, where there is no forecast.")
    thr = cfg.motor_sog or (auto_sog(cfg) if legs and auto_motored(cfg, legs) else 0)
    if thr:
        line = (f"Motoring at {motor:g} kn wherever the speed made good toward the mark under sail (current and the time "
                "of the tacks or gybes included) would " + ("be lower" if thr >= SUNSET_SOG_MAX else f"fall below {thr:g} kn")
                + ("." if cfg.motor_sog else ", because under sail the passage would arrive after sunset."))
        if fig and fig["slow"]["nm"]:
            f_ = fig["slow"]
            line += f" This passage: {f_['nm']:.1f} nm ({f_['h']:.1f} h, {f_['where']}) at {f_['kn']}."
        out.append(line)
    if cfg.motor_below:
        out.append(f"Motoring at {motor:g} kn in less than {cfg.motor_below:g} kn of wind.")
    h = headwind_speed_loss_frac_under_motor
    line = (f"Motoring at {motor:g} kn, without boards, on the straight lines through the narrow passes and where "
            "there is no room to tack or gybe (every lane of boards crosses shallow water or land).")
    if not b.constant:
        line += (f" Under motor a headwind slows the boat: about {h(10):.0%} in 10 kn on the nose, {h(20):.0%} in 20 kn, "
                 f"{h(30):.0%} in 30 kn; wind abeam or from behind changes nothing.")
    if fig:
        p_, r_ = fig["pass"], fig["no_room"]
        if p_["nm"]:
            line += f" This passage: {p_['nm']:.1f} nm in the passes ({', '.join(p_['names'])}) at {p_['kn']}"
            line += (f", {r_['nm']:.1f} nm where there is no room ({r_['where']})." if r_["nm"] else ".")
        elif r_["nm"]:
            line += f" This passage: {r_['nm']:.1f} nm where there is no room ({r_['where']}) at {r_['kn']}."
    return out + [line] + _common_assumptions(cfg, fig, "wind, current and the polar give", shelter_nm)


def _common_assumptions(cfg: Settings, fig: dict | None, from_what: str, shelter_nm: float) -> list[str]:
    """The Assumptions that hold for a sailboat and a powerboat alike."""
    b = cfg.boat
    out = ["Current: in a narrow tidal gate the prediction of its current station; elsewhere the SSCOFS model, "
            "beyond its 3 days the station nearest by water; each at the time the boat passes. The current along "
            "the course adds or takes off; across it, the boat points up into it to hold the line, so only "
            f"√({'speed' if b.power else 'VMG'}² − cross²) goes along the course; one as strong as the boat holds it at {MIN_SOG:g} kn."]
    if cfg.time_overhead:
        line = f"Every stretch timed {cfg.time_overhead:.0%} longer than {from_what}, for an easy pace."
        if fig:
            line += f" This passage: about {round(fig['overhead_min'])} min."
        out.append(line)
    out += [f"Every course line keeps {b.min_depth_ft:g} ft at MLLW, checked against the charts (soundings, rocks, "
            f"wrecks and obstructions within {depth_mod.BUFFER_M} m); lines through narrow passes keep "
            f"{b.draft_ft + b.pass_margin_ft:g} ft (draft + {b.pass_margin_ft:g} ft), {depth_mod.PASS_BUFFER_M} m from hazards; a shallow pass needs draft + "
            f"{b.anchorage_margin_ft:g} ft at the tide when passing.",
            "Bridge clearance: the charted height, plus the room the tide leaves when passing (below the high water "
            f"the clearance is given for), less {tide_mod.RESIDUAL_FT:g} ft for the water standing above the "
            f"prediction and {tide_mod.SWELL_CHART_FT:g} ft for swell and chart error.",]
    if surge.in_use():
        out.append("Tides in US waters: the tide tables and, for the next 3 days, NOAA's water level forecast (wind and air "
                   "pressure): for depths the lower of the two, for bridges the forecast where it is more than "
                   f"{tide_mod.RESIDUAL_FT:g} ft above the tables, the room the margin has for it.")
    if shelter_nm:
        out.append(f"Shelter: anchorages within 4 nm by water (great), 3 nm (good) or 2 nm (acceptable), reached at "
                   f"5 kn, rated for the forecast wind over a 12 h stay; {b.anchor_depth_ft:g} ft (draft + "
                   f"{b.anchorage_margin_ft:g} ft) at the lowest predicted tide of the day.")
    if not cfg.night_ok:
        out.append("Depart after sunrise, arrive before sunset.")
    return out


def current_sides(boat: boat_mod.Boat, legs, grid: str | None) -> list[dict]:
    """Per tack/gybe stretch with boards: the SSCOFS current SIDE_NM either side of the rhumb line (SIDE_NM/2
    where that is too shallow), at the time the boat is abreast, against the current on the line.
    A side counts where it is deep enough (the depth check from the line, or water.py's land without one)
    at more than half of the comparisons. Returns the stretches where one side is SIDE_KN or more better."""
    out = []
    for leg in legs:
        for a, b in dict.fromkeys(tuple(z.get("stretch", z["run_nm"])) for z in leg.zigzag):   # whole stretches
            cum, sts = 0.0, []
            for s in leg.steps:
                if a - 1e-6 <= cum + s.dist_nm / 2 <= b + 1e-6 and s.mode in ("tack", "gybe"):
                    sts.append(s)
                cum += s.dist_nm
            sts = [s for s in sts if (s.cur_source or "").startswith("SSCOFS")]
            if not sts:
                continue
            n = max(1, round((b - a) / SIDE_SAMPLE_NM))
            picks = [sts[i] for i in sorted({min(len(sts) - 1, int((k + 0.5) * len(sts) / n)) for k in range(n)})]
            q, meta = [], []
            for i, s in enumerate(picks):
                t = s.t + timedelta(hours=s.dt_h / 2)
                for side, turn in (("left", -90), ("right", 90)):
                    for d in (SIDE_NM, SIDE_NM / 2):
                        p = destination(s.lat, s.lon, (leg.course + turn) % 360, metres_from_nm(d))
                        ok = (depth_mod.check_leg(s.lat, s.lon, *p, boat, grid).status == "PASS" if grid
                              else water.is_land(*p) is False)
                        if ok:
                            q.append((*p, t))
                            meta.append((i, side, d))
                            break
            got = cur_mod.currents_at(q) if q else []
            best = None
            for side, turn in (("left", -90), ("right", 90)):
                rows = [(picks[i], c, d) for (i, sd, d), c in zip(meta, got)
                        if sd == side and c and c.source.startswith("SSCOFS")]
                if len(rows) * 2 <= len(picks):
                    continue
                there = [cur_mod.along_course(c, leg.course) for _, c, _ in rows]
                on = [s.cur_along for s, _, _ in rows]
                gain = (sum(there) - sum(on)) / len(rows)
                if gain >= SIDE_KN and (best is None or gain > best["gain"]):
                    best = {"leg": leg, "what": "tacking" if any(s.mode == "tack" for s in sts) else "gybing",
                            "side": _side_name((leg.course + turn) % 360), "gain": gain,
                            "there": sum(there) / len(rows), "on": sum(on) / len(rows),
                            "off_nm": max(d for _, _, d in rows), "t0": sts[0].t,
                            "t1": sts[-1].t + timedelta(hours=sts[-1].dt_h)}
            if best:
                out.append(best)
    return out


def _side_name(deg: float) -> str:
    return ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"][round(deg / 45) % 8]


def _along_words(kn: float) -> str:
    return "slack" if abs(kn) < 0.1 else f"{abs(kn):.1f} kn {'fair' if kn > 0 else 'foul'}"


def current_side_notes(found: list[dict]) -> list[str]:
    """One note per tack/gybe stretch where one side of the rhumb line has the better current."""
    return [f"{r['leg'].a.name or 'start'} → {r['leg'].b.name or 'end'} ({clock_span(r['t0'], r['t1'])}, "
            f"{r['what']}): the current is better on the {r['side']} side, {r['off_nm']:g} nm off the rhumb line: "
            f"{_along_words(r['there'])} there against {_along_words(r['on'])} on the line (SSCOFS): boards on that "
            f"side gain about {r['gain']:.1f} kn."
            for r in found]


STAND_ON = "In passages with current, the vessel traveling with the current is the stand-on vessel."


def stand_on_note(legs) -> list[str]:
    """The stand-on rule (the user's rule, 2026-12-19), once, when the track goes through a narrow pass of
    .cache/passes.json (Step.in_pass) in Canadian waters (ecmarine.canadian)."""
    from .ecmarine import canadian
    hit = any(s.in_pass and canadian(s.lat, s.lon) for l in legs for s in l.steps)
    return [STAND_ON] if hit else []


def line_notes(boat: boat_mod.Boat, legs) -> list[str]:
    """One note per narrow pass taken on a stored line that keeps less than the minimum depth. The
    motoring through the passes and where there is no room for boards gets no note (the user, 2026-12-20):
    the Assumptions say the boat motors there."""
    return [f"{name}: taken on the line through the pass, which keeps {p['line_depth_ft']:g} ft at MLLW: less than "
            f"the {boat.min_depth_ft:g} ft kept elsewhere, at least the {boat.pass_depth_ft:g} ft (draft + "
            f"{boat.pass_margin_ft:g} ft) a narrow pass needs."
            for name, (p, ls) in line_legs(boat, legs).items() if p["line_depth_ft"] < boat.min_depth_ft
            and not p.get("margin_exempt")]             # an exception: its own warning says what was found


def _on_line(lat: float, lon: float, p: dict, max_m: float = 15) -> bool:
    """True if the point lies on the pass's stored line (its waypoints and the legs between them)."""
    return common.off_line_m(lat, lon, p.get("line") or []) <= max_m


def pass_records() -> list[dict]:
    """The passes of .cache/passes.json (written by hand); [] if unreadable (common.records)."""
    return common.records("passes")


PASS_STRONG_KN = 2.0   # a caution "strong" applies from this current at passing; "ebb" and "flood" from PASS_PHASE_KN
PASS_PHASE_KN = 1.0


def _caution_applies(when: str, cur: dict | None) -> bool:
    if when == "always":
        return True
    if not cur:                                          # not known: it may run strong
        return True
    if when in ("ebb", "flood") and cur.get("phase"):     # a NOAA station names the phase
        return cur["phase"] == when and cur["kn"] >= PASS_PHASE_KN
    return cur["kn"] >= PASS_STRONG_KN                   # "strong", or a CHS station (no phase)


def _for_boat(boat: boat_mod.Boat, c: dict) -> bool:
    """Whether a caution concerns this boat: one marked "sail_only" (not recommended under sail) not for a powerboat."""
    return not (c.get("sail_only") and boat.power)


LOCAL_NOTE = "planner's note"   # the label of a caution written by the planner's owner (source doc "local")


def _quotes(cautions: list[dict]) -> str:
    """The planner's own notes (source doc "local"), then the quoted pilot cautions and where they are:
    "Strongly favour … (planner's note) “…” (Coast Pilot 7, chapter 7, ¶344–351)"."""
    local = [c for c in cautions if c["source"]["doc"] == "local"]
    cautions = [c for c in cautions if c["source"]["doc"] != "local"]
    own = (" ".join(f"{c['quote'].rstrip('.')}." for c in local) + f" ({LOCAL_NOTE})") if local else ""
    if not cautions:
        return own
    text = " ".join(f"“{c['quote'].rstrip('.')}.”" for c in cautions)
    refs: dict[tuple, list] = {}
    for c in cautions:
        refs.setdefault((c["source"]["doc"], c["source"]["chapter"]), []).append(c["source"]["para"])
    where = []
    for (doc, ch), ns in refs.items():
        ns = sorted(set(ns))
        num = f"¶{ns[0]}" if len(ns) == 1 else f"¶{ns[0]}–{ns[-1]}" if ns[-1] - ns[0] == len(ns) - 1 else "¶" + ", ".join(map(str, ns))
        where.append(f"{doc if doc.startswith('PAC') else 'Coast Pilot 7'}, chapter {ch.split('-')[-1]}, {num}")
    return (own + " " if own else "") + f"{text} ({'; '.join(where)})"


def pass_warnings(boat: boat_mod.Boat, gates: list[dict] | None, legs) -> list[str]:
    """One warning per pass of .cache/passes.json the route goes through, with the pilots' cautions
    that apply then (always; strong current; on the ebb or flood; all of them when the current is not known): a tidal gate (tools/gates.py) with
    its current at passing and the slacks around it; a pass without a station on its stored line
    (Step.in_pass) or by its area (a step within PASS_NEAR_M), with its "always" cautions. None for a pass whose cautions don't apply."""
    from . import gates as gates_mod
    recs = {p["name"]: p for p in pass_records()}
    out = []
    for g in gates or []:
        p = recs.get(g["name"])
        cs = [c for c in (p or {}).get("cautions", []) if _caution_applies(c["when"], g["current"]) and _for_boat(boat, c)]
        if cs or (g.get("narrow") and not g["current"]):
            slack = (f"slack {gates_mod.hm(g['slack_before'])} and {gates_mod.hm(g['slack_after'])}"
                     if g["slack_before"] or g["slack_after"] else "no prediction of its slack: look it up before leaving")
            out.append(f"{g['name']} ({gates_mod.hm(g['t'])}): "
                       f"{gates_mod.current_text(g) if g['current'] else 'current not known, taken as 0 in the times of this plan'}; {slack}.{' ' + _quotes(cs) if cs else ''}")
    for p in recs.values():
        if "gate" in p:
            continue
        cs = [c for c in p.get("cautions", []) if c["when"] == "always" and _for_boat(boat, c)]
        inside = [s for l in legs for s in l.steps if cs and (s.in_pass == p["name"] or (
            "areas" in p and _near_area(s.lat, s.lon, p["areas"], PASS_NEAR_M)))]   # on its line, or by its area
        if inside:
            when = clock(inside[0].t) if inside[0].t == inside[-1].t else clock_span(inside[0].t, inside[-1].t)
            out.append(f"{p['name']} ({when}): {_quotes(cs)}")
    return out


def uses_nonna(legs) -> bool:
    """Whether the plan rests on NONNA, the CHS depth grid, and so carries its licence's notice
    (chs.NONNA_NOTICE): a depth of it was read in this run, or the track goes through a pass whose
    record in .cache/passes.json names it as a source of its depth."""
    from . import chs
    if chs.NONNA_READ["any"]:
        return True
    return any(s.in_pass == p["name"] or _near_area(s.lat, s.lon, p.get("areas") or [], PASS_NEAR_M)
               for p in pass_records() if "NONNA" in p.get("source", "") for l in legs for s in l.steps)


_pass_tides: dict = {}        # (pass, day) -> [(time, tide ft)] every 10 min: shared by the plan and its departure window


def _pass_samples(name: str, lat: float, lon: float, day: datetime) -> list[tuple[datetime, float]]:
    """The tide at a pass every 10 min of the local day, [] when it is not known at every one of them."""
    if (name, day) not in _pass_tides:
        samples = []
        for k in range(0, 24 * 6 + 1):
            t = day + timedelta(minutes=10 * k)
            tide = tide_mod.depth_tide(lat, lon, t)
            if tide is None:
                samples = []
                break
            samples.append((t, tide.height_ft))
        _pass_tides[(name, day)] = samples
    return _pass_tides[(name, day)]


def shallow_pass_check(boat: boat_mod.Boat, legs) -> list[dict]:
    """The passes of .cache/passes.json the track goes through: with a least depth (a step within
    PASS_NEAR_M of one of its areas), or with a stored line (a step in its channel, the line's depth or
    the pass depth, the lower, as its least depth), each {name, t0, t1, least, tide_need, at, ok, spans, no_tide}:
    ok is False when its least depth + the predicted tide falls short of draft + anchorage margin at
    passing time or within PASS_SOON_H of it (the ETA is not that exact); at the lowest tide while
    passing; spans the times when the water is too shallow, of that day and of the hours round the passing that
    reach into the next or the last one."""
    need = boat.anchor_depth_ft
    out = []
    for p in pass_records():
        if "least_depth_ft" in p and "areas" in p:
            inside = [s for l in legs for s in l.steps if _near_area(s.lat, s.lon, p["areas"], PASS_NEAR_M)]
            least = p["least_depth_ft"]
        elif len(p.get("line") or []) > 1:
            # a pass with a stored line (the user, 2026-12-23): its channel needs only the pass depth at
            # chart datum (depth.PASS_CORRIDOR_M around the line), so the tide at passing is checked too
            inside = [s for l in legs for s in l.steps
                      if common.off_line_m(s.lat, s.lon, p["line"]) <= depth_mod.PASS_CORRIDOR_M]
            least = min(float(p.get("line_depth_ft") or boat.min_depth_ft), boat.pass_depth_ft)
        else:
            continue
        if not inside:
            continue
        exc = p.get("line_exception") or {}
        if exc.get("least_ft") is not None:          # the skipper's exception: the shallowest depth its check found
            least = min(least, float(exc["least_ft"]))
        mid = inside[len(inside) // 2]
        tide_need = need - least
        t0, t1 = inside[0].t, inside[-1].t
        day = t0.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        soon = timedelta(hours=PASS_SOON_H)
        samples = _pass_samples(p["name"], mid.lat, mid.lon, day)
        near = list(samples)                       # with the day before or after, where the passing or its margin reaches it
        for other in {(t0 - soon).astimezone(LOCAL_TZ).date(), (t1 + soon).astimezone(LOCAL_TZ).date()} - {day.date()}:
            more = _pass_samples(p["name"], mid.lat, mid.lon, datetime.combine(other, datetime.min.time(), LOCAL_TZ))
            near = sorted({*near, *more}) if near and more else []
        datum = p.get("datum") or ("LLWLT" if mid.lat > 49.0 and mid.lon < -123.0 else "MLLW")
        c = {"name": p["name"], "datum": datum, "t0": t0, "t1": t1, "least": least, "tide_need": tide_need,
             "lat": mid.lat, "lon": mid.lon,
             "no_tide": not near, "ok": True, "at": None, "spans": [], "shallow": "least_depth_ft" in p,
             "exception": exc or None}
        if near:
            c["ok"] = not any(t0 - soon <= t <= t1 + soon and h < tide_need for t, h in near)
            first, last = min(day, t0 - soon), max(day + timedelta(days=1), t1 + soon)
            low = [(t, h) for t, h in near if first <= t <= last and h < tide_need]
            c["at"] = min((h for t, h in near if t0 - timedelta(minutes=10) <= t <= t1 + timedelta(minutes=10)), default=None)
            if low:
                cur = [low[0]]
                for x in low[1:]:
                    if x[0] - cur[-1][0] > timedelta(minutes=10):
                        c["spans"].append((cur[0][0], cur[-1][0])); cur = [x]
                    else:
                        cur.append(x)
                c["spans"].append((cur[0][0], cur[-1][0]))
        out.append(c)
    return out


def shallow_pass_warnings(boat: boat_mod.Boat, legs) -> list[str]:
    """A warning for each pass of shallow_pass_check that is too shallow at passing (or has no tide
    prediction), with the tide it needs and when on that day the water is too shallow. No warning
    when the water is deep enough."""
    need = boat.anchor_depth_ft
    who = boat.vessel_name or boat.name
    out = []
    for c in shallow_pass_check(boat, legs):
        if c["no_tide"]:
            out.append(f"{c['name']} ({clock_span(c['t0'], c['t1'])}): charted {c['least']:.1f} ft at {c['datum']}; {who} needs "
                       f"{need:.0f} ft; no tide prediction here: check the tide before passing.")
            continue
        if c["ok"]:
            continue
        when = too_shallow_when(c["spans"])
        at = c["at"]
        now = (f"the tide then is {at:+.1f} ft, so {c['least'] + at:.1f} ft of water" if at is not None else "")
        out.append(f"{c['name']} ({clock_span(c['t0'], c['t1'])}): not passable at low water. Charted {c['least']:.1f} ft at "
                   f"{c['datum']}; {who} needs {need:.0f} ft (draft {boat.draft_ft:g} ft + {boat.anchorage_margin_ft:g} ft), "
                   f"so a tide of at least {c['tide_need']:+.1f} ft; {now}. Too shallow on that day: {when}.")
    return out


def _spans_text(spans, day0, day1) -> str:
    """Times of day as "–10:20, 15:40–21:10, 22:30–" (a span reaching the day's start or end open on
    that side, the user's wording, 2026-12-19); "none" when there is none, "all day" when it is all
    of it. One gap between spans is named instead: "all day except 01:27–02:03"."""
    if not spans:
        return "none"
    gaps, t = [], day0
    for a, b in spans:
        if a - t > timedelta(minutes=10):
            gaps.append((t, a))
        t = max(t, b)
    if day1 - t > timedelta(minutes=10):
        gaps.append((t, day1))
    if not gaps:
        return "all day"

    def edge(a, b):
        if a <= day0 + timedelta(minutes=10):
            return f"–{clock(b)}"
        if b >= day1 - timedelta(minutes=10):
            return f"{clock(a)}–"
        return clock_span(a, b)
    if len(gaps) == 1 and len(spans) > 1:           # one exception is easier to read than the times around it
        return "all day except " + ", ".join(edge(a, b) for a, b in gaps)
    return ", ".join(edge(a, b) for a, b in spans)




def pass_boxes(boat: boat_mod.Boat, legs, gates) -> list[dict]:
    """A box for the map at each pass on the route that can be taken only part of the day (the user's
    rule, 2026-12-19): a shallow pass of .cache/passes.json, the times of the passing day with enough
    water for draft + anchorage margin; a narrow tidal gate (radius gates.NARROW_GATE_NM or less, as
    Deception Pass), the current along the course at passing (+ fair, − foul) that the plan was timed
    with (the station's, measured in the pass; one figure throughout the plan, the user's rule,
    2026-12-20), and the station's slack times of that day. So the skipper sees what a delay costs.
    Each {name, lat, lon, passed, kind, lines}."""
    out = []
    for c in shallow_pass_check(boat, legs):
        if c["no_tide"] or not (c["shallow"] or c["spans"]):   # a line's pass deep enough all day: no box
            continue
        day = c["t0"].astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        samples = _pass_tides[(c["name"], day)]
        runs, cur = [], None
        for t, h in samples:                       # the stretches with enough water
            if h >= c["tide_need"]:
                cur = [t, t] if cur is None else [cur[0], t]
            elif cur is not None:
                runs.append(tuple(cur)); cur = None
        if cur is not None:
            runs.append(tuple(cur))
        out.append({"name": c["name"], "lat": c["lat"], "lon": c["lon"], "kind": "tide", "passed": clock(c["t0"]),
                    "lines": [f"{c['name']} · passing at {clock(c['t0'])}",
                              f"Enough water (tide ≥{c['tide_need']:+.1f} ft): "
                              f"{_spans_text(runs, day, day + timedelta(days=1))}"]})

    def kn(v):                                 # + fair, − foul; 0.0 at slack, unsigned
        return f"{v:+.1f} kn" if abs(v) >= 0.05 else "0.0 kn"
    for g in gates or []:
        if not g.get("narrow") or g.get("slacks") is None:
            continue
        t = datetime.fromisoformat(g["t"])
        # the current the plan was timed with at the pass (tidal_gates: the station's, measured in the pass)
        c = g.get("current")
        txt = f" · {kn(c['along'])}" if c else ""
        slacks = ", ".join(clock(datetime.fromisoformat(x)) for x in g["slacks"]) or "none that day"
        out.append({"name": g["name"], "lat": g["lat"], "lon": g["lon"], "kind": "slack", "passed": clock(t),
                    "lines": [f"{g['name']} · passing at {clock(t)}{txt}", f"Slack: {slacks}"]})
    return out


def shallow_pass_notes(boat: boat_mod.Boat, legs) -> list[str]:
    """A note for each shallow pass of shallow_pass_check that is deep enough at passing (the user's rule,
    2026-12-18: little water under the keel there, a maintained depth that may have silted, so the margin is
    worth knowing even when there is no warning): the tide and the water under the keel at passing, the
    time that day with enough water around the passing, and the nearest high water."""
    out = []
    for c in shallow_pass_check(boat, legs):
        if c["no_tide"] or not c["ok"] or c["at"] is None:
            continue                            # no tide or too shallow: the warning says it
        if not c["shallow"] and not c["spans"]:
            continue                            # a line's pass deep enough all day: nothing to know
        samples = _pass_tides[(c["name"], c["t0"].astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0))]
        i = min(range(len(samples)), key=lambda k: abs(samples[k][0] - c["t0"]))
        lo = hi = i                             # the stretch with enough water around the passing
        while lo > 0 and samples[lo - 1][1] >= c["tide_need"]:
            lo -= 1
        while hi < len(samples) - 1 and samples[hi + 1][1] >= c["tide_need"]:
            hi += 1
        highs = [(t, h) for k, (t, h) in enumerate(samples[1:-1], 1)
                 if h >= samples[k - 1][1] and h > samples[k + 1][1]]
        hw = min(highs, key=lambda x: abs(x[0] - c["t0"]), default=None)
        water = c["least"] + c["at"]
        if lo == 0 and hi == len(samples) - 1:
            span = "all day"
        elif lo == 0:
            span = f"until {clock(samples[hi][0])}"
        elif hi == len(samples) - 1:
            span = f"from {clock(samples[lo][0])}"
        else:
            span = clock_span(samples[lo][0], samples[hi][0])
        out.append(f"{c['name']} (charted {c['least']:g} ft at {c['datum']}): passed {clock_span(c['t0'], c['t1'])}, the tide "
                   f"at least {c['at']:+.1f} ft: {water:.1f} ft of water, {water - boat.draft_ft:.1f} ft under the keel. Enough "
                   f"water {span} (tide above {c['tide_need']:+.1f} ft)"
                   + (f"; high water {clock(hw[0])}, {hw[1]:+.1f} ft." if hw else "."))
    return out

def minus_tide_note(wps, legs, depart: datetime) -> str | None:
    """One short note on minus tides on the day(s) of the trip (local calendar days from departure to
    arrival), at the tide stations nearest by water to the route: the lowest low water more than
    -MINUS_TIDE_FT (1.0 ft) below the chart datum (the user's rule, 2026-12-20: the times and stations are
    in the anchorages' Minus tide column). None when there is none: that needs no note."""
    arrive = legs[-1].end
    d0, d1 = depart.astimezone(LOCAL_TZ).date(), arrive.astimezone(LOCAL_TZ).date()
    start = datetime.combine(d0, datetime.min.time(), LOCAL_TZ)
    end = datetime.combine(d1 + timedelta(days=1), datetime.min.time(), LOCAL_TZ)
    pts = [(wps[0].lat, wps[0].lon)] + [(l.steps[len(l.steps) // 2].lat, l.steps[len(l.steps) // 2].lon) for l in legs] \
        + [(wps[-1].lat, wps[-1].lon)]
    try:
        stations = tide_mod.low_waters(pts, start, end)
    except Exception as e:                     # a source that is down: say so, don't stop the plan
        return f"Minus tides on the day(s) of the trip: not checked ({e})."
    minus = [(h, st) for st in stations or [] for t, h in st["lows"] if h < MINUS_TIDE_FT]
    if not minus:
        return None
    h, st = min(minus, key=lambda x: x[0])
    return f"Minus tides of up to {h:.1f} ft below {st['datum']} expected on this route."


def bridge_name(r: dict) -> str:
    return r["name"] or ("Overhead cable" if r["type"] == "cable" else (r["category"] or "bridge").capitalize())


def higher_water_note(rows: list[dict]) -> str | None:
    """Under the Bridge Height table: what its tides have on top of the tide tables (tides.clearance_tide), as a
    reader comparing them finds more; None with none."""
    ft = sorted({r.get("forecast_ft") or 0.0 for r in rows} - {0.0})
    if not ft:
        return None
    return (f"Tide: {f'{ft[0]:.1f}–' if len(ft) > 1 else ''}{ft[-1]:.1f} ft added to the tide tables, as NOAA forecasts the "
            f"water (wind and air pressure) that much beyond the {tide_mod.RESIDUAL_FT:g} ft the margin has for it.")


def bridge_lines(rows: list[dict]) -> list[str]:
    """The Bridge Height section of the text report; none when the route crosses no bridge or cable."""
    if not rows:
        return []
    ca = any(r.get("ref") == "HHWLT" for r in rows)
    ref = "MHW (HHWLT in Canadian waters)" if ca else "MHW"
    out = [f"**Bridge Height** (clearance at passage time = charted clearance, the lower of the chart's and the pilot's, "
           f"+ {ref} − predicted tide − {tide_mod.BRIDGE_MARGIN_FT:.0f} ft margin ({tide_mod.RESIDUAL_FT:.0f} ft for water above the "
           f"prediction, {tide_mod.SWELL_CHART_FT:.0f} ft for swell and chart error); above the Ballard "
           f"Locks the lakes' level, no tide; a floating bridge as charted less {tide_mod.SWELL_CHART_FT:.0f} ft; gap = clearance − air draft):"]
    out += [f"| Bridge or cable | Passing | Charted | {'MHW/HHWLT' if ca else 'MHW'} | Tide | Margin | Clearance | Air draft | Gap |",
            "|---|---|---|---|---|---|---|---|---|"]
    f = lambda v, fmt="{:.1f} ft": fmt.format(v) if v is not None else "–"
    tag = lambda r: " HHWLT" if ca and r.get("ref") == "HHWLT" else ""
    for r in rows:
        link = f"[{bridge_name(r)}]({position_link(r['lat'], r['lon'], bridge_name(r))})"
        gap = ("opens" if r.get("remark") and (r["gap_ft"] is None or r["gap_ft"] <= 0)   # a span that opens: no gap
               else f"**{r['gap_ft']:+.1f} ft**" if r["gap_ft"] is not None else r["status"].lower())
        refc = r["ref"] if r.get("ref") in ("lake level", "floating") else f"{f(r['ref_ft'])}{tag(r)}"
        marg = f"−{r['margin_ft']:.0f} ft" if r["margin_ft"] else "–"
        charted = f(r['charted_ft']) + (f" ({r['charted_src']})" if r.get("charted_src") else "")
        out.append(f"| {link} | {local_str(r['time'])} | {charted} | {refc} "
                   f"| {f(r['tide_ft'], '{:+.1f} ft')} | {marg} | {f(r['clearance_ft'])} | {r['air_ft']:.0f} ft | {gap} |")
    out += [""] + [f"- {x}" for x in (higher_water_note(rows), *(r.get("remark") for r in rows)) if x]
    return out + [""]


# ================================================================ report

def _vec_mean_dir(steps, attr_speed, attr_dir, weight):
    return common.mean_dir((getattr(s, attr_dir), getattr(s, attr_speed) * weight(s)) for s in steps)


def heading_text(leg: Leg) -> str:
    """The magnetic heading for the leg. Sailed straight: the heading to steer, the course corrected
    for the cross-current (time-weighted mean over the steps). With tacks or gybes: the rhumb line's,
    as how the boards will really be sailed is not known in advance."""
    from . import magvar
    mid = leg.steps[len(leg.steps) // 2]
    mag = lambda h: f"{magvar.magnetic(h, mid.lat, mid.lon, mid.t):03.0f}°M"
    if any(s.mode in ("tack", "gybe") for s in leg.steps):
        return mag(leg.course)
    heads = []
    for s in leg.steps:
        d = 0.0
        if s.cur_speed and s.boat_kn > 0:
            cross = s.cur_speed * math.sin(math.radians(s.cur_set - leg.course))
            d = math.degrees(math.asin(max(-1.0, min(1.0, cross / s.boat_kn))))
        heads.append((leg.course - d, s.dt_h))
    return mag(common.mean_dir(heads))


def leg_summary(boat: boat_mod.Boat, leg: Leg) -> dict:
    st = leg.steps
    hrs = sum(s.dt_h for s in st)
    w = lambda s: s.dt_h / hrs if hrs else 1 / len(st)          # a leg of no length: its steps alike
    mean = lambda f: sum(f(s) * w(s) for s in st)
    modes = sorted({s.mode for s in st})
    used = {m for s in st for m in s.wind_model.split("/")}
    models = "/".join(m for m in ("HRRR", "RRFS", "GFS") if m in used) or ("no wind data" if NO_WIND in used else "")
    ws = [s for s in st if s.wind_model != NO_WIND]          # the steps with wind data
    ww = sum(s.dt_h for s in ws)
    tw = (lambda s: s.dt_h / ww) if ww else (lambda s: 1 / len(ws))
    if ws:
        lo_twa, hi_twa = round(min(s.twa for s in ws)), round(max(s.twa for s in ws))
        twa = f"{lo_twa}°" if lo_twa == hi_twa else f"{lo_twa}–{hi_twa}°"
        wind = (f"{sum(s.tws * tw(s) for s in ws):.0f} kn from {_vec_mean_dir(ws, 'tws', 'twd', tw):03.0f}°"
                + (" (part no wind data)" if len(ws) < len(st) else ""))
    else:
        twa, wind = "–", "no wind data"
    return {
        "leg": f"{leg.a.name or 'start'} → {leg.b.name or 'end'}",
        "time": clock_span(leg.start, leg.end),
        "hours": hrs,
        "straight_nm": leg.dist_nm,
        "heading": heading_text(leg),
        "sailed_nm": sum(s.dist_nm * s.factor for s in st),
        "wind": wind,
        "wind_model": models,
        "twa": twa + (f" ({', '.join(m for m in modes if m != 'sail')})"
                      if modes != ["sail"] and not boat.power else ""),
        "boat_kn": mean(lambda s: s.boat_kn),
        "vmg": mean(lambda s: s.vmg),
        "cur_along": mean(lambda s: s.cur_along),
        "cur_source": ", ".join(sorted({s.cur_source.split(' run')[0].split(' (')[0] for s in st})),
        "sog": leg.dist_nm / hrs if hrs else mean(lambda s: s.sog),
    }


def no_current_note(legs) -> list[str]:
    """One note for all the steps with no current data (outside SSCOFS's range and no station within 10 km):
    how far in all, and from which leg to which (current stronger than boat speed is a warning instead,
    and so is a narrow tidal gate without a prediction: pass_warnings)."""
    total = sum(s.dist_nm for l in legs for s in l.steps)
    hit = [(l, sum(s.dist_nm for s in l.steps if s.cur_source == "none" and cur_mod.pass_station(s.lat, s.lon) is None)) for l in legs]
    hit = [(l, nm) for l, nm in hit if nm > 0.05]
    if not hit:
        return []
    nm = sum(x for _, x in hit)
    a, b = hit[0][0], hit[-1][0]
    where = (f"{a.a.name or 'start'} → {a.b.name or 'end'}" if a is b else
             f"between {a.a.name or 'start'} and {b.b.name or 'end'}")
    return [f"No current data due to outside SSCOFS range and no station within 10 km for {nm:.1f} of "
            f"{total:.1f} nm ({where}): current taken as 0 there."]


def _span(steps, sep="–") -> str:
    a, b = steps[0].t, steps[-1].t + timedelta(hours=steps[-1].dt_h)
    return clock_span(a, b, sep)


NWS_ZONE_URL = "https://forecast.weather.gov/shmrn.php?mz={z}&syn=pzz100"
NWS_ZONES = {   # US marine zones of the Salish Sea
    "PZZ130": "West Entrance U.S. Waters Strait of Juan de Fuca",
    "PZZ131": "Central U.S. Waters Strait of Juan de Fuca",
    "PZZ132": "East Entrance U.S. Waters Strait of Juan de Fuca",
    "PZZ133": "Northern Inland Waters including the San Juan Islands",
    "PZZ134": "Admiralty Inlet",
    "PZZ135": "Puget Sound and Hood Canal",
}


def no_chart_note(legs: list[Leg]) -> str | None:
    """One note for the legs no chart could check (NO CHART DATA): from the first to the last of them."""
    bad = [l for l in legs if l.depth and l.depth.get("status") == "NO CHART DATA"]
    if not bad:
        return None
    ca = any("Canadian chart" in r for l in bad for r in l.depth.get("reasons", []))
    why = ("the Canadian chart service (CHS) did not answer" if ca else "no NOAA or Canadian chart covers them")
    span = (f"{bad[0].a.name or 'start'} → {bad[-1].b.name or 'end'}" if len(bad) > 1
            else f"{bad[0].a.name or 'start'} → {bad[0].b.name or 'end'}")
    return (f"Depth not checked on {len(bad)} leg{'s' if len(bad) > 1 else ''} ({span}): {why}. "
            f"Check them on the CHS chart, or plan again once the service answers.")


def ec_marine(legs: list[Leg]) -> tuple[list[str], list[dict], list[str]]:
    """(warnings, links, notes) of the Environment Canada marine areas the track crosses (tools/ecmarine.py)."""
    from . import ecmarine
    pts = [(s.lat, s.lon) for l in legs for s in l.steps]
    try:
        return ecmarine.route_warnings(pts, legs[0].steps[0].t if legs and legs[0].steps else None)
    except Exception as ex:
        return [], [], [f"Environment Canada marine forecasts could not be read ({str(ex)[:60]}): check them before leaving."]


NWS_ZONE_API = "https://api.weather.gov/zones/marine/{z}"
NWS_ZONE_FILE = "nws_zones.json"     # in .cache/, in git: the outlines of NWS_ZONES, fetched again yearly
ZONE_SIMPLIFY_M = 100                # outline points kept at least this far apart (the coast's detail is not needed)


def _thin(ring: list, min_m: float) -> list:
    """The ring with points closer than min_m to the last kept one dropped (its first and last kept)."""
    out = [ring[0]]
    for p in ring[1:-1]:
        if distance_m(out[-1][1], out[-1][0], p[1], p[0]) >= min_m:
            out.append(p)
    return out + [ring[-1]]


def nws_zone_outlines() -> dict[str, list]:
    """{zone: [ring, ...]} (rings of [lon, lat], outer rings and holes alike) of the US marine zones of
    the Salish Sea, from the NWS API, thinned to ZONE_SIMPLIFY_M and kept in .cache/nws_zones.json for
    a year; the copy kept is used when the server does not answer."""
    path = common.CACHE_DIR / NWS_ZONE_FILE
    if path.exists() and common.is_fresh(path, 365):
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        out = {}
        for z in NWS_ZONES:
            g = common.http_json(NWS_ZONE_API.format(z=z))["geometry"]
            polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
            out[z] = [[[round(x, 5), round(y, 5)] for x, y in _thin(r, ZONE_SIMPLIFY_M)] for p in polys for r in p]
    except Exception:
        if not path.exists():
            raise
        common.stale_used("the NWS marine zone outlines", common.fetched_at(path), "api.weather.gov")
        return json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(out, separators=(",", ":")), encoding="utf-8")
    common.record_fetch(path, 365)
    return out


_zone_hits_kept: dict[tuple, dict[str, tuple[int, int]]] = {}
_zone_lock = threading.Lock()


def zone_hits(points: list[tuple[float, float]]) -> dict[str, tuple[int, int]]:
    """{zone: (first, last)}: the numbers of the first and last of the points (lat, lon) in each US marine
    zone they reach, in the order they reach them. Worked out once a run for the same points: every
    departure weighed sails the same track, and two stages may ask at once."""
    import numpy as np
    if not points:
        return {}
    key = tuple(points)
    with _zone_lock:
        if key not in _zone_hits_kept:
            lat, lon = np.array([p[0] for p in points]), np.array([p[1] for p in points])
            hits = {}
            for z, rings in nws_zone_outlines().items():
                ins = np.flatnonzero(common.points_in_rings(lat, lon, rings))
                if len(ins):
                    hits[z] = (int(ins[0]), int(ins[-1]))
            _zone_hits_kept[key] = dict(sorted(hits.items(), key=lambda kv: kv[1][0]))
        return _zone_hits_kept[key]


def zones_crossed(points: list[tuple[float, float]]) -> list[str]:
    """The US marine zones the track (lat, lon) points lie in, in the order the track reaches them."""
    return list(zone_hits(points))


def zone_spans(legs: list[Leg]) -> dict[str, tuple[datetime, datetime]]:
    """{zone: (first, last)}: when the boat is in each US marine zone the track crosses (step times, UTC),
    in the order the track reaches them."""
    steps = [s for l in legs for s in l.steps]
    return {z: (steps[i].t, steps[j].t + timedelta(hours=steps[j].dt_h))
            for z, (i, j) in zone_hits([(s.lat, s.lon) for s in steps]).items()}


NWS_ALERTS_API = "https://api.weather.gov/alerts/active"


_NWS_ALERTS: list[dict] | None = None   # this run's active NWS alerts of the Salish Sea zones (nws_alerts)


def nws_alerts() -> list[dict]:
    """The NWS advisories and warnings in force in the US marine zones of the Salish Sea (NWS_ZONES), one
    request a run (alerts/active, kept 30 min like every forecast): [{"event", "start", "end", "what",
    "zones"}], start or end None when not given (no end: until further notice). Raises when not read."""
    global _NWS_ALERTS
    if _NWS_ALERTS is not None:
        return _NWS_ALERTS
    j = common.forecast_json(NWS_ALERTS_API, {"zone": ",".join(NWS_ZONES)})

    def when(s):
        try:
            return datetime.fromisoformat(s) if s else None
        except ValueError:
            return None
    out = []
    for f in j.get("features") or []:
        p = f.get("properties") or {}
        if p.get("status", "Actual") != "Actual" or p.get("messageType") == "Cancel":
            continue
        m = re.search(r"\*\s*WHAT\.\.\.(.*?)(?=\*\s*[A-Z][A-Z ]*\.\.\.|$)", p.get("description") or "", re.S)
        event = p.get("event") or "Marine warning"
        out.append({"event": event,
                    "start": when(p.get("onset") or p.get("effective")), "end": when(p.get("ends")),
                    "what": _own_words(event, " ".join((m[1] if m else p.get("headline") or "").split())).rstrip("."),
                    "zones": [z.rstrip("/").rsplit("/", 1)[-1] for z in p.get("affectedZones") or []]})
    _NWS_ALERTS = out
    return out


def _alerts_met(spans: dict, alerts: list[dict]) -> list[tuple[dict, list[str]]]:
    """The alerts in force in a zone while the boat is in it (spans: zone_spans), each with those zones."""
    out = []
    for al in alerts:
        hit = [z for z in spans if z in al["zones"] and (al["end"] is None or al["end"] > spans[z][0])
               and (al["start"] is None or al["start"] < spans[z][1])]
        if hit:
            out.append((al, hit))
    return out


def _own_words(event: str, what: str) -> str:
    """What an alert says of its own event, where the NWS gives one text for two ("For the Small Craft Advisory,
    southeast winds 15 to 25 kt. For the Gale Warning, southeast winds 20 to 30 kt ..."); else all of it."""
    own = re.search(rf"\bFor the {re.escape(event)}, (.+?)(?=\s*\bFor the [A-Z]|$)", what)
    return own[1][0].upper() + own[1][1:] if own else what


def _gales_around(legs: list[Leg], spans: dict, alerts: list[dict]) -> list[tuple[dict, list[str], str]]:
    """The gale and storm warnings in force in a zone the track crosses at some time from the start of the
    departure day to the arrival, but not while the boat is there: (alert, zones, "before" or "after" she is)."""
    t0 = legs[0].steps[0].t.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for al in alerts:
        if (not GALE_EVENTS.search(al["event"]) or "watch" in al["event"].lower()
                or (al["end"] and al["end"] <= t0) or (al["start"] and al["start"] >= legs[-1].end)):
            continue
        zs = [z for z in spans if z in al["zones"]]
        before = [z for z in zs if al["end"] and al["end"] <= spans[z][0]]
        after = [z for z in zs if al["start"] and al["start"] >= spans[z][1]]
        out += [(al, x, when) for x, when in ((before, "before"), (after, "after")) if x]
    return out


GALE_EVENTS = re.compile(r"\b(gale|storm|hurricane force wind)\b", re.I)   # an official warning of gale force or more


def official_gales(ls: list[Leg]) -> list[str]:
    """The official warnings of gale force or more on this timing of the route, a departure factor like a
    gale in the model wind (the user, 2026-12-25): an NWS Gale, Storm or Hurricane Force Wind Warning in
    force in a US zone while the boat is in it; an Environment Canada gale or storm warning for an area
    crossed, when the passage is within its forecast. ["Gale Warning, Admiralty Inlet", ...]; [] when
    none or the sources can't be read (their warning or note comes from nws_advisories, ec_marine)."""
    out = []
    try:
        for al, zs in _alerts_met(zone_spans(ls), nws_alerts()):
            if GALE_EVENTS.search(al["event"]) and "watch" not in al["event"].lower():
                out.append(f"{al['event']}, {', '.join(NWS_ZONES.get(z, z) for z in zs)}")
    except Exception:
        pass
    try:
        from . import ecmarine
        pts = [(s.lat, s.lon) for l in ls for s in l.steps]
        day = ls[0].steps[0].t.astimezone(LOCAL_TZ).date()
        for site, name in ecmarine.areas_on(pts):
            f = ecmarine.area_forecast(site)
            end = ecmarine.forecast_end(f["issued"])
            if end is None or day <= end:
                out += [f"{w}, {name}" for w in f["warnings"] if GALE_EVENTS.search(w)]
    except Exception:
        pass
    return out


def nws_advisories(legs: list[Leg]) -> tuple[list[str], list[str]]:
    """(warnings, notes): the NWS advisories and warnings in force (Small Craft Advisory, Gale Warning ...)
    in each US marine zone the track crosses, for the time the boat is in that zone, as issued: the event,
    the zones, its period and its "WHAT" line; one warning for the zones that share them (nws_alerts); a
    note when they can't be read. A gale or storm warning of a zone crossed too when it is in force at another
    time from the start of the departure day to the arrival (_gales_around; the user, 2026-12-27)."""
    try:
        spans = zone_spans(legs)
    except Exception as ex:
        return [], [f"NWS marine zones not found ({str(ex)[:60]}): check the NWS marine warnings before leaving."]
    if not spans:
        return [], []
    try:
        met = _alerts_met(spans, nws_alerts())
        around = _gales_around(legs, spans, nws_alerts())
    except Exception as ex:
        return [], [f"NWS marine warnings could not be read ({str(ex)[:60]}): check the zone forecasts under "
                    "Marine Weather before leaving."]
    groups: dict[tuple, list[str]] = {}
    for al, hit, when in [(*m, "") for m in met] + around:
        g = groups.setdefault((al["event"], al["start"], al["end"], al["what"], when), [])
        g += [z for z in hit if z not in g]
    out = []
    loc = lambda x: x.astimezone(LOCAL_TZ).strftime("%a %H:%M")
    for (event, start, end, what, when), zs in sorted(groups.items(), key=lambda kv: min(spans[z][0] for z in kv[1])):
        names = ", ".join(f"{NWS_ZONES.get(z, z)} ({z})" for z in sorted(zs, key=lambda z: spans[z][0]))
        period = (f"{loc(start)} to {loc(end)}" if start and end else f"until {loc(end)}" if end
                  else f"from {loc(start)}, until further notice" if start else "in effect")
        there = min(spans[z][0] for z in zs) if when == "before" else max(spans[z][1] for z in zs)
        more = {"": "", "before": f" It ends before you get there (about {loc(there)}). Before leaving, check that it "
                                  "has not been extended; the seas may still be rough.",
                "after": f" It begins after you have passed there (about {loc(there)}). Before leaving, check that it "
                         "has not been brought forward."}[when]
        out.append((f"NWS {event}, {names}, {period}: {what}." if what else f"NWS {event}, {names}, {period}.") + more)
    return out, []


def marine_weather(zones: list[str], legs: list | None = None) -> list[dict]:
    """The NWS marine forecast of each zone on the route, in order: [{"zone", "name", "url"}], for the
    "Marine Weather" section under the warnings: the zones the track crosses (zones_crossed), then any
    other named with --zone. When the outlines cannot be had, only the zones named."""
    found = []
    if legs:
        try:
            found = zones_crossed([(s.lat, s.lon) for l in legs for s in l.steps])
        except Exception as ex:
            print(f"NWS marine zones not found ({str(ex)[:60]}): only those named with --zone listed", file=sys.stderr)
    return [{"zone": z, "name": NWS_ZONES.get(z, ""), "url": NWS_ZONE_URL.format(z=z.lower())}
            for z in dict.fromkeys(found + [z.strip().upper() for z in zones])]


def day_str(t: datetime) -> str:
    """Local time for the plan's header: "Thu 17 Dec, 08:00 PST"."""
    return t.astimezone(LOCAL_TZ).strftime("%a %d %b, %H:%M %Z")


def dark_note(end, arrive) -> str:
    """"sunrise at 07:52 PST" for an arrival before sunrise, "sunset at 16:23 PST" for one after
    sunset, both on the arrival day at the destination; "" for an arrival in daylight. Shown next to
    the ETA instead of a warning."""
    sun = sun_times(end.lat, end.lon, arrive.astimezone(LOCAL_TZ).date())
    rise, sset = sun.sunrise, sun.sunset
    if arrive < rise:
        return f"sunrise at {rise.astimezone(LOCAL_TZ):%H:%M %Z}"
    if arrive > sset:
        return f"sunset at {sset.astimezone(LOCAL_TZ):%H:%M %Z}"
    return ""


def dark_tag(end, arrive) -> str:
    """" (sunrise at 07:52 PST)" after the ETA when the boat arrives in the dark, else ""."""
    n = dark_note(end, arrive)
    return f" ({n})" if n else ""


BY_HAND_SPARE_FT = 13.0   # no tide here: a clearance charted this far above the air draft needs no warning. The worst
                          # water: the highest tide at Seattle, 3.8 ft above MHHW (4), + 3 ft for the largest measured
                          # water above the predicted one (tides.RESIDUAL_FT) = 7 ft above MHHW, rounded up to 10 (covers
                          # MHHW above MHW, the charts' reference, about 1 ft), + 3 ft for swell and chart error
                          # (tides.SWELL_CHART_FT)


def warnings(cfg: Settings, wps, legs, depart, extra: list[str] | None = None, bridges: list[dict] | None = None) -> list[str]:
    """Things the skipper must see before the table: given ones (advisories, crosschecks) first,
    then the ones found here (departure before sunrise, strong wind and gusts, depth failures, air
    draft, no progress). An arrival in the dark is shown next to the ETA, not here."""
    out = list(extra or [])
    rise = sun_times(wps[0].lat, wps[0].lon, depart.astimezone(LOCAL_TZ).date()).sunrise
    if not cfg.night_ok and depart < rise:
        light = sun_times(wps[0].lat, wps[0].lon, depart.astimezone(LOCAL_TZ).date()).first_light
        out.append(f"Departure is before sunrise ({local_str(rise)})" + (", in twilight." if depart >= light else "."))
    leg_of = {id(s): l for l in legs for s in l.steps}
    where = lambda s: f"{leg_of[id(s)].a.name or 'start'} → {leg_of[id(s)].b.name or 'end'}"
    steps = [s for l in legs for s in l.steps]
    strong = [s for s in steps if s.tws > STRONG_WIND_KN]
    if strong:
        top = max(strong, key=lambda s: s.tws)
        b = cfg.boat
        held = (f"Boat speed there is held at the polar's {STRONG_WIND_KN:.0f} kn values" if b.has_polar else
                f"The plan counts on the same {b.avg_speed_under_sail_no_polar:g} kn there as in less wind")
        out.append(f"Wind above {STRONG_WIND_KN:.0f} kn for {sum(s.dist_nm for s in strong):.1f} nm from {_span(strong, ' to ')}, "
                   f"up to {top.tws:.0f} kn ({crosscheck.model_label([top])}) at {clock(top.t)} on {where(top)}. "
                   f"{held}{'' if b.power else '; reef'}.")
    gusty = [s for s in steps if s.gust is not None and s.gust >= GUST_WARN_KN]
    if gusty:
        top = max(gusty, key=lambda s: s.gust)
        out.append(f"Gusts of {GUST_WARN_KN:.0f} kn or more from {_span(gusty, ' to ')}, up to {top.gust:.0f} kn "
                   f"({crosscheck.model_label([top])}) at {clock(top.t)} on {where(top)}.")
    min_ft = cfg.boat.min_depth_ft
    shallow = [p for p in pass_records() if "least_depth_ft" in p and "areas" in p]
    in_pass = {}   # failed legs through a shallow pass: one warning for the pass, its tide in the shallow pass warning
    for l in legs:
        if l.depth and l.depth.get("status") in ("FAIL", "UNDECIDED"):
            p = next((p for p in shallow if any(_near_area(s.lat, s.lon, p["areas"], PASS_NEAR_M) for s in l.steps)
                      or (_on_line(l.a.lat, l.a.lon, p) and _on_line(l.b.lat, l.b.lon, p))), None)
            if p:
                in_pass.setdefault(p["name"], (p, []))[1].append(l)
    for name, (p, ls) in in_pass.items():
        out.append(f"{name}: {len(ls)} leg{'s' if len(ls) > 1 else ''} ({ls[0].a.name or 'start'} to {ls[-1].b.name or 'end'}) "
                   f"shallower than the {min_ft:.0f} ft kept elsewhere: the channel's charted depth is {p['least_depth_ft']:g} ft "
                   f"at {p['datum']}. Keep to the marked channel on the chart.")
    failed_in_pass = {id(l) for _, ls in in_pass.values() for l in ls}
    failed_in_pass |= {id(l) for _, ls in line_legs(cfg.boat, legs).values() for l in ls}   # checked on the line's depth
    for l in legs:
        name = f"{l.a.name or 'start'} → {l.b.name or 'end'}"
        if l.depth and l.depth.get("status") in ("FAIL", "UNDECIDED") and id(l) not in failed_in_pass:
            why = l.depth.get("summary") or "; ".join(l.depth.get("reasons", [])[:2])
            out.append(f"{name}: not shown to keep {l.depth.get('need_ft') or min_ft:.0f} ft ({why}). Add waypoints or check the leg on the chart.")
        if any(s.sog <= MIN_SOG + 1e-9 for s in l.steps):
            out.append(f"{name}: current stronger than boat speed on part of the leg.")
    out += keel_warnings(cfg.boat, legs)
    out += survey_warnings(cfg.boat, legs)
    for c in shallow_pass_check(cfg.boat, legs):           # a line the skipper accepted though its check found something
        e = c.get("exception")
        if not e:
            continue
        finds = []
        for f in e.get("findings", [])[:3]:
            what = f["what"].split(": ", 1)[-1] if f["what"].split(":", 1)[0] in ("FAIL", "UNDECIDED") else f["what"]
            what = what.split(" MLLW at ")[0] + (" MLLW" if " MLLW at " in what else "")   # the link gives the place
            finds.append(f"{what} ([leg {f['leg']}]({position_link(f['at'][0], f['at'][1], c['name'] + ' leg ' + str(f['leg']))}))"
                         if f.get("at") else what)
        out.append(f"{c['name']}: its line was drawn by the skipper and accepted though the chart check found "
                   + "; ".join(finds) + ". Keep to the chart there.")
    for r in bridges or []:
        what = f"{bridge_name(r)} ({r['leg']}, {local_str(r['time'])})"
        if r["status"] == "TOO LOW" and r.get("remark"):
            out.append(f"{what}: {r['clearance_ft']:.1f} ft closed at passage time, under the {r['air_ft']:.0f} ft air draft: "
                       f"the span must be open; see Bridge Height for its opening rules.")
        elif r["status"] == "TOO LOW":
            out.append(f"{what}: clearance {r['clearance_ft']:.1f} ft at passage time, {-r['gap_ft']:.1f} ft less than "
                       f"the {r['air_ft']:.0f} ft air draft. Do not pass; see Bridge Height.")
        elif r["status"] == "NO PASSAGE":
            out.append(f"{what}: no way under it ({r['why']}). Do not pass; see Bridge Height.")
        elif r["status"] == "NOT CHARTED" and r.get("remark"):
            pass                                    # an opening span: it opens; its rules are under the Bridge Height table
        elif r["status"] == "NOT CHARTED" and (r.get("category") or "") in ("fixed bridge", "footbridge"):
            out.append(f"{what}: a {r['category']} with no clearance charted (a road or path over a creek or lagoon, a "
                       "gangway): taken as not passable. Do not pass; see Bridge Height.")
        elif r["status"] == "NOT CHARTED":
            out.append(f"{what}: no clearance charted (opening span?): check the Coast Pilot before passing.")
        elif r["status"] == "BY HAND" and (r.get("charted_ft") is None or r["charted_ft"] - BY_HAND_SPARE_FT < r["air_ft"]):
            out.append(f"{what}: charted {r['charted_ft']:.0f} ft; no MLLW tide or datum here: compute the clearance by hand "
                       "(Canadian waters: HHWLT and the CHS tide).")
    return out


KEEL_MIN_FT = 4.0      # less water than this under the keel anywhere on the route: a warning (the user, 2026-12-23)


def survey_warnings(boat: boat_mod.Boat, legs) -> list[str]:
    """Where the route crosses shallow water the US chart grades poorly surveyed (the user, 2026-12-26; zone of
    confidence C, D or not assessed: depth.poor_surveys): where the charted depth less that grade's error leaves
    less than the minimum depth does with the 4 ft of a good survey. A milder one where the chart gives no grade
    (the user, 2026-12-27). One warning per stretch of legs in a row, the graded and the ungraded apart."""
    keep = boat.min_depth_ft - depth_mod.CHART_ERROR_FT
    hits, bare = [], []                              # graded, without a grade: (leg number, depth charted ft, area, point)
    pts, of = [], []
    for i, l in enumerate(legs):
        if l.depth:                                  # not with --no-depth
            p = common.points_along(l.a.lat, l.a.lon, l.b.lat, l.b.lon, 75) + [(s.lat, s.lon) for s in l.steps]
            pts += p
            of += [i] * len(p)
    try:
        from . import pathfinder
        poor = [(i, p, a) for i, p, a in zip(of, pts, depth_mod.poor_surveys(pts)) if a]
        depths = pathfinder.charted_depths_ft([p for _, p, _ in poor])
    except Exception:                                # the list not there and the chart server down
        common.data_missing("the survey grades of the US charts", depth_mod.ENC)
        return []
    for (i, p, a), d in zip(poor, depths):
        if d is not None and d - depth_mod.survey_error_ft(a["grade"], d) < keep:
            (hits if a["grade"] else bare).append((i, d, a, p))
    out, run, end = [], [], (len(legs) + 9, 0, None, None)
    for h in hits + [end]:
        if run and h[0] > run[-1][0] + 1:
            first, last = legs[run[0][0]], legs[run[-1][0]]
            worst = max(run, key=lambda x: (x[2]["grade"], -x[1]))
            years = sorted(y for x in run for y in (x[2]["from"], x[2]["to"]) if y)
            when = "" if not years else years[0] + (f"–{years[-1]}" if years[-1] != years[0] else "")
            err = depth_mod.survey_error_ft(4, max(worst[1], 0))
            how = (f"depths may be off by {err:.0f} ft and shoals 0.3 nm out of place" if worst[2]["grade"] == 4 else
                   f"depths may be off by more than {err:.0f} ft and shoals over 0.3 nm out of place" if worst[2]["grade"] == 5 else "depths and positions never rated")
            out.append(f"Poorly surveyed shallow water, {first.a.name or 'start'} → {last.b.name or 'end'}: "
                       f"{f'surveyed {when}' if when else 'no survey date'}, {how} (grade {depth_mod.GRADES[worst[2]['grade']]}, "
                       f"[here]({position_link(*worst[3], 'Poorly surveyed')})).")
            run = []
        run.append(h)
    run = []
    for h in bare + [end]:
        if run and h[0] > run[-1][0] + 1:
            first, last = legs[run[0][0]], legs[run[-1][0]]
            least = min(run, key=lambda x: x[1])
            out.append(f"Survey quality not stated on the chart for shallow water, {first.a.name or 'start'} → {last.b.name or 'end'}: "
                       f"allow extra depth ([here]({position_link(*least[3], 'Survey quality not stated')})).")
            run = []
        run.append(h)
    return out


def keel_warnings(boat: boat_mod.Boat, legs) -> list[str]:
    """A warning for each leg (outside the passes, whose tide shallow_pass_warnings checks at passing) where
    the least depth known on it (the depth grid's minimum, else the depth the leg was checked to keep:
    the minimum depth, or the pass depth in a pass's channel) plus the lowest predicted tide while on it
    leaves less than KEEL_MIN_FT under the keel: where (the grid minimum's position, else the leg's middle)
    and why (a minus tide, a shallow spot on the grid). Tide and depth are added within one datum only: a
    Canadian tide (above LLWLT) counts in Canadian water, whose charts are above it too; a US one (above MLLW)
    everywhere, as MLLW is the higher, so it errs to the safe side on a Canadian chart."""
    from .ecmarine import canadian
    out = []
    for l in legs:
        if not l.depth or l.depth.get("status") != "PASS" or l.narrow or not l.steps:
            continue                               # failed legs have their own warning; a pass its own check
        if depth_mod.in_pass_channel(l.a.lat, l.a.lon, l.b.lat, l.b.lon):
            continue
        least = l.depth.get("grid_min_ft")
        base = least if least is not None else boat.min_depth_ft
        if base - boat.draft_ft - KEEL_MIN_FT > 15:   # no tide reaches that low: no tide asked
            continue
        lows = []
        for st in (l.steps[0], l.steps[len(l.steps) // 2], l.steps[-1]):
            t = tide_mod.depth_tide(st.lat, st.lon, st.t)
            if t is not None and (t.datum == "MLLW" or canadian(st.lat, st.lon)):
                lows.append((t.height_ft, st))
        if not lows:
            continue
        h, st = min(lows, key=lambda x: x[0])
        keel = base + h - boat.draft_ft
        if keel >= KEEL_MIN_FT:
            continue
        at = l.depth.get("grid_min_at") or (st.lat, st.lon)
        why = []
        if h < 0:
            why.append(f"{'an extreme ' if h <= -2 else 'a '}minus tide ({h:+.1f} ft at {clock(st.t)})")
        if least is not None and least < boat.min_depth_ft + 2:
            why.append(f"a shallow spot of {least:.1f} ft at {'chart datum' if canadian(st.lat, st.lon) else 'MLLW'} on the depth grid")
        out.append(f"{l.a.name or 'start'} → {l.b.name or 'end'}: only {keel:.1f} ft under the keel "
                   f"([here]({position_link(at[0], at[1], 'Least water under the keel')})), "
                   f"{base + h:.1f} ft of water for the {boat.draft_ft:g} ft draft"
                   + (f": {' and '.join(why)}." if why else "."))
    return out


# how far off the track by water an anchorage is offered, by its rating (the user's rule, 2026-12-19):
# a better shelter is worth a longer way off the route; unknown (no wind forecast) as good
SHELTER_MAX_NM = {"great": 4.0, "good": 3.0, "acceptable": 2.0, "not advised": 2.0, "unknown": 3.0}


def shelter(boat: boat_mod.Boat, legs, radius_nm: float = SHELTER_NM, hours: int = SHELTER_HOURS) -> dict:
    """Anchorages within radius_nm of the track, rated for the forecast wind over `hours` from
    arrival (tools.anchorages). Listed: great, good, acceptable, not advised (in red: possible, but the
    wind makes it a poor choice; the user's rule, 2026-12-20) or unknown (no wind forecast), each within
    its SHELTER_MAX_NM by water (and radius_nm). Not offered: unusable (too shallow or dries: not
    possible at all), and those farther than their rating's limit, listed so the reader knows why a
    nearby bay is missing."""
    from . import anchorages as anch_mod
    pts = [(s.lat, s.lon, s.t) for l in legs for s in l.steps] + [(legs[-1].b.lat, legs[-1].b.lon, legs[-1].end)]
    found = anch_mod.along_route(boat, pts, radius_nm, hours, include_shallow=True)
    for x in found:                            # too far for its rating: not worth the way there
        lim = min(SHELTER_MAX_NM.get(x["rating"], radius_nm), radius_nm)
        if x["rating"] in SHELTER_MAX_NM and x["off_nm"] > lim:
            x["far"] = True
            art = "an" if x["rating"][0] in "aeiou" else "a"
            x["reason"] = f"{x['off_nm']} nm away, over {lim:g} nm for {art} {x['rating']} shelter; {x['reason']}"
    ok = [x for x in found if x["rating"] in ("great", "good", "acceptable", "not advised", "unknown") and not x.get("far")]
    for i, x in enumerate(ok):
        x["n"] = i + 1
        x["minus_tide"] = overnight_minus_tide(x)
    return {"radius_nm": radius_nm, "hours": hours, "margin_ft": boat.anchor_depth_ft,
            "offered": ok, "not_offered": [x for x in found if x not in ok]}


def night_stop(boat: boat_mod.Boat, legs, hours: int = SHELTER_HOURS) -> list[dict]:
    """The anchorages at the destination itself, rated for the night from the ETA, best first, each with
    its overnight minus tide: the night's stop of one day of a multi-day trip (--day; tools/multiday.py).
    The anchorage list leaves them out, as the destination is no place to turn off to."""
    from . import anchorages as anch_mod
    out = anch_mod.at_destination(boat, legs[-1].b.lat, legs[-1].b.lon, legs[-1].end, hours)
    for x in out:
        x["minus_tide"] = overnight_minus_tide(x)
    return out


MINUS_TIDE_FT = -1.0          # a minus tide worth a note, and red in the tables: more than 1.0 ft below the chart
                              # datum (MLLW; LLWLT in Canada) (the user's rule, 2026-12-20)
MINUS_TIDE_UNTIL_H = 10       # an anchorage's minus tide: from arrival to 10:00 local the next morning


def overnight_minus_tide(x: dict) -> dict | None:
    """The lowest predicted tide at an anchorage from the boat's arrival there to 10:00 local the
    next morning (a night at anchor; the user's rule, 2026-12-20), at the tide station nearest by
    water: {"ft", "time", "station"} when below 0 ft (MLLW; chart datum in Canada), None when it stays
    above, {"unknown": True} when the tide could not be had."""
    low = overnight_low_tide(x)
    if low is None:
        return {"unknown": True}
    return low if low["ft"] < 0 else None


def overnight_low_tide(x: dict, until: datetime | None = None) -> dict | None:
    """The lowest predicted tide at an anchorage from the boat's arrival there (x["arrive"]) to until
    (default 10:00 local the next morning), at the tide station nearest by water: {"ft", "time",
    "station"}. None when that station's low waters could not be had, or its tide at either end: the lowest
    of what is left, or of another station, would pass for the night's lowest. The multi-day trip page
    gives it to the next departure."""
    try:
        arrive = datetime.fromisoformat(x["arrive"])
    except (KeyError, TypeError, ValueError):
        return None
    loc = arrive.astimezone(LOCAL_TZ)
    end = until or (loc + timedelta(days=1)).replace(hour=MINUS_TIDE_UNTIL_H, minute=0, second=0, microsecond=0)
    try:
        found = tide_mod.low_waters([(x["lat"], x["lon"])], arrive, end, straight=True)
        if not found:
            return None
        st = found[0]
        cands, station = list(st["lows"]), st["station"]
        for t in (arrive, end):                  # the tide may still be falling at either end
            tt = tide_mod.depth_tide(x["lat"], x["lon"], t)
            if tt is None or not tt.station.startswith(f"{st['agency']} {station} ("):
                return None
            cands.append((t, tt.height_ft))
    except Exception:                            # no prediction: the column stays empty
        return None
    t, h = min(cands, key=lambda c: c[1])
    return {"ft": round(h, 1), "time": t.isoformat(), "station": station}


def not_advised_text(x: dict) -> str:
    """Why an anchorage is not advised, in plain words, for the Notes cell (the user's rule, 2026-12-20):
    from its worst hour's reason (anchorages.rate_hour), with that hour. "" when it is not not advised."""
    if x.get("rating") != "not advised":
        return ""
    m = re.match(r"(\d+) kn ([A-Z]+)(?: g(\d+))?: (.*)", x.get("reason") or "")
    if not m:
        return f"Not advised: {x.get('reason')}."
    kn, d, gust, why = m.groups()
    wind = f"{kn} kn from {d}" + (f", gusts {gust}" if gust else "")
    when = ""
    if x.get("worst_time"):
        when = f" (worst {datetime.fromisoformat(x['worst_time']).astimezone(LOCAL_TZ):%a %H:%M})"
    parts = why.split("; ")
    main, rest = parts[0], parts[1:]
    if (f := re.match(r"([\d.]+) nm fetch", main)):
        out = (f"Not advised: {wind}{when} blows over {f.group(1)} nm of open water into the anchorage: "
               "a chop that makes the boat pitch and can drag the anchor.")
    elif "says exposed to" in main:
        out = f"Not advised: open to the {d}, as the pilot says, and {wind} is forecast{when}: waves run straight in."
    elif "only fair protection" in main:
        out = f"Not advised: the pilot gives only fair protection from the {d}, and {wind} is forecast{when}."
    elif "fair-weather" in main or "indifferent" in main:
        out = f"Not advised: a fair-weather anchorage only, and {wind} is forecast{when}."
    else:
        out = f"Not advised: {wind}{when}: {main}."
    if any("buoy does not help" in r for r in rest):
        out += " A park buoy doesn't help: the seas, not the holding, are the danger."
    return out


def shelter_cells(x: dict) -> dict:
    """Text for one anchorage row: shared by the report and the map page."""
    dep = x.get("depth_ft")
    why_not = not_advised_text(x)                # why it is not advised first, where it is: a sentence of its own
    notes = [f"{dep[0]}–{dep[1]} ft" if dep and dep[0] != dep[1] else (f"{dep[0]} ft" if dep else "")]
    notes += [x.get("buoys") or "", x.get("bottom") or "", KIND.get(x["kind"], "")] + x.get("tide_notes", []) + [(x.get("cautions") or "").rstrip(".")]
    if x.get("source"):                          # the pilot paragraph; a park's buoys name their owner already
        from .anchorages import source_label
        label = source_label(x["source"], x.get("page"))
        notes.append("" if label and label in (x.get("buoys") or "") else label)
    return {"name": x["name"], "link": x["link"],
            "rating": x["rating"], "wind": x.get("wind", "no forecast"), "why": x["reason"],
            "minus": ("unknown" if (x.get("minus_tide") or {}).get("unknown") else f"{mt['ft']:.1f} ft, {datetime.fromisoformat(mt['time']).astimezone(LOCAL_TZ):%a %H:%M}"
                      if (mt := x.get("minus_tide")) else "–"),
            "notes": _after_sentence(why_not, "; ".join(n for n in notes if n))}


def _after_sentence(first: str, rest: str) -> str:
    """first (a sentence, or ""), then rest, its first letter a capital when it follows the sentence."""
    if not first or not rest:
        return first or rest
    return f"{first} {rest[0].upper()}{rest[1:]}"


def marinas_on_route(boat: boat_mod.Boat, given, legs, along_nm: float = MARINA_NM) -> dict:
    """The departure and destination marinas and those along the way (tools.marinas), for the
    plan's Marinas section. given: the start and end as given (before the path finder moved them
    out of a marina)."""
    from . import marinas as mar_mod
    track = [(s.lat, s.lon, s.t) for l in legs for s in l.steps] + [(legs[-1].b.lat, legs[-1].b.lon, legs[-1].end)]
    return mar_mod.along_route((given[0].lat, given[0].lon), (given[-1].lat, given[-1].lon), track,
                               boat.draft_ft, boat.anchorage_margin_ft, boat.fuel_type or None, along_nm=along_nm)


def marina_cells(x: dict) -> dict:
    """Text for one marina row: shared by the report and the map page. Fuel: the fuels it sells
    ("diesel, gasoline"), "none" where its site says it sells none, else "not known"."""
    if x["role"] == "along":
        where = f"{x['off_nm']:.1f} nm off, abeam {clock(datetime.fromisoformat(x['abeam']), zone=True)}"
    else:
        where = x["role"].capitalize()
    fuel = ", ".join(x["fuel"]) or ("none" if x.get("no_fuel") else "not known")
    datum = "MLLW" if x.get("datum") == "MLLW" else "chart datum"
    depth = ", ".join(t for t in (f"{x['depth_ft']:g} ft at {datum}" if x.get("depth_ft") is not None else "",
                                  f"max draft {x['max_draft_ft']:g} ft" if x.get("max_draft_ft") is not None else "") if t) \
        or "not known: call ahead"
    site = x.get("website") or ""
    return {"name": x["name"], "link": x["link"], "where": where, "vhf": x.get("vhf") or "", "phone": x.get("phone") or "",
            "fuel": fuel, "pumpout": "yes" if x.get("pumpout") else "", "depth": depth, "website": site,
            "site_label": re.sub(r"^https?://(www\.)?", "", site).rstrip("/") if site else ""}


def marina_list(m: dict) -> list[dict]:
    return [x for x in [m.get("departure")] + m.get("along", []) + [m.get("destination")] if x]


def marina_note(m: dict | None) -> str | None:
    """A note when the marina details are more than a year old."""
    from . import marinas as mar_mod
    built = (m or {}).get("built")
    if built and (date.today() - date.fromisoformat(built)).days > mar_mod.RECHECK_DAYS:
        return f"Marina details last gathered on {built}, more than a year ago: they may have changed."
    return None


def forecast_reach_note(legs, all_parts: bool = False):
    """A note when part of the passage lies beyond the short-range forecasts: tidal currents from the
    tide-only station predictions instead of SSCOFS (about 3 days ahead), wind from GFS (25 km) instead
    of HRRR (3 km, about 2 days ahead). None when SSCOFS and HRRR cover the whole passage."""
    from . import gates as gates_mod
    steps = [s for l in legs for s in l.steps]
    total = sum(s.dist_nm for s in steps)
    chosen = {f"{st['agency']} {st['name']}" for _, st, _ in gates_mod.narrow_stations()}   # by choice (plan_currents)
    stat = sum(s.dist_nm for s in steps if s.cur_source != "none" and not s.cur_source.startswith("SSCOFS")
               and s.cur_source not in chosen)
    gfs = sum(s.dist_nm for s in steps if "GFS" in s.wind_model.split("/") and "RRFS" not in s.wind_model)
    rrfs = sum(s.dist_nm for s in steps if "RRFS" in s.wind_model.split("/"))
    part = lambda nm: "the whole passage" if nm >= total - 0.05 else f"{nm:.1f} of {total:.1f} nm"
    out = []
    if stat >= 0.05:
        why = ("because NOAA's SSCOFS server did not answer. Plan again later for SSCOFS." if cur_mod.SSCOFS_FAILED else
               "because SSCOFS forecasts only about 3 days ahead. Replan within 3 days of departure for SSCOFS.")
        out.append(f"Tidal currents for {part(stat)}: NOAA/CHS station predictions (tide only: no wind or river "
                   f"outflow), {why}")
    nw = sum(s.dist_nm for s in steps if s.wind_model == NO_WIND)
    if nw >= 0.05:
        u = wind_mod.UNAVAILABLE or ""
        why = ("the plan was made without the wind forecasts" if wind_mod.OFF else
               "the passage lies beyond the wind forecasts (16 days)" if not u else
               "the wind forecast service " + ("could not be asked: this computer's allowance of requests "
               "was used up" if "allowance" in u and "used up" in u else "refused more requests" if "refuses" in u
               else "did not answer") + ", and no wind is kept from an earlier plan")
        again = "Plan again with them." if wind_mod.OFF else "Plan again once there is a forecast."
        out.append(f"No wind data for {part(nw)}, as {why}. {again}")
    if gfs >= 0.05 or rrfs >= 0.05:
        w = " and ".join(x for x in (f"RRFS (3 km) for {part(rrfs)}" if rrfs >= 0.05 else "",
                                    f"GFS (25 km grid, 3-hourly beyond 5 days) for {part(gfs)}" if gfs >= 0.05 else "") if x)
        out.append(f"Wind: {w}, because HRRR (3 km) forecasts only about 2 days ahead. Replan within 2 days of "
                   "departure for HRRR.")
    if all_parts:
        return out
    return " ".join(x for x in out if not x.startswith("No wind data")) or None


def no_wind_note(legs) -> str | None:
    """The note for the stretch with no wind data (forecast_reach_note's text for it), on its own line."""
    out = [x for x in (forecast_reach_note(legs, all_parts=True) or []) if x.startswith("No wind data")]
    return out[0] if out else None


def report(cfg: Settings, wps, legs, depart, warns: list[str] | None = None, extra_notes: list[str] | None = None,
           anchor: dict | None = None, marine: list[dict] | None = None, bridges: list[dict] | None = None,
           gates: list[dict] | None = None, win: dict | None = None, marinas: dict | None = None,
           show_legs: bool = False, assum: list[str] | None = None, ntm: dict | None = None, prompt: str | None = None) -> str:
    arrive = legs[-1].end
    dur = arrive - depart
    h, m = divmod(round(dur.total_seconds() / 60), 60)
    out = [cfg.boat.header()] + ([f"Prompt: “{prompt}”"] if prompt else []) + ["",
           f"**Depart: {day_str(depart)}**     **ETA: {day_str(arrive)}**{dark_tag(wps[-1], arrive)}, "
           f"{h} h {m:02d} min underway"]
    out.append("")
    rise = sun_times(wps[0].lat, wps[0].lon, depart.astimezone(LOCAL_TZ).date()).sunrise
    aday = arrive.astimezone(LOCAL_TZ).date()
    sun = sun_times(wps[-1].lat, wps[-1].lon, aday)
    arise, sset = sun.sunrise, sun.sunset
    if arrive < arise:                          # in before dawn: the sunset that mattered was the evening before
        sset = sun_times(wps[-1].lat, wps[-1].lon, aday - timedelta(days=1)).sunset
    if warns:
        out += ["**Warnings:**"] + [f"- ⚠ {w}" for w in warns] + [""]
    if marine:
        out += ["**Marine Weather:**"]
        out += [f"- [{m['zone']}{' ' + m['name'] if m['name'] else ''}]({m['url']})" for m in marine] + [""]
    # notes right under the NWS links, as on the map page: the ways through a shallow pass, the leg notes, the route's
    notes = [f"- {n}" for n in LEAD_NOTES]
    notes += [f"- {l.a.name or 'start'} → {l.b.name or 'end'}: {n}" for l in legs for n in l.notes]
    notes += [f"- {n}" for n in extra_notes or []]
    if notes:
        out += ["**Notes:**"] + notes + [""]
    if ntm and (ntm["lines"] or ntm["failed"]):   # only when there is a notice to show, or a source was down
        out += ["**Notices to Mariners:**"] + [f"- {x}" for x in ntm["lines"] + ntm["failed"]] + [""]
    out.append(f"Sunrise {local_str(rise)}, sunset {local_str(sset)}.")
    rows = [leg_summary(cfg.boat, l) for l in legs]
    table = ["", "**Leg Details:**", "", "| Leg | Time | Straight nm | Sailed nm | Heading | Wind | Wind model | TWA | Boat kn | VMG | Current along | Current source | SOG |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    def wp_link(w, i):
        n = w.name or f"WP{i + 1}"
        return f"[{n}]({position_link(w.lat, w.lon, n)})"
    for k, r in enumerate(rows):
        table.append(f"| {wp_link(wps[k], k)} → {wp_link(wps[k + 1], k + 1)} | {r['time']} | {r['straight_nm']:.1f} | {r['sailed_nm']:.1f} | {r['heading']} | {r['wind']} | {r['wind_model']} "
                   f"| {r['twa']} | {r['boat_kn']:.1f} | {r['vmg']:.1f} | {r['cur_along']:+.1f} | {r['cur_source']} | {r['sog']:.1f} |")
    if win is not None:
        out += [""] + window_lines(cfg.boat, win)
    if gates:
        from . import gates as gates_mod
        out += [""] + gates_mod.lines(gates)
    if anchor is not None:
        out += ["", "Anchorages along route:"]
        if anchor["offered"]:
            out += ["| # | Anchorage | Rating | Wind over the stay | Why | Minus tide | Notes |",
                    "|---|---|---|---|---|---|---|"]
            for x in anchor["offered"]:
                c = shelter_cells(x)
                out.append(f"| {x['n']} | [{c['name']}]({c['link']}) | {c['rating']} | {c['wind']} "
                           f"| {c['why']} | {c['minus']} | {c['notes']} |")
        else:
            out.append("- none suitable")
        if anchor["not_offered"]:
            out.append("Not offered: " + "; ".join(f"{x['name']} ({x['rating']}: {x['reason']})" for x in anchor["not_offered"]))
    if marinas is not None:
        out += [""] + marina_lines(marinas)
    if bridges:
        out += [""] + bridge_lines(bridges)
    if cfg.boat.power:                  # nothing sailed: no Sailed nm and VMG
        table = [_drop_cells(r, (3, 9)).replace("| TWA |", "| Wind angle |").replace("Straight nm", "Distance nm")
                 if r.startswith("|") else r for r in table]
    if show_legs:                                 # only when asked (--legs): too much detail for the usual plan
        out += table                              # the leg table comes last, as on the map page and PDF
    if assum:                                     # at the very end: what the times and checks take for granted
        out += ["", "**Assumptions:**"] + [f"- {x}" for x in assum]
    return "\n".join(out)


def _drop_cells(row: str, which: tuple[int, ...]) -> str:
    """A Markdown table row without the given cells (counted from 0)."""
    cells = row.strip("|").split("|")
    return "|" + "|".join(c for i, c in enumerate(cells) if i not in which) + "|"


def notices_on_route(legs, reading=None) -> dict:
    """The Notices to Mariners on the track at passing time (tools.notices): {"lines", "failed"}.
    reading: their download, started with the plan (notices.Reading). A source that can't be read gives
    a line in failed; the plan never stops for it."""
    from . import notices
    try:
        lines, failed = notices.along_route([(s.lat, s.lon, s.t) for l in legs for s in l.steps], reading=reading)
    except Exception as ex:
        lines, failed = [], [f"Notices to Mariners could not be read ({str(ex)[:80]}): check them before leaving."]
    return {"lines": lines, "failed": failed}


def marina_lines(m: dict) -> list[str]:
    out = ["**Marinas**"]
    rows = marina_list(m)
    if not rows:
        return out + ["- none"]
    out += ["| Marina | Where | VHF | Phone | Fuel | Pump-out | Web site |", "|---|---|---|---|---|---|---|"]
    for x in rows:
        c = marina_cells(x)
        site = f"[{c['site_label']}]({c['website']})" if c["website"] else ""
        out.append(f"| [{c['name']}]({c['link']}) | {c['where']} | {c['vhf']} | {c['phone']} | {c['fuel']} | {c['pumpout']} "
                   f"| {site} |")
    if m.get("skipped"):
        out.append("Too shallow for the boat: " + "; ".join(f"{x['name']} ({x['why']})" for x in m["skipped"]))
    return out


def track_json(cfg: Settings, legs: list[Leg], depart: datetime | None = None, warns: list[str] | None = None,
               extra_notes: list[str] | None = None, anchor: dict | None = None, retrieved: datetime | None = None) -> dict:
    """Everything the map needs: legs with steps, sailed track and notes, plus the leg summaries."""
    out = {"legs": [{"from": asdict(l.a), "to": asdict(l.b), "course": l.course, "dist_nm": l.dist_nm,
                     "start": l.start.isoformat(), "end": l.end.isoformat(),
                     "depth": l.depth, "notes": l.notes, "zigzag": l.zigzag,
                     "summary": leg_summary(cfg.boat, l),
                     "steps": [{**{k: v for k, v in asdict(s).items() if k != "t"}, "t": s.t.isoformat()}
                               for s in l.steps]}
                    for l in legs]}
    if depart is not None:
        out["depart"] = depart.isoformat()
        out["arrive"] = legs[-1].end.isoformat()
        out["night_ok"] = cfg.night_ok
        out["dark"] = dark_note(legs[-1].b, legs[-1].end)
    out["retrieved"] = (retrieved or now_utc()).isoformat()   # when the forecasts were fetched (the page may be built later)
    out["warnings"] = warns or []
    out["extra_notes"] = extra_notes or []
    out["lead_notes"] = list(LEAD_NOTES)         # first in the Notes, before the legs' (pass_options)
    b = cfg.boat
    out["boat"] = {"name": b.name, "type": b.boat_type, "file": b.file.name, "draft_ft": b.draft_ft, "air_draft_ft": b.air_draft_ft,
                   "min_depth_ft": b.min_depth_ft, "anchor_depth_ft": b.anchor_depth_ft, "summary": b.summary(),
                   "header": b.header()}
    if anchor is not None:
        out["anchorages"] = {**anchor, "offered": [{**x, "cells": shelter_cells(x)} for x in anchor["offered"]],
                              "at_end": [{**x, "cells": shelter_cells(x)} for x in anchor.get("at_end", [])]}
    return out


WINDY_KN, GUSTY_KN, GALE_KN = 20.0, 25.0, 34.0   # the polar's top; strong gusts; gale force (Beaufort 8)

# The factors that choose the recommended departure (the user's rules, 2026-12-20): safety first, the
# arrival time last. "must": a departure that meets it is not possible. "safety": weighed, the lowest sum
# wins. "time": only between departures of the same safety weight. (key, tier, weight, label)
DEPARTURE_FACTORS = [
    ("too shallow", "must", None, "A shallow pass too shallow"),
    ("bridge", "must", None, "Too little room under a bridge or cable"),
    ("gale", "safety", 4, "Gale-force wind or a gale warning"),
    ("slack", "safety", 3, "A critical pass more than 30 min from slack"),
    ("dark", "safety", 3, "Arrives after dark"),
    ("twilight", "safety", 1, "Arrives in twilight"),
    ("wind", "safety", 1, "Wind over 20 kn"),
    ("gusts", "safety", 2, "Gusts of 25 kn or more"),
    ("further", "time", None, "Further from slack"),
    ("later", "time", None, "Longer in the dark"),
    ("slower", "time", None, "Slower"),
]
FACTOR = {k: (tier, w, label) for k, tier, w, label in DEPARTURE_FACTORS}


def _bridges_low(boat: boat_mod.Boat, bridges: list[dict] | None, ls: list[Leg]) -> list[str]:
    """The bridges and cables of the route (bridge_table rows) with too little room when this departure
    passes them: those whose clearance moves with the tide, again at the tide then. Opening spans and
    those worked out by hand are left to the Bridge Height table."""
    if not bridges:
        return []
    air = boat.air_draft_ft
    steps = [s for l in ls for s in l.steps]
    out = []
    for b in bridges:
        if b.get("tide_ft") is None or b.get("clearance_ft") is None or b.get("remark"):
            continue
        st = min(steps, key=lambda x: distance_m(x.lat, x.lon, b["lat"], b["lon"]))
        tide = tide_mod.clearance_tide(b["lat"], b["lon"], st.t)
        if tide is None:
            continue
        clear = b["clearance_ft"] + b["tide_ft"] - tide.height_ft
        if clear <= air:
            out.append(f"{bridge_name(b)} at {clock(st.t)} ({clear - air:+.1f} ft)")
    return out


def critical_passes(ls: list[Leg]) -> list[dict]:
    """The critical passes of a timed departure (_narrow_gates): when it is there, the minutes from the nearer
    slack, that slack, and the station's current then (kn, None without a prediction)."""
    out = []
    for g in _narrow_gates(ls):
        near = min((x for x in (g["slack_before"], g["slack_after"]) if x),
                   key=lambda x: abs(datetime.fromisoformat(x) - datetime.fromisoformat(g["t"])), default=None)
        out.append({"name": g["name"], "t": g["t"], "miss": slack_miss_min(g), "slack": near,
                    "kn": (g.get("current") or {}).get("kn")})
    return out


def over_slack_kn(gates: list[dict]) -> float:
    """How far the current at the critical passes exceeds SLACK_KN, the worst of them; 0 when each is within it."""
    return max((max(0.0, (99.0 if g["kn"] is None else g["kn"]) - SLACK_KN) for g in gates), default=0.0)


def depart_row(boat: boat_mod.Boat, d: datetime, ls: list[Leg], depart: datetime, sset: datetime, bridges=None) -> dict:
    """One departure, timed (ls): what the window shows and what the recommendation weighs."""
    steps = [s for l in ls for s in l.steps]
    tws = [s.tws for s in steps if s.wind_model != NO_WIND]
    gst = [s.gust for s in steps if s.gust is not None]
    passes, low = shallow_pass_check(boat, ls), _bridges_low(boat, bridges, ls)   # the must factors first
    ruled_out = bool(low) or any(not c["ok"] for c in passes)
    gates = [] if ruled_out else critical_passes(ls)   # the gates' predictions only for a possible one
    end = ls[-1].b
    dusk = sun_times(end.lat, end.lon, sset.astimezone(LOCAL_TZ).date()).last_light
    return {"depart": d, "arrive": ls[-1].end, "minutes": (ls[-1].end - d).total_seconds() / 60,
            "after_sunset": max(0.0, (ls[-1].end - sset).total_seconds() / 60),
            "twilight_min": (dusk - sset).total_seconds() / 60,        # how long the light lasts after sunset
            "wind": f"{min(tws):.0f}–{max(tws):.0f} kn" if tws else "no wind data", "gust": max(gst) if gst else None,
            "tws_max": max(tws) if tws else None,
            "passes": passes, "planned": d == depart, "gates": gates,
            "slack_miss": max((g["miss"] for g in gates if g["miss"] is not None), default=0.0),
            "bridges_low": low, "gale_warn": [] if ruled_out else official_gales(ls),
            "stalled": any(s.sog <= MIN_SOG + 1e-6 for s in steps),
            "motor_nm": round(sum(s.dist_nm for s in steps if s.slow), 1)}


def _windy(r: dict) -> bool:
    return (r["tws_max"] or 0) > WINDY_KN or (r["gust"] or 0) >= GUSTY_KN


def departure_factors(r: dict, dark: bool, night_ok: bool = False) -> list[tuple[str, str]]:
    """The must and safety factors (DEPARTURE_FACTORS) a departure meets: [(key, detail)]."""
    out = []
    shut = [c["name"] for c in r["passes"] if not c["ok"]]
    if shut:
        out.append(("too shallow", " and ".join(shut) + " too shallow"))
    if r["bridges_low"]:
        out.append(("bridge", "; ".join(r["bridges_low"])))
    tws, gust = r["tws_max"] or 0, r["gust"] or 0
    gale = [f"{tws:.0f} kn"] if tws >= GALE_KN else []
    gale += r.get("gale_warn") or []              # an official gale warning counts the same (the user, 2026-12-25)
    if gale:
        out.append(("gale", "; ".join(gale)))
    elif tws > WINDY_KN:
        out.append(("wind", f"{tws:.0f} kn"))
    if gust >= GUSTY_KN and not gale:
        out.append(("gusts", f"{gust:.0f} kn"))
    if r["slack_miss"] > SLACK_WINDOW_MIN:
        g = max((g for g in r["gates"] if g["miss"] is not None), key=lambda g: g["miss"])
        out.append(("slack", f"{g['name']} {g['miss']:.0f} min from slack"))
    if not night_ok and r["after_sunset"] > 0:   # also in a dark window, where every one does (the user, 2026-12-25)
        out.append(("twilight" if r["after_sunset"] <= r["twilight_min"] else "dark",
                    f"{_dur(r['after_sunset'])} after sunset"))
    return out


def factors_text(fs: list[tuple[str, str]]) -> str:
    """The safety factors a departure meets, after its time: "meets gusts of 25 kn or more (30 kn) and arrives
    in twilight (12 min after sunset)"."""
    fs = [(k, f"{FACTOR[k][2].lower()} ({d})") for k, d in fs if FACTOR[k][0] == "safety"]
    met = "; ".join(x for k, x in fs if k not in ("dark", "twilight"))
    late = [x for k, x in fs if k in ("dark", "twilight")]
    return " and ".join(([f"meets {met}"] if met else []) + late)


def possible(r: dict) -> bool:
    """Whether no must factor rules the departure out."""
    return not r["bridges_low"] and all(c["ok"] for c in r["passes"])


def in_light(r: dict) -> bool:
    """A possible departure that arrives by the end of civil twilight."""
    return possible(r) and r["after_sunset"] <= r["twilight_min"]


def early_starts(wps, day: date) -> list[datetime]:
    """Sunrise and first light (civil twilight) at the start, to the next whole minute: the departures tried
    when none at a full hour arrives before sunset (the user's rule, 2026-12-27)."""
    sun = sun_times(wps[0].lat, wps[0].lon, day)
    at = (sun.sunrise, sun.first_light)
    now = now_utc()
    return [t for t in (x.replace(second=0, microsecond=0) + timedelta(minutes=1) for x in at) if t >= now]


def safety_weight(fs: list[tuple[str, str]]) -> float:
    return sum(FACTOR[k][1] or 0 for k, _ in fs if FACTOR[k][0] == "safety")


def rank_departures(rows: list[dict], dark: bool, night_ok: bool = False, light: bool = False) -> dict | None:
    """The recommended departure of rows, by DEPARTURE_FACTORS: none that meets a must factor; of the
    rest the lowest safety weight; then nearest slack (10 min steps) and the fastest (whole minutes; the
    planned one on a tie), in a dark window first the least time after sunset. Foul current and light air
    count only as time. None when every one meets a must. light: no departure at a full hour arrives before
    sunset, so one that arrives by the end of twilight is taken before any that arrives in the dark, unless it
    meets a gale (the user's rule, 2026-12-27)."""
    fs = {id(r): departure_factors(r, dark, night_ok) for r in rows}
    pool = [r for r in rows if not any(FACTOR[k][0] == "must" for k, _ in fs[id(r)])]
    if not pool:
        return None
    if light:
        pool = [r for r in pool if in_light(r) and "gale" not in dict(fs[id(r)])] or pool

    def key(r):
        k = (safety_weight(fs[id(r)]),)
        if dark:
            k += (round(r["after_sunset"] / 10),)
        return k + (round(r["slack_miss"] / 10), round(r["minutes"]), not r["planned"], r["depart"])
    return min(pool, key=key)


def window_summary(rec: dict | None, rows: list[dict], dark: bool, night_ok: bool = False, light: bool = False) -> list[str]:
    """Why the recommended departure was chosen, for the lines under the window (the user's rules,
    2026-12-20: only why it was chosen, not why the others were not): its passing and slack at each
    critical pass and its arrival; the rule that picked it from the rest; any safety factor it still
    meets; what was checked and is no constraint for it."""
    if rec is None:
        return ["No departure is recommended: every one is ruled out (a shallow pass or a bridge)."] if rows else []
    parts = [f"{g['name']} at {clock(datetime.fromisoformat(g['t']))}, {g['miss']:.0f} min from slack"
             + (f" ({clock(datetime.fromisoformat(g['slack']))})" if g.get("slack") else "")
             for g in rec["gates"] if g["miss"] is not None]
    line = f"Recommended {clock(rec['depart'])}: " + ("; ".join(parts) if parts else "no critical pass to time")
    line += f"; arrives {clock(rec['arrive'])}" + (f", {_dur(rec['after_sunset'])} after sunset"
                                                   if rec["after_sunset"] > 0 else ", before sunset")
    out = [line + f", {_dur(rec['minutes'])} underway."]
    fs = {id(r): departure_factors(r, dark, night_ok) for r in rows}
    can = [r for r in rows if possible(r)]
    by_light = light and in_light(rec) and "gale" not in dict(fs[id(rec)])
    if by_light:                                # weighed only with the others that arrive in the light
        can = [r for r in can if in_light(r)]
        out.append("It arrives by the end of twilight, which comes before the other safety factors on a day too short "
                   "to leave at a full hour and arrive before sunset.")
    w0 = safety_weight(fs[id(rec)])
    same = [r for r in can if safety_weight(fs[id(r)]) == w0]
    pick = []                                   # the time rules that chose it among those as safe
    if dark and len(same) > 1:
        pick.append("the least time after sunset")
    if rec["gates"] and len(same) > 1 and all(round(rec["slack_miss"] / 10) <= round(r["slack_miss"] / 10) for r in same):
        pick.append("the nearest to slack")
    if len(same) > 1 and all(round(rec["minutes"]) <= round(r["minutes"]) for r in same):
        pick.append("the fastest")
    if len(same) == 1 and len(can) > 1:
        out.append("The only departure with no safety factor." if w0 == 0 else "The safest departure of the day.")
    if pick:
        out.append(("Of the departures with no safety factor, " if w0 == 0 else "Of the safest departures, ")
                   + " and ".join(pick) + ".")
    if w0:
        out.append(f"It still {factors_text(fs[id(rec)])}" + ("." if by_light else "; no other departure is safer."))
    ok = []                                     # checked, and no constraint for it
    for c in rec["passes"]:
        ok.append(f"{c['name']} deep enough at {clock(c['t0'])}" + (f" (tide {c['at']:+.1f} ft)" if c.get("at") is not None else ""))
    if not _windy(rec) and rec["tws_max"] is not None:
        ok.append(f"wind up to {rec['tws_max']:.0f} kn" + (f", gusts {rec['gust']:.0f}" if rec["gust"] else ""))
    if rec["motor_nm"]:
        ok.append(f"motors {rec['motor_nm']:.1f} nm")
    if ok:
        out.append("Also: " + "; ".join(ok) + ".")
    return out


_TIMED: dict[tuple, list] = {}      # departures timed in this run (timed)


def timed(cfg: Settings, wps, d: datetime) -> list[Leg]:
    """The passage timed for a departure at d, once a run: the proposed departure and the window under it
    weigh the same hourly departures. Read only. Timed again when a stretch was found meanwhile to have no
    room to tack (NO_ROOM). SystemExit when d is beyond the forecast."""
    key = (cfg, d, tuple((w.lat, w.lon, w.name) for w in wps), len(NO_ROOM))
    if key not in _TIMED:
        ls = build_legs(wps)
        time_legs(cfg, ls, d)
        _TIMED[key] = ls
    return _TIMED[key]


def departure_window(cfg: Settings, wps, legs, depart, bridges=None) -> dict | None:
    """Hourly departures on the departure day, from the first full hour after sunrise, earlier and later
    than the planned one, each simulated again on the same waypoints; only those that arrive before
    sunset (the arrival day's, at the destination) are listed. When the passage is longer than the
    daylight, so that none can, every hourly departure from sunrise to sunset is listed with its time
    after sunset ("dark": True), so the one with the least time in the dark can be chosen; and when none of
    them arrives before sunset, those at sunrise and first light that arrive by the end of twilight too.
    The recommended one and why (rank_departures, window_summary): {rows, dark, summary}; rows with depart,
    arrive, minutes, after_sunset, wind, gust, shallow passes, planned/fastest/recommended. None when it
    offers no alternative to the planned departure."""
    day = depart.astimezone(LOCAL_TZ).date()
    rise = sun_times(wps[0].lat, wps[0].lon, day).sunrise
    sset = sun_times(wps[-1].lat, wps[-1].lon, day).sunset
    dur = legs[-1].end - depart
    dark = dur >= sset - rise                 # no departure after sunrise can arrive before sunset
    t = t0 = rise.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    now = now_utc()
    starts = []
    # every hourly start from sunrise that could arrive before sunset, earlier and later than the planned one
    # (a later one cannot unless it runs at least 2.5 times as fast); when none can, departures until sunset
    while t < sset if dark else t + dur * 0.4 < sset:
        if t >= now and abs((t - depart).total_seconds()) >= 60:
            starts.append(t)
        t += timedelta(hours=1)
    rows = [depart_row(cfg.boat, depart, legs, depart, sset, bridges)]
    for d in starts:
        try:
            alt = timed(cfg, wps, d)
        except SystemExit:                     # beyond the forecast
            continue
        rows.append(depart_row(cfg.boat, d, alt, depart, sset, bridges))
    light = bool(cfg.daylight_sog)
    if not cfg.night_ok and not any(possible(r) and r["arrive"] <= sset for r in rows if r["depart"] >= t0):
        light = True
        for d in early_starts(wps, day):
            if abs((d - depart).total_seconds()) < 60:
                continue
            try:
                r = depart_row(cfg.boat, d, timed(cfg, wps, d), depart, sset, bridges)
            except SystemExit:
                continue
            if in_light(r):
                rows.append(r)
    dark = dark and not any(r["arrive"] <= sset for r in rows)
    rows.sort(key=lambda r: r["depart"])
    rec = rank_departures(rows, dark, cfg.night_ok, light)
    summary = window_summary(rec, rows, dark, cfg.night_ok, light)
    shown = [r for r in rows if dark or cfg.night_ok or r["arrive"] <= sset or r is rec]
    # a shallow pass reached while the water is too shallow, or a bridge or cable with too little room
    # under it at the tide then: that departure does not work (the must factors)
    shut = [r for r in shown if any(not c["ok"] for c in r["passes"])]
    low = [r for r in shown if r["bridges_low"] and r not in shut]
    shown = [r for r in shown if r not in shut and r not in low]
    if not shown and shut:
        cs = {c["name"]: c for r in shut for c in r["passes"] if not c["ok"]}
        return {"rows": [], "dark": dark, "none_pass": list(cs.values())}
    if not shown and low:
        names = list(dict.fromkeys(x.rsplit(" at ", 1)[0] for r in low for x in r["bridges_low"]))
        return {"rows": [], "dark": dark, "none_bridge": names}
    if not any(not r["planned"] for r in shown):
        return None
    fastest = min(shown, key=lambda r: r["minutes"])
    nm = sum(l.dist_nm for l in legs)               # the same route for every departure
    for r in shown:
        r["fastest"] = r is fastest
        r["recommended"] = r is rec
        r["sog"] = round(nm / (r["minutes"] / 60), 2) if r["minutes"] else None   # average speed over ground
    return {"rows": shown, "dark": dark, "summary": summary}


def sog_text(kn: float | None) -> str:
    return "–" if kn is None else f"{kn:.1f} kn"


def _dur(minutes: float) -> str:
    h, m = divmod(round(abs(minutes)), 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def window_lines(boat: boat_mod.Boat, win: dict | None) -> list[str]:
    if win is None:
        return []
    dark = win.get("dark")
    if none_text(boat, win):
        return ["**Best departure window**", "", none_text(boat, win)]
    out = ["**Best departure window**", ""] + (
        ["The passage is longer than the daylight: none arrives before sunset.", ""] if dark else [])
    names = list(dict.fromkeys(c["name"] for r in win["rows"] for c in r["passes"]))
    out += ["| Depart | ETA | Underway | Avg SOG |" + (" After sunset |" if dark else "") + " Wind | Gusts |"
            + "".join(f" {n} |" for n in names),
            "|---|---|---|---|" + ("---|" if dark else "") + "---|---|" + "---|" * len(names)]
    for r in win["rows"]:
        tag = ", ".join(x for x, on in (("planned", r["planned"]), ("recommended", r.get("recommended")),
                                         ("fastest", r["fastest"])) if on)
        g = f"{r['gust']:.0f} kn" if r["gust"] is not None else "–"
        out.append(f"| {local_str(r['depart'])[11:]}{f' ({tag})' if tag else ''} | {local_str(r['arrive'])[11:]} "
                   f"| {_dur(r['minutes'])} | {sog_text(r.get('sog'))} |" + (f" {_dur(r['after_sunset'])} |" if dark else "")
                   + f" {r['wind']} | {g} |"
                   + "".join(f" {pass_cell(r, n)} |" for n in names))
    if win.get("summary"):                    # what led to the recommended departure
        out += [""] + [f"- {x}" for x in win["summary"]]
    return out


def too_shallow_when(spans) -> str:
    """The times of a day when a shallow pass is too shallow: "18:10–22:50", or "all day"."""
    if len(spans) == 1 and spans[0][1] - spans[0][0] >= timedelta(hours=23, minutes=50):
        return "all day"
    return ", ".join(clock_span(a, z) for a, z in spans)


def pass_cell(r: dict, name: str) -> str:
    """A shallow pass in a window row: when it is reached and the tide then ("19:10, tide +3.2 ft")."""
    c = next((x for x in r["passes"] if x["name"] == name), None)
    if c is None:
        return "–"
    return clock(c["t0"]) + (f", tide {c['at']:+.1f} ft" if c["at"] is not None else "")


def _when(x):
    """A time kept as a datetime or as ISO text."""
    if x is None or isinstance(x, datetime):
        return x
    try:
        return datetime.fromisoformat(x)
    except ValueError:
        return None


LEAD_NOTES: list[str] = []  # the notes before the legs' (pass_options), set by main

OPTION_MAX_H = 8            # pass_options: departures tried up to this much earlier than planned, each 30 min before the last
OPTION_ANCHOR_NM = 5        # an anchorage this near the pass's entrance to wait for the tide in


def _pass_ok(boat: boat_mod.Boat, legs, name):
    """The pass of shallow_pass_check named name on these legs, or None when the track misses it."""
    return next((c for c in shallow_pass_check(boat, legs) if c["name"] == name), None)


def pass_options(cfg: Settings, wps, legs, depart, anchor=None) -> list[str]:
    """For each shallow pass reached with too little water as planned (shallow_pass_check), the notes
    with the ways through it (the user, 2026-12-23): leave earlier (the latest departure that passes,
    timed again, also before sunrise), motor at cruising speed from the start (timed again; said when it
    does not help either), and anchor overnight near the pass and go through the next morning (the
    first time after sunrise the water stays enough while passing). Not: plan another day."""
    out = []
    b = cfg.boat
    who = b.vessel_name or b.name
    for c in shallow_pass_check(b, legs):
        if c["ok"] or c["no_tide"]:
            continue
        name, need = c["name"], c["tide_need"]
        tide = f"tide {c['at']:+.1f} ft; " if c["at"] is not None else ""
        head = f"{name} is too shallow when {who} reaches it ({clock(c['t0'])}, {tide}it needs {need:+.1f} ft)."
        # 1. leave earlier: by how much the pass comes too late (the low-water span over the passing,
        # PASS_SOON_H either side), then 30 min more each try, all the way to OPTION_MAX_H
        soon = timedelta(hours=PASS_SOON_H)
        late = [sp for sp in c["spans"] if sp[0] <= c["t1"] + soon and sp[1] >= c["t0"] - soon]
        shift = (c["t1"] + soon - late[0][0]) if late else timedelta(hours=1)
        shift = timedelta(minutes=30 * math.ceil(max(shift, timedelta(minutes=30)) / timedelta(minutes=30)))
        early = None
        now, past = now_utc(), False
        d = depart - shift
        while depart - d <= timedelta(hours=OPTION_MAX_H):
            if d < now:
                past = True
                break
            try:
                alt = timed(cfg, wps, d)
            except SystemExit:
                break
            x = _pass_ok(b, alt, name)
            if x and x["ok"]:
                early = (d, x, alt[-1].end)
                break
            d -= timedelta(minutes=30)
        if early:
            d, x, eta = early
            rise = sun_times(wps[0].lat, wps[0].lon, d.astimezone(LOCAL_TZ).date()).sunrise
            dark = f", {_dur((rise - d).total_seconds() / 60)} before sunrise" if d < rise else ""
            out.append(f"{head} Leave by {clock(d, zone=True)}{dark}: through {name} {clock_span(x['t0'], x['t1'])} "
                       f"with enough water, ETA {day_str(eta)}.")
        elif past:
            out.append(f"{head} It is too late now to leave early enough to get through it.")
        else:
            out.append(f"{head} Leaving up to {OPTION_MAX_H} h earlier does not get through it with enough water.")
        # 2. motor at cruising speed from the start (a powerboat does already)
        alt = build_legs(wps)
        try:
            if not b.power:
                simulate(replace(cfg, motor_below=999.0, motor_speed=cfg.motor_speed_kn), alt, depart)     # in any wind
            x = None if b.power else _pass_ok(b, alt, name)
        except SystemExit:
            x = None
        kn = cfg.motor_speed_kn
        if x and x["ok"]:
            out.append(f"Or motor at {kn:g} kn from the start: through {name} {clock_span(x['t0'], x['t1'])} with enough "
                       f"water, ETA {day_str(alt[-1].end)}.")
        elif x:
            out.append(f"Motoring at {kn:g} kn from the start does not help: {name} is reached at {clock(x['t0'])}, "
                       f"still with too little water" + (f" (tide {x['at']:+.1f} ft)." if x["at"] is not None else "."))
        # 3. anchor near it and go through the next morning
        near = [y for y in ((anchor or {}).get("offered") or []) if y["rating"] in ("great", "good")
                and distance_m(y["lat"], y["lon"], c["lat"], c["lon"]) <= metres_from_nm(OPTION_ANCHOR_NM)
                and _when(y.get("abeam")) is not None and _when(y["abeam"]) <= c["t1"]]
        if near:
            y = min(near, key=lambda y: ({"great": 0, "good": 1}[y["rating"]],
                                          distance_m(y["lat"], y["lon"], c["lat"], c["lon"])))
            nxt = c["t0"].astimezone(LOCAL_TZ).date() + timedelta(days=1)
            sun = sun_times(c["lat"], c["lon"], nxt)
            rise, sset = sun.sunrise, sun.sunset
            span = c["t1"] - c["t0"] + timedelta(hours=PASS_SOON_H)
            t, go = rise, None
            while t + span <= sset:
                hs = [tide_mod.depth_tide(c["lat"], c["lon"], t + timedelta(minutes=10 * i))
                      for i in range(int(span / timedelta(minutes=10)) + 1)]
                if all(h is not None and h.height_ft >= need for h in hs):
                    go = t
                    break
                t += timedelta(minutes=10)
            nm = nm_from_metres(distance_m(y["lat"], y["lon"], c["lat"], c["lon"]))
            if go:
                out.append(f"Or anchor overnight at [{y['name']}]({y['link']}) ({y['rating']}, {nm:.1f} nm from {name}) "
                           f"and go through it from {go.astimezone(LOCAL_TZ):%a} {clock(go, zone=True).split()[-2]} "
                           f"{clock(go, zone=True).split()[-1]}, when the tide "
                           f"stays above {need:+.1f} ft while passing.")
    return out


def none_pass_text(boat: boat_mod.Boat, cs: list[dict]) -> str:
    """No departure of the window reaches the shallow pass with water enough: say so, and when it is too shallow."""
    parts = [f"{c['name']} (charted {c['least']:.1f} ft, needs a tide of at least {c['tide_need']:+.1f} ft; too shallow "
             + too_shallow_when(c["spans"]) + ")" for c in cs]
    return (f"No departure on this day reaches {' and '.join(parts)} with the {boat.anchor_depth_ft:.0f} ft of water "
            f"{boat.vessel_name or boat.name} needs: it cannot be passed within the trip's constraints (departure after "
            "sunrise, timed as planned); the Notes give the ways through it.")


def none_bridge_text(boat: boat_mod.Boat, names: list[str]) -> str:
    """No departure of the window passes a bridge or cable with room enough under it: say so."""
    return (f"No departure on this day passes under {' and '.join(names)} with room for the "
            f"{boat.air_draft_ft:.0f} ft air draft and the {tide_mod.BRIDGE_MARGIN_FT:.0f} ft margin: the tide is too high "
            "there whenever the boat would reach it (departure after sunrise, timed as planned); see Bridge Height.")


def none_text(boat: boat_mod.Boat, win: dict | None) -> str | None:
    """The window's text when no departure of the day works (a shallow pass or a bridge), else None."""
    if not win:
        return None
    if win.get("none_pass"):
        return none_pass_text(boat, win["none_pass"])
    if win.get("none_bridge"):
        return none_bridge_text(boat, win["none_bridge"])
    return None


def window_json(boat: boat_mod.Boat, win: dict | None) -> dict | None:
    if win is None:
        return None
    names = list(dict.fromkeys(c["name"] for r in win["rows"] for c in r["passes"]))
    return {"dark": bool(win.get("dark")), "summary": win.get("summary") or [],
            "none_pass": none_text(boat, win),
            "rows": [{**{k: v for k, v in r.items() if k not in ("gates",)}, "depart": r["depart"].isoformat(),
                      "arrive": r["arrive"].isoformat(), "passes": {n: pass_cell(r, n) for n in names}}
                     for r in win["rows"]]}


ASKS_DEPARTURE = re.compile(
    r"\b(propos\w*|recommend\w*|suggest\w*|best|good|right|ideal|optimal)\b[^.?!]{0,40}\b(departure|depart\w*|leav\w*|start\w*)"
    r"|\bwhen (should|shall|to|do|can|would) (i|we)?\s*(leave|depart|go|start)\b"
    r"|\b(departure|leaving) time\b[^.?!]{0,20}\b(propos|recommend|suggest)\w*", re.I)


GIVES_TIME = re.compile(r"\b(at|by|from)\s+\d{1,2}(:\d{2})?\s*(am|pm|h)?\b|\b\d{1,2}:\d{2}\b|\b\d{1,2}\s*(am|pm)\b", re.I)


def asks_departure(prompt: str | None) -> bool:
    """The request asks for a departure time (instructions/Planning.md, "Proposed departure"): "Propose
    departure time.", "Recommend best departure time.", "When should we leave?"; then route.py plans with
    --propose by itself."""
    if not prompt or GIVES_TIME.search(prompt):   # "leaving at 9", "depart 08:30": the time is given
        return False
    return bool(ASKS_DEPARTURE.search(prompt))


SLACK_WINDOW_MIN = 30     # a proposed departure passes each critical pass within this of slack (the user, 2026-12-20)
SLACK_KN = 1.0            # with every departure ruled out: a critical pass counts as at slack up to this current (the user, 2026-12-26)
CRITICAL_KN = 3.0         # a narrow tidal gate is critical where its current runs this strong between the slacks


def _narrow_gates(legs: list[Leg]) -> list[dict]:
    """The critical passes the track goes through: the narrow tidal gates (gates.NARROW_GATE_NM or less:
    Deception Pass, Dodd Narrows, the rapids …) whose current runs CRITICAL_KN or more between the slacks
    around the passing (a weak one, as Thatcher Pass, is passed at any time), with the passing time and
    the slacks before and after (gates.along_route)."""
    from . import gates as gates_mod
    return [g for g in gates_mod.along_route([{"lat": s.lat, "lon": s.lon, "t": s.t, "course": l.course}
                                              for l in legs for s in l.steps])
            if g["narrow"] and (g.get("max") or {}).get("kn", 0) >= CRITICAL_KN]


def slack_miss_min(g: dict) -> float | None:
    """Minutes from the gate's passing to the nearer slack (before or after); None without either."""
    t = datetime.fromisoformat(g["t"])
    d = [abs((t - datetime.fromisoformat(s)).total_seconds()) / 60 for s in (g["slack_before"], g["slack_after"]) if s]
    return min(d) if d else None


def _met(rows: list[dict], dark: bool, night_ok: bool) -> str:
    """What makes these departures less safe, in a few words: "wind up to 34 kn, gusts up to 47 kn,
    Spieden Channel up to 210 min from slack"; "" when nothing does. An official gale warning is not repeated
    here: it is under Warnings (the user, 2026-12-27)."""
    keys = {k for r in rows for k, _ in departure_factors(r, dark, night_ok)}
    out = []
    if (tws := max((r["tws_max"] or 0 for r in rows), default=0)) > WINDY_KN:
        out.append(f"wind up to {tws:.0f} kn")
    gust = max((r["gust"] or 0 for r in rows), default=0)
    if gust >= GUSTY_KN:
        out.append(f"gusts up to {gust:.0f} kn")
    far = [g for r in rows for g in r["gates"] if (g["miss"] or 0) > SLACK_WINDOW_MIN]
    if far:
        g = max(far, key=lambda g: g["miss"])
        out.append(f"{g['name']} up to {g['miss']:.0f} min from slack")
    shut: dict[str, list[str]] = {}               # what rules a departure out, and which one it does
    for r in rows:
        low = [x.rsplit(" at ", 1)[0] for x in r["bridges_low"]]
        low = ["too little room under " + ("an overhead cable" if x == "Overhead cable" else x) for x in low]
        for x in dict.fromkeys([f"{c['name']} too shallow" for c in r["passes"] if not c["ok"]] + low):
            shut.setdefault(x, []).append(clock(r["depart"]))
    out += [x + ("" if len(at) == len(rows) else f" (at {' and '.join(at)})") for x, at in shut.items()]
    if not out and "gale" in keys:                # the warning itself is under Warnings (nws_advisories, ec_marine)
        out.append("a gale warning")
    return ", ".join(out)


def proposed_why(rec: dict, rows: list[dict], sset: datetime, dark: bool, night_ok: bool) -> str:
    """Why this departure is proposed, for a route with no critical pass to time (its passing at slack is
    the reason otherwise): the fastest or the least time after sunset only when it is; chosen for safety
    over a faster or an earlier one: what those meet."""
    after = rec["arrive"] > sset and not night_ok
    if dark and not night_ok:
        if round(rec["after_sunset"]) <= min(round(r["after_sunset"]) for r in rows):
            return "the least time after sunset, as none arrives before it"
        better, text = [r for r in rows if r["after_sunset"] < rec["after_sunset"]], "the safest of the day; none arrives before sunset"
        those = "leaving at {} means less time after sunset but"
    elif after:
        better, text = [r for r in rows if r["arrive"] <= sset], "the safest of the day, though it arrives after sunset"
        those = "leaving at {} arrives before it but"
    else:
        daylight = [r for r in rows if night_ok or r["arrive"] <= sset]
        better = [r for r in daylight if round(r["minutes"]) < round(rec["minutes"])]
        end = "" if night_ok else ", arriving before sunset"
        if not better:
            return "the fastest of the day" if night_ok else "the fastest that arrives before sunset"
        text, those = "the safest of the day" + end, "leaving at {} is faster but"
    better.sort(key=lambda r: r["depart"])
    met = _met(better, dark, night_ok)
    if not met:
        return text
    at = [clock(r["depart"]) for r in better]
    when = at[0] if len(at) == 1 else f"{', '.join(at[:-1])} or {at[-1]}"
    return f"{text}: {those.format(when)} meets {met}"


def propose_departure(cfg: Settings, wps, day: date, bridges=None):
    """The departure to propose on `day` (route.py --propose; the user's rule, 2026-12-20): of the hourly
    departures from the first full hour after sunrise and those timed to reach each critical pass at one
    of that day's slacks, the one rank_departures recommends (the window's rule). bridges: the route's
    bridges and cables (bridge_table), weighed as in the window; the first proposal is made without them,
    as they come from the depth check made after it, and main() proposes again with them when the
    departure proposed has too little room under one. None it can recommend (each meets a must): of those
    arriving before sunset, where any does, the fastest with at most SLACK_KN of current at every critical
    pass, else the one with the least there, with a warning.
    When none of them arrives before sunset (not with --night-ok): the departures at sunrise and at first
    light too (daylight_starts; the user's rule, 2026-12-27).
    -> (depart, note, warning or None, the settings to plan with: cfg, with the motoring that departure needs)."""
    cfg = replace(cfg, daylight_sog=0.0)
    rise = sun_times(wps[0].lat, wps[0].lon, day).sunrise
    sset = sun_times(wps[-1].lat, wps[-1].lon, day).sunset
    now = now_utc()
    tried: dict = {}

    def run(d, cfg):
        d = d.replace(second=0, microsecond=0)
        if d in tried:
            return tried[d]
        progress.detail(f"{len(tried)} timed" if tried else None)
        try:
            ls = timed(cfg, wps, d)
        except SystemExit:                       # beyond the forecast
            tried[d] = None
            return None
        tried[d] = depart_row(cfg.boat, d, ls, None, sset, bridges)
        return tried[d]

    t = rise.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while t < sset:
        if t >= now:
            run(t, cfg)
        t += timedelta(hours=1)

    def at_passes(r) -> list[dict]:              # a departure ruled out has none worked out: only here
        if "at_passes" not in r:
            r["at_passes"] = r["gates"] or critical_passes(timed(cfg, wps, r["depart"]))
        return r["at_passes"]
    base = next((r for r in tried.values() if r and r["gates"]), None) or next((r for r in tried.values() if r), None)
    if base:                                     # aim at each slack of the day, at each critical pass
        from . import gates as gates_mod
        for g in at_passes(base):
            off = datetime.fromisoformat(g["t"]) - base["depart"]
            st = gates_mod.station_of(g["name"])
            slacks = []
            for x in gates_mod.along_route([{"lat": st["lat"], "lon": st["lng"], "t": datetime.fromisoformat(g["t"]),
                                             "course": 0.0}]) if st else []:
                if x["name"] == g["name"]:
                    slacks = x.get("slacks") or []
            for sl in slacks:
                aim = datetime.fromisoformat(sl)
                d = aim - off
                for _ in range(5):               # the passing time moves with the departure: correct it
                    d = d.replace(minute=d.minute - d.minute % 5, second=0, microsecond=0)
                    if not (rise <= d < sset) or d < now:
                        break
                    r = run(d, cfg)
                    gg = next((x for x in (at_passes(r) if r else []) if x["name"] == g["name"]), None)
                    if gg is None:
                        break
                    err = aim - datetime.fromisoformat(gg["t"])
                    if abs(err) <= timedelta(minutes=5):
                        break
                    d += err
    rows = [r for r in tried.values() if r and r["depart"] >= rise]
    early: list[datetime] = []
    light = not cfg.night_ok and not any(possible(r) and r["arrive"] <= sset for r in rows)
    if light:
        early = early_starts(wps, day)
        rows, cfg = daylight_starts(cfg, wps, rows, early, run, tried, sset)
    if not rows:
        return None, None, None, cfg
    dark = not any(r["arrive"] <= sset for r in rows)
    rec = rank_departures(rows, dark, cfg.night_ok, light)
    warn = None
    if rec is None:                              # every departure meets a must factor: by the current, warned
        day_rows = [r for r in rows if cfg.night_ok or dark or r["arrive"] <= sset]
        rec = min(day_rows, key=lambda r: (round(over_slack_kn(at_passes(r)), 1), 0 if cfg.night_ok else round(r["after_sunset"]),
                                            round(r["minutes"]), r["depart"]))
        rec = {**rec, "gates": at_passes(rec)}
        fs = [d for k, d in departure_factors(rec, dark, cfg.night_ok) if FACTOR[k][0] == "must"]
        warn = (f"No departure on {day:%a %d %b} can make the passage: leaving at {clock(rec['depart'])}, {'; '.join(fs)}."
                + (" The Notes give the ways through." if any(not c["ok"] for c in rec["passes"]) else "")
                + (" See Bridge Height for the room under it." if rec["bridges_low"] else ""))
    else:
        warn = safety_warning(rec, day, cfg.night_ok)
    PROPOSED.clear()
    PROPOSED.update(rec)
    ruled_out = bool(rec["bridges_low"]) or any(not c["ok"] for c in rec["passes"])
    parts = [f"{g['name']} at {clock(datetime.fromisoformat(g['t']))}, {g['miss']:.0f} min from slack"
             + (f" ({clock(datetime.fromisoformat(g['slack']))})" if g.get("slack") else "")
             + (f", {g['kn']:.1f} kn of current" if ruled_out and g["kn"] is not None else "")
             for g in rec["gates"] if g["miss"] is not None]
    if rec["depart"] in early:
        dusk = sset + timedelta(minutes=rec["twilight_min"])
        parts.insert(0, ("at sunrise" if rec["depart"] >= rise else f"in first light, sunrise is at {clock(rise)}")
                     + f", as {no_later_start(rows, early, sset)}; arrives "
                     + ("before sunset" if rec["arrive"] <= sset else
                        f"{_dur(rec['after_sunset'])} after sunset, before the end of twilight ({clock(dusk)})"))
    note = f"Proposed departure {clock(rec['depart'])}: " + ("; ".join(parts) if parts else
                                                             proposed_why(rec, rows, sset, dark, cfg.night_ok)) + "."
    return rec["depart"], note, warn, cfg


def no_later_start(rows: list[dict], early: list[datetime], sset: datetime) -> str:
    """Why a departure at sunrise or first light is proposed: the later ones arrive after sunset, or those that
    arrive before it are each ruled out by a bridge or a shallow pass, which are then named."""
    later = [r for r in rows if r["depart"] not in early and r["arrive"] <= sset]
    if not later or any(possible(r) for r in later):
        return "no departure at a full hour after it arrives before sunset"
    low = list(dict.fromkeys(x.rsplit(" at ", 1)[0].replace("Overhead cable", "an overhead cable") for r in later for x in r["bridges_low"]))
    shoal = list(dict.fromkeys(c["name"] for r in later for c in r["passes"] if not c["ok"]))
    why = [f"too little room under {' and '.join(low)}"] * bool(low) + [f"too little water in {' and '.join(shoal)}"] * bool(shoal)
    return f"every later departure that arrives before sunset has {' or '.join(why)}"


PROPOSED: dict = {}       # the row propose_departure chose, for proposal_holds


def proposal_holds(cfg: Settings, legs: list[Leg], depart: datetime, day: date) -> bool:
    """Whether the finished plan meets the same factors as the proposal it follows (PROPOSED). Its depth check
    can find stretches with no room to tack, which it then motors: an arrival just inside the light may not be.
    One in twilight never holds when the times moved, as its note gives the arrival."""
    end = legs[-1].b
    now = depart_row(cfg.boat, depart, legs, depart, sun_times(end.lat, end.lon, day).sunset)
    was = {**PROPOSED, "bridges_low": []}
    kinds = lambda r: {k for k, _ in departure_factors(r, False, cfg.night_ok)}
    return kinds(now) == kinds(was) and not ("twilight" in kinds(now) and abs(now["minutes"] - was["minutes"]) >= 1)


def safety_warning(r: dict, day: date, night_ok: bool = False) -> str | None:
    """The warning for a proposed departure (its depart_row) that still meets safety factors; None when it meets none."""
    fs = [(k, d) for k, d in departure_factors(r, False, night_ok) if FACTOR[k][0] == "safety"]
    return f"{NO_SAFE_DEPARTURE.format(day=day)} the proposed {clock(r['depart'])} {factors_text(fs)}." if fs else None


def final_warning(cfg: Settings, warn: str, legs: list[Leg], depart: datetime, day: date) -> str | None:
    """The proposal's safety warning with the times of the finished plan, which can motor and narrow its lanes
    where the comparison of departures did not; any other warning as it is."""
    if not warn.startswith(NO_SAFE_DEPARTURE.format(day=day)):
        return warn
    end = legs[-1].b
    return safety_warning(depart_row(cfg.boat, depart, legs, depart, sun_times(end.lat, end.lon, day).sunset), day, cfg.night_ok)


NO_SAFE_DEPARTURE = "No departure on {day:%a %d %b} avoids every safety factor:"


def daylight_starts(cfg: Settings, wps, rows: list[dict], early: list[datetime], run, tried: dict,
                    sset: datetime) -> tuple[list[dict], Settings]:
    """The rows to choose from when no departure at a full hour arrives before sunset: with them those at
    sunrise and at first light (early) that arrive by the end of civil twilight, first light only when sunrise
    does not arrive before sunset. When neither does under sail (motoring below AUTO_MOTOR_SOG), with the
    least motoring that brings one of them in before sunset (sunset_motoring), or motoring wherever sailing is
    slower: that threshold (Settings.daylight_sog) then holds for the whole plan, and every departure is timed again
    with it, so they are compared alike. rows as they are when nothing arrives in the light. run(d, cfg): the row of a
    departure, kept in tried. -> (rows, the settings they were timed with)"""
    def take(cfg) -> list[dict]:
        got = []
        for d in early:
            r = run(d, cfg)
            if r and in_light(r):
                got.append(r)
                if r["arrive"] <= sset:
                    break
        return got
    if got := take(cfg):
        return rows + got, cfg
    if cfg.motor_sog or cfg.boat.power:       # the motoring asked for, or nothing but motoring
        return rows, cfg
    sog = 0.0
    for d in early:
        r = tried.get(d)
        if not r or not possible(r):                # beyond the forecast, or ruled out whatever the speed
            continue
        m = sunset_motoring(cfg, wps, timed(cfg, wps, d), d)
        if m and m.get("possible") is not False:
            sog = m["sog"]
            break
        if m and (m["arrive"] - sset).total_seconds() / 60 <= r["twilight_min"]:
            sog = SUNSET_SOG_MAX
    if not sog:
        return rows, cfg
    kept, more = dict(tried), replace(cfg, daylight_sog=sog)
    tried.clear()
    again = [r for r in (run(r["depart"], more) for r in rows) if r]
    if got := take(more):
        return again + got, more
    tried.clear()                                   # to the minute it does not after all
    tried.update(kept)
    return rows, cfg


def gates_and_window(cfg: Settings, wps, legs, depart, window: bool, depth: bool = True):
    gates = tidal_gates(legs)
    # the bridges and cables, to weigh each departure's room under them at its tide (none without the depth check)
    bridges = bridge_table(cfg.boat, legs) if (window and depth) else None
    return gates, (departure_window(cfg, wps, legs, depart, bridges) if window else None)


def tidal_gates(legs: list[Leg]) -> list[dict]:
    """The tidal gates the track passes through (tools/gates.py), with the station's slack and max."""
    from . import gates as gates_mod
    gates = gates_mod.along_route([{"lat": s.lat, "lon": s.lon, "t": s.t, "course": l.course}
                                   for l in legs for s in l.steps])
    steps = [s for l in legs for s in l.steps]
    for g in gates:
        # the current at the gate is the one the plan was timed with there (the step nearest in time): the
        # station's in a narrow gate (plan_currents), SSCOFS elsewhere, as the map's arrows show; one figure
        # throughout the plan (the user's rule, 2026-12-20). Flood or ebb by the station's flood direction.
        # A narrow gate without a prediction stays not known: neither SSCOFS nor a step farther on tells its jet.
        if not steps:
            continue
        t = datetime.fromisoformat(g["t"])
        st = min(steps, key=lambda x: abs((x.t - t).total_seconds()))
        if st.cur_speed is None or (g["narrow"] and g["current"] is None):
            continue
        sta = gates_mod.station_of(g["name"])
        fl = cur_mod.flood_dir(sta, t) if sta else None
        phase = ("flood" if math.cos(math.radians(st.cur_set - fl)) >= 0 else "ebb") if fl is not None else ""
        g["current"] = {"kn": round(st.cur_speed, 1), "set": round(st.cur_set), "along": round(st.cur_along, 1),
                        "phase": phase, "fair": st.cur_along >= 0}
    return gates


BRIDGE_SHOW_GAP_FT = 15.0   # a crossing with more room than this over the air draft is left out of the Bridge Height table


def shown_bridges(rows: list[dict]) -> list[dict]:
    """The Bridge Height rows worth showing: a gap of BRIDGE_SHOW_GAP_FT or less, or no gap worked out
    (an opening span with no clearance, no passage, no reference level: their remarks and warnings
    matter). A crossing with more room is left out, and with none left the plan has no section."""
    def show(r):
        if r.get("gap_ft") is not None:
            return r["gap_ft"] <= BRIDGE_SHOW_GAP_FT
        # worked out by hand (no tide or datum here): left out only when even the worst water
        # (BY_HAND_SPARE_FT: 10 ft of water above the charted clearance's datum, 3 ft for swell and the chart) leaves more than BRIDGE_SHOW_GAP_FT
        return not (r.get("status") == "BY HAND" and r.get("charted_ft") is not None
                    and r["charted_ft"] - BY_HAND_SPARE_FT - r["air_ft"] > BRIDGE_SHOW_GAP_FT)
    return [r for r in rows if show(r)]


def bridges_json(rows: list[dict]) -> list[dict]:
    return [{**r, "time": r["time"].isoformat(), "label": bridge_name(r)} for r in rows]


def fetch_early(wps: list[Waypoint], day: date) -> None:
    """Start fetching, in the background, what the plan needs whatever the route between the points turns
    out to be (the user, 2026-12-26: the start and the destination are known before the route): the
    currents of the box around them for the daylight of the day, the NWS warnings of the region's zones,
    the Environment Canada forecasts of the areas in the box. The steps that use them find them kept, or
    wait for the one on its way. A failure is left to them to tell."""
    pts = [(w.lat, w.lon) for w in wps]
    rise = sun_times(wps[0].lat, wps[0].lon, day).sunrise
    sset = sun_times(wps[-1].lat, wps[-1].lon, day).sunset
    cur_mod.prefetch(pts, rise, sset + timedelta(hours=1))

    def weather():
        from . import ecmarine
        try:
            nws_alerts()
        except Exception:
            pass
        la, lo = [p[0] for p in pts], [p[1] for p in pts]
        dy, dx = cur_mod.PREFETCH_MARGIN
        n = 24
        box = [(min(la) - dy + (max(la) - min(la) + 2 * dy) * i / n, min(lo) - dx + (max(lo) - min(lo) + 2 * dx) * j / n)
               for i in range(n + 1) for j in range(n + 1)]
        for site, _ in ecmarine.areas_on(box):
            try:
                ecmarine.area_forecast(site)
            except Exception:                    # the server failing: the plan's own request says so
                return
    threading.Thread(target=weather, daemon=True).start()


# ================================================================ CLI

STEP_FIND = "finding a safe route"
STEP_PROPOSE = "comparing departure times"
STEP_TIME = "working out the times and checking the depths"
STEP_AROUND = "looking up weather warnings, tidal currents, anchorages, marinas and notices to mariners"
STEP_PAGES = "drawing the charts and writing the plan"

PLAN_LOGS = common.CACHE_DIR / "plan_logs"      # what a quiet plan printed (progress.quiet), local only


def parse_waypoints(args: list[str]) -> list[Waypoint]:
    wps = []
    for a in args:
        p = Path(a)
        if p.suffix.lower() == ".json" and p.exists():
            data = json.loads(p.read_text(encoding="utf-8"))
            wps += [Waypoint(float(w["lat"]), float(w["lon"]), w.get("name", "")) for w in data["waypoints"]]
            continue
        parts = [x.strip() for x in a.split(",")]
        wps.append(Waypoint(float(parts[0]), float(parts[1]), ",".join(parts[2:])))
    if len(wps) < 2:
        raise SystemExit("Need at least two waypoints")
    return wps


def plan(cfg: Settings, wps: list[Waypoint], depart: datetime, grid="ncei", depth=True):
    legs = build_legs(wps)
    water.prepare([(w.lat, w.lon) for w in wps])   # land raster for station lookups by water
    time_legs(cfg, legs, depart)
    if depth:                                  # the chart for the whole route, fetched once
        depth_mod.prepare_area([(w.lat, w.lon) for w in wps])

    def one(leg):
        zigzag(cfg.boat, leg, grid if depth else None)
        if depth:
            check(cfg.boat, leg, grid)
    with ThreadPoolExecutor(max_workers=4) as ex:   # legs are independent; the depth grid requests overlap
        list(ex.map(one, legs))
    # a stretch whose boards cross shallow water or land in every lane tried has no room to tack or gybe:
    # it is motored on the straight line, like a narrow pass, and the passage timed again (new tack
    # stretches elsewhere get their boards); at most NO_ROOM_ROUNDS times
    for rnd in range(NO_ROOM_ROUNDS):
        squeezed = [(leg, z) for leg in legs for z in leg.zigzag if z["clear"] is False]
        if not squeezed:
            break
        for leg, z in squeezed:
            a, b = z["run_nm"]
            cum = 0.0
            for st in leg.steps:
                if a - 1e-6 <= cum + st.dist_nm / 2 <= b + 1e-6 and st.mode in ("tack", "gybe"):
                    st.no_room = True
                    NO_ROOM.add(_step_key(st))
                cum += st.dist_nm
        time_legs(cfg, legs, depart)
        last = rnd == NO_ROOM_ROUNDS - 1
        for leg in legs:
            leg.zigzag = []
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lambda leg: zigzag(cfg.boat, leg, grid if depth else None), legs))
        if last:                                 # still squeezed after the last round: drawn straight, motored
            for leg in legs:
                leg.zigzag = [z for z in leg.zigzag if z["clear"] is not False]
        if depth:                                # the minus-tide notes at the new times
            for leg in legs:
                leg.notes = []
            with ThreadPoolExecutor(max_workers=4) as ex:
                list(ex.map(lambda leg: check(cfg.boat, leg, grid), legs))
    return legs


NO_ROOM_ROUNDS = 3


def main() -> None:
    utf8_console()
    try:
        _main()
    except depth_mod.ChartsDown as ex:         # said plainly, not as a mistake in the program
        progress.stop()
        raise SystemExit(str(ex))


def _main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("waypoints", nargs="+", help='"lat,lon,name" items and/or a JSON file {"waypoints": [...]}')
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--depart", help="departure time, ISO; Pacific if no offset")
    g.add_argument("--date", help="departure date (YYYY-MM-DD); departs at sunrise")
    ap.add_argument("--find", action="store_true",
                    help="find the route first (tools.pathfinder): the waypoints given are start, via points and end")
    ap.add_argument("--json", help="write track and legs to this file")
    ap.add_argument("--pdf", help="write the plan to this PDF (to keep and email)")
    ap.add_argument("--map", help="write the interactive map page (HTML, for the artifact page) to this file")
    ap.add_argument("--title", help="map title (default: first to last waypoint)")
    ap.add_argument("--grid", choices=["ncei", "bluetopo", "both"], default="ncei")
    ap.add_argument("--no-depth", action="store_true", help="skip depth, tide and clearance checks")
    ap.add_argument("--motor-below", type=float, help="motor when TWS is below this (kn), at --motor-speed or the boat file's motor speed")
    ap.add_argument("--motor-speed", type=float, help="motoring speed (kn); a powerboat: her speed for this plan")
    ap.add_argument("--motor-sog", type=float, default=0.0, metavar="KN",
                    help="motor where the speed made good toward the mark under sail, current and tacks included, would fall below KN (without it: 2 kn when the passage would otherwise arrive after sunset)")
    ap.add_argument("--sails", type=int, metavar="N",
                    help="plan with sail configuration N of the boat file (default: the one its settings name)")
    ap.add_argument("--speed", type=float, metavar="KN",
                    help="ignore the polar: KN through the water all the way, under sail and motor, whatever the wind and "
                         "waves (current still counts, and a sailboat's tacks and gybes)")
    ap.add_argument("--night-ok", action="store_true", help="night sailing is fine")
    ap.add_argument("--day", type=int, metavar="N", help="this plan is day N of a trip of several days: \"(Day N)\" after the title")
    ap.add_argument("--propose", action="store_true",
                    help="propose the departure on the day (of --date or --depart): the safest by the departure factors "
                         "(slack in the critical passes, wind, daylight), then the fastest")
    ap.add_argument("--time-overhead", type=float, default=0.0, metavar="PCT",
                    help="add PCT %% to the time of every step (an easy pace; default 0)")
    ap.add_argument("--warn", action="append", default=[], metavar="TEXT",
                    help="warning to list first (official advisory, crosscheck finding); repeatable")
    ap.add_argument("--prompt", metavar="TEXT", help="the request the plan was made for, shown in the plan's header")
    ap.add_argument("--note", action="append", default=[], metavar="TEXT", help="extra note; repeatable")
    ap.add_argument("--zone", action="append", default=[], metavar="PZZnnn",
                    help="another NWS marine zone to link in the Marine Weather section (the zones the track crosses are found by themselves); repeatable")
    ap.add_argument("--fresh", action="store_true",
                    help=f"fetch every forecast again (else answers younger than {common.FORECAST_MAX_AGE_MIN} min are reused)")
    ap.add_argument("--assumptions", action="store_true",
                    help="add the Assumptions section at the end (what the times and checks take for granted)")
    ap.add_argument("--legs", action="store_true",
                    help="add the Leg Details table at the end (leg by leg: time, distance, heading, wind, current)")
    ap.add_argument("--no-window", action="store_true",
                    help="skip the Best departure window (hourly departures of the day, simulated again)")
    ap.add_argument("--no-notices", action="store_true",
                    help="leave out the Notices to Mariners section (US Coast Guard, Canadian Coast Guard)")
    ap.add_argument("--tide-tables", action="store_true",
                    help="tide heights from the tide tables alone, without the forecast of water above or below them")
    ap.add_argument("--no-wind", action="store_true",
                    help="ask no wind forecast: time the whole passage at the boat's average speed under sail")
    ap.add_argument("--no-crosscheck", action="store_true",
                    help="skip the automatic crosschecks (tools.crosscheck: NWS point forecast, "
                         "wind against tide, wind shifts)")
    ap.add_argument("--shelter", type=float, default=SHELTER_NM, metavar="NM",
                    help=f"list anchorages for shelter at most NM off the track by water (default {SHELTER_NM:g}: great 4, good 3, acceptable 2 nm; 0 = none)")
    ap.add_argument("--marinas", type=float, default=MARINA_NM, metavar="NM",
                    help=f"list the marinas within NM of the track by water, with the departure and destination "
                         f"marinas (default {MARINA_NM:g}; 0 = none)")
    ap.add_argument("--verbose", action="store_true",
                    help="print everything on the console: every message of the tools, and the plan as text (else that "
                         "goes to a log file, and the console gets the progress in plain words and the result)")
    ap.add_argument("--log", metavar="FILE", help=f"the log file (default: a new one in {PLAN_LOGS.parent.name}/{PLAN_LOGS.name}/)")
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    if a.verbose:
        make_plan(a)
        return
    wps = parse_waypoints(a.waypoints)
    path = Path(a.log) if a.log else progress.new_log(PLAN_LOGS, f"{wps[0].name}-{wps[-1].name}")
    with progress.quiet(path):
        make_plan(a)
        progress.tell(f"Details: {path}")


def make_plan(a: argparse.Namespace) -> None:
    """The plan for the arguments of the command line."""
    if not a.propose and asks_departure(a.prompt):   # "propose / recommend / best departure time" in the request
        a.propose = True
        print("The request asks for a departure time: proposing one (--propose).", file=sys.stderr)
    common.PLAN = True          # a plan does no upkeep of the stores: the background download does it
    cfg = settings.from_args(a)
    try:                                         # the background chart download, if the computer was off
        from . import prime
        if (r := prime.resume_background()):
            print(f"Background chart download: {r}", file=sys.stderr)
    except Exception:
        pass
    try:                                         # for Claude, not the plan: records to correct by hand
        from .anchorages import records_to_review
        if (rv := records_to_review()):
            print("Hand-written records whose pilot quote was not found (correct them): " + "; ".join(rv), file=sys.stderr)
    except Exception:
        pass
    wps = parse_waypoints(a.waypoints)
    given = wps                                  # start and end as given: the marinas there
    if a.depart:
        depart = parse_time(a.depart)
    else:
        depart = sun_times(wps[0].lat, wps[0].lon, date.fromisoformat(a.date)).sunrise
        depart = depart.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if a.fresh:
        common.FORECAST_FRESH = True
    # the downloads that need no route start now, beside the path finder and the timing
    reading = None
    if not a.no_notices:
        from . import notices
        reading = notices.Reading()
    fetch_early(wps, depart.astimezone(LOCAL_TZ).date())
    progress.tell(f"Planning {wps[0].name or 'the start'} to {wps[-1].name or 'the end'}, "
                  f"{day_str(depart).split(',')[0]}, for {cfg.boat.vessel_name or cfg.boat.name}.")
    progress.start([x for x, on in ((STEP_FIND, a.find), (STEP_PROPOSE, a.propose), (STEP_TIME, True), (STEP_AROUND, True),
                                    (STEP_PAGES, a.map or a.pdf)) if on])
    if a.find:
        from . import pathfinder
        try:
            found = pathfinder.find_route(cfg.boat, [pathfinder.Point(w.lat, w.lon, w.name) for w in wps], log=lambda m: print(m, file=sys.stderr))
        except LookupError as ex:                  # no route (a bridge the boat can't pass, no water): say why
            raise SystemExit(f"Route not possible: {ex}")
        wps = [Waypoint(p.lat, p.lon, p.name) for p in found.waypoints]
        # its leg notes (depth FAIL / UNDECIDED) not added: every leg is checked again here, and warned once
        for n in found.moved:                   # on the console only: close in, the skipper uses the chart
            print(n, file=sys.stderr)
        print(f"{len(wps)} waypoints (tools.pathfinder)", file=sys.stderr)
        progress.tell(f"Route found: {found.path_nm:.1f} nm.")
    wind_mod.OFF = a.no_wind
    if not a.tide_tables and not a.no_depth:
        surge.start()                          # the water above or below the tide tables, fetched beside the rest
    propose_note = propose_warn = None
    if a.propose:                               # the user asks for a departure time: slack in the narrow passes
        progress.step(STEP_PROPOSE)
        water.prepare([(w.lat, w.lon) for w in wps])
        day = depart.astimezone(LOCAL_TZ).date()
        wind_mod.for_departure(depart)
        p_d, propose_note, propose_warn, cfg = propose_departure(cfg, wps, day)
        if p_d is not None:
            depart = p_d
            progress.tell(f"Best departure: {day_str(depart)}.")
    progress.step(STEP_TIME)
    started = now_utc()
    wind_mod.for_departure(depart)
    legs = plan(cfg, wps, depart, a.grid, not a.no_depth)
    if a.propose and propose_note and not a.no_depth and not proposal_holds(cfg, legs, depart, day):
        # proposed again with the stretches without room to tack that the depth check found (NO_ROOM), and timed again
        p_d, propose_note, propose_warn, cfg_d = propose_departure(cfg, wps, day)
        if p_d is not None:
            cfg = cfg_d
            if p_d != depart:
                progress.tell(f"Best departure with the room to tack on the way: {day_str(p_d)}.")
            depart = p_d
            wind_mod.for_departure(depart)
            legs = plan(cfg, wps, depart, a.grid, not a.no_depth)
    if a.propose and propose_note and not a.no_depth:
        # the bridges and cables are known only now, from the depth check: a proposed departure with too
        # little room under one is proposed again with them weighed, and the passage timed again
        brs = bridge_table(cfg.boat, legs)
        if _bridges_low(cfg.boat, brs, legs):
            p_d, propose_note, propose_warn, cfg_d = propose_departure(cfg, wps, day, brs)
            if p_d is not None and (p_d, cfg_d) != (depart, cfg):   # another departure, or the same motored more or less
                depart, cfg = p_d, cfg_d
                progress.tell(f"Best departure with the bridges on the way: {day_str(depart)}.")
                wind_mod.for_departure(depart)
                legs = plan(cfg, wps, depart, a.grid, not a.no_depth)
    propose_warn = propose_warn and final_warning(cfg, propose_warn, legs, depart, day)
    set_trip(depart, legs[-1].end)
    progress.step(STEP_AROUND)
    # The steps below only read the timed legs and wait mostly on web services: run them at once.
    with ThreadPoolExecutor(max_workers=5) as ex:
        # model vs NWS, wind against tide, fronts
        f_cc = None if a.no_crosscheck else ex.submit(crosscheck.run, cfg.boat, legs)
        f_br = None if a.no_depth else ex.submit(bridge_table, cfg.boat, legs)
        f_mt = None if a.no_depth else ex.submit(minus_tide_note, wps, legs, depart)
        f_sp = None if a.no_depth else ex.submit(shallow_pass_warnings, cfg.boat, legs)   # a shallow pass at low water
        f_an = ex.submit(shelter, cfg.boat, legs, a.shelter) if a.shelter > 0 else None
        # the tidal gates, then the hourly departures of the day timed against them
        f_gt = ex.submit(gates_and_window, cfg, wps, legs, depart, not a.no_window, not a.no_depth)
        # Environment Canada warnings of the Canadian marine areas the track crosses
        f_ec = ex.submit(ec_marine, legs)
        # the NWS advisories and warnings of the US marine zones the track crosses, while the boat is in them
        f_nw = ex.submit(nws_advisories, legs)
        # the departure and destination marinas and those along the way
        f_mr = ex.submit(marinas_on_route, cfg.boat, given, legs, a.marinas) if a.marinas > 0 else None
        # after sunset: how much motoring in light air would bring the boat in before it
        f_sm = None if a.night_ok or cfg.daylight_sog else ex.submit(sunset_motoring, cfg, wps, legs, depart)
        # on the tack and gybe stretches: which side of the rhumb line has the better current
        f_cs = ex.submit(current_sides, cfg.boat, legs, None if a.no_depth else a.grid)
        # Notices to Mariners on the track at passing time (on by default for now: the user watches how many come)
        f_nm = None if a.no_notices else ex.submit(notices_on_route, legs, reading)
        parts = {"the weather crosschecks": f_cc, "bridges": f_br, "anchorages": f_an, "the departure window": f_gt,
                 "marinas": f_mr, "weather warnings": f_nw, "Notices to Mariners": f_nm}
        progress.detail(lambda: (w := ", ".join(k for k, f in parts.items() if f and not f.done())) and f"waiting for {w}")
    cc_warns, cc_notes = f_cc.result() if f_cc else ([], [])
    bridges = f_br.result() if f_br else None
    ec_warns, ec_links, ec_notes = f_ec.result()
    nws_warns, nws_notes = f_nw.result()
    warns = warnings(cfg, wps, legs, depart, nws_warns + [w for w in a.warn if w not in nws_warns]
                     + ([propose_warn] if propose_warn else []) + ec_warns + cc_warns, bridges)
    warns += f_sp.result() if f_sp else []
    sp_notes = shallow_pass_notes(cfg.boat, legs) if f_sp else []   # deep enough there: the margin, as a note
    if bridges is not None:                    # the table shows only the crossings worth a look
        bridges = shown_bridges(bridges)
    # the notes say what the skipper needs to know, never how the times were worked out (the user, 2026-12-20):
    # that is in the Assumptions
    notes = a.note + ([propose_note] if propose_note else []) + nws_notes + ec_notes + cc_notes
    if gap := no_chart_note(legs):
        notes.insert(len(a.note), gap)
    for reach in (no_wind_note(legs), forecast_reach_note(legs)):
        if reach:
            notes.insert(len(a.note), reach)
    if f_mt and (mt := f_mt.result()):
        notes.append(mt)
    for x in sail_change_note(cfg.boat, legs):             # to act on: right after the notes asked for
        notes.insert(len(a.note), x)
    notes += auto_motor_note(cfg, legs)
    notes += sunset_motoring_note(f_sm.result() if f_sm else None)
    notes += line_notes(cfg.boat, legs)                    # a narrow pass on a line shallower than the minimum depth
    notes += stand_on_note(legs)                 # a narrow pass in Canadian waters: the stand-on rule
    notes += no_current_note(legs)               # steps with no current data: one note for them all
    notes += sp_notes
    notes += current_side_notes(f_cs.result())
    if (bt := cfg.boat).polar_missing:
        notes.insert(len(a.note), f"The polar file {bt.polar_missing} was not found: the times assume "
                                  f"{bt.avg_speed_under_sail_no_polar:g} kn under sail on every point of sail.")
    marine = marine_weather(a.zone, legs) + ec_links
    anchor = f_an.result() if f_an else None
    if anchor is not None and a.day:             # a day of a multi-day trip: the night's stop at its destination
        anchor["at_end"] = night_stop(cfg.boat, legs, anchor["hours"])
    gates, win = f_gt.result()
    # a shallow pass reached with too little water: the ways through it, first in the notes, before the
    # legs' (the user, 2026-12-23)
    LEAD_NOTES[:] = pass_options(cfg, wps, legs, depart, anchor)
    warns += pass_warnings(cfg.boat, gates, legs)          # the pilots' cautions for the passes on the route
    if none_text(cfg.boat, win):                           # no departure that day gets through a shallow pass or under a bridge
        warns.append(none_text(cfg.boat, win))
    try:
        mar = f_mr.result() if f_mr else None
    except Exception as ex:                     # the marinas are a convenience: never stop the plan
        mar = None
        notes.append(f"Marinas not listed: {ex}")
    if mn := marina_note(mar):
        notes.append(mn)
    notes += [n for n in common.STALE_NOTES if n not in notes]   # cached families due for a refresh by hand
    if common._wanted:                           # due data used as kept: who refreshes it?
        try:
            from . import prime
            if not prime.BACKGROUND_JOB.running() and prime.BACKGROUND_JOB.state().get("state") == "stopped":
                notes.append("Some data kept on this computer (charts, depths or station lists) is due to be fetched "
                             "again, and the background download that fetches it is stopped: ask for it to be started "
                             "again. This plan used the data as kept.")
        except Exception:
            pass
    warns += [w for w in common.stale_warnings() if w not in warns]   # kept data used past its refresh: server down
    warns += [w for w in common.due_warnings() if w not in warns]     # due data used as kept, overdue by > 10 %
    warns += [w for w in common.missing_warnings() if w not in warns]   # data a server did not give: made without
    assum = assumptions(cfg, a.shelter, no_wind=_no_wind_extent(legs), legs=legs)
    ntm = f_nm.result() if f_nm else None
    text = report(cfg, wps, legs, depart, warns, notes, anchor, marine, bridges, gates, win, mar,
                  show_legs=a.legs, assum=assum if a.assumptions else None, ntm=ntm, prompt=a.prompt)
    nonna = uses_nonna(legs)
    if nonna:                                  # the notice the licence of the CHS depth grid asks for
        from .chs import NONNA_NOTICE
        text += "\n\n" + NONNA_NOTICE
    from . import credits
    said = credits.of_plan(legs, common.PREDICTIONS_READ, bool(mar and marina_list(mar)))
    text += ("\n\n" + credits.CHS_TIDES_NOTICE if said["chs_tides"] else "") + "\n\n" + said["sources"]
    if a.pdf or a.map or a.verbose:            # in the log; with no file asked for, the text is the plan
        print(text)
    else:
        progress.tell(text)
    # when the forecasts used were fetched: the oldest answer, which a replan soon after reuses
    retrieved = common.forecast_retrieved() or started
    data = track_json(cfg, legs, depart, warns, notes, anchor, retrieved)
    data["marine_weather"] = marine
    data["steep_seas"] = list(crosscheck.STEEP) if f_cc else []   # marked on the chart
    data["prompt"] = a.prompt                   # the request the plan was made for, in the header
    data["day"] = a.day                         # the day of a trip of several days, after the title
    data["show_legs"] = a.legs                  # the Leg Details table on the map page and PDF too
    data["assumptions"] = assum                 # the Assumptions section, at the very end
    data["show_assumptions"] = a.assumptions    # only when asked (--assumptions); kept, for map.py --assumptions
    data["gates"] = gates
    data["pass_boxes"] = pass_boxes(cfg.boat, legs, gates)   # on the map: when each pass can be taken that day
    if ntm and (ntm["lines"] or ntm["failed"]):
        data["notices"] = ntm
    data["nonna"] = nonna                       # the page and the PDF then carry chs.NONNA_NOTICE
    data.update(said)                           # the sources line, and whether credits.CHS_TIDES_NOTICE goes with it
    data["window"] = window_json(cfg.boat, win)
    if bridges is not None:
        data["bridges"] = bridges_json(bridges)
    if mar is not None:
        data["marinas"] = {**mar, "rows": [{**x, "cells": marina_cells(x)} for x in marina_list(mar)]}
    progress.step(STEP_PAGES)
    if a.json or a.map or a.pdf:               # the map's wind arrows, kept with the track for a rebuild
        from .map import map_winds
        map_winds(data)
    if a.json:
        Path(a.json).write_text(json.dumps(data, indent=1), encoding="utf-8")
    out = {}
    if a.map or a.pdf:                         # the PDF is printed from the page (a temporary file without --map)
        from .map import build_map, write_outputs
        out = write_outputs(build_map(data, a.title), a.pdf, a.map)
    progress.finish()
    n = len(warns)
    progress.tell(f"Leave {day_str(depart)}, arrive {day_str(legs[-1].end)}. "
                  f"{f'{n} warning' + 's' * (n > 1) if n else 'No warnings'}.")
    if "pdf" in out:
        progress.tell(f"PDF: {out['pdf']}")
    if "html" in out:
        progress.tell(f"Map page: {out['html']}")


def _resume_fill() -> None:
    """After the plan: the chart fill started again if it was cut off (prime.resume_fill), so it does not
    slow the plan."""
    try:
        from . import prime
        if (r := prime.resume_fill()):
            progress.log(f"Chart fill: {r}")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        main()
    finally:
        progress.stop()
        _resume_fill()
