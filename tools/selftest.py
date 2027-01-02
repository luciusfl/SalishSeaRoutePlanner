"""The automatic check: questions with known answers, and servers made to fail, in under a minute.

The sample plans show that a result changed, not that it was right; this checks what has a known
answer (a leg over an island must fail, a bridge too low must be avoided, a tide the tables publish)
and what a plan does when servers fail. A full test pass is this, then every sample plan
(design/Testing.md). It runs under the sampling profiler, keeps the time of every check in
.cache/check_times.json (local only) and says which took longer than they usually do on this computer.

CLI:  uv run -m tools.selftest              every check, under py-spy
      uv run -m tools.selftest NAME ...     only the checks whose name contains one of the words
      uv run -m tools.selftest --list
Ends with exit code 1 when a check fails. A slower check is reported, not failed.

A check is a function marked @check("what must be true"); it returns None when it holds, else what
was found instead. Known answers come from the charts, the pilots, published tables or arithmetic,
never from what the planner printed. Failures are made in this process only, and the files that would
remember them go to a temporary folder, so a plan running meanwhile is not misled.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import re
import statistics
import sys
import tempfile
import time
import urllib.error
from datetime import date, datetime, timedelta
from pathlib import Path

from . import boat as boat_mod
from . import common
from .common import CACHE_DIR, LOCAL_TZ, UTC
from .units import metres_from_feet
from .settings import Settings

TIMES = CACHE_DIR / "check_times.json"     # computer -> check -> its last KEEP times (s), local only
KEEP = 10
BOAT = "Tartan 4100"                       # the answers below are for this boat


def her(sails: int | None = None, speed: float | None = None, **more):
    """The settings of a plan for that boat, with other sails or a fixed speed; more: other choices (settings.Settings)."""
    b = boat_mod.chosen(BOAT)
    b = b if sails is None else boat_mod.with_sails(b, sails)
    return Settings(b if speed is None else boat_mod.at_speed(b, speed), **more)


CHECKS: list[tuple[str, str, object]] = []


def check(what: str):
    def add(fn):
        CHECKS.append((fn.__name__, what, fn))
        return fn
    return add


def _differs(got, want, tol: float = 0.0) -> str | None:
    ok = abs(got - want) <= tol if tol else got == want
    return None if ok else f"{got}, not {want}"


# ================================================================ known answers

def _legs(want: str, legs: dict) -> str | None:
    from .depth import check_leg
    b = her().boat
    bad = [f"{name}: {r.status}" for name, c in legs.items() if (r := check_leg(*c, b)).status != want]
    return "; ".join(bad) or None


@check("legs over land and shoals fail the depth check (US charts)")
def shallow_us():
    return _legs("FAIL", {"across Vashon Island": (47.45, -122.52, 47.45, -122.40),
                          "across Blake Island": (47.55, -122.51, 47.53, -122.47),
                          "along the shore off Kingston": (47.792, -122.485, 47.796, -122.495),
                          "over Alki Point": (47.57, -122.43, 47.578, -122.418)})


@check("legs in deep water pass it (US charts)")
def deep_us():
    return _legs("PASS", {"mid Puget Sound off Kingston": (47.80, -122.46, 47.81, -122.40)})


@check("a leg across Galiano Island fails, Trincomali Channel and the open Strait of Georgia pass (Canadian charts)")
def canada():
    return "; ".join(x for x in (
        _legs("FAIL", {"across Galiano Island": (48.93, -123.50, 48.96, -123.44)}),
        _legs("PASS", {"Trincomali Channel": (48.93, -123.52, 48.96, -123.57),
                       "Strait of Georgia": (49.30, -123.80, 49.33, -123.90)})) if x) or None


def _find(*points):
    from . import pathfinder as pf
    return pf.find_route(her().boat, [pf.Point(*p) for p in points], log=lambda m: None)


@check("the route into Hale Passage goes round Fox Island: its bridge (31 ft) is too low for a 65 ft mast")
def low_bridge():
    r = _find((47.285, -122.660, "Hale Passage west"), (47.268, -122.560, "The Narrows"))
    if not 8 <= r.path_nm <= 13:              # 4.2 nm under the bridge, about 10 round the island
        return f"{r.path_nm:.1f} nm, not the 8 to 13 nm round the island"
    if r.notes:
        return "; ".join(r.notes)


@check("no route from Lake Washington's north to its south: the SR 520 bridge has no way under it for 65 ft")
def no_route():
    try:
        r = _find((47.70, -122.25, "north"), (47.61, -122.26, "south"))
    except LookupError:
        return None
    return f"a route of {r.path_nm:.1f} nm was found"


@check("tide and current as published: Port Ludlow's high of 16 Dec 2026, Active Pass's maxima of 19 Dec")
def tables():
    from . import currents, tides
    h = tides.tide_at(47.925, -122.68, "2026-12-16 09:53").height_ft
    out = [f"Port Ludlow {h:.2f} ft, not 10.35"] if abs(h - 10.35) > 0.05 else []
    st = next(s for s in currents.current_stations() if s["agency"] == "CHS" and s["name"] == "Active Pass")
    for t, kn, flood in (("2026-12-19T11:14+00:00", 1.9, False), ("2026-12-19T16:48+00:00", 1.8, True),
                         ("2026-12-19T23:14+00:00", 4.2, False)):
        c = currents.station_value(st, t)
        if abs(c.speed_kn - kn) > 0.06 or (c.set_deg < 180) != flood:      # flood NE, ebb SW
            out.append(f"Active Pass {t}: {c.speed_kn:.2f} kn toward {c.set_deg:.0f}, not {kn} kn")
    return "; ".join(out) or None


@check("sunrise 07:55 and sunset 16:20 in Seattle on 21 Dec 2026, within 2 minutes")
def sun():
    from .sun import sun_times
    sun = sun_times(47.6, -122.33, date(2026, 12, 21))
    rise, sset = sun.sunrise, sun.sunset
    for t, (h, m) in ((rise, (7, 55)), (sset, (16, 20))):
        if abs(t - datetime(2026, 12, 21, h, m, tzinfo=LOCAL_TZ)) > timedelta(minutes=2):
            return f"{t.astimezone(LOCAL_TZ):%H:%M}, not {h:02d}:{m:02d}"


@check("the polar's own table: 7.72 kn at 90° in 12 kn; never under the beat angle or over 150°")
def polar():
    from .polar import load
    p = load(her().boat)
    return (_differs(round(p.speed(90, 12), 2), 7.72)
            or _differs(p.speed(10, 12), p.speed(p.beat_angle(12), 12)) or _differs(p.speed(180, 12), p.speed(150, 12)))


@contextlib.contextmanager
def _put(obj, **new):
    """obj's attributes replaced for a while."""
    old = {k: getattr(obj, k) for k in new}
    for k, v in new.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(obj, k, v)


@check("a beam reach of 10 nm takes its distance over the polar speed, plus or minus the current along it")
def timing():
    from . import currents, route, wind
    from .polar import load
    t0 = datetime(2026, 12, 21, 18, tzinfo=UTC)
    wps = [route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.70 + 10 / 60, -122.44, "B")]
    kn = load(her().boat).speed(90, 8) * (1 - route.sailing_wave_speed_loss(8, 90))
    west = lambda la, lo, t: wind.Wind(t, 8.0, 270.0, None, "test")
    with _put(wind, fetch=lambda *a, **k: None, wind_at=west), _put(route, narrow_pass_at=lambda la, lo: ""):
        for along in (0.0, 1.5, -1.5):
            legs = route.build_legs(wps)
            cur = currents.Current(t0, abs(along), 0.0 if along >= 0 else 180.0, "test")
            route.simulate(her(), legs, t0, current_fn=lambda q: [cur] * len(q))
            got, want = (legs[-1].end - t0).total_seconds() / 60, 60 * legs[0].dist_nm / (kn + along)
            if abs(got - want) > 0.5:
                return f"{got:.1f} min with {along:+.1f} kn of current, not {want:.1f}"


@check("a fixed speed (--speed): 5 kn whatever the wind, slower only by the way sailed on a beat; no polar in the warning")
def fixed_speed():
    from . import route
    from .polar import load
    t0, out = datetime(2026, 12, 21, 18, tzinfo=UTC), []
    cfg = her(speed=5.0, night_ok=True)
    b = cfg.boat
    for tws in (2.0, 12.0, 28.0):
        for twd, mode, vmg in ((90.0, "sail", 5.0), (0.0, "tack", 5.0 * math.cos(math.radians(b.beat_angle_deg))),
                               (180.0, "gybe", 5.0 * math.cos(math.radians(180 - b.max_true_wind_angle_deg)))):
            m, _, _, kn, got = route.sail(cfg, load(b), tws, twd, 0.0)
            if m != mode or abs(kn - 5.0) > 1e-9 or abs(got - vmg) > 1e-6:
                out.append(f"{tws:g} kn from {twd:g}°: {m} at {kn:.2f} kn, {got:.2f} toward the mark")
        if route.motor_kn(b, b.motor_speed_kn, tws, 0.0) != 5.0:
            out.append(f"under motor into {tws:g} kn: not 5 kn")
    wps = [route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.72, -122.44, "B")]
    legs = route.build_legs(wps)
    for s in legs[0].steps:
        s.t, s.dt_h, s.tws, s.twd, s.gust, s.wind_model, s.sog = t0, 0.02, 25.0, 90.0, None, "HRRR", 5.0
    text = " ".join(route.warnings(cfg, wps, legs, t0))
    if "polar" in text or "same 5 kn" not in text:
        out.append(f"the warning: {text}")
    return "; ".join(out) or None


