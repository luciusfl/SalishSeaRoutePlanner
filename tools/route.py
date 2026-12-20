"""Route time / ETA calculation per AGENTS.md "Passage planning".

Steps along each leg every STEP_NM. At each step, wind (tools.wind) and current (tools.currents)
are taken for the position and the time the boat gets there, then:
  - TWA inside the beat angle: tack at the beat angle (zig-zag formula below)
  - TWA beyond 150 deg: gybe at 150 deg
  - otherwise: sail the course at the polar speed
  boat speed = polar, less the wave loss; 1 min per tack or gybe;  zig-zag: sailed = D(sin o1 + sin o2)/sin(o1 + o2), VMG = bs x D/sailed
  SOG = sqrt(VMG² − cross-current²) + current component along the course
Three passes, so currents are looked up at the corrected passage times.

Then per leg: depth check (tools.depth) of the leg and, where it tacks or gybes, of every board of
the sailed track; minus-tide and bridge/cable clearance at passage time (tools.tides); sunrise/sunset.

CLI:
  python -m tools.route --depart "2026-12-17 08:30" 47.6803,-122.4100,Shilshole 47.9260,-122.6830,"Port Ludlow"
  python -m tools.route --date 2026-12-17 route.json      (depart at sunrise; JSON: {"waypoints": [...]})
Options: --json out.json (track and legs, for a map), --pdf plan.pdf (the plan to keep and
  email), --map out.html (the interactive map page, for the artifact page), --no-depth,
  --motor-below KN --motor-speed KN, --motor-sog KN (motor where the SOG under sail would fall below KN), --night-ok,
  --time-overhead PCT (every step takes PCT % longer: an easy pace; the ETA, departure window, gates
  and anchorage turn-offs all use the slower timing),
  --warn TEXT (repeatable; official advisories, crosscheck findings: listed first, above the table),
  --note TEXT (repeatable; extra notes after the leg notes),
  --zone PZZnnn (repeatable; link to that NWS marine zone forecast in the "Marine Weather" section under the warnings; the Environment Canada areas crossed are added there, with their warnings),
  --shelter NM (anchorages for shelter at most NM off the track by water, default 4; 0 = none)
  --marinas NM (marinas within NM of the track by water, with the departure and destination marinas; default 2; 0 = none)
  --find (find the route first with tools.pathfinder: the points given are start, via points, end)
  --no-crosscheck (skip tools.crosscheck: model vs NWS point forecast, SSCOFS vs stations,
  wind against tide, wind shifts; on by default, findings go to warnings and notes)
  --fresh (fetch every forecast again; else wind, NWS and SSCOFS catalog answers younger than 30 min are reused)
  --no-window (skip the Best departure window: the hourly departures of the day, each simulated again)
  --no-notices (leave out the Notices to Mariners on the track: on by default for now)
  --no-wind (ask no wind forecast: the whole passage timed at the boat's average speed under sail, as a plan
  beyond the forecasts; for tests, and plans far ahead)
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import crosscheck
from . import currents as cur_mod
from . import depth as depth_mod
from . import tides as tide_mod
from . import water
from . import wind as wind_mod
from .common import (FT_PER_M, clock, clock_span, set_trip, LOCAL_TZ, M_PER_NM, angle_diff, bearing_deg, destination, distance_m,
                     local_str, now_utc, osm_link, parse_time, points_along, sun_times, utf8_console)
from . import boat as boat_mod
from .anchorages import source_label as anch_source_label
from . import common
from .polar import load as load_polar

STEP_NM = 0.1
PASSES = 3
WIND_ROUND = 0.02          # deg; wind models are ~3 km, so nearby steps share one wind lookup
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
    slow: bool = False           # motored because under sail its SOG would fall below --motor-sog
    no_room: bool = False        # no room for the boards there (every lane crosses shallow water or land): motor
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


def motor_kn(base: float, tws: float, twa: float) -> float:
    """Speed under motor: the cruising speed less the share headwind_speed_loss_frac_under_motor gives for the
    wind's component against the course (tws·cos TWA); a wind abeam or from behind changes nothing."""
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
    U = max(0.0, wind_speed_kt) * 0.514444            # the full wind speed makes the waves, m/s
    F = 5.0 * 1.852                                    # fixed fetch: 5 nm, in km
    Ua = 0.71 * U ** 1.23                              # fetch-limited wave estimate
    Hs = 0.01616 * Ua * math.sqrt(F)
    activation = 1.0 - math.exp(-(max(0.0, wind_speed_kt - 5.0) / 5.0) ** 2)
    direction_factor = 0.35 + 0.65 * (1.0 + math.cos(math.radians(twa_deg))) / 2.0
    raw = k * Hs ** 1.5 * direction_factor * activation
    return cap * (1.0 - math.exp(-raw / cap))


def _no_wind_extent(legs) -> str:
    """"all" when no step of the passage has wind data, "part" when some have none, else ""."""
    nw = [s.wind_model == NO_WIND for l in legs for s in l.steps]
    return "all" if nw and all(nw) else "part" if any(nw) else ""


def no_wind_kn(polar=None) -> float:
    """The boat speed where there is no wind data: the boat file's avg_speed_under_sail_no_polar, or
    without it the polar's beam reach in 10 kn."""
    b = boat_mod.current()
    return b.avg_speed_under_sail_no_polar or (polar or load_polar(b)).speed(90, 10)


def sail(polar, tws: float, twd: float, course: float, motor_below: float | None, motor_speed: float | None):
    """(mode, sail_twa, factor, boat_kn, vmg) for one step; under sail the boat speed less the waves' share
    (sailing_wave_speed_loss at the TWA sailed)."""
    twa = abs(angle_diff(twd, course))
    if motor_below is not None and motor_speed and tws < motor_below:
        ms = motor_kn(motor_speed, tws, twa)
        return "motor", twa, 1.0, ms, ms
    b = boat_mod.current()
    max_twa = b.max_true_wind_angle_deg
    beat = polar.beat_angle(tws)
    if twa < beat:
        o1, o2, mode, a = beat - twa, beat + twa, "tack", beat
    elif twa > max_twa:
        g, psi = 180 - max_twa, 180 - twa
        o1, o2, mode, a = g - psi, g + psi, "gybe", max_twa
    else:
        bs = polar.speed(twa, tws) * (1.0 - sailing_wave_speed_loss(tws, twa))
        return "sail", twa, 1.0, bs, bs
    r1, r2 = math.radians(o1), math.radians(o2)
    factor = (math.sin(r1) + math.sin(r2)) / math.sin(r1 + r2)
    bs = polar.speed(a, tws) * (1.0 - sailing_wave_speed_loss(tws, a))
    return mode, a, factor, bs, bs / factor


# ================================================================ simulation

def build_legs(wps: list[Waypoint]) -> list[Leg]:
    legs = []
    for a, b in zip(wps, wps[1:]):
        d = distance_m(a.lat, a.lon, b.lat, b.lon) / M_PER_NM
        leg = Leg(a, b, bearing_deg(a.lat, a.lon, b.lat, b.lon), d)
        leg.narrow = next((p["name"] for p in pass_records() if p.get("line") and _on_line(a.lat, a.lon, p)
                           and _on_line(b.lat, b.lon, p)), "")
        pts = points_along(a.lat, a.lon, b.lat, b.lon, STEP_NM * M_PER_NM)
        for (la0, lo0), (la1, lo1) in zip(pts, pts[1:]):
            leg.steps.append(Step((la0 + la1) / 2, (lo0 + lo1) / 2, None,
                                  distance_m(la0, lo0, la1, lo1) / M_PER_NM))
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


def _wind_key(lat, lon):
    r = WIND_ROUND
    return round(lat / r) * r, round(lon / r) * r


NO_WIND = "none"          # the wind model of a step with no wind data: timed at the boat's average speed under sail
TIME_OVERHEAD = 0.0       # --time-overhead: every step takes this share longer (0.1 = 10 %)
MOTOR_SOG = 0.0           # --motor-sog: motor where the SOG under sail (current included) would fall below this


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


def simulate(legs: list[Leg], depart: datetime, motor_below=None, motor_speed=None, current_fn=None,
             motor_sog: float | None = None) -> None:
    """current_fn([(lat, lon, time)]) -> currents; default SSCOFS, else stations (cur_mod.currents_at).
    motor_sog: motor where the SOG under sail would fall below it (default MOTOR_SOG, --motor-sog)."""
    sog_floor = MOTOR_SOG if motor_sog is None else motor_sog
    current_fn = current_fn or cur_mod.currents_at
    polar = load_polar()
    steps = [s for leg in legs for s in leg.steps]
    wind_mod.fetch(sorted({_wind_key(s.lat, s.lon) for s in steps}))
    currents = [None] * len(steps)
    for p in range(PASSES):
        t = depart
        i = 0
        for leg in legs:
            for s in leg.steps:
                s.t = t
                w = wind_mod.wind_at(*_wind_key(s.lat, s.lon), t)
                if w is None:     # no wind data (beyond the forecasts, or none from Open-Meteo nor kept)
                    sp = no_wind_kn(polar)
                    s.tws, s.twd, s.gust, s.wind_model = 0.0, (leg.course + 90) % 360, None, NO_WIND
                    s.mode, s.sail_twa, s.factor, s.boat_kn, s.vmg = "sail", 90.0, 1.0, sp, sp
                else:
                    s.tws, s.twd, s.gust, s.wind_model = w.speed_kn, w.dir_from, w.gust_kn, w.model
                    s.mode, s.sail_twa, s.factor, s.boat_kn, s.vmg = sail(polar, s.tws, s.twd, leg.course,
                                                                          motor_below, motor_speed)
                if s.in_pass or (s.no_room and s.mode in ("tack", "gybe")):   # a narrow pass, or no room: motor, no boards
                    ms = motor_kn(motor_speed or boat_mod.current().motor_speed_kn, s.tws,
                                  abs(angle_diff(s.twd, leg.course)))
                    s.mode, s.factor, s.boat_kn, s.vmg = "motor", 1.0, ms, ms
                s.twa = abs(angle_diff(s.twd, leg.course))
                c = currents[i]
                s.cur_along = cur_mod.along_course(c, leg.course) if c else 0.0
                s.cur_speed, s.cur_set = (c.speed_kn, c.set_deg) if c else (None, None)
                s.cur_source = c.source if c else ("pending" if p == 0 else "none")
                s.sog = over_ground(s.vmg, c, leg.course)
                s.slow = False
                if sog_floor and s.mode != "motor" and s.sog < sog_floor:   # too slow under sail: motor
                    ms = motor_kn(motor_speed or boat_mod.current().motor_speed_kn, s.tws, s.twa)
                    s.mode, s.factor, s.boat_kn, s.vmg, s.slow = "motor", 1.0, ms, ms, True
                    s.sog = over_ground(s.vmg, c, leg.course)
                s.wave = sailing_wave_speed_loss(s.tws, s.sail_twa) if s.mode != "motor" else 0.0
                s.turns = turns_per_nm(s.mode, s.twa, s.sail_twa) * s.dist_nm
                s.dt_h = s.dist_nm / s.sog * (1 + TIME_OVERHEAD) + s.turns * TURN_MIN / 60
                t += timedelta(hours=s.dt_h)
                i += 1
        if p < PASSES - 1:
            currents = current_fn([(s.lat, s.lon, s.t + timedelta(hours=s.dt_h / 2)) for s in steps])


# ================================================================ checks

def _headings(zig: list[Step], course: float):
    """(h1, h2, o1, o2) for tack/gybe steps: the two headings (wind and sailed TWA averaged by distance)
    and their offsets from the course in radians; None if they don't straddle the course."""
    u = sum(math.sin(math.radians(s.twd)) * s.dist_nm for s in zig)
    v = sum(math.cos(math.radians(s.twd)) * s.dist_nm for s in zig)
    twd = math.degrees(math.atan2(u, v)) % 360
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
        la, lo = destination(la, lo, h, d * M_PER_NM)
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


def zigzag(leg: Leg, grid: str | None) -> None:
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
            p0 = destination(leg.a.lat, leg.a.lon, leg.course, ps * M_PER_NM)
            p1 = destination(leg.a.lat, leg.a.lon, leg.course, pe * M_PER_NM) if pe < leg.dist_nm - 1e-6 \
                else (leg.b.lat, leg.b.lon)
            tries = [t for e1, e2 in _lanes() for t in ((h1, h2, o1, o2, e1, e2), (h2, h1, o2, o1, e2, e1))]
            first = z = None
            for a1, a2, q1, q2, e1, e2 in tries if grid else tries[:1]:
                path, turns = _zig_path(p0, pe - ps, a1, a2, q1, q2, e1, e2, p1)
                blocked, why = [], []
                if grid:
                    for i, (pa, pb) in enumerate(zip(path, path[1:])):
                        r = depth_mod.check_leg(pa[0], pa[1], pb[0], pb[1], grid=grid)
                        if r.status in ("FAIL", "UNDECIDED"):
                            blocked.append(i)
                            link = osm_link(pa[0], pa[1], "Board start")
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


def check(leg: Leg, grid: str) -> None:
    r = depth_mod.check_leg(leg.a.lat, leg.a.lon, leg.b.lat, leg.b.lon, grid=grid)
    leg.depth = {"status": r.status, "reasons": r.reasons, "grid_min_ft": r.grid_min_ft_mllw,
                 "chart": r.decision_chart, "summary": r.summary()}
    # FAIL / UNDECIDED: a warning (warnings()), not a note as well
    # NO CHART DATA (Canadian chart service down, or outside every chart): one note for the route

    mid = leg.steps[len(leg.steps) // 2]
    tide = tide_mod.tide_at(mid.lat, mid.lon, mid.t)
    if tide and tide.datum == "MLLW" and tide.height_ft < 0:
        leg.notes.append(f"Minus tide {tide.height_ft:.1f} ft at {local_str(mid.t)}: depths {abs(tide.height_ft):.1f} ft "
                         f"less than charted" + (f" (grid minimum {r.grid_min_ft_mllw + tide.height_ft:.1f} ft)"
                                                 if r.grid_min_ft_mllw is not None else ""))
    for c in r.clearances:                     # the table is built for the whole route: bridge_table()
        f = c.get("frac")
        f = 0.5 if f is None else f
        leg.crossings.append({**c, "lat": leg.a.lat + f * (leg.b.lat - leg.a.lat),
                              "lon": leg.a.lon + f * (leg.b.lon - leg.a.lon)})


MERGE_M = 300          # crossings of the same type closer than this are one structure (several chart scales)


def bridge_table(legs) -> list[dict]:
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
    air = boat_mod.current().air_draft_ft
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
               "chart": best["chart"], "ref": None, "ref_ft": None, "tide_ft": None, "tide_station": None,
               "clearance_ft": None, "margin_ft": tide_mod.BRIDGE_MARGIN_FT, "air_ft": air, "gap_ft": None,
               "status": "NOT CHARTED"}
        if blocked:
            # no way under it (a pontoon with no opening, a low approach, a gangway): bridges.json no_passage
            row.update(status="NO PASSAGE", why=blocked["no_passage"])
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
            tide = tide_mod.tide_at(best["lat"], best["lon"], s.t)
            if tide and tide.datum != "MLLW":
                # Canadian waters: clearance above HHWLT, the CHS tide above chart datum, both from CHS
                try:
                    dat = tide_mod.chs_datums(best["lat"], best["lon"])
                    clear = low + dat["HHWLT"] - tide.height_ft - tide_mod.BRIDGE_MARGIN_FT
                    row.update(ref="HHWLT", ref_ft=dat["HHWLT"], ref_station=dat["station"],
                               tide_ft=round(tide.height_ft, 1), tide_station=tide.station,
                               clearance_ft=round(clear, 1), gap_ft=round(clear - air, 1),
                               status="OK" if clear > air else "TOO LOW")
                except LookupError:
                    row["status"] = "BY HAND"
            elif not tide:
                row["status"] = "BY HAND"
            else:
                try:
                    dat = tide_mod.datums(best["lat"], best["lon"], need=("MHW", "MLLW"))
                    clear = low + dat["MHW"] - tide.height_ft - tide_mod.BRIDGE_MARGIN_FT
                    row.update(ref="MHW" if rec else "MHW (assumed)", ref_ft=dat["MHW"], ref_station=dat["station"],
                               tide_ft=round(tide.height_ft, 1), tide_station=tide.station,
                               clearance_ft=round(clear, 1), gap_ft=round(clear - air, 1),
                               status="OK" if clear > air else "TOO LOW")
                except LookupError:
                    row["status"] = "BY HAND"
        opens = row["type"] == "bridge" and (_opens(cat) or _opens((rec or {}).get("kind")))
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
        try:
            _bridges = json.loads((common.CACHE_DIR / "bridges.json").read_text(encoding="utf-8"))["bridges"]
        except (OSError, ValueError, KeyError):
            _bridges = []
        for r in _bridges:                     # the pilot's figure as published ({value, unit}); feet worked out here
            for k in ("closed", "open"):
                if isinstance(r.get(k), dict):
                    r[f"{k}_ft"] = round(as_ft(r[k]), 1)
    return _bridges


def as_ft(figure: dict) -> float:
    """A published height {"value", "unit": "ft" or "m"} in feet."""
    return figure["value"] * (FT_PER_M if figure["unit"] == "m" else 1.0)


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
    pad = max_m / 111320
    if not (box[0] - pad <= lat <= box[2] + pad
            and box[1] - pad / max(0.1, math.cos(math.radians(lat))) <= lon <= box[3] + pad / max(0.1, math.cos(math.radians(lat)))):
        return False
    kx = 111320 * math.cos(math.radians(lat))
    for a in areas:
        if point_in_rings(lat, lon, a):
            return True
        for ring in a:
            for (x1, y1), (x2, y2) in zip(ring, ring[1:]):
                ax, ay = (x1 - lon) * kx, (y1 - lat) * 111320
                bx, by = (x2 - lon) * kx, (y2 - lat) * 111320
                dx, dy = bx - ax, by - ay
                u = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
                if math.hypot(ax + u * dx, ay + u * dy) <= max_m:
                    return True
    return False


_boxes: dict = {}          # id(areas) → (south, west, north, east), for _near_area
_passes: list | None = None


def line_legs(legs) -> dict:
    """The legs on the stored line of a narrow pass (a passes.json line with line_depth_ft, both ends on
    it) that the boat may take there (line_depth_ft at least draft + pass margin, as the path finder
    opens it): {pass name: (record, legs)}. These are checked against the line's depth, not the
    minimum depth."""
    need = boat_mod.current().pass_depth_ft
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


def sunset_motoring(wps, legs, depart, motor_below=None, motor_speed=None) -> dict | None:
    """When the passage arrives after sunset (at the destination, on the arrival day), the least motoring
    in light air that brings it in before sunset: the lowest --motor-sog threshold (to 0.1 kn, bisection,
    each try timed again on the same waypoints) whose ETA is at or before sunset. {sog, hours, nm, kn,
    arrive, sunset}, or {possible: False, arrive, sunset} when even motoring wherever sailing is slower
    than motoring arrives after it; None when the plan already arrives before sunset."""
    end = legs[-1].end
    day = end.astimezone(LOCAL_TZ).date()
    srise, sset = sun_times(wps[-1].lat, wps[-1].lon, day)
    if end < srise:                             # after midnight, before dawn: the evening before is the sunset missed
        _, sset = sun_times(wps[-1].lat, wps[-1].lon, day - timedelta(days=1))
    if end <= sset:
        return None

    def run(thr):
        alt = build_legs(wps)
        simulate(alt, depart, motor_below, motor_speed, motor_sog=thr)
        return alt

    try:
        hi_legs = run(SUNSET_SOG_MAX)
        if hi_legs[-1].end > sset:
            return {"possible": False, "arrive": hi_legs[-1].end, "sunset": sset}
        lo, hi = MOTOR_SOG, SUNSET_SOG_MAX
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
        return [f"Even motoring wherever sailing is slower, the boat arrives at {clock(r['arrive'])}, after "
                f"sunset ({clock(r['sunset'])}): this passage is longer than the daylight."]
    return [f"Arriving before sunset ({clock(r['sunset'])}) needs about {r['hours']:.1f} h of motoring "
            f"({r['nm']:.1f} nm at {r['kn']}) because of light wind or foul current: motor wherever the speed over ground "
            f"under sail falls below {r['sog']:g} kn; the ETA is then {clock(r['arrive'])}."]