@check("sail configurations: 1 gybes at 150°, 2 sails dead downwind (5.77 kn in 12), alike upwind; an empty or wrong one refused")
def sails():
    import openpyxl
    from . import route
    from .polar import load
    out, speeds = [], {}
    start = "| Setting | Value |\n|---|---|\n| draft_ft | 6 |\n| air_draft_ft | 65 |\n| sail_configuration | 1 |\n"
    head = "### Sail Configuration 1\nJib.\n| Setting | Value |\n|---|---|\n| downwind_safety_angle_deg | 0 |\n"
    tab = "| True wind angle | 6 kn | 12 kn |\n|---|---|---|\n| Beat angle | 44° | 40° |\n| Beat speed | 4 | 5 |\n| 90° | 5 | 7 |\n"
    for n, dead, kn, vmg in ((1, "gybe", 6.16, 6.16 * math.cos(math.radians(30))), (2, "sail", 5.77, 5.77)):
        cfg = her(n)
        with _put(route, wave_loss=lambda boat, tws, twa: 0.0):
            mode, _, _, got, made = route.sail(cfg, load(cfg.boat), 12.0, 180.0, 0.0)
        if mode != dead or abs(got - kn) > 0.005 or abs(made - vmg) > 0.005:
            out.append(f"configuration {n} dead downwind: {mode} at {got:.2f} kn, {made:.2f} toward the mark")
        speeds[n] = [load(cfg.boat).speed(a, w) for a in (30, 41, 60, 90) for w in (6, 9, 12, 20)]
    if speeds[1] != speeds[2]:
        out.append("the same sails upwind, not the same speeds")
    said = route.assumptions(her(2, night_ok=True))
    if "without gybing" not in said[1] or "Sail Configuration 2" not in said[0]:
        out.append("the Assumptions do not name configuration 2 or its course downwind")
    for n in (3, 7):
        try:
            her(n)
            out.append(f"configuration {n} was accepted")
        except SystemExit:
            pass
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "Test.md"
        for text, why in ((start + head + tab, "ends at 90°"), (start + head + tab.replace("| 5 | 7 |", "| 5 |"), "1 values for 2"),
                          (start + head + tab.replace("| 7 |", "| x |"), "not a number"), (start, "not there"),
                          (start + (head + tab).replace("tion 1", "tion 1 - Jib"), "nothing else"),
                          (start + (head + tab).replace("| 0 |", "| 90 |\n| max_gust_kn | 20 |").replace("| 90 |", "| 89 |", 1)
                           .replace("| 90° | 5", "| 91° | 5"), "sail_configuration_above")):
            f.write_text(text, encoding="utf-8")
            try:
                boat_mod.read(f)
                out.append(f"accepted: {why}")
            except ValueError as ex:
                if why not in str(ex):
                    out.append(f"{why}: {ex}")
        wb = openpyxl.Workbook()                     # a boat file as before: a spreadsheet, the angle from the bow
        for row in (("TWA / TWS", 6, 12), ("Beat angle (TWA)", 44, 40), ("Beat speed", 4, 5),
                    ("Boat speed (kt) by true wind angle",), (90, 5, 7), (160, 3, 6)):
            wb.active.append(row)
        wb.save(Path(d) / "p.xlsx")
        f.write_text("| Setting | Value |\n|---|---|\n| draft_ft | 6 |\n| air_draft_ft | 65 |\n| polar_filename | p.xlsx |\n| polar_sheet_name | Sheet |\n"
                     "| max_true_wind_angle_deg | 160 |\n", encoding="utf-8")
        b = boat_mod.read(f)
        if b.max_true_wind_angle_deg != 160 or load(b).speed(170, 12) != 6:
            out.append("a polar spreadsheet is not read as before")
    return "; ".join(out) or None


@check("the most wind for a spinnaker: down where the forecast first passes it and not up again, the note says where; none for the genoa")
def wind_limit():
    from . import route
    from .wind import Wind
    t0, out = datetime(2026, 12, 21, 18, tzinfo=UTC), []
    wps = [route.Waypoint(47.90, -122.44, "A"), route.Waypoint(47.80, -122.44, "B"), route.Waypoint(47.70, -122.44, "C")]
    # from behind (north), sailing south: 12 kn, a gust of 24 at 47.76, then 10 kn again
    blow = lambda la, lo, t: Wind(t, 12.0 if la > 47.78 else 10.0, 0.0, 24.0 if 47.75 < la < 47.77 else 14.0, "HRRR")

    def run(n, wind=blow, speed=None):
        cfg = her(n, speed)
        legs = route.build_legs(wps)
        with _put(route.wind_mod, wind_at=wind, fetch=lambda pts: None), _put(route, narrow_pass_at=lambda la, lo: ""):
            route.simulate(cfg, legs, t0, current_fn=lambda q: [None] * len(q))
        return route.sail_change_note(cfg.boat, legs), [s for l in legs for s in l.steps]
    for speed in (None, 6.0):
        note, st = run(2, speed=speed)
        first = next((s for s in st if s.sails == 1), None)
        if first is None or not 47.774 < first.lat < 47.7775:     # the edge of the forecast point 47.763's square (wind.grid)
            return "the spinnaker is not taken down at the gust"
        if any((s.mode, s.sails) != (("sail", 2) if s.t < first.t else ("gybe", 1)) for s in st):
            out.append("not dead downwind with the spinnaker before, or not gybing without it to the end")
        note = " ".join(note)
        if "Change sails by" not in note or "B → C" not in note or "gusts over 20 kn" not in note or "no spinnaker" not in note:
            out.append(f"the note: {note}")
    note, st = run(2, lambda la, lo, t: Wind(t, 16.0, 0.0, None, "HRRR"))
    if any(s.sails != 1 for s in st) or "from the start" not in " ".join(note):
        out.append("16 kn from the start: the spinnaker is up")
    note, st = run(1)
    if any(s.sails != 1 for s in st) or note:
        out.append("a change of sails for the genoa, which has no limit")
    want = '"Chance" · draft 6 ft · air draft 65 ft · 130% genoa and main sail, no spinnaker.'
    out += [x for x in [_differs(her().boat.header(), want)] if x]
    return "; ".join(out) or None


@check("a powerboat: her cruising speed at every wind, straight along the course, no words about sailing")
def powerboat():
    from . import crosscheck, route
    from .polar import load
    head = "| Setting | Value |\n|---|---|\n| vessel_name | Test |\n| boat_type | powerboat |\n| draft_ft | 4 |\n| air_draft_ft | 20 |\n"
    sailing = "| sail_configuration | 1 |\n| polar_filename | none.xlsx |\n| beat_angle_deg | 45 |\n"         # left from a sailboat's file: ignored
    t0, out = datetime(2026, 12, 21, 18, tzinfo=UTC), []
    with tempfile.TemporaryDirectory() as d:
        good, bad, plain = Path(d) / "Good.md", Path(d) / "Bad.md", Path(d) / "Plain.md"
        plain.write_text("| Setting | Value |\n|---|---|\n| draft_ft | 6 |\n| air_draft_ft | 65 |\n| avg_speed_under_sail_no_polar | 6 |\n", encoding="utf-8")
        if boat_mod.read(plain).power:                   # a sailboat unless the boat file says otherwise (the user)
            out.append("a boat file without boat_type was taken as a powerboat")
        good.write_text(head + sailing + "| motor_speed_kn | 9 |\n", encoding="utf-8")
        bad.write_text(head, encoding="utf-8")
        try:
            boat_mod.read(bad)
            out.append("a powerboat without a cruising speed was accepted")
        except ValueError as ex:
            if "cruising speed" not in str(ex):
                out.append(f"without a cruising speed: {ex}")
        for kn in (9.0, 12.0):                       # hers, then --speed 12
            b = boat_mod.chosen(str(good))
            cfg = Settings(b if kn == 9.0 else boat_mod.at_speed(b, kn), night_ok=True)
            for tws in (0.0, 12.0, 35.0):
                for twd in range(0, 360, 15):
                    got = route.sail(cfg, load(cfg.boat), tws, float(twd), 0.0)
                    if got[0] != "motor" or got[2:] != (1.0, kn, kn):
                        out.append(f"{tws:g} kn from {twd}°: {got}")
        cfg = Settings(boat_mod.chosen(str(good)), night_ok=True)
        legs = route.build_legs([route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.90, -122.44, "B")])
        wps = [legs[0].a, legs[0].b]
        for i, s in enumerate(legs[0].steps):        # a gale on the nose, and a front half way
            s.t, s.dt_h, s.sog, s.mode, s.boat_kn, s.vmg = t0 + timedelta(minutes=5 * i), 1 / 12, 9.0, "motor", 9.0, 9.0
            s.tws, s.gust, s.wind_model = 28.0, 40.0, "HRRR"
            s.twd = 0.0 if i < len(legs[0].steps) / 2 else 120.0
        shifts = crosscheck.wind_shifts(legs, {id(s): legs[0] for s in legs[0].steps}, cfg.boat.power)
        text = route.report(cfg, wps, legs, t0, route.warnings(cfg, wps, legs, t0) + shifts, show_legs=True,
                            assum=route.assumptions(cfg, legs=legs))
        if not shifts or "Wind above 20 kn" not in text or "same 9 kn" not in text:
            out.append("the warnings of strong wind or the wind change are missing")
        if words := re.findall(r"\b(?:sail\w*|tack\w*|gyb\w*|reef\w*|polar|beat|VMG|TWA)\b", text, re.I):
            out.append(f"sailing words in the plan: {', '.join(sorted(set(words)))}")
        marked = [c["quote"] for p in route.pass_records() for c in p.get("cautions", []) if not route._for_boat(cfg.boat, c)]
        if len(marked) != 2:
            out.append(f"{len(marked)} cautions about sailing left out, not 2")
    return "; ".join(out[:4]) or None