def slow_motor_note(legs) -> list[str]:
    """One note for the stretches motored by --motor-sog, where sailing would make less than that over ground."""
    ss = [s for l in legs for s in l.steps if s.slow]
    if not ss:
        return []
    nm, h = sum(s.dist_nm for s in ss), sum(s.dt_h for s in ss)
    first = next(l for l in legs if any(s.slow for s in l.steps))
    last = next(l for l in reversed(legs) if any(s.slow for s in l.steps))
    where = (f"{first.a.name or 'start'} → {first.b.name or 'end'}" if first is last else
             f"between {first.a.name or 'start'} and {last.b.name or 'end'}")
    return [f"Motored {nm:.1f} nm ({h:.1f} h, {where}) at {_kn_range([s.boat_kn for s in ss])}, where under sail "
            f"the speed over ground, current included, would fall below {MOTOR_SOG:g} kn."]


def wave_note(legs) -> list[str]:
    """One note for the time the waves cost under sail (sailing_wave_speed_loss), when a minute or more: the
    largest share lost, where and in what wind, and the minutes in all. Only the steps passed within
    crosscheck.LOW_CONF_DAYS of now: a wind forecast further ahead is of low confidence, and so the waves
    it raises (they are still in the timing)."""
    extra, top = 0.0, None
    soon = now_utc() + timedelta(days=crosscheck.LOW_CONF_DAYS)
    for l in legs:
        for s in l.steps:
            if s.wave <= 0 or s.mode == "motor" or s.t > soon:
                continue
            calm = over_ground(s.vmg / (1.0 - s.wave), _step_current(s), l.course)   # the SOG without the waves' loss
            extra += s.dt_h - s.turns * TURN_MIN / 60 - s.dist_nm / calm * (1 + TIME_OVERHEAD)
            if top is None or s.wave > top[0]:
                top = (s.wave, l, s)
    if top is None or extra * 60 < 1:
        return []
    w, l, s = top
    return [f"Waves slow the boat under sail by up to {w:.0%} ({l.a.name or 'start'} → {l.b.name or 'end'}, "
            f"{s.tws:.0f} kn at {s.sail_twa:.0f}° true wind angle): about {round(extra * 60)} min in all."]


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


def turn_note(legs) -> list[str]:
    """One note: how many tacks and gybes the passage needs (turn_count), and the time they add at
    TURN_MIN each."""
    count = turn_count(legs)
    n = count["tack"] + count["gybe"]
    if not n:
        return []
    what = " and ".join(f"{k} {w}{'s' if k > 1 else ''}" for k, w in ((count["tack"], "tack"), (count["gybe"], "gybe")) if k)
    return [f"About {what} (boards reaching {TURN_LANE_NM:g} nm either side of the rhumb line), "
            f"{TURN_MIN:g} min each: about {round(n * TURN_MIN)} min."]


def assumptions(night_ok: bool, motor_below=None, motor_speed=None, shelter_nm: float = SHELTER_NM,
                no_wind: str = "") -> list[str]:
    """The plan's Assumptions section, at the very end: what the times and checks take for granted, with this
    run's own settings (boat file, --motor-sog, --time-overhead, --motor-below) filled in; one line each."""
    b = boat_mod.current()
    pol = load_polar(b)
    motor = motor_speed or b.motor_speed_kn
    if b.polar_filename and not b.polar_missing:
        beats = [pol.beat_angle(t) for t in range(6, 21, 2)]
        beat = f"{min(beats):.0f}–{max(beats):.0f}°"
        speed = "Boat speed from the polar, for the forecast wind where and when the boat passes."
    else:
        beat = f"{b.beat_angle_deg:g}°"
        speed = f"Boat speed {b.avg_speed_under_sail_no_polar:g} kn under sail on every point of sail."
    mx = f"{b.max_true_wind_angle_deg:g}°"
    out = [speed,
           f"Tacking at {beat}, gybing at {mx} true wind angle, {TURN_MIN:g} min a turn; "
           "timed by distance made good.",
           "Waves slow the boat under sail: up to 35%, most into the waves (about 11% on a beat in 20 kn)."]
    if no_wind == "all":           # no wind anywhere: the polar, the turns and the waves don't come into it
        out = [f"No wind data: {no_wind_kn(pol):g} kn under sail, constant, without tacks, gybes or waves."]
    elif no_wind:
        out.append(f"No wind data: {no_wind_kn(pol):g} kn under sail, constant, without tacks, gybes or waves, where there is no forecast.")
    if MOTOR_SOG:
        out.append(f"Motoring at {motor:g} kn where the speed over ground under sail falls below {MOTOR_SOG:g} kn.")
    if motor_below:
        out.append(f"Motoring at {motor:g} kn in less than {motor_below:g} kn of wind.")
    out += [f"Motoring at {motor:g} kn in narrow passes and where there is no room to tack; slower into a headwind.",
            "Current along the course adds or takes off; across it, the boat points up into it, at some loss."]
    if TIME_OVERHEAD:
        out.append(f"Every stretch timed {TIME_OVERHEAD:.0%} longer, for an easy pace.")
    out += [f"Every course line keeps {b.min_depth_ft:g} ft at MLLW; pass lines keep "
            f"{b.draft_ft + b.pass_margin_ft:g} ft.",
            "Bridge clearance: the charted height, plus the room the tide leaves when passing, less "
            f"{tide_mod.RESIDUAL_FT:g} ft for the water standing above the prediction and {tide_mod.SWELL_CHART_FT:g} ft "
            "for swell and chart error.",]
    if shelter_nm:
        out.append(f"Shelter: reached at 5 kn, rated for a 12 h stay, {b.anchor_depth_ft:g} ft at the lowest tide.")
    if not night_ok:
        out.append("Depart after sunrise, arrive before sunset.")
    return out