@check("the recommended departure: safety before speed, no departure under a bridge too low, the true reason given")
def departures():
    from . import route
    t0 = datetime(2026, 12, 21, 17, tzinfo=UTC)
    sset = t0 + timedelta(hours=7)

    def row(h, hours_, tws=10, gust=12, low=()):
        d = t0 + timedelta(hours=h)
        end = d + timedelta(hours=hours_)
        return {"depart": d, "arrive": end, "minutes": hours_ * 60, "after_sunset": max(0.0, (end - sset).total_seconds() / 60),
                "twilight_min": 35.0,
                "tws_max": tws, "gust": gust, "passes": [], "gates": [], "slack_miss": 0.0, "bridges_low": list(low),
                "gale_warn": [], "planned": False, "motor_nm": 0}
    fast_gale, slow_calm, fast_low = row(0, 4, 36, 45), row(1, 5), row(2, 3, low=["A cable at 11:00 (-1.0 ft)"])
    rows = [fast_gale, slow_calm, fast_low]
    rec = route.rank_departures(rows, False)
    if rec is not slow_calm:
        return "a departure in a gale or under a bridge too low was preferred"
    why = route.proposed_why(rec, rows, sset, False, False)
    if "safest" not in why or "36 kn" not in why:
        return f"reason given: {why}"
    if (why := route.proposed_why(slow_calm, [slow_calm, row(2, 5.5)], sset, False, False)) != "the fastest that arrives before sunset":
        return f"reason given: {why}"
    windy_early, calm_late, gale_early = row(-1, 8.5, 23, 26), row(1, 8), row(-1, 8.2, 36, 45)   # 30 min, 2 h, 12 min after sunset
    if route.rank_departures([windy_early, calm_late], True, light=True) is not windy_early:
        return "gusts outweighed arriving by the end of twilight on a day too short"
    if route.rank_departures([gale_early, calm_late], True, light=True) is not calm_late:
        return "a gale did not outweigh arriving by the end of twilight"
    if route.rank_departures([fast_low], False) is not None:
        return "a departure that cannot pass a bridge was recommended"


@check("every departure ruled out: up to 1 kn at the critical passes all count as slack, the fastest of them is taken")
def all_ruled_out():
    from . import route
    gate = lambda kn: [{"name": "Test Narrows", "t": "2026-12-21T20:00+00:00", "miss": 20.0, "slack": None, "kn": kn}]
    over = [route.over_slack_kn(gate(kn)) for kn in (0.0, 1.0, 1.5)] + [route.over_slack_kn([])]
    if over != [0.0, 0.0, 0.5, 0.0]:
        return f"over 1 kn by {over}"
    wps = [route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.90, -122.44, "B")]
    day = date(2027, 6, 20)
    kns, took = {9: 0.9, 10: 0.2, 11: 3.0}, {9: 100, 10: 130, 11: 60}      # hour -> current at the pass, minutes

    def row(boat, d, ls, depart, sset, bridges=None):
        h = d.astimezone(LOCAL_TZ).hour
        m = took.get(h, 90)
        return {"depart": d, "arrive": d + timedelta(minutes=m), "minutes": m, "after_sunset": 0.0, "twilight_min": 35.0, "tws_max": 10, "gust": 12,
                "passes": [], "gates": [], "at_passes": gate(kns.get(h, 4.0)), "slack_miss": 0.0, "bridges_low": ["A cable (-1.0 ft)"],
                "gale_warn": [], "planned": False, "motor_nm": 0}
    with _put(route, timed=lambda *a: [], depart_row=row, now_utc=lambda: datetime(2027, 6, 1, tzinfo=UTC)):
        got, _, warn, _ = route.propose_departure(her(), wps, day)
    if got.astimezone(LOCAL_TZ).hour != 9:
        return f"{got.astimezone(LOCAL_TZ):%H:%M} proposed, not 09:00 (0.9 kn, faster than 10:00 with 0.2 kn)"
    if "another day" in warn:
        return warn


@check("a day too short for full hours: sunrise and first light are tried, motored where that brings her in by the end of twilight, and proposed only then")
def early_start():
    from . import route, wind
    day = date(2026, 12, 30)
    a = route.Waypoint(48.14, -123.40, "A")

    def propose(nm):                             # due west, no wind, no current: 5 kn under sail, 6 under motor
        wps = [a, route.Waypoint(48.14, -123.40 - nm / 60 / math.cos(math.radians(48.14)), "B")]
        with _put(route, now_utc=lambda: datetime(2026, 12, 29, tzinfo=UTC), plan_currents=lambda q: [None] * len(q),
                  critical_passes=lambda ls: [], official_gales=lambda ls: [], shallow_pass_check=lambda boat, ls: [],
                  narrow_pass_at=lambda *x: "", _TIMED={}), _put(wind, OFF=True, _cache={}):
            d, note, _, cfg = route.propose_departure(her(), wps, day)
            win = route.departure_window(cfg, wps, route.timed(cfg, wps, d), d)
            rec = next(r["depart"] for r in win["rows"] if r["recommended"]) if win else d
            return f"{d.astimezone(LOCAL_TZ):%H:%M}", cfg.daylight_sog > 0, note, rec == d
    # 8 h 26 min from sunrise (08:03) to sunset, twilight 34 min before and after
    # in time from 09:00; at sunrise; in first light; in first light, in by twilight; motored from sunrise; motored
    # from first light, in by twilight; too long for any of them
    want = [(35, "09:00", False), (40, "08:04", False), (44, "07:28", False), (47, "07:28", False), (50, "08:04", True),
            (54, "07:28", True), (62, "09:00", False)]
    out, notes = [], []
    for nm, _, _ in want:
        at, motored, note, same = propose(nm)
        if not same:
            return f"{nm} nm: the window recommends another departure than the {at} proposed"
        out.append((nm, at, motored))
        notes.append(note)
    return _differs(out, want) or next((n for n in notes[1:6] if "end of twilight" not in n and "before sunset;" not in n), None)


@check("a Claude session opening starts the downloads again: a fill cut off first, else the background download; nothing before setup or after a stop on request")
def session_start():
    from . import prime

    class Job:
        def __init__(self, state, on=False):
            self.st, self.on = {"state": state, "t": time.time()} if state else {}, on

        def running(self):
            return self.on

        def state(self):
            return self.st

    def did(fill, back):
        with _put(prime, FILL_JOB=fill, BACKGROUND_JOB=back, start_fill=lambda a: "fill", start_background=lambda: "download"):
            return prime.resume_session()
    done = Job("done")
    got = [did(Job(None), Job(None)), did(Job("started"), Job(None)), did(Job("started", True), Job(None)),
           did(done, Job(None)), did(done, Job(None, True)), did(done, Job("stopped"))]
    if (bad := _differs(got, [None, "fill", None, "download", None, None])):
        return bad
    hooks = json.loads((common.PROJECT_DIR / ".claude" / "settings.json").read_text(encoding="utf-8"))["hooks"]["SessionStart"]
    return None if "--resume" in hooks[0]["hooks"][0]["args"] else "the project's Claude settings do not run --resume"


@check("a June window lists every hourly departure that arrives before sunset (05:10 to 21:11)")
def long_day():
    from . import route
    wps = [route.Waypoint(47.70, -122.44, "A"), route.Waypoint(47.90, -122.44, "B")]
    depart = datetime(2027, 6, 20, 9, tzinfo=LOCAL_TZ).astimezone(UTC)

    class Leg:                                                          # 2 h whenever it leaves
        def __init__(self, d):
            self.start, self.end, self.steps, self.dist_nm = d, d + timedelta(hours=2), [], 12.0

    def row(boat, d, ls, dep, sset, bridges=None):
        return {"depart": d, "arrive": ls[-1].end, "minutes": 120, "after_sunset": 0.0, "twilight_min": 35.0, "wind": "10 kn", "tws_max": 10, "gust": 12,
                "passes": [], "gates": [], "slack_miss": 0.0, "bridges_low": [], "gale_warn": [], "planned": d == depart,
                "stalled": False, "motor_nm": 0}
    with _put(route, timed=lambda cfg, w, d: [Leg(d)], depart_row=row, now_utc=lambda: datetime(2027, 6, 1, tzinfo=UTC)):
        w = route.departure_window(her(), wps, [Leg(depart)], depart)
    hours = [r["depart"] if isinstance(r["depart"], datetime) else datetime.fromisoformat(r["depart"]) for r in w["rows"]]
    return _differs([h.astimezone(LOCAL_TZ).hour for h in hours], list(range(6, 20)))