def current_sides(legs, grid: str | None) -> list[dict]:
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
                        p = destination(s.lat, s.lon, (leg.course + turn) % 360, d * M_PER_NM)
                        ok = (depth_mod.check_leg(s.lat, s.lon, *p, grid=grid).status == "PASS" if grid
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


def line_notes(legs) -> list[str]:
    """One note per narrow pass taken on a stored line that keeps less than the minimum depth, and one per
    pass timed under motor (the boat motors through every narrow pass)."""
    b = boat_mod.current()
    motor = {}
    for s in (s for l in legs for s in l.steps):
        if s.in_pass and s.mode == "motor":
            nm, kns = motor.get(s.in_pass, (0.0, []))
            motor[s.in_pass] = (nm + s.dist_nm, kns + [s.boat_kn])
    room = {}
    for l in legs:
        ss = [s for s in l.steps if s.no_room and not s.in_pass and s.mode == "motor"]
        if ss:
            room[f"{l.a.name or 'start'} → {l.b.name or 'end'}"] = (sum(s.dist_nm for s in ss), [s.boat_kn for s in ss])
    return [f"{name}: {nm:.1f} nm timed under motor at {_kn_range(kns)} on the straight line through the pass."
            for name, (nm, kns) in motor.items()] + [
            f"{name}: {nm:.1f} nm timed under motor at {_kn_range(kns)} on the straight line, where there is no room to tack or gybe."
            for name, (nm, kns) in room.items()] + [f"{name}: taken on the line through the pass, which keeps {p['line_depth_ft']:g} ft at MLLW: less than "
            f"the {b.min_depth_ft:g} ft kept elsewhere, at least the {b.pass_depth_ft:g} ft (draft + "
            f"{b.pass_margin_ft:g} ft) a narrow pass needs."
            for name, (p, ls) in line_legs(legs).items() if p["line_depth_ft"] < b.min_depth_ft]


def _on_line(lat: float, lon: float, p: dict, max_m: float = 15) -> bool:
    """True if the point lies on the pass's stored line (its waypoints and the legs between them)."""
    pts = p.get("line") or []
    kx = 111320 * math.cos(math.radians(lat))
    for (y1, x1), (y2, x2) in zip(pts, pts[1:]):
        ax, ay, bx, by = (x1 - lon) * kx, (y1 - lat) * 111320, (x2 - lon) * kx, (y2 - lat) * 111320
        dx, dy = bx - ax, by - ay
        u = max(0.0, min(1.0, -(ax * dx + ay * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
        if math.hypot(ax + u * dx, ay + u * dy) <= max_m:
            return True
    return False


def pass_records() -> list[dict]:
    """The passes of .cache/passes.json (written by hand), read once per run; [] if unreadable."""
    global _passes
    if _passes is None:
        try:
            _passes = json.loads((common.CACHE_DIR / "passes.json").read_text(encoding="utf-8"))["passes"]
        except (OSError, ValueError, KeyError):
            _passes = []
    return _passes


PASS_STRONG_KN = 2.0   # a caution "strong" applies from this current at passing; "ebb" and "flood" from PASS_PHASE_KN
PASS_PHASE_KN = 1.0


def _caution_applies(when: str, cur: dict | None) -> bool:
    if when == "always":
        return True
    if not cur:
        return False
    if when in ("ebb", "flood") and cur.get("phase"):     # a NOAA station names the phase
        return cur["phase"] == when and cur["kn"] >= PASS_PHASE_KN
    return cur["kn"] >= PASS_STRONG_KN                   # "strong", or a CHS station (no phase)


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


def pass_warnings(gates: list[dict] | None, legs) -> list[str]:
    """One warning per pass of .cache/passes.json the route goes through, with the pilots' cautions
    that apply then (always; strong current; on the ebb or flood): a tidal gate (tools/gates.py) with
    its current at passing and the slacks around it; a pass without a station on its stored line
    (Step.in_pass) or by its area (a step within PASS_NEAR_M), with its "always" cautions. None for a pass whose cautions don't apply."""
    from . import gates as gates_mod
    recs = {p["name"]: p for p in pass_records()}
    out = []
    for g in gates or []:
        p = recs.get(g["name"])
        cs = [c for c in (p or {}).get("cautions", []) if _caution_applies(c["when"], g["current"])]
        if cs:
            out.append(f"{g['name']} ({gates_mod.hm(g['t'])}): {gates_mod.current_text(g)}; slack "
                       f"{gates_mod.hm(g['slack_before'])} and {gates_mod.hm(g['slack_after'])}. {_quotes(cs)}")
    for p in recs.values():
        if "gate" in p:
            continue
        cs = [c for c in p.get("cautions", []) if c["when"] == "always"]
        inside = [s for l in legs for s in l.steps if cs and (s.in_pass == p["name"] or (
            "areas" in p and _near_area(s.lat, s.lon, p["areas"], PASS_NEAR_M)))]   # on its line, or by its area
        if inside:
            when = clock(inside[0].t) if inside[0].t == inside[-1].t else clock_span(inside[0].t, inside[-1].t)
            out.append(f"{p['name']} ({when}): {_quotes(cs)}")
    return out


_pass_tides: dict = {}        # (pass, day) -> [(time, tide ft)] every 10 min: shared by the plan and its departure window


def shallow_pass_check(legs) -> list[dict]:
    """The passes of .cache/passes.json with a least depth that the track goes through (a step within
    PASS_NEAR_M of one of its areas), each {name, t0, t1, least, tide_need, at, ok, spans, no_tide}:
    ok is False when its least depth + the predicted tide falls short of draft + anchorage margin at
    passing time or within PASS_SOON_H of it (the ETA is not that exact); at the lowest tide while
    passing; spans the times of that day when the water is too shallow."""
    need = boat_mod.current().anchor_depth_ft
    out = []
    for p in pass_records():
        if "least_depth_ft" not in p or "areas" not in p:
            continue
        inside = [s for l in legs for s in l.steps if _near_area(s.lat, s.lon, p["areas"], PASS_NEAR_M)]
        if not inside:
            continue
        mid = inside[len(inside) // 2]
        least = p["least_depth_ft"]
        tide_need = need - least
        t0, t1 = inside[0].t, inside[-1].t
        day = t0.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        key = (p["name"], day)
        if key not in _pass_tides:
            samples = []
            for k in range(0, 24 * 6 + 1):
                t = day + timedelta(minutes=10 * k)
                tide = tide_mod.tide_at(mid.lat, mid.lon, t)
                if tide is None:
                    break
                samples.append((t, tide.height_ft))
            _pass_tides[key] = samples
        samples = _pass_tides[key]
        c = {"name": p["name"], "datum": p["datum"], "t0": t0, "t1": t1, "least": least, "tide_need": tide_need,
             "lat": mid.lat, "lon": mid.lon,
             "no_tide": not samples, "ok": True, "at": None, "spans": []}
        if samples:
            low = [(t, h) for t, h in samples if h < tide_need]
            c["ok"] = not any(t0 - timedelta(hours=PASS_SOON_H) <= t <= t1 + timedelta(hours=PASS_SOON_H) for t, _ in low)
            c["at"] = min((h for t, h in samples if t0 - timedelta(minutes=10) <= t <= t1 + timedelta(minutes=10)), default=None)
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


def shallow_pass_warnings(legs) -> list[str]:
    """A warning for each pass of shallow_pass_check that is too shallow at passing (or has no tide
    prediction), with the tide it needs and when on that day the water is too shallow. No warning
    when the water is deep enough."""
    b = boat_mod.current()
    need = b.anchor_depth_ft
    who = b.vessel_name or b.name
    out = []
    for c in shallow_pass_check(legs):
        if c["no_tide"]:
            out.append(f"{c['name']} ({clock_span(c['t0'], c['t1'])}): charted {c['least']:.1f} ft at {c['datum']}, under the "
                       f"{need:.0f} ft {who} needs; no tide prediction here: check the tide before passing.")
            continue
        if c["ok"]:
            continue
        when = too_shallow_when(c["spans"])
        at = c["at"]
        now = (f"the tide then is {at:+.1f} ft, so {c['least'] + at:.1f} ft of water" if at is not None else "")
        out.append(f"{c['name']} ({clock_span(c['t0'], c['t1'])}): not passable at low water. Charted {c['least']:.1f} ft at "
                   f"{c['datum']}; {who} needs {need:.0f} ft (draft {b.draft_ft:g} ft + {b.anchorage_margin_ft:g} ft), "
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


PASS_BOX_DIFF_KN = 0.5     # a pass box adds the station's current where it differs from the plan's by this


def pass_boxes(legs, gates) -> list[dict]:
    """A box for the map at each pass on the route that can be taken only part of the day (the user's
    rule, 2026-12-19): a shallow pass of .cache/passes.json, the times of the passing day with enough
    water for draft + anchorage margin; a narrow tidal gate (radius gates.NARROW_GATE_NM or less, as
    Deception Pass), the current along the course at passing (+ fair, − foul) that the plan was timed
    with, as the map's arrows show, with the station's own figure where it differs (the user's rule,
    2026-12-19), and the station's slack times of that day. So the skipper sees what a delay costs.
    Each {name, lat, lon, passed, kind, lines}."""
    out = []
    for c in shallow_pass_check(legs):
        if c["no_tide"]:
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
    steps = [st for l in legs for st in l.steps]

    def kn(v):                                 # + fair, − foul; 0.0 at slack, unsigned
        return f"{v:+.1f} kn" if abs(v) >= 0.05 else "0.0 kn"
    for g in gates or []:
        if not g.get("narrow") or g.get("slacks") is None:
            continue
        t = datetime.fromisoformat(g["t"])
        # the current the plan timed with at the pass (SSCOFS where it covers), as the map's arrows show;
        # the station's own figure beside it where the two differ by PASS_BOX_DIFF_KN or in direction
        st = min(steps, key=lambda x: abs((x.t - t).total_seconds())) if steps else None
        c = g.get("current")
        sta = c["along"] if c else None
        now = st.cur_along if st is not None and st.cur_source else sta
        txt = ""
        if now is not None:
            txt = f" · {kn(now)}"
            if sta is not None and st is not None and st.cur_source and (
                    abs(now - sta) >= PASS_BOX_DIFF_KN or (now * sta < 0 and min(abs(now), abs(sta)) >= 0.1)):
                txt += f" (station {kn(sta).removesuffix(' kn')})"
        slacks = ", ".join(clock(datetime.fromisoformat(x)) for x in g["slacks"]) or "none that day"
        out.append({"name": g["name"], "lat": g["lat"], "lon": g["lon"], "kind": "slack", "passed": clock(t),
                    "lines": [f"{g['name']} · passing at {clock(t)}{txt}", f"Slack: {slacks}"]})
    return out


def shallow_pass_notes(legs) -> list[str]:
    """A note for each shallow pass of shallow_pass_check that is deep enough at passing (the user's rule,
    2026-12-18: little water under the keel there, a maintained depth that may have silted, so the margin is
    worth knowing even when there is no warning): the tide and the water under the keel at passing, the
    time that day with enough water around the passing, and the nearest high water."""
    b = boat_mod.current()
    out = []
    for c in shallow_pass_check(legs):
        if c["no_tide"] or not c["ok"] or c["at"] is None:
            continue                            # no tide or too shallow: the warning says it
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
                   f"at least {c['at']:+.1f} ft: {water:.1f} ft of water, {water - b.draft_ft:.1f} ft under the keel. Enough "
                   f"water {span} (tide above {c['tide_need']:+.1f} ft)"
                   + (f"; high water {clock(hw[0])}, {hw[1]:+.1f} ft." if hw else "."))
    return out

def minus_tide_note(wps, legs, depart: datetime) -> str | None:
    """One note on minus tides on the day(s) of the trip (local calendar days from departure to
    arrival), at every tide station nearest by water to the route: each low water under 0 ft and by
    how much. None when there is no minus tide: that needs no note."""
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
    if not stations:
        return None
    fmt = lambda t: t.astimezone(LOCAL_TZ).strftime("%a %d %b %H:%M")
    days = d0.strftime("%a %d %b") + ("" if d1 == d0 else " – " + d1.strftime("%a %d %b"))
    minus = [(h, t, st) for st in stations for t, h in st["lows"] if h < 0]
    if minus:
        items = "; ".join(f"{st['station']} {h:.1f} ft ({abs(h):.1f} ft below {st['datum']}) at {fmt(t)}"
                          for h, t, st in sorted(minus, key=lambda x: x[1]))
        h, t, st = min(minus, key=lambda x: x[0])
        return (f"Minus tide on the day(s) of the trip ({days}), predicted: {items}. Lowest {h:.1f} ft at "
                f"{st['station']}, {fmt(t)}: depths there are {abs(h):.1f} ft less than charted, and more if the "
                f"water stands below the prediction.")
    return None


def bridge_name(r: dict) -> str:
    return r["name"] or ("Overhead cable" if r["type"] == "cable" else (r["category"] or "bridge").capitalize())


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
        link = f"[{bridge_name(r)}]({osm_link(r['lat'], r['lon'], bridge_name(r))})"
        gap = (f"**{r['gap_ft']:+.1f} ft**" if r["gap_ft"] is not None else r["status"].lower())
        refc = r["ref"] if r.get("ref") in ("lake level", "floating") else f"{f(r['ref_ft'])}{tag(r)}"
        marg = f"−{r['margin_ft']:.0f} ft" if r["margin_ft"] else "–"
        charted = f(r['charted_ft']) + (f" ({r['charted_src']})" if r.get("charted_src") else "")
        out.append(f"| {link} | {local_str(r['time'])} | {charted} | {refc} "
                   f"| {f(r['tide_ft'], '{:+.1f} ft')} | {marg} | {f(r['clearance_ft'])} | {r['air_ft']:.0f} ft | {gap} |")
    out += [""] + [f"- {r['remark']}" for r in rows if r.get("remark")]
    return out + [""]


# ================================================================ report

def _vec_mean_dir(steps, attr_speed, attr_dir, weight):
    u = sum(getattr(s, attr_speed) * math.sin(math.radians(getattr(s, attr_dir))) * weight(s) for s in steps)
    v = sum(getattr(s, attr_speed) * math.cos(math.radians(getattr(s, attr_dir))) * weight(s) for s in steps)
    return math.degrees(math.atan2(u, v)) % 360


def heading_text(leg: Leg) -> str:
    """The magnetic heading for the leg. Sailed straight: the heading to steer, the course corrected
    for the cross-current (time-weighted mean over the steps). With tacks or gybes: the rhumb line's,
    as how the boards will really be sailed is not known in advance."""
    from . import magvar
    mid = leg.steps[len(leg.steps) // 2]
    mag = lambda h: f"{magvar.magnetic(h, mid.lat, mid.lon, mid.t):03.0f}°M"
    if any(s.mode in ("tack", "gybe") for s in leg.steps):
        return mag(leg.course)
    u = v = 0.0
    for s in leg.steps:
        d = 0.0
        if s.cur_speed and s.boat_kn > 0:
            cross = s.cur_speed * math.sin(math.radians(s.cur_set - leg.course))
            d = math.degrees(math.asin(max(-1.0, min(1.0, cross / s.boat_kn))))
        h = math.radians(leg.course - d)
        u, v = u + math.sin(h) * s.dt_h, v + math.cos(h) * s.dt_h
    return mag(math.degrees(math.atan2(u, v)) % 360)


def leg_summary(leg: Leg) -> dict:
    st = leg.steps
    hrs = sum(s.dt_h for s in st)
    w = lambda s: s.dt_h / hrs
    mean = lambda f: sum(f(s) * w(s) for s in st)
    modes = sorted({s.mode for s in st})
    used = {m for s in st for m in s.wind_model.split("/")}
    models = "/".join(m for m in ("HRRR", "RRFS", "GFS") if m in used) or ("no wind data" if NO_WIND in used else "")
    ws = [s for s in st if s.wind_model != NO_WIND]          # the steps with wind data
    ww = sum(s.dt_h for s in ws)
    if ws:
        lo_twa, hi_twa = round(min(s.twa for s in ws)), round(max(s.twa for s in ws))
        twa = f"{lo_twa}°" if lo_twa == hi_twa else f"{lo_twa}–{hi_twa}°"
        wind = (f"{sum(s.tws * s.dt_h for s in ws) / ww:.0f} kn from {_vec_mean_dir(ws, 'tws', 'twd', lambda s: s.dt_h / ww):03.0f}°"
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
        "twa": twa + (f" ({', '.join(m for m in modes if m != 'sail')})" if modes != ["sail"] else ""),
        "boat_kn": mean(lambda s: s.boat_kn),
        "vmg": mean(lambda s: s.vmg),
        "cur_along": mean(lambda s: s.cur_along),
        "cur_source": ", ".join(sorted({s.cur_source.split(' run')[0].split(' (')[0] for s in st})),
        "sog": leg.dist_nm / hrs,
    }


def no_current_note(legs) -> list[str]:
    """One note for all the steps with no current data (outside SSCOFS's range and no station within 10 km):
    how far in all, and from which leg to which (current stronger than boat speed is a warning instead)."""
    total = sum(s.dist_nm for l in legs for s in l.steps)
    hit = [(l, sum(s.dist_nm for s in l.steps if s.cur_source == "none")) for l in legs]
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
        return ecmarine.route_warnings(pts)
    except Exception as ex:
        return [], [], [f"Environment Canada marine forecasts could not be read ({str(ex)[:60]}): check them before leaving."]


def marine_weather(zones: list[str]) -> list[dict]:
    """The NWS marine forecast of each zone on the route, in order: [{"zone", "name", "url"}], for the
    "Marine Weather" section under the warnings."""
    return [{"zone": z, "name": NWS_ZONES.get(z, ""), "url": NWS_ZONE_URL.format(z=z.lower())}
            for z in dict.fromkeys(z.strip().upper() for z in zones)]


def day_str(t: datetime) -> str:
    """Local time for the plan's header: "Thu 17 Dec, 08:00 PST"."""
    return t.astimezone(LOCAL_TZ).strftime("%a %d %b, %H:%M %Z")


def dark_note(end, arrive) -> str:
    """"sunrise at 07:52 PST" for an arrival before sunrise, "sunset at 16:23 PST" for one after
    sunset, both on the arrival day at the destination; "" for an arrival in daylight. Shown next to
    the ETA instead of a warning."""
    rise, sset = sun_times(end.lat, end.lon, arrive.astimezone(LOCAL_TZ).date())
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


def warnings(wps, legs, depart, night_ok: bool, extra: list[str] | None = None,
             bridges: list[dict] | None = None) -> list[str]:
    """Things the skipper must see before the table: given ones (advisories, crosschecks) first,
    then the ones found here (departure before sunrise, strong wind and gusts, depth failures, air
    draft, no progress). An arrival in the dark is shown next to the ETA, not here."""
    out = list(extra or [])
    arrive = legs[-1].end
    rise, _ = sun_times(wps[0].lat, wps[0].lon, depart.astimezone(LOCAL_TZ).date())
    if not night_ok and depart < rise:
        out.append(f"Departure is before sunrise ({local_str(rise)}).")
    leg_of = {id(s): l for l in legs for s in l.steps}
    where = lambda s: f"{leg_of[id(s)].a.name or 'start'} → {leg_of[id(s)].b.name or 'end'}"
    steps = [s for l in legs for s in l.steps]
    strong = [s for s in steps if s.tws > STRONG_WIND_KN]
    if strong:
        top = max(strong, key=lambda s: s.tws)
        out.append(f"Wind above {STRONG_WIND_KN:.0f} kn for {sum(s.dist_nm for s in strong):.1f} nm from {_span(strong, ' to ')}, "
                   f"up to {top.tws:.0f} kn ({crosscheck.model_label([top])}) at {clock(top.t)} on {where(top)}. "
                   f"Boat speed there is held at the polar's {STRONG_WIND_KN:.0f} kn values; reef.")
    gusty = [s for s in steps if s.gust is not None and s.gust >= GUST_WARN_KN]
    if gusty:
        top = max(gusty, key=lambda s: s.gust)
        out.append(f"Gusts of {GUST_WARN_KN:.0f} kn or more from {_span(gusty, ' to ')}, up to {top.gust:.0f} kn "
                   f"({crosscheck.model_label([top])}) at {clock(top.t)} on {where(top)}.")
    min_ft = boat_mod.current().min_depth_ft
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
    failed_in_pass |= {id(l) for _, ls in line_legs(legs).values() for l in ls}   # checked on the line's depth
    for l in legs:
        name = f"{l.a.name or 'start'} → {l.b.name or 'end'}"
        if l.depth and l.depth.get("status") in ("FAIL", "UNDECIDED") and id(l) not in failed_in_pass:
            why = l.depth.get("summary") or "; ".join(l.depth.get("reasons", [])[:2])
            out.append(f"{name}: not shown to keep {min_ft:.0f} ft ({why}). Add waypoints or check the leg on the chart.")
        if any(s.sog <= MIN_SOG + 1e-9 for s in l.steps):
            out.append(f"{name}: current stronger than boat speed on part of the leg.")
    for r in bridges or []:
        what = f"{bridge_name(r)} ({r['leg']}, {local_str(r['time'])})"
        if r["status"] == "TOO LOW" and r.get("remark"):
            out.append(f"{what}: clearance {r['clearance_ft']:.1f} ft closed at passage time, {-r['gap_ft']:.1f} ft less than "
                       f"the {r['air_ft']:.0f} ft air draft: the span must open; see Bridge Height for its opening rules.")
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


# how far off the track by water an anchorage is offered, by its rating (the user's rule, 2026-12-19):
# a better shelter is worth a longer way off the route; unknown (no wind forecast) as good
SHELTER_MAX_NM = {"great": 4.0, "good": 3.0, "acceptable": 2.0, "unknown": 3.0}


def shelter(legs, radius_nm: float = SHELTER_NM, hours: int = SHELTER_HOURS) -> dict:
    """Anchorages within radius_nm of the track, rated for the forecast wind over `hours` from
    arrival (tools.anchorages). Offered: great, good, acceptable, or unknown (no wind forecast),
    each within its SHELTER_MAX_NM by water (and radius_nm). Not offered: not advised and unusable,
    and those farther than their rating's limit, listed so the reader knows why a nearby bay is missing."""
    from . import anchorages as anch_mod
    pts = [(s.lat, s.lon, s.t) for l in legs for s in l.steps] + [(legs[-1].b.lat, legs[-1].b.lon, legs[-1].end)]
    found = anch_mod.along_route(pts, radius_nm, hours, include_shallow=True)
    for x in found:                            # too far for its rating: not worth the way there
        lim = min(SHELTER_MAX_NM.get(x["rating"], radius_nm), radius_nm)
        if x["rating"] in SHELTER_MAX_NM and x["off_nm"] > lim:
            x["far"] = True
            art = "an" if x["rating"][0] in "aeiou" else "a"
            x["reason"] = f"{x['off_nm']} nm away, over {lim:g} nm for {art} {x['rating']} shelter; {x['reason']}"
    ok = [x for x in found if x["rating"] in ("great", "good", "acceptable", "unknown") and not x.get("far")]
    for i, x in enumerate(ok):
        x["n"] = i + 1
    return {"radius_nm": radius_nm, "hours": hours, "margin_ft": boat_mod.current().anchor_depth_ft,
            "offered": ok, "not_offered": [x for x in found if x not in ok]}


def shelter_cells(x: dict) -> dict:
    """Text for one anchorage row: shared by the report and the map page."""
    dep = x.get("depth_ft")
    notes = [f"{dep[0]}–{dep[1]} ft" if dep and dep[0] != dep[1] else (f"{dep[0]} ft" if dep else "")]
    notes += [x.get("buoys") or "", x.get("bottom") or "", KIND.get(x["kind"], "")] + x.get("tide_notes", []) + [x.get("cautions") or ""]
    src = x["source"]
    return {"name": x["name"], "link": x["link"], "off": f"{x['off_nm']:.1f}",
            "abeam": clock(datetime.fromisoformat(x["abeam"]), zone=True),
            "rating": x["rating"], "wind": x.get("wind", "no forecast"), "why": x["reason"],
            "notes": "; ".join(n for n in notes if n),
            "cp": anch_source_label(src, x.get("page"))}


def marinas_on_route(given, legs, along_nm: float = MARINA_NM) -> dict:
    """The departure and destination marinas and those along the way (tools.marinas), for the
    plan's Marinas section. given: the start and end as given (before the path finder moved them
    out of a marina)."""
    from . import marinas as mar_mod
    b = boat_mod.current()
    track = [(s.lat, s.lon, s.t) for l in legs for s in l.steps] + [(legs[-1].b.lat, legs[-1].b.lon, legs[-1].end)]
    return mar_mod.along_route((given[0].lat, given[0].lon), (given[-1].lat, given[-1].lon), track,
                               b.draft_ft, b.anchorage_margin_ft, b.fuel_type or None, along_nm=along_nm)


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
    steps = [s for l in legs for s in l.steps]
    total = sum(s.dist_nm for s in steps)
    stat = sum(s.dist_nm for s in steps if s.cur_source != "none" and not s.cur_source.startswith("SSCOFS"))
    gfs = sum(s.dist_nm for s in steps if "GFS" in s.wind_model.split("/"))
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


STATION_ETA_MIN = 30      # the second ETA (station predictions at the stations) is a warning from this difference on


def _dur(minutes: float) -> str:
    h, m = divmod(round(abs(minutes)), 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def station_eta(wps, legs, depart, motor_below=None, motor_speed=None) -> dict | None:
    """The passage timed again with the NOAA/CHS station prediction (tide only) wherever a current station
    lies within 1 nm by water, SSCOFS (tide, wind, rivers) elsewhere (currents.mixed_currents): the spread
    from the passes, where neither source is proven better. None if no step used SSCOFS."""
    if not any(s.cur_source.startswith("SSCOFS") for l in legs for s in l.steps):
        return None
    alt = build_legs(wps)
    simulate(alt, depart, motor_below, motor_speed, current_fn=cur_mod.mixed_currents)
    rows = []
    for a, b in zip(legs, alt):
        sa, sb = leg_summary(a), leg_summary(b)
        rows.append({"leg": sa["leg"], "min_sscofs": (a.end - a.start).total_seconds() / 60,
                     "min_stations": (b.end - b.start).total_seconds() / 60,
                     "cur_sscofs": sa["cur_along"], "cur_stations": sb["cur_along"]})
    return {"depart": depart, "arrive": alt[-1].end, "diff_min": (alt[-1].end - legs[-1].end).total_seconds() / 60, "legs": rows,
            "station_nm": sum(s.dist_nm for l in alt for s in l.steps
                              if s.cur_source != "none" and not s.cur_source.startswith("SSCOFS"))}


def station_eta_text(se: dict | None, wps, night_ok: bool) -> tuple[list[str], list[str]]:
    """(warnings, notes) for the second ETA: a warning from STATION_ETA_MIN apart, else nothing."""
    if se is None:
        return [], []
    d, arr, depart = se["diff_min"], se["arrive"], se["depart"]
    when = f"{day_str(arr)}, {_dur(d)} {'later' if d > 0 else 'earlier'}"
    if abs(d) < STATION_ETA_MIN:                # a smaller difference is not worth a line
        return [], []
    big = sorted((r for r in se["legs"] if abs(r["min_stations"] - r["min_sscofs"]) >= 10),
                 key=lambda r: -abs(r["min_stations"] - r["min_sscofs"]))[:4]
    kn = lambda x: "0.0" if abs(x) < 0.05 else f"{x:+.1f}"
    legs = "; ".join(f"{r['leg']}: {kn(r['cur_sscofs'])} kn along on SSCOFS, {kn(r['cur_stations'])} kn on the "
                     f"stations, {_dur(r['min_stations'] - r['min_sscofs'])} "
                     f"{'longer' if r['min_stations'] > r['min_sscofs'] else 'shorter'}" for r in big)
    text = (f"Tidal current sources disagree: the ETA uses SSCOFS (NOAA's forecast model: tide, wind, river flow). "
            f"With NOAA's tide-only station predictions near the stations instead ({se['station_nm']:.1f} nm within 1 nm "
            f"of a current station, SSCOFS elsewhere) the boat arrives at {when}."
            + (f" Most of the difference: {legs}." if legs else "")
            + " Neither is proven better in these waters: plan for either.")
    return [text], []


def report(wps, legs, depart, night_ok: bool, warns: list[str] | None = None, extra_notes: list[str] | None = None,
           anchor: dict | None = None, se: dict | None = None, marine: list[dict] | None = None,
           bridges: list[dict] | None = None, gates: list[dict] | None = None, win: dict | None = None,
           marinas: dict | None = None, show_legs: bool = False, assum: list[str] | None = None,
           ntm: dict | None = None) -> str:
    arrive = legs[-1].end
    dur = arrive - depart
    h, m = divmod(round(dur.total_seconds() / 60), 60)
    out = [f"Plan for {boat_mod.current().summary()}", "",
           f"**Depart: {day_str(depart)}**     **ETA: {day_str(arrive)}**{dark_tag(wps[-1], arrive)}, "
           f"{h} h {m:02d} min underway"]
    if se and abs(se["diff_min"]) >= STATION_ETA_MIN:
        out.append(f"**ETA with station predictions near the stations {day_str(se['arrive'])}**"
                   f"{dark_tag(wps[-1], se['arrive'])} ({'+' if se['diff_min'] > 0 else '−'}"
                   f"{_dur(se['diff_min'])})")
    out.append("")
    rise, _ = sun_times(wps[0].lat, wps[0].lon, depart.astimezone(LOCAL_TZ).date())
    aday = arrive.astimezone(LOCAL_TZ).date()
    arise, sset = sun_times(wps[-1].lat, wps[-1].lon, aday)
    if arrive < arise:                          # in before dawn: the sunset that mattered was the evening before
        _, sset = sun_times(wps[-1].lat, wps[-1].lon, aday - timedelta(days=1))
    if warns:
        out += ["**Warnings:**"] + [f"- ⚠ {w}" for w in warns] + [""]
    if marine:
        out += ["**Marine Weather:**"]
        out += [f"- [{m['zone']}{' ' + m['name'] if m['name'] else ''}]({m['url']})" for m in marine] + [""]
    # notes right under the NWS links, as on the map page: leg notes, then the route's
    notes = [f"- {l.a.name or 'start'} → {l.b.name or 'end'}: {n}" for l in legs for n in l.notes]
    notes += [f"- {n}" for n in extra_notes or []]
    if notes:
        out += ["**Notes:**"] + notes + [""]
    if ntm and (ntm["lines"] or ntm["failed"]):   # only when there is a notice to show, or a source was down
        out += ["**Notices to Mariners:**"] + [f"- {x}" for x in ntm["lines"] + ntm["failed"]] + [""]
    out.append(f"Sunrise {local_str(rise)}, sunset {local_str(sset)}.")
    rows = [leg_summary(l) for l in legs]
    table = ["", "**Leg Details:**", "", "| Leg | Time | Straight nm | Sailed nm | Heading | Wind | Wind model | TWA | Boat kn | VMG | Current along | Current source | SOG |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    def wp_link(w, i):
        n = w.name or f"WP{i + 1}"
        return f"[{n}]({osm_link(w.lat, w.lon, n)})"
    for k, r in enumerate(rows):
        table.append(f"| {wp_link(wps[k], k)} → {wp_link(wps[k + 1], k + 1)} | {r['time']} | {r['straight_nm']:.1f} | {r['sailed_nm']:.1f} | {r['heading']} | {r['wind']} | {r['wind_model']} "
                   f"| {r['twa']} | {r['boat_kn']:.1f} | {r['vmg']:.1f} | {r['cur_along']:+.1f} | {r['cur_source']} | {r['sog']:.1f} |")
    if win is not None:
        out += [""] + window_lines(win)
    if gates:
        from . import gates as gates_mod
        out += [""] + gates_mod.lines(gates)
    if anchor is not None:
        out += ["", "Anchorages and mooring buoys for shelter:"]
        if anchor["offered"]:
            out += ["| # | Anchorage | nm by water | Turn off | Rating | Wind over the stay | Why | Notes | Source |",
                    "|---|---|---|---|---|---|---|---|---|"]
            for x in anchor["offered"]:
                c = shelter_cells(x)
                out.append(f"| {x['n']} | [{c['name']}]({c['link']}) | {c['off']} | {c['abeam']} | {c['rating']} | {c['wind']} "
                           f"| {c['why']} | {c['notes']} | {c['cp']} |")
        else:
            out.append("- none suitable")
        if anchor["not_offered"]:
            out.append("Not offered: " + "; ".join(f"{x['name']} ({x['rating']}: {x['reason']})" for x in anchor["not_offered"]))
    if marinas is not None:
        out += [""] + marina_lines(marinas)
    if bridges:
        out += [""] + bridge_lines(bridges)
    if show_legs:                                 # only when asked (--legs): too much detail for the usual plan
        out += table                              # the leg table comes last, as on the map page and PDF
    if assum:                                     # at the very end: what the times and checks take for granted
        out += ["", "**Assumptions:**"] + [f"- {x}" for x in assum]
    return "\n".join(out)


def notices_on_route(legs) -> dict:
    """The Notices to Mariners on the track at passing time (tools.notices): {"lines", "failed"}.
    A source that can't be read gives a line in failed; the plan never stops for it."""
    from . import notices
    try:
        lines, failed = notices.along_route([(s.lat, s.lon, s.t) for l in legs for s in l.steps])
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


def track_json(legs: list[Leg], depart: datetime | None = None, night_ok: bool = False,
               warns: list[str] | None = None, extra_notes: list[str] | None = None, anchor: dict | None = None,
               se: dict | None = None, retrieved: datetime | None = None) -> dict:
    """Everything the map needs: legs with steps, sailed track and notes, plus the leg summaries."""
    out = {"legs": [{"from": asdict(l.a), "to": asdict(l.b), "course": l.course, "dist_nm": l.dist_nm,
                     "start": l.start.isoformat(), "end": l.end.isoformat(),
                     "depth": l.depth, "notes": l.notes, "zigzag": l.zigzag,
                     "summary": leg_summary(l),
                     "steps": [{**{k: v for k, v in asdict(s).items() if k != "t"}, "t": s.t.isoformat()}
                               for s in l.steps]}
                    for l in legs]}
    if depart is not None:
        out["depart"] = depart.isoformat()
        out["arrive"] = legs[-1].end.isoformat()
        out["night_ok"] = night_ok
        out["dark"] = dark_note(legs[-1].b, legs[-1].end)
    out["retrieved"] = (retrieved or now_utc()).isoformat()   # when the forecasts were fetched (the page may be built later)
    out["warnings"] = warns or []
    out["extra_notes"] = extra_notes or []
    if se is not None:
        out["eta_stations"] = {"arrive": se["arrive"].isoformat(), "diff_min": round(se["diff_min"]),
                               "dark": dark_note(legs[-1].b, se["arrive"]),
                               "shown": abs(se["diff_min"]) >= STATION_ETA_MIN}
    b = boat_mod.current()
    out["boat"] = {"name": b.name, "file": b.file.name, "draft_ft": b.draft_ft, "air_draft_ft": b.air_draft_ft,
                   "min_depth_ft": b.min_depth_ft, "anchor_depth_ft": b.anchor_depth_ft, "summary": b.summary()}
    if anchor is not None:
        out["anchorages"] = {**anchor, "offered": [{**x, "cells": shelter_cells(x)} for x in anchor["offered"]]}
    return out


WINDOW_MAX_RUNS = 12        # departure window: at most this many hourly departures simulated


def departure_window(wps, legs, depart, gates: list[dict] | None, motor_below=None, motor_speed=None) -> dict | None:
    """Hourly departures on the departure day, from the first full hour after sunrise, earlier and later
    than the planned one, each simulated again on the same waypoints; only those that arrive before
    sunset (the arrival day's, at the destination) are listed. When the passage is longer than the
    daylight, so that none can, every hourly departure from sunrise to sunset is listed with its time
    after sunset ("dark": True), so the one with the least time in the dark can be chosen.
    {rows, dark}: rows with depart, arrive, minutes, after_sunset (minutes), wind range, gust, gate
    states, planned/fastest. None when it offers no alternative to the planned departure."""
    from . import gates as gates_mod
    day = depart.astimezone(LOCAL_TZ).date()
    rise, _ = sun_times(wps[0].lat, wps[0].lon, day)
    _, sset = sun_times(wps[-1].lat, wps[-1].lon, day)
    dur = legs[-1].end - depart
    dark = dur >= sset - rise                 # no departure after sunrise can arrive before sunset
    t = rise.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    now = now_utc()
    starts = []
    # later starts cannot arrive in daylight; when none can, departures until sunset
    while (t < sset if dark else t + dur * 0.6 < sset) and len(starts) < WINDOW_MAX_RUNS:
        if t >= now and abs((t - depart).total_seconds()) >= 60:
            starts.append(t)
        t += timedelta(hours=1)

    def row(d, ls):
        steps = [s for l in ls for s in l.steps]
        tws = [s.tws for s in steps if s.wind_model != NO_WIND]
        gst = [s.gust for s in steps if s.gust is not None]
        pts = [{"lat": s.lat, "lon": s.lon, "t": s.t, "course": l.course} for l in ls for s in l.steps]
        return {"depart": d, "arrive": ls[-1].end, "minutes": (ls[-1].end - d).total_seconds() / 60,
                "after_sunset": max(0.0, (ls[-1].end - sset).total_seconds() / 60),
                "wind": f"{min(tws):.0f}–{max(tws):.0f} kn" if tws else "no wind data", "gust": max(gst) if gst else None,
                "gates": [gates_mod.short_status(g["name"], gates_mod.status(g, pts)) for g in gates or []],
                "passes": shallow_pass_check(ls), "planned": d == depart}

    rows = [row(depart, legs)]
    for d in starts:
        alt = build_legs(wps)
        try:
            simulate(alt, d, motor_below, motor_speed)
        except SystemExit:                     # beyond the forecast
            continue
        rows.append(row(d, alt))
    rows = sorted((r for r in rows if dark or r["arrive"] <= sset), key=lambda r: r["depart"])
    # a shallow pass reached while the water is too shallow: that departure does not work
    shut = [r for r in rows if any(not c["ok"] for c in r["passes"])]
    rows = [r for r in rows if r not in shut]
    if not rows and shut:
        cs = {c["name"]: c for r in shut for c in r["passes"] if not c["ok"]}
        return {"rows": [], "dark": dark, "none_pass": list(cs.values())}
    if not any(not r["planned"] for r in rows):
        return None
    fastest = min(rows, key=lambda r: r["minutes"])
    nm = sum(l.dist_nm for l in legs)               # the same route for every departure
    for r in rows:
        r["fastest"] = r is fastest
        r["sog"] = round(nm / (r["minutes"] / 60), 2) if r["minutes"] else None   # average speed over ground
    return {"rows": rows, "dark": dark}


def sog_text(kn: float | None) -> str:
    return "–" if kn is None else f"{kn:.1f} kn"


def window_lines(win: dict | None) -> list[str]:
    if win is None:
        return []
    dark = win.get("dark")
    if win.get("none_pass"):
        return ["**Best departure window**", "", none_pass_text(win["none_pass"])]
    out = ["**Best departure window** (hourly from sunrise; " + ("no departure arrives before sunset)" if dark else
                                                                  "only departures that arrive before sunset)"), ""]
    gates = any(r["gates"] for r in win["rows"])
    names = list(dict.fromkeys(c["name"] for r in win["rows"] for c in r["passes"]))
    out += ["| Depart | ETA | Underway | Avg SOG |" + (" After sunset |" if dark else "") + " Wind | Gusts |" + (" Tidal gates |" if gates else "")
            + "".join(f" {n} |" for n in names),
            "|---|---|---|---|" + ("---|" if dark else "") + "---|---|" + ("---|" if gates else "") + "---|" * len(names)]
    for r in win["rows"]:
        tag = ", ".join(x for x, on in (("planned", r["planned"]), ("fastest", r["fastest"])) if on)
        g = f"{r['gust']:.0f} kn" if r["gust"] is not None else "–"
        out.append(f"| {local_str(r['depart'])[11:]}{f' ({tag})' if tag else ''} | {local_str(r['arrive'])[11:]} "
                   f"| {_dur(r['minutes'])} | {sog_text(r.get('sog'))} |" + (f" {_dur(r['after_sunset'])} |" if dark else "")
                   + f" {r['wind']} | {g} |" + (f" {'; '.join(r['gates'])} |" if gates else "")
                   + "".join(f" {pass_cell(r, n)} |" for n in names))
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


def none_pass_text(cs: list[dict]) -> str:
    """No departure of the window reaches the shallow pass with water enough: say so, and when it is too shallow."""
    b = boat_mod.current()
    parts = [f"{c['name']} (charted {c['least']:.1f} ft, needs a tide of at least {c['tide_need']:+.1f} ft; too shallow "
             + too_shallow_when(c["spans"]) + ")" for c in cs]
    return (f"No departure on this day reaches {' and '.join(parts)} with the {b.anchor_depth_ft:.0f} ft of water "
            f"{b.vessel_name or b.name} needs: it cannot be passed within the trip's constraints (departure after "
            "sunrise, timed as planned). Wait for the tide before it, or plan another day.")


def window_json(win: dict | None) -> dict | None:
    if win is None:
        return None
    names = list(dict.fromkeys(c["name"] for r in win["rows"] for c in r["passes"]))
    return {"dark": bool(win.get("dark")),
            "none_pass": none_pass_text(win["none_pass"]) if win.get("none_pass") else None,
            "rows": [{**r, "depart": r["depart"].isoformat(), "arrive": r["arrive"].isoformat(),
                      "passes": {n: pass_cell(r, n) for n in names}} for r in win["rows"]]}


def gates_and_window(wps, legs, depart, window: bool, motor_below=None, motor_speed=None):
    gates = tidal_gates(legs)
    return gates, departure_window(wps, legs, depart, gates, motor_below, motor_speed) if window else None


def tidal_gates(legs: list[Leg]) -> list[dict]:
    """The tidal gates the track passes through (tools/gates.py), with the station's slack and max."""
    from . import gates as gates_mod
    return gates_mod.along_route([{"lat": s.lat, "lon": s.lon, "t": s.t, "course": l.course}
                                  for l in legs for s in l.steps])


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


# ================================================================ CLI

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


def plan(wps: list[Waypoint], depart: datetime, grid="ncei", depth=True, motor_below=None, motor_speed=None):
    legs = build_legs(wps)
    water.prepare([(w.lat, w.lon) for w in wps])   # land raster for station lookups by water
    simulate(legs, depart, motor_below, motor_speed)
    if depth:                                  # the chart for the whole route, fetched once
        depth_mod.prepare_area([(w.lat, w.lon) for w in wps])

    def one(leg):
        zigzag(leg, grid if depth else None)
        if depth:
            check(leg, grid)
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
        simulate(legs, depart, motor_below, motor_speed)
        last = rnd == NO_ROOM_ROUNDS - 1
        for leg in legs:
            leg.zigzag = []
        with ThreadPoolExecutor(max_workers=4) as ex:
            list(ex.map(lambda leg: zigzag(leg, grid if depth else None), legs))
        if last:                                 # still squeezed after the last round: drawn straight, motored
            for leg in legs:
                leg.zigzag = [z for z in leg.zigzag if z["clear"] is not False]
        if depth:                                # the minus-tide notes at the new times
            for leg in legs:
                leg.notes = []
            with ThreadPoolExecutor(max_workers=4) as ex:
                list(ex.map(lambda leg: check(leg, grid), legs))
    return legs


NO_ROOM_ROUNDS = 3


def main() -> None:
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
    ap.add_argument("--motor-below", type=float, help="motor when TWS is below this (kn)")
    ap.add_argument("--motor-speed", type=float, help="motoring speed (kn)")
    ap.add_argument("--motor-sog", type=float, default=0.0, metavar="KN",
                    help="motor where the SOG under sail, current included, would fall below KN (e.g. 2)")
    ap.add_argument("--night-ok", action="store_true", help="night sailing is fine")
    ap.add_argument("--time-overhead", type=float, default=0.0, metavar="PCT",
                    help="add PCT %% to the time of every step (an easy pace; default 0)")
    ap.add_argument("--warn", action="append", default=[], metavar="TEXT",
                    help="warning to list first (official advisory, crosscheck finding); repeatable")
    ap.add_argument("--note", action="append", default=[], metavar="TEXT", help="extra note; repeatable")
    ap.add_argument("--zone", action="append", default=[], metavar="PZZnnn",
                    help="NWS marine zone the route crosses: a link to its forecast goes in the Marine Weather section under the warnings; repeatable")
    ap.add_argument("--fresh", action="store_true",
                    help=f"fetch every forecast again (else answers younger than {common.FORECAST_MAX_AGE_MIN} min are reused)")
    ap.add_argument("--legs", action="store_true",
                    help="add the Leg Details table at the end (leg by leg: time, distance, heading, wind, current)")
    ap.add_argument("--no-window", action="store_true",
                    help="skip the Best departure window (hourly departures of the day, simulated again)")
    ap.add_argument("--no-notices", action="store_true",
                    help="leave out the Notices to Mariners section (US Coast Guard, Canadian Coast Guard)")
    ap.add_argument("--no-wind", action="store_true",
                    help="ask no wind forecast: time the whole passage at the boat's average speed under sail")
    ap.add_argument("--no-crosscheck", action="store_true",
                    help="skip the automatic crosschecks (tools.crosscheck: NWS point forecast, current stations, "
                         "wind against tide, wind shifts)")
    ap.add_argument("--shelter", type=float, default=SHELTER_NM, metavar="NM",
                    help=f"list anchorages for shelter at most NM off the track by water (default {SHELTER_NM:g}: great 4, good 3, acceptable 2 nm; 0 = none)")
    ap.add_argument("--marinas", type=float, default=MARINA_NM, metavar="NM",
                    help=f"list the marinas within NM of the track by water, with the departure and destination "
                         f"marinas (default {MARINA_NM:g}; 0 = none)")
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    global TIME_OVERHEAD, MOTOR_SOG
    TIME_OVERHEAD = max(0.0, a.time_overhead) / 100
    MOTOR_SOG = max(0.0, a.motor_sog)
    utf8_console()
    boat_mod.select(a.boat)
    wps = parse_waypoints(a.waypoints)
    given = wps                                  # start and end as given: the marinas there
    if a.find:
        from . import pathfinder
        try:
            found = pathfinder.find_route([pathfinder.Point(w.lat, w.lon, w.name) for w in wps], log=lambda m: print(m, file=sys.stderr))
        except LookupError as ex:                  # no route (a bridge the boat can't pass, no water): say why
            raise SystemExit(f"Route not possible: {ex}")
        wps = [Waypoint(p.lat, p.lon, p.name) for p in found.waypoints]
        # its leg notes (depth FAIL / UNDECIDED) not added: every leg is checked again here, and warned once
        for n in found.moved:                   # on the console only: close in, the skipper uses the chart
            print(n, file=sys.stderr)
        print(f"Route found (tools.pathfinder): {len(wps)} waypoints, {found.path_nm:.1f} nm", file=sys.stderr)
    if a.depart:
        depart = parse_time(a.depart)
    else:
        depart = sun_times(wps[0].lat, wps[0].lon, date.fromisoformat(a.date))[0]
        depart = depart.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if a.fresh:
        common.FORECAST_FRESH = True
    wind_mod.OFF = a.no_wind
    started = now_utc()
    # forecast days asked from Open-Meteo: to the departure and 6 days on (a long passage, the
    # departure window, a night at anchor); up to 14 days count as one call per point, 16 as 1.14
    wind_mod.DAYS = min(16, max(0, math.ceil((depart - started).total_seconds() / 86400)) + 6)
    legs = plan(wps, depart, a.grid, not a.no_depth, a.motor_below, a.motor_speed)
    set_trip(depart, legs[-1].end)
    # The steps below only read the timed legs and wait mostly on web services: run them at once.
    with ThreadPoolExecutor(max_workers=5) as ex:
        # the passage again with station predictions near the stations: SSCOFS and the stations can differ by hours
        f_se = ex.submit(station_eta, wps, legs, depart, a.motor_below, a.motor_speed)
        # model vs NWS, SSCOFS vs stations, wind against tide, fronts
        f_cc = None if a.no_crosscheck else ex.submit(crosscheck.run, legs)
        f_br = None if a.no_depth else ex.submit(bridge_table, legs)
        f_mt = None if a.no_depth else ex.submit(minus_tide_note, wps, legs, depart)
        f_sp = None if a.no_depth else ex.submit(shallow_pass_warnings, legs)   # a shallow pass at low water
        f_an = ex.submit(shelter, legs, a.shelter) if a.shelter > 0 else None
        # the tidal gates, then the hourly departures of the day timed against them
        f_gt = ex.submit(gates_and_window, wps, legs, depart, not a.no_window, a.motor_below, a.motor_speed)
        # Environment Canada warnings of the Canadian marine areas the track crosses
        f_ec = ex.submit(ec_marine, legs)
        # the departure and destination marinas and those along the way
        f_mr = ex.submit(marinas_on_route, given, legs, a.marinas) if a.marinas > 0 else None
        # after sunset: how much motoring in light air would bring the boat in before it
        f_sm = None if a.night_ok else ex.submit(sunset_motoring, wps, legs, depart, a.motor_below, a.motor_speed)
        # on the tack and gybe stretches: which side of the rhumb line has the better current
        f_cs = ex.submit(current_sides, legs, None if a.no_depth else a.grid)
        # Notices to Mariners on the track at passing time (on by default for now: the user watches how many come)
        f_nm = None if a.no_notices else ex.submit(notices_on_route, legs)
    se = f_se.result()
    se_warns, se_notes = station_eta_text(se, wps, a.night_ok)
    cc_warns, cc_notes = f_cc.result() if f_cc else ([], [])
    bridges = f_br.result() if f_br else None
    ec_warns, ec_links, ec_notes = f_ec.result()
    warns = warnings(wps, legs, depart, a.night_ok, a.warn + ec_warns + se_warns + cc_warns, bridges)
    warns += f_sp.result() if f_sp else []
    sp_notes = shallow_pass_notes(legs) if f_sp else []   # deep enough there: the margin, as a note
    if bridges is not None:                    # the table shows only the crossings worth a look
        bridges = shown_bridges(bridges)
    notes = a.note + ec_notes + se_notes + cc_notes
    if gap := no_chart_note(legs):
        notes.insert(len(a.note), gap)
    if TIME_OVERHEAD:
        notes.insert(len(a.note), f"Times include {TIME_OVERHEAD:.0%} overhead: every stretch is timed "
                                  f"{TIME_OVERHEAD:.0%} longer than wind, current and the polar give.")
    for reach in (no_wind_note(legs), forecast_reach_note(legs)):
        if reach:
            notes.insert(len(a.note), reach)
    if f_mt and (mt := f_mt.result()):
        notes.append(mt)
    notes += slow_motor_note(legs)
    notes += wave_note(legs)
    notes += turn_note(legs)
    notes += sunset_motoring_note(f_sm.result() if f_sm else None)
    notes += line_notes(legs)                    # a narrow pass on a line shallower than the minimum depth
    notes += stand_on_note(legs)                 # a narrow pass in Canadian waters: the stand-on rule
    notes += no_current_note(legs)               # steps with no current data: one note for them all
    notes += sp_notes
    notes += current_side_notes(f_cs.result())
    if (bt := boat_mod.current()).polar_missing:
        notes.insert(len(a.note), f"The polar file {bt.polar_missing} was not found: the times assume "
                                  f"{bt.avg_speed_under_sail_no_polar:g} kn under sail on every point of sail.")
    marine = marine_weather(a.zone) + ec_links
    anchor = f_an.result() if f_an else None
    gates, win = f_gt.result()
    warns += pass_warnings(gates, legs)          # the pilots' cautions for the passes on the route
    if win and win.get("none_pass"):             # no departure that day gets through a shallow pass
        warns.append(none_pass_text(win["none_pass"]))
    try:
        mar = f_mr.result() if f_mr else None
    except Exception as ex:                     # the marinas are a convenience: never stop the plan
        mar = None
        notes.append(f"Marinas not listed: {ex}")
    if mn := marina_note(mar):
        notes.append(mn)
    notes += [n for n in common.STALE_NOTES if n not in notes]   # cached families due for a refresh by hand
    warns += [w for w in common.stale_warnings() if w not in warns]   # kept data used past its refresh: server down
    warns += [w for w in common.missing_warnings() if w not in warns]   # data a server did not give: made without
    assum = assumptions(a.night_ok, a.motor_below, a.motor_speed, a.shelter,
                        no_wind=_no_wind_extent(legs))
    ntm = f_nm.result() if f_nm else None
    print(report(wps, legs, depart, a.night_ok, warns, notes, anchor, se, marine, bridges, gates, win, mar,
                 show_legs=a.legs, assum=assum, ntm=ntm))
    # when the forecasts used were fetched: the oldest answer, which a replan within 30 min reuses
    retrieved = common.forecast_retrieved() or started
    data = track_json(legs, depart, a.night_ok, warns, notes, anchor, se, retrieved)
    data["marine_weather"] = marine
    data["show_legs"] = a.legs                  # the Leg Details table on the map page and PDF too
    data["assumptions"] = assum                 # the Assumptions section, at the very end
    data["gates"] = gates
    data["pass_boxes"] = pass_boxes(legs, gates)   # on the map: when each pass can be taken that day
    if ntm and (ntm["lines"] or ntm["failed"]):
        data["notices"] = ntm
    data["window"] = window_json(win)
    if bridges is not None:
        data["bridges"] = bridges_json(bridges)
    if mar is not None:
        data["marinas"] = {**mar, "rows": [{**x, "cells": marina_cells(x)} for x in marina_list(mar)]}
    if a.json or a.map or a.pdf:               # the map's wind arrows, kept with the track for a rebuild
        from .map import map_winds
        map_winds(data)
    if a.json:
        Path(a.json).write_text(json.dumps(data, indent=1), encoding="utf-8")
    if a.map or a.pdf:                         # the PDF is printed from the page (a temporary file without --map)
        from .map import build_map, write_outputs
        out = write_outputs(build_map(data, a.title), a.pdf, a.map)
        if "html" in out:
            print(f"\nMap page: {out['html']}")
        if "pdf" in out:
            print(f"PDF: {out['pdf']}")


if __name__ == "__main__":
    main()