@check("a depth grid with a gap never passes a leg: the second source is asked, else it stays undecided")
def grid_gap():
    from . import depth
    leg = (47.80, -122.46, 47.81, -122.46)

    def status(ncei, bt):
        """An undecided leg with a gap in its middle: NCEI's and BlueTopo's depth (m) there, None for no value."""
        r = depth.LegCheck(need_ft=20)
        r.status = "UNDECIDED"
        n = len(depth.points_along(*leg, depth.GRID_STEP_M))
        with _put(depth, _ncei_guarded=lambda pts: [-50.0] * (n // 2) + [ncei] + [-50.0] * (n - n // 2 - 1),
                  bluetopo_elevations=lambda pts: [bt] * len(pts), _bt_gaps_ok=True):
            depth.grid_check(r, *leg, metres_from_feet(her().boat.min_depth_ft))
        return r.status
    out = [f"{what}: {got}, not {want}" for what, a, b, want in (
        ("no gap", -50.0, None, "PASS"), ("a gap neither source fills", None, None, "UNDECIDED"),
        ("a gap BlueTopo fills, deep", None, -50.0, "PASS"), ("a gap BlueTopo fills, shallow", None, -3.0, "FAIL"),
        ("a shallow spot", -3.0, None, "FAIL")) if (got := status(a, b)) != want]
    return "; ".join(out) or None


@check("the minimum depth is draft + 11 ft (17 ft for 6); for 18 ft a line charted 18 ft (5.4 m) is deep enough, 5.3 m is not")
def minimum_depth():
    import numpy as np
    from . import boat as boat_mod, pathfinder
    b = boat_mod.read(boat_mod.BOATS_DIR / "Tartan 4100.md")
    text = b.file.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as d:
        f = Path(d) / "x.md"
        f.write_text(text.replace("| draft_ft | 6 |", "| draft_ft | 4.5 |"), encoding="utf-8")
        shoal_draft = boat_mod.read(f).min_depth_ft
        f.write_text(text.replace("| depth_margin_ft | 11 |", "| min_depth_ft | 20 |"), encoding="utf-8")
        old_file = boat_mod.read(f).min_depth_ft
    if (b.min_depth_ft, shoal_draft, old_file) != (17, 15.5, 20):
        return f"minimum depth {b.min_depth_ft:g}, {shoal_draft:g} for a draft of 4.5 ft, {old_file:g} from an old file with 20"
    # cells (band: an area's shallow edge, shoal: its deep edge): 18-30 ft, 0-18 ft, 5.3-9.1 m, and a sounding of 18 ft (5.4 m) and of 5.3 m in deep water
    water = {"base": np.full(5, pathfinder.WATER), "band": np.array([540, 0, 530, 3000, 3000]),
             "shoal": np.array([910, 540, 910, 9000, 9000]), "haz": np.array([3000, 3000, 3000, 540, 530])}
    cls, haz = pathfinder.classify(water, metres_from_feet(18))
    want = [pathfinder.OPEN, pathfinder.SHOAL, pathfinder.BAND, pathfinder.OPEN, pathfinder.OPEN]
    if list(cls) != want or list(haz) != [False, False, False, False, True]:
        return f"cells {list(cls)} (want {want}), hazards {list(haz)}"


@check("poorly surveyed shallow water is named: Skagit Bay is grade C on the chart, off Shilshole is not; 18 ft warns, 30 ft does not; water without a grade (Case Inlet) gets the milder warning, Canadian water none")
def surveys():
    from types import SimpleNamespace as N
    from . import depth, pathfinder, route
    skagit, shilshole = depth.poor_surveys([(48.33, -122.50), (47.6808, -122.4126)])
    if not skagit or skagit["grade"] != 4 or shilshole:
        return f"Skagit Bay {skagit and skagit['grade']} (want 4), off Shilshole {shilshole and shilshole['grade']} (want none)"
    leg = N(a=N(lat=48.33, lon=-122.50, name="A"), b=N(lat=48.331, lon=-122.50, name="B"), depth={"status": "PASS"}, steps=[])
    said = []
    for charted in (18.0, 30.0):
        with _put(pathfinder, charted_depths_ft=lambda pts, d=charted: [d] * len(pts)):
            said.append(route.survey_warnings(her().boat, [leg]))
    if len(said[0]) != 1 or "off by 7 ft and shoals 0.3 nm out of place (grade C" not in said[0][0] or said[1]:
        return f"at 18 ft {said[0]}, at 30 ft {said[1]}"
    case, discovery, budd, georgia = depth.poor_surveys([(47.33, -122.80), (48.05, -122.88), (47.10, -122.91), (49.05, -123.40)])
    if case is not depth.UNGRADED or discovery is not depth.UNGRADED or budd or georgia:
        return f"without a grade: Case Inlet {case}, Discovery Bay {discovery} (want both), Budd Inlet {budd}, Strait of Georgia {georgia} (want none)"
    leg = N(a=N(lat=47.33, lon=-122.80, name="A"), b=N(lat=47.331, lon=-122.80, name="B"), depth={"status": "PASS"}, steps=[])
    said = []
    for charted in (18.0, 30.0):
        with _put(pathfinder, charted_depths_ft=lambda pts, d=charted: [d] * len(pts)):
            said.append(route.survey_warnings(her().boat, [leg]))
    if len(said[0]) != 1 or not said[0][0].startswith("Survey quality not stated") or said[1]:
        return f"without a grade: at 18 ft {said[0]}, at 30 ft {said[1]}"


@check("the Hood Canal Bridge is passed at its opening span: the route goes through it, and a leg over the pontoons is warned of")
def floating_bridge():
    from types import SimpleNamespace as N
    from . import depth, route

    def crossed(*wps):
        legs = []
        for a, b in zip(wps, wps[1:]):
            cs = [{**c, "lat": a.lat + c["frac"] * (b.lat - a.lat), "lon": a.lon + c["frac"] * (b.lon - a.lon)}
                  for c in depth.check_leg(a.lat, a.lon, b.lat, b.lon, her().boat).clearances]
            legs.append(N(a=a, b=b, crossings=cs, steps=[N(lat=a.lat, lon=a.lon, t=datetime(2026, 12, 28, 21, tzinfo=UTC))]))
        return route.bridge_table(her().boat, legs)
    wps = _find((47.7657, -122.7444, "South"), (47.9000, -122.6000, "North")).waypoints
    rows = crossed(*wps)
    if len(rows) != 1 or rows[0]["status"] == "NO PASSAGE" or "33 CFR 117.1045" not in (rows[0]["remark"] or ""):
        return f"the route crosses at {[(r['name'], r['status'], r['lon']) for r in rows]}"
    if abs(rows[0]["lon"] + 122.6230) > 0.0006:                          # about 45 m; the opening is 180 m wide
        return f"crossed at {rows[0]['lon']:.4f}, not in the middle of the opening (-122.6230)"
    over = crossed(N(lat=47.8580, lon=-122.6350, name="A"), N(lat=47.8680, lon=-122.6230, name="B"))
    if len(over) != 1 or over[0]["status"] != "NO PASSAGE" or over[0]["remark"]:
        return f"a leg over the pontoons: {[(r['name'], r['status'], r['remark']) for r in over]}"


@check("a bridge or cable is crossed where the leg cuts it, not at the nearest point drawn on it")
def crossing():
    from .depth import _frac_along
    leg = (48.0, -123.0, 48.1, -123.0)                                   # due north
    line = lambda *p: {"geometry": {"paths": [[list(q) for q in p]]}}
    slanted = line((-123.05, 48.0), (-122.95, 48.05))                    # cuts it a quarter of the way; its ends lie at 0 and 1/2
    band = {"geometry": {"rings": [[[-123.05, 48.06], [-122.95, 48.06], [-122.95, 48.08], [-123.05, 48.08], [-123.05, 48.06]]]}}
    beyond = line((-123.05, 48.1001), (-122.90, 48.1001))                # just past the leg's end
    return "; ".join(x for x in (_differs(_frac_along(slanted, *leg), 0.25, 0.001), _differs(_frac_along(band, *leg), 0.7, 0.001),
                                 _differs(_frac_along(beyond, *leg), 1.0, 0.001)) if x) or None


@check("a bridge a general chart draws out of place is the one charted beside it; a detailed chart's second one is not")
def same_bridge():
    from .route import _join_general_copies
    c = lambda lat, ft, chart: {"type": "bridge", "lat": lat, "lon": -122.55, "clearance_ft": ft, "chart": chart}
    narrows = [c(47.2682, 180.0, "harbour")]
    for lat, chart, want in ((47.2724, "general", 1), (47.2724, "harbour", 2), (47.2900, "general", 2)):
        if (n := len(_join_general_copies([[c(lat, None, chart)], list(narrows)]))) != want:
            return f"{chart} {abs(lat - 47.2682) * 111.2:.1f} km away: {n} bridges, not {want}"


@check("a leg in a pass's channel is reported at the distance and depth it was checked at (50 m, 12 ft)")
def pass_wording():
    from .depth import LegCheck
    r = LegCheck(buffer_m=50, need_ft=12, shoal_sounding_m=2.0, grid_min_ft_mllw=15)
    r.status = "FAIL"
    s = r.summary()
    return None if "within 50 m" in s and "grid minimum" not in s else s


@check("the PDF has every word and link of its page, whole times, long tables, cells and pictures taller than a page, and no empty page at the end")
def pdf_whole():
    import base64
    from PIL import Image
    from pypdf import PdfReader
    from . import pdf
    pic = io.BytesIO()
    Image.new("RGB", (60, 120), "#88aacc").save(pic, "JPEG")            # twice as high as wide: over a page
    img = f"<img src='data:image/jpeg;base64,{base64.b64encode(pic.getvalue()).decode()}' width='60' height='120'>"
    rows = "".join(f"<tr><td><span class='an' style='background:#c4001a'>{i}</span></td><td><a href='https://example.org/?a={i}&amp;b=2'>Stop {i} → Saanich</a></td>"
                   f"<td>1{i % 10}:25–1{i % 10}:39</td><td class='minus'>-1.{i} ft</td><td>{'wind over a long stretch of water ' * (i % 5)}</td></tr>" for i in range(60))
    head = "<thead><tr><th>#</th><th>Leg</th><th>Time</th><th>Tide</th><th>Notes</th></tr></thead>"
    plan = ("<html><head><title>T</title><style>:root{--accent:#1f5fd6}</style></head><body><header class='band'><h1>A &amp; B</h1><p class='boat'>Boat · 6 ft</p>"
            "<p class='eta'>Depart: <b>08:00</b><span class='gap'></span>ETA: <b>12:00</b></p><ul class='figs'><li>Distance<b>30.7 nm</b></li></ul>"
            "<section class='warn'><h2>Warnings</h2><ul><li>≥ 25 kn, “gusts” ¶20, SX̱IXEȾEN, −2°</li></ul></section>"
            "<section class='marine'><h2>Weather</h2><ul><li><a href='https://example.org/x'>Zone</a></li></ul></section></header>"
            f"<figure class='static'>{img}</figure><p class='small legend'><span><svg class='sym' width='30' height='14'><path d='M3 7H26M20 3L26 7' stroke='#111111' "
            f"stroke-width='2'/></svg> wind</span></p><section class='rest'><h2>Legs</h2><table>{head}<tbody>{rows}</tbody></table>"
            f"<h2>Tall</h2><table><tr><td>one cell: {'<br>'.join(f'line {i}' for i in range(150))}</td><td>end</td></tr></table><aside>an element <i>not</i> known</aside></section></body></html>")
    trip = "<html><body><h1>Trip</h1><div class='days'>" + "".join(
        f"<div class='day'><h2>Day {d}</h2><p><b>08:00 → 12:00</b></p><ul>{'<li>gusts <span class=red>30 kn</span> on this day</li>' * n}</ul></div>"
        for d, n in ((1, 3), (2, 90), (3, 4))) + "</div><p class='note'>The end.</p></body></html>"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        for name, page in (("plan", plan), ("trip", trip)):
            f = pdf.write_pdf(page, Path(d) / "new" / f"{name}.pdf")
            if gone := pdf.lost(page, f):
                return f"{name}: lacks {gone[:4]}"
            if not pdf.lost(page.replace("</body>", "<p>never printed</p></body>"), f):
                return "a missing sentence was not noticed"
            text = "\n".join(p.extract_text() for p in PdfReader(f).pages)
            if name == "plan" and (n := len(re.findall(r"1\d:25–1\d:39", text))) != 60:
                return f"{60 - n} of 60 times broken over two lines"
        for gap in range(0, 28, 3):            # a page just full, to within 3 px, must not start an empty one
            for n in range(38, 41):
                f = pdf.write_pdf(f"<html><body><h2 style='margin-top:{gap}px'>T</h2>" + "<p class='note'>line</p>" * n + "</body></html>", Path(d) / "full.pdf")
                if not all(p.extract_text().strip() for p in PdfReader(f).pages):
                    return f"an empty page after {n} lines"
                f = pdf.write_pdf(f"<html><body><h2 style='margin-top:{gap}px'>T</h2>" + "<p class='note'>line</p>" * n + f"<figure>{img}</figure></body></html>", Path(d) / "map.pdf")
                if not all(p.extract_text().strip() or len(p.images) for p in PdfReader(f).pages):
                    return f"an empty page between {n} lines and the map"


@check("secure connections work where Python finds no root certificates (python.org's Python on a Mac)")
def certificates():
    import ssl
    with _put(ssl.SSLContext, load_default_certs=lambda self, purpose=None: None):
        bare, ours = ssl.create_default_context(), common.tls_context()
    if bare.cert_store_stats()["x509_ca"] or ours.verify_mode != ssl.CERT_REQUIRED or not ours.check_hostname:
        return "the test did not take the certificates away, or the checks are off"
    return None if ours.cert_store_stats()["x509_ca"] > 50 else "no root certificates"


@check("every tool prints →, − and ⚠ on Windows: utf8_console() is called before its arguments are read")
def utf8_output():
    bad = []
    for f in sorted(Path(__file__).parent.glob("*.py")):
        text = f.read_text(encoding="utf-8")
        if "\nif __name__ ==" not in text:
            continue
        start = re.search(r"^def main\(", text, re.M)
        body = text[start.start():] if start else text[text.index("\nif __name__ =="):]
        call, args = re.search(r"^\s+(common\.)?utf8_console\(\)", body, re.M), body.find(".parse_args(")
        if not call or 0 <= args < call.start():
            bad.append(f.name)
    return ", ".join(bad) or None


@check("a quiet plan: the console gets only the lines for the user, the log everything, and an error gets out")
def quiet_plan():
    from . import progress
    console = io.StringIO()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, contextlib.redirect_stdout(console):
        log, stopped = Path(d) / "a.txt", False
        try:
            with progress.quiet(log):
                print("bridge closed →")
                print("chart grid", file=sys.stderr)
                progress.tell("Route found: 15.2 nm.")
                raise SystemExit("Route not possible")
        except SystemExit:
            stopped = True
        print("after")
        text = log.read_text(encoding="utf-8")
    if console.getvalue() != "Route found: 15.2 nm.\nafter\n":
        return f"the console got {console.getvalue()!r}"
    lost = [w for w in ("bridge closed →", "chart grid", "Route found", "Route not possible") if w not in text]
    return f"not in the log: {lost}" if lost else None if stopped else "the error did not get out"


# ================================================================ failures

def _http_error(code: int):
    def fetch(url, body=None, timeout=None):
        raise urllib.error.HTTPError(url, code, "test", {}, None)
    return fetch


@contextlib.contextmanager
def _servers(fetch):
    """Every web request answered by fetch, and what a run remembers of failures kept in a temporary
    folder; the waits between tries left out."""
    from . import currents, notices, retry
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        d = Path(d)
        with _put(common, _fetch=fetch, SERVER_STATUS=d / "status.json", _status=None, SERVICE_LOG=d / "log.txt",
                  FORECAST_CACHE=d / "forecast", REFRESH_WANTED=d / "wanted.json", _host_down={}, _connect_fails={}, _answer_fails={}, _host_last={}, _host_slots={}), \
                _put(retry, sleep=lambda s: None), _put(notices, DIR=d / "notices"), \
                _put(currents, SSCOFS_CACHE=d / "sscofs", _available={}, _uv={}, _raw={}, _disk_loaded=set()):
            yield d


@check("Notices to Mariners: given up at the time limit, and the reason named (too slow, HTTP 503)")
def notices_fail():
    from . import notices
    out = []
    for fetch, limit, want in ((lambda *a: time.sleep(30), 1.0, "responded too slowly"),
                               (_http_error(503), 8.0, "HTTP error 503")):      # its one retry comes 2 s later
        with _servers(fetch), _put(notices, MAX_S=limit):
            t0 = time.monotonic()
            _, failed = notices.Reading().items()
            took = time.monotonic() - t0
        if len(failed) != 2 or not all(want in x for x in failed) or took > limit + 1:
            out.append(f"after {took:.1f} s: {failed}, not \"{want}\" for both")
    return "; ".join(out) or None


@check("a server found down is not asked again for 2 h, then asked even if nobody renewed its status")
def server_status():
    host = "nonna-geoserver.data.chs-shc.ca"
    asked = []

    def fetch(url, body=None, timeout=None):
        asked.append(url)
        raise urllib.error.HTTPError(url, 503, "test", {}, None)
    out = []
    with _servers(fetch):
        def tries(age_h, up=False) -> int:
            if age_h is not None:
                common.SERVER_STATUS.write_text(json.dumps({host: {"up": up, "checked": time.time() - age_h * 3600, "since": 0}}))
            common._status = None
            asked.clear()
            with contextlib.suppress(RuntimeError):
                common.http_bytes(f"https://{host}/x")
            return len(asked)
        svc = common.service(host)
        with _put(svc, interval_s=0.0, windows=()):
            for age, up, want in ((None, False, True), (None, False, False), (1.9, False, False), (2.1, False, True), (0.1, True, True)):
                if (tries(age, up) > 0) != want:
                    out.append(f"last check {age} h ago, {'up' if up else 'down'}: {'not ' if want else ''}asked")
    return "; ".join(out) or None


@check("wind kept for when its server is down: the nearest, the newest of a position; past 3 days not used, deleted by the next save")
def kept_wind():
    from . import wind
    from .services import WindUnavailable
    now, t = time.time(), common.now_utc()
    series = lambda kn: {t.isoformat(): [kn, 180.0, None, "GFS"]}
    def got(lat, lon):
        with _put(wind, _cache={}, UNAVAILABLE=None), _put(common, _stale={}), contextlib.redirect_stderr(io.StringIO()):
            wind._from_kept([(lat, lon)], WindUnavailable("down"))
            return next((w.speed_kn for w in wind._cache[wind._key(lat, lon)].values()), None)
    with tempfile.TemporaryDirectory() as d, _put(wind, KEPT=Path(d), _store_ready=None):
        for name, age_d, points in (("1", 2, [[48.0, -123.0, series(11)], [48.05, -123.0, series(22)]]), ("2", 1, [[48.0, -123.0, series(12)]]),
                                    ("3", 4, [[49.0, -123.0, series(44)]])):
            (Path(d) / f"{name}.json").write_text(json.dumps({"fetched": now - age_d * 86400, "points": points}), encoding="utf-8")
        out = _differs([got(48.001, -123.0), got(48.049, -123.0), got(48.5, -123.0), got(49.0, -123.0)], [12, 22, None, None])
        if list(Path(d).glob("*.json")):
            out = "the old files are still there"
        with wind._store() as con:
            wind._put(con, now - 3.1 * 86400, [(49.0, -123.0, series(44))])
        before = got(49.0, -123.0)
        wind._keep([((47.0, -123.0), {})])
        wind.shrink_store()
        with wind._store() as con:
            left = [r[0] for r in con.execute("select lat from wind order by lat")]
        return out or _differs(before, None) or _differs(left, [47.0, 48.0, 48.05])


@check("wind of an earlier plan is used again: recent, far enough ahead, and each point asked and looked up once; an old or short one, or --fresh, asks again")
def reused_wind():
    from . import wind
    now, asked = common.now_utc(), []
    hour = now.replace(minute=0, second=0, microsecond=0)

    def answer(url, params):                      # 7 kn for as many days as asked, at every point
        pts = params["latitude"].split(",")
        asked.append(len(pts))
        ts = [hour + timedelta(hours=h) for h in range(24 * params["forecast_days"])]
        one = {"hourly": {"time": [f"{t:%Y-%m-%dT%H:%M}" for t in ts], **{f"{v}_gfs_global": [7.0] * len(ts) for v in
                          ("wind_speed_10m", "wind_direction_10m", "wind_gusts_10m")}}}
        return [one] * len(pts)

    def run(depart_h, points, fresh=False):       # a plan of its own: what it asks
        asked.clear()
        with _put(wind, _cache={}, OFF=False, DAYS=16, REUSE_H=1.0), _put(common, FORECAST_FRESH=fresh, _RUN_STARTED=time.time() + 1), \
                _put(wind.OPEN_METEO, forecast=answer):
            wind.for_departure(now + timedelta(hours=depart_h))
            wind.fetch([wind.grid(*p) for p in points])
            opened = []
            with _put(wind, _store=lambda: opened.append(1)):      # known points: no look into the store, at every step
                wind.wind_at(*wind.grid(*points[0]), now)
        return sum(asked) + 100 * len(opened)

    def age(h):
        with wind._store() as con:
            con.execute("update wind set fetched = ?", (time.time() - h * 3600,))
    a, near, b = (48.0, -123.0), (48.005, -123.005), (48.2, -123.0)
    with tempfile.TemporaryDirectory() as d, _put(wind, KEPT=Path(d), _store_ready=None):
        got = [run(30, [a, near, a, b])]          # two points of the grid
        age(2)
        got += [run(30, [a, b]), run(30, [a], fresh=True)]
        age(2)
        got += [run(6, [a])]                      # soon: 2 h is too old
        age(3.5)
        got += [run(30, [a])]
        age(0.5)
        got += [run(24 * 6, [a])]                 # six days off: the kept week is too short
    return _differs(got, [2, 0, 1, 1, 1, 1])


@check("wind against current: a warning where the seas are steep, the choppy stretches in one sentence of it and not in the notes; a note where it is only choppy")
def wind_against_tide():
    from types import SimpleNamespace as NS
    from . import crosscheck
    def found(*parts):                         # (wind from the south kn, current setting south kn), 1 nm each
        t = common.now_utc()
        steps = [NS(lat=48.0 + i / 600, lon=-123.0, t=t + timedelta(minutes=i), dist_nm=0.1, tws=w, twd=180.0, wind_model="HRRR",
                    cur_speed=c, cur_set=180.0) for i, (w, c) in enumerate(p for p in parts for _ in range(10))]
        leg = NS(a=NS(name="A"), b=NS(name="B"), steps=steps)
        with _put(crosscheck, _nws={}):
            warns, notes = crosscheck.wind_against_current([leg], {id(s): leg for s in steps})
        also = re.sub(r"\d\d:\d\d–\d\d:\d\d", "T", warns[-1].partition(" Choppy ")[2]) if warns else ""
        return len(warns), len(notes), also
    return _differs([found((12, 1.2), (17, 2.0), (12, 3.1)), found((12, 1.2), (17, 2.0)), found((12, 1.2)), found((17, 2.0)), found((5, 2.0))],
                    [(1, 0, "against the current also T and T (current up to 3.1 kn)."), (1, 0, "against the current also T."),
                     (0, 1, ""), (1, 0, ""), (0, 0, "")])


@check("a proposal is made again when the finished plan no longer fits it: past the end of twilight, or in it at another minute; not for a few minutes more by day or by night")
def proposal_holds():
    from . import route
    day, t = date(2026, 12, 28), datetime(2026, 12, 28, 9, tzinfo=LOCAL_TZ)
    row = {"tws_max": 10, "gust": 12, "passes": [], "slack_miss": 0.0, "gates": [], "bridges_low": [], "twilight_min": 35.0}
    legs = [route.Leg.__new__(route.Leg)]
    legs[0].b = route.Waypoint(48.117, -122.7512, "End")
    late = lambda m: {**row, "after_sunset": max(0.0, m), "minutes": 480.0 + m}
    out = []
    for was, now in ((33, 38), (30, 33), (30, 30), (-60, -50), (300, 310)):
        with _put(route, PROPOSED=late(was), depart_row=lambda *a: late(now)):
            out.append(route.proposal_holds(her(), legs, t, day))
    return _differs(out, [False, False, True, True, True])


@check("the warning on a proposed departure gives the finished plan's arrival, not the comparison's; none when the plan meets no factor")
def final_warning():
    from . import route
    day, t = date(2026, 12, 28), lambda h, m=0: datetime(2026, 12, 28, h, m, tzinfo=LOCAL_TZ)
    row = {"tws_max": 10, "gust": 12, "passes": [], "slack_miss": 0.0, "gates": [], "bridges_low": [], "twilight_min": 35.0}
    legs = [route.Leg.__new__(route.Leg)]
    legs[0].b = route.Waypoint(48.117, -122.7512, "End")
    before = route.safety_warning({**row, "depart": t(9), "after_sunset": 530.0}, day)
    out = []
    for late, warn in ((481.0, before), (0.0, before), (481.0, "another")):
        with _put(route, depart_row=lambda *a: {**row, "depart": t(9), "after_sunset": late}):
            out.append(route.final_warning(her(), warn, legs, t(9), day))
    return _differs([out[0].split("(")[-1], out[1], out[2]], ["8 h 01 min after sunset).", None, "another"])


@check("a gale warning of a zone crossed, over before the boat gets there or beginning after, is under Warnings and not in the Notes; one of the day before, or a small craft advisory then, is not")
def gale_around():
    from types import SimpleNamespace as NS
    from . import route
    t = lambda h: datetime(2026, 12, 28, h, tzinfo=LOCAL_TZ).astimezone(UTC)
    legs = [NS(steps=[NS(t=t(16))], end=t(23))]
    al = lambda event, a, z: {"event": event, "start": a, "end": z, "what": "gusts to 40 kt", "zones": ["PZZ134"]}

    def warned(alert):
        with _put(route, zone_spans=lambda ls: {"PZZ135": (t(16), t(20)), "PZZ134": (t(20), t(22))}, nws_alerts=lambda: [alert]):
            w, _ = route.nws_advisories(legs)
        return "none" if not w else "before" if "before you get there" in w[0] else "after" if "after you have passed" in w[0] else "met"
    day = timedelta(days=1)
    both = "For the Small Craft Advisory, southeast winds 15 to 25 kt. For the Gale Warning, southeast winds 20 to 30 kt with gusts to 40 kt."
    if (bad := _differs([route._own_words(e, both) for e in ("Small Craft Advisory", "Gale Warning", "Storm Warning")],
                        ["Southeast winds 15 to 25 kt.", "Southeast winds 20 to 30 kt with gusts to 40 kt.", both])):
        return bad
    got = [warned(al("Gale Warning", None, t(16))), warned(al("Gale Warning", None, t(21))), warned(al("Storm Warning", t(22), None)),
           warned(al("Gale Warning", None, t(16) - day)), warned(al("Small Craft Advisory", None, t(16))), warned(al("Gale Watch", None, t(16)))]
    if (bad := _differs(got, ["before", "met", "after", "none", "none", "none"])):
        return bad
    r = {"tws_max": 10, "gust": 12, "passes": [], "gates": [], "slack_miss": 0.0, "bridges_low": [], "after_sunset": 0.0, "twilight_min": 35.0,
         "gale_warn": ["Gale Warning, Admiralty Inlet"], "depart": t(9)}
    return _differs([route._met([r], False, False), route._met([{**r, "tws_max": 29, "gust": 45}], False, False)],
                    ["a gale warning", "wind up to 29 kn, gusts up to 45 kn"])


@check("steep seas on the chart: each warned stretch along the track with its bend, one label for stretches within 2 nm, none without a warning")
def steep_on_chart():
    from . import map as map_mod
    t0 = datetime(2026, 6, 1, 18, tzinfo=UTC)
    at = lambda i: (t0 + timedelta(minutes=i)).isoformat()
    legs = [{"from": {"lat": 48.0, "lon": -123.0}, "course": 0,     # 5 nm north, then 5 nm east, a step each 0.1 nm and minute
             "steps": [{"t": at(i), "lat": 48.0 + (i + 0.5) / 600, "lon": -123.0, "dist_nm": 0.1} for i in range(50)]},
            {"from": {"lat": 48.0 + 5 / 60, "lon": -123.0}, "course": 90,
             "steps": [{"t": at(50 + i), "lat": 48.0 + 5 / 60, "lon": -123.0 + (i + 0.5) / 400, "dist_nm": 0.1} for i in range(50)]}]
    w = lambda a, b: {"from": at(a), "to": at(b), "text": f"W{a}. Choppy against the current also T."}
    def got(*seas):
        r = {"legs": legs, "steep_seas": list(seas)}
        out, labels = map_mod.sea_stretches(r, map_mod._track(r))
        return [len(s["pts"]) for s in out], [x["tip"] for x in labels]
    corner = [48.0 + 5 / 60, -123.0]
    r = {"legs": legs, "steep_seas": [w(45, 54)]}
    if corner not in map_mod.sea_stretches(r, map_mod._track(r))[0][0]["pts"]:
        return "the bend is cut off"
    return _differs([got(w(0, 9), w(20, 24), w(80, 89)), got(w(45, 54)), got()],
                    [([10, 5, 10], ["W0. W20.", "W80."]), ([11], ["W45."]), ([], [])])


@check("a warning on a trip's summary page: its first sentence, not cut at the U.S. of a marine zone's name")
def summary_warning():
    from . import multiday
    zone = "NWS Gale Watch, East Entrance U.S. Waters Strait of Juan de Fuca (PZZ132), Sun 10:00 to Mon 13:00: south winds 15 to 25 kt."
    got = multiday.warnings({"warnings": [zone + " For the Gale Watch, southeast winds.", "Gusts of 25 kn or more. Reef."]})
    return _differs([re.sub("<[^>]+>", "", g) for g in got], [zone, "Gusts of 25 kn or more."])


@check("the lowest tide overnight, and an anchorage's Minus tide: its station's own low water, or said to be not known when that station or every server is down; never the tide at arrival, or another station's")
def overnight_tide():
    from . import multiday, route, tides
    lat, lon = 48.1125, -122.7530                # Point Hudson
    arrive = datetime.now(LOCAL_TZ).replace(hour=16, minute=0, second=0, microsecond=0) + timedelta(days=300)   # not kept
    low = arrive + timedelta(hours=9)
    day = {"arrive": arrive.isoformat(), "legs": [{"to": {"lat": lat, "lon": lon}}],
           "marinas": {"destination": {"name": "Marina", "link": "x", "lat": lat, "lon": lon}}}

    def fresh():
        return _put(tides, _failed=set(), _empty=set(), _series={}, _hilo={}, _chs_blocks={})

    def height(t):                               # 2 ft below the datum at `low`, 8 ft above it 6 h either side
        return 3 - 5 * math.cos(math.pi * (t - low) / timedelta(hours=6))

    def noaa(down):
        def get(sid, start, interval):
            if sid in down:
                raise LookupError("test")
            start = start.astimezone(UTC)
            if interval == "hilo":
                turns = [low.astimezone(UTC) + timedelta(hours=6 * k) for k in range(-12, 13)]
                return [(t, height(t)) for t in turns if start <= t <= start + timedelta(hours=48)]
            return [(t, height(t)) for t in (start + timedelta(minutes=6 * k) for k in range(481))]
        return get

    def column(lat=lat, lon=lon):                # the anchorage table's Minus tide
        x = {"lat": lat, "lon": lon, "arrive": day["arrive"], "name": "A", "link": "x", "rating": "good", "reason": "", "kind": ""}
        return route.shelter_cells({**x, "minus_tide": route.overnight_minus_tide(x)})["minus"]
    asked = []
    with fresh(), _put(tides, _noaa=lambda sid, *a: asked.append(sid) or noaa(())(sid, *a)):
        up = route.overnight_low_tide({"lat": lat, "lon": lon, "arrive": day["arrive"]})
        text, cells = multiday.night(day)["tide"], [column()]
        cells.append(column(48.5704, -123.1586))     # Mitchell Bay: its station is not found by water, 1.5 km off
    with fresh(), _put(tides, _noaa=lambda *a: [(t, h + 5) for t, h in noaa(())(*a)]):      # never below the datum
        cells.append(column())
    with fresh(), _put(tides, _noaa=noaa(asked[:1])):          # the nearest station only
        one = multiday.night(day)["tide"]
    with fresh(), _put(tides, _noaa=noaa(asked[:1])):
        cells.append(column())
    with fresh(), _put(common, _missing={}), _servers(_http_error(503)), contextlib.redirect_stderr(io.StringIO()):
        none = multiday.night(day)["tide"]
        cells.append(column())
    unknown = "Lowest tide overnight: not known"
    if not up or up["ft"] != -2.0 or datetime.fromisoformat(up["time"]) != low or not up["station"]:
        return f"{up}, not -2.0 ft at {low:%H:%M}"
    return (_differs(("−2.0 ft" in text, one.startswith(unknown), none.startswith(unknown)), (True, True, True))
            or _differs(cells, [f"-2.0 ft, {low:%a %H:%M}"] * 2 + ["–", "unknown", "unknown"]))


@check("a tide station without predictions (North Galiano) is passed over for the next nearest, for the tide at a time and the low waters alike")
def empty_station():
    from . import currents, route, tides
    lat, lon = 48.9423, -123.5538                # Princess Cove, Wallace Island
    empty = next(s["id"] for s in tides.tide_stations() if s["name"] == "North Galiano")
    when = datetime(2027, 1, 2, 22, tzinfo=UTC)

    def block(sid, b):                           # every other station: low water at each 00:00 and 12:00 UTC, 4 ft
        t0 = currents._BLOCK_EPOCH + timedelta(days=b * currents.BLOCK_DAYS)
        times = [t0 + timedelta(minutes=15 * k) for k in range(24 * 4 * currents.BLOCK_DAYS + 5)]
        return [] if sid == empty else [(t, 7 - 3 * math.cos(math.pi * (t.hour + t.minute / 60) / 6)) for t in times]

    def fresh():
        return _put(tides, _failed=set(), _empty=set(), _series={}, _hilo={}, _chs_blocks={}, _chs_block=block)
    with fresh():
        t = tides.tide_at(lat, lon, when)
    with fresh():
        lows = tides.low_waters([(lat, lon)], when, when + timedelta(hours=16))
    with fresh():
        night = route.overnight_low_tide({"lat": lat, "lon": lon, "arrive": when.isoformat()})
    if t is None or "North Galiano gave no prediction" not in t.station:
        return f"tide {t}"
    if [s["station"] for s in lows] in ([], ["North Galiano"]) or not lows[0]["lows"]:
        return f"low waters {lows}"
    return _differs(night and (night["ft"], night["station"]), (4.0, lows[0]["station"]))


@check("a plan that uses NONNA, the CHS depth grid, carries its licence's notice: a depth read, or a pass whose depth rests on it; no other plan does")
def nonna_notice():
    from types import SimpleNamespace as NS
    import numpy as np
    from . import chs, map as map_mod, route
    leg = lambda name="": [NS(steps=[NS(lat=47.75, lon=-122.45, in_pass=name)])]
    key, was, mem = chs.nonna_square_of(49.0, -123.6), dict(chs.NONNA_READ), dict(chs._nonna_mem)
    try:
        chs.NONNA_READ["any"] = False
        got = [route.uses_nonna(leg()), route.uses_nonna(leg("Deception Pass")), route.uses_nonna(leg("Whiterock Passage"))]
        x0, y1 = key[0] * chs.NONNA_SQUARE_M, (key[1] + 1) * chs.NONNA_SQUARE_M
        for elev in (np.nan, -8.0):                    # no value there, then 8 m
            chs._nonna_set(key, np.full((214, 214), elev, np.float32), (chs.NONNA_SQUARE_M / 214, 0, x0, 0, -chs.NONNA_SQUARE_M / 214, y1))
            chs.nonna_depths([(49.0, -123.6)])
            got.append(route.uses_nonna(leg()))
    finally:
        chs.NONNA_READ.update(was)
        chs._nonna_mem.clear()
        chs._nonna_mem.update(mem)
    page = [chs.NONNA_NOTICE in map_mod.nonna_html(r) for r in ({"nonna": True}, {"nonna": False}, {})]
    return _differs((got, page), ([False, False, True, False, True], [True, False, False]))


@check("a plan's files compared with their usual sizes: BIGGER over a quarter and 100 KB larger, a file the run did not write left out")
def file_sizes():
    from . import profiles
    with tempfile.TemporaryDirectory() as d:
        store, pdf, page, old = Path(d) / "sizes.json", Path(d) / "a.pdf", Path(d) / "map", Path(d) / "a.json"
        page.mkdir()
        old.write_bytes(b"x")
        since = time.time() + 60               # the files are given times after it; a.json keeps its own, before it
        args = ["tools.route", "--pdf", str(pdf), f"--map={page}", "--json", str(old), "--find"]
        def run(pdf_kb, day_kb):               # the map page of a trip is a folder of two files
            import os
            for f, kb in ((pdf, pdf_kb), (page / "1.html", day_kb), (page / "2.html", day_kb)):
                f.write_bytes(b"x" * kb * 1000)
                os.utime(f, (since + 5, since + 5))
            row = profiles.size_row("t", args, since, store) or ""
            return "json" in row, row.partition("BIGGER: look for the cause ")[2]
        got = [run(1000, 100), run(1200, 100), run(1000, 100), run(1000, 140), run(1300, 160), run(1000, 100)]
        kept = json.loads(store.read_text(encoding="utf-8"))["t"]
    return (_differs(got, [(False, ""), (False, ""), (False, ""), (False, ""), (False, "(pdf, map)"), (False, "")])
            or _differs(kept["map"], [200000, 200000, 200000, 280000, 320000, 200000]))


@check("the age of kept data: this computer's own fetch counts while its files are there, and reaches the file in git only when asked")
def fetch_times():
    import os
    name = "noaa_tide_stations.json"
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        data, git, local = d / name, d / "fetch_cycle.json", d / "fetch_cycle_local.json"
        old = (datetime.now(UTC) - timedelta(days=30)).isoformat(timespec="seconds")
        shipped = json.dumps({"families": {name: {"oldest": old, "newest": old}}})
        data.write_text("[]", encoding="utf-8")
        git.write_text(shipped, encoding="utf-8")

        def due():                             # as a new run sees it
            common._cycle = None
            return common.family_due(name)
        with _put(common, CACHE_DIR=d, FETCH_CYCLE=git, FETCH_CYCLE_LOCAL=local, _cycle=None, _cycle_changes={}):
            got = [due()]                      # 30 days old, fetched again after 7
            common.record_fetch(data)
            got += [due(), git.read_text(encoding="utf-8") == shipped]
            later = time.time() + 3600         # git put another copy of the file there
            os.utime(data, (later, later))
            got += [due(), common.ship_fetch_times()]
            os.utime(data)
            got += [due(), common.ship_fetch_times()]
            local.unlink()
            got += [due(), common.ship_fetch_times()]
    return _differs(got, [True, False, True, True, [], False, [name], False, []])


@check("Canadian charts down while a pass's channel is painted: the painting is not kept")
def channel_kept():
    import numpy as np
    from . import chs, depth, pathfinder as pf

    def down(*a, **k):
        raise RuntimeError("test")
    name, line, box = next(c for c in depth.pass_corridors() if "Dodd" in c[0])
    grid = pf.Grid.around(*box, pf.CELL_M)
    out = {"haz": np.zeros((grid.nrow, grid.ncol), dtype=np.int16)}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d, _put(chs, depth_objects=down), \
            _put(pf, GRID_CACHE=Path(d)), _put(depth, pass_corridors=lambda: [(name, line, box)]):
        pf._channel_hazards(grid, out, log=lambda m: None)
        kept = [f.name for f in Path(d).rglob("*channel*")]
    if kept or out["haz"].any():
        return f"kept {kept}" if kept else "a painting without the Canadian rocks was used"


@check("every server down: the plan is still made, and says what it could not get")
def all_down():
    from . import route, wind
    day = (datetime.now(LOCAL_TZ) + timedelta(days=1)).date()
    text, err = io.StringIO(), io.StringIO()
    args = ["route", "--depart", f"{day} 09:00", "48.655,-123.3895,Off Sidney", "48.63,-123.20,Haro Strait", "--boat", BOAT]
    plan, off = common.PLAN, wind.OFF
    try:
        with _servers(_http_error(503)), _put(sys, argv=args), _put(route, _NWS_ALERTS=None), \
                contextlib.redirect_stdout(text), contextlib.redirect_stderr(err), \
                _put(common, _missing={}, _stale={}):
            route.main()
    except SystemExit as ex:                  # no wind kept from an earlier plan near here: it stops and says so
        return None if "wind forecast service" in str(ex) else f"the plan stopped: {ex}"
    finally:
        common.PLAN, wind.OFF = plan, off
        route.progress.stop()
    t = text.getvalue()
    want = {"an ETA": "**ETA:", "the notices": "HTTP error 503", "the NWS warnings": "NWS marine warnings could not be read",
            "the Canadian forecasts": "Environment Canada marine forecast", "the wind": "the wind forecast service did not answer",
            "the currents": "SSCOFS server did not answer"}
    missing = [k for k, v in want.items() if v not in t]
    return f"the plan does not mention {', '.join(missing)}" if missing else None


# ================================================================ the run

def _slower(got: float, before: list[float]) -> bool:
    """Clearly slower than usual: over half as long again as the median, and by more than 2 seconds."""
    return len(before) >= 2 and got > 1.5 * (m := statistics.median(before)) and got - m > 2.0


def _times() -> dict:
    try:
        return json.loads(TIMES.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def run(words: list[str]) -> int:
    from .profiles import computer
    host, times = computer(), _times()
    mine = times.setdefault(host, {})
    failed = slow = 0
    todo = [c for c in CHECKS if not words or any(w in c[0] for w in words)]
    for name, what, fn in todo:
        t0 = time.monotonic()
        try:
            wrong = fn()
        except Exception as ex:
            wrong = f"{type(ex).__name__}: {ex}"
        took = time.monotonic() - t0
        before = mine.get(name, [])
        note = f", usually {statistics.median(before):.1f}" if before else ""
        if _slower(took, before):
            slow += 1
            note += "  SLOWER"
        print(f"{'FAIL' if wrong else 'ok  '}  {name:14} {took:5.1f} s{note:24} {what}" + (f"\n      found: {wrong}" if wrong else ""), flush=True)
        failed += bool(wrong)
        if not wrong:
            mine[name] = (before + [round(took, 2)])[-KEEP:]
    common.write_atomic(TIMES, json.dumps(times, indent=1))
    print(f"\n{len(todo) - failed} of {len(todo)} checks hold" + (f", {failed} FAILED" if failed else "")
          + (f"; {slow} slower than usual" if slow else ""))
    return 1 if failed else 0


def main() -> None:
    common.utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("names", nargs="*", metavar="NAME")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--inner", action="store_true", help=argparse.SUPPRESS)      # the run itself, under the profiler
    a = ap.parse_args()
    if a.list:
        print("\n".join(f"{n:14} {w}" for n, w, _ in CHECKS))
        return
    if a.inner:
        sys.exit(run(a.names))
    from .profiles import record
    sys.exit(record("selftest" + ("-" + "-".join(a.names) if a.names else ""), "tools.selftest", ["--inner", *a.names]))


if __name__ == "__main__":
    main()
