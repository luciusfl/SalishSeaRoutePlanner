"""Tidal gates: the narrow passes where the tidal current decides when to go.

A gate is a current station in a pass, with a radius around it. A route traverses the gate when its
track comes within that radius of the station, by water. For each gate traversed: the time the boat
passes, the station's predicted current then (fair or foul for the boat's course), and the slack
before, the strongest current between, and the slack after.

The predictions are the stations' (NOAA or CHS, tide only), as the gates are timed by them in the
tide and current tables; SSCOFS does not report slack and max events.

CLI: python -m tools.gates track.json   (route.py --json output)
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .common import utf8_console, clock, distance_m, parse_time, LOCAL_TZ

NM = 1852.0
WINDOW_H = 10         # slack and max events are searched this far either side of the passing time

def _gates() -> list[tuple[str, str, float]]:
    """(name, station id (currents.current_stations), radius nm) of each pass in .cache/passes.json
    with a current station, in the file's order. The radius covers the pass, not its approaches; the
    next gate along a channel is farther than the sum of both radii."""
    from .common import CACHE_DIR
    try:
        passes = json.loads((CACHE_DIR / "passes.json").read_text(encoding="utf-8"))["passes"]
    except (OSError, ValueError, KeyError):
        return []
    return [(p["name"], p["gate"]["station"], p["gate"]["radius_nm"]) for p in passes if "gate" in p]


GATES = _gates()

NARROW_GATE_NM = 0.7      # a tidal gate of this radius or less is a narrow pass (wider: Admiralty Inlet, Rosario Strait …)
SLACK_KN = 1.0            # a narrow pass is run near slack: while the station's current is at most this (the user's rule, 2026-12-19)
_narrow: list | None = None


def narrow_passes() -> list[dict]:
    """The narrow passes of .cache/passes.json: each tidal gate of radius NARROW_GATE_NM or less, as
    {name, lat, lon, radius_m} at its station, and each pass with an area (dredged channel, named
    water), as {name, areas} (Esri rings of [lon, lat]); a pass with both gives both. There route.py
    motors instead of tacking, and the way by water to an anchorage does not go through one the track
    does not take (anchorages.along_route)."""
    global _narrow
    if _narrow is None:
        from . import currents
        from .common import CACHE_DIR
        try:
            passes = json.loads((CACHE_DIR / "passes.json").read_text(encoding="utf-8"))["passes"]
        except (OSError, ValueError, KeyError):
            passes = []
        sts = {s["id"]: s for s in currents.current_stations()}
        out = []
        for p in passes:
            g = p.get("gate")
            if g and g["radius_nm"] <= NARROW_GATE_NM and g["station"] in sts:
                s = sts[g["station"]]
                out.append({"name": p["name"], "lat": s["lat"], "lon": s["lng"], "radius_m": g["radius_nm"] * NM})
            if p.get("areas"):
                out.append({"name": p["name"], "areas": p["areas"]})
        _narrow = out
    return _narrow


@dataclass
class Event:
    kind: str           # "slack", "max flood", "max ebb", "max"
    t: datetime
    kn: float = 0.0
    set_deg: float | None = None


def _zero(t0, v0, t1, v1) -> datetime:
    return t0 + (t1 - t0) * (v0 / (v0 - v1))


def events(series: list[tuple[datetime, float, float]], noaa: bool) -> list[Event]:
    """Slack (sign change, interpolated) and the strongest current between two slacks
    (parabola through the three samples around the largest one)."""
    out: list[Event] = []
    seg: list[tuple[datetime, float, float]] = []

    def close_segment():
        if len(seg) < 2:
            return
        i = max(range(len(seg)), key=lambda k: abs(seg[k][1]))
        t, v, d = seg[i]
        if 0 < i < len(seg) - 1:
            a, b, c = abs(seg[i - 1][1]), abs(v), abs(seg[i + 1][1])
            den = a - 2 * b + c
            if den < 0:
                x = 0.5 * (a - c) / den
                t = t + (seg[i + 1][0] - t) * x
                v = math.copysign(b - 0.25 * (a - c) * x, v)
        kind = ("max flood" if v > 0 else "max ebb") if noaa else "max"
        out.append(Event(kind, t, abs(v), d))

    for (t0, v0, d0), (t1, v1, d1) in zip(series, series[1:]):
        seg.append((t0, v0, d0))
        if v0 == 0 or (v0 > 0) != (v1 > 0):
            close_segment()
            seg = []
            out.append(Event("slack", _zero(t0, v0, t1, v1) if v0 != v1 else t0))
    if series:
        seg.append(series[-1])
    close_segment()
    return out


def slack_windows(series: list[tuple[datetime, float, float]], t0: datetime, t1: datetime,
                  kn: float = SLACK_KN) -> list[tuple[datetime, datetime]]:
    """The stretches between t0 and t1 when the current's speed is at most kn (the edges
    interpolated between samples): when a narrow pass is run near slack."""
    out, start = [], None
    prev = None
    for t, v, _ in series:
        a = abs(v)
        if prev is not None:
            pt, pa = prev
            if (pa <= kn) != (a <= kn) and pa != a:           # crossed the edge between the two samples
                x = pt + (t - pt) * ((kn - pa) / (a - pa))
                if a <= kn:
                    start = x
                elif start is not None:
                    out.append((start, x))
                    start = None
        elif a <= kn:
            start = t
        prev = (t, a)
    if start is not None and prev is not None:
        out.append((start, prev[0]))
    return [(max(a, t0), min(b, t1)) for a, b in out if b > t0 and a < t1]


def _station(sid: str) -> dict | None:
    from . import currents
    return next((s for s in currents.current_stations() if s["id"] == sid), None)


def along_route(steps: list[dict]) -> list[dict]:
    """The gates the track traverses, in order of passing. steps: [{lat, lon, t, course}] (route.py
    track steps; course = the leg's course)."""
    from . import currents, water
    found = []
    for name, sid, r_nm in GATES:
        st = _station(sid)
        if st is None or not steps:
            continue
        i = min(range(len(steps)), key=lambda k: distance_m(st["lat"], st["lng"], steps[k]["lat"], steps[k]["lon"]))
        s = steps[i]
        if distance_m(st["lat"], st["lng"], s["lat"], s["lon"]) > r_nm * NM:
            continue
        # by water: a track on the far side of a point or island has not passed through the gate
        if water.distance(st["lat"], st["lng"], s["lat"], s["lon"], r_nm * NM * 1.5) is None:
            continue
        t = parse_time(s["t"])
        series = currents.station_series(st, t - timedelta(hours=WINDOW_H), t + timedelta(hours=WINDOW_H))
        if len(series) < 3:
            continue
        noaa = st["agency"] == "NOAA"
        ev = events(series, noaa)
        now = currents.station_value(st, t)
        cur = None
        if now is not None:
            along = currents.along_course(now, s["course"])
            sign = next((v for tt, v, _ in series if tt >= t), 0.0)
            phase = ("flood" if sign >= 0 else "ebb") if noaa else ""
            cur = {"kn": round(now.speed_kn, 1), "set": round(now.set_deg), "along": round(along, 1),
                   "phase": phase, "fair": along >= 0}
        before = [e for e in ev if e.kind == "slack" and e.t <= t]
        after = [e for e in ev if e.kind == "slack" and e.t > t]
        s0 = before[-1].t if before else None
        s1 = after[0].t if after else None
        maxes = [e for e in ev if e.kind != "slack" and (s0 is None or e.t >= s0) and (s1 is None or e.t <= s1)]
        mx = max(maxes, key=lambda e: e.kn) if maxes else None
        slack = None
        if r_nm <= NARROW_GATE_NM:            # a narrow pass: the times that day it is near slack
            day = t.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
            full = currents.station_series(st, day - timedelta(hours=1), day + timedelta(hours=25))
            slack = [[a.isoformat(), b.isoformat()] for a, b in slack_windows(full, day, day + timedelta(days=1))]
        found.append({
            "name": name, "station": f"{st['agency']} {st['name']}", "station_id": sid,
            "narrow": r_nm <= NARROW_GATE_NM, "slack_windows": slack,
            "lat": st["lat"], "lon": st["lng"], "t": t.isoformat(), "current": cur,
            "slack_before": s0.isoformat() if s0 else None,
            "max": {"kind": mx.kind, "t": mx.t.isoformat(), "kn": round(mx.kn, 1)} if mx else None,
            "slack_after": s1.isoformat() if s1 else None,
            "_i": i,
        })
    found.sort(key=lambda g: g["_i"])
    for g in found:
        del g["_i"]
    return found


def status(gate: dict, steps: list[dict]) -> dict | None:
    """The current at a gate already found by along_route, for another timing of the same route
    (the departure window): {t, kn, along, fair}, or None without a prediction."""
    from . import currents
    st = _station(gate["station_id"])
    if st is None or not steps:
        return None
    s = min(steps, key=lambda s: distance_m(st["lat"], st["lng"], s["lat"], s["lon"]))
    t = parse_time(s["t"])
    c = currents.station_value(st, t)
    if c is None:
        return None
    along = currents.along_course(c, s["course"])
    return {"t": t.isoformat(), "kn": round(c.speed_kn, 1), "along": round(along, 1), "fair": along >= 0}


def short_status(name: str, c: dict | None) -> str:
    if c is None:
        return f"{name} –"
    if c["kn"] < 0.3:
        return f"{name} slack"
    return f"{name} {'fair' if c['fair'] else 'foul'} {abs(c['along']):.1f} kn"


def hm(iso: str | None) -> str:
    return clock(parse_time(iso), zone=True) if iso else "–"


def current_text(g: dict) -> str:
    c = g["current"]
    if c is None:
        return "–"
    if c["kn"] < 0.3:
        return f"slack ({c['kn']:.1f} kn)"
    phase = f"{c['phase']} " if c["phase"] else ""
    return f"{phase}{c['kn']:.1f} kn, {'fair' if c['fair'] else 'foul'} ({c['along']:+.1f} kn along)"


def max_text(g: dict) -> str:
    m = g["max"]
    return f"{m['kind']} {m['kn']:.1f} kn at {hm(m['t'])}" if m else "–"


def lines(gates: list[dict]) -> list[str]:
    """The Tidal Gates section of the text report; [] when the route traverses none."""
    if not gates:
        return []
    out = ["**Tidal Gates** (station predictions, tide only)", "",
           "| Gate | Passed | Current then | Slack before | Max between | Slack after |",
           "|---|---|---|---|---|---|"]
    for g in gates:
        out.append(f"| {g['name']} | {hm(g['t'])} | {current_text(g)} | {hm(g['slack_before'])} | "
                   f"{max_text(g)} | {hm(g['slack_after'])} |")
    return out


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("track", help="route.py --json output")
    a = ap.parse_args()
    route = json.load(open(a.track, encoding="utf-8"))
    print("\n".join(lines(along_route(track_steps(route))) or ["No tidal gate on this route."]))


def track_steps(route: dict) -> list[dict]:
    """The steps of a route.py track JSON, with each leg's course."""
    out = []
    for leg in route["legs"]:
        for s in leg["steps"]:
            out.append({"lat": s["lat"], "lon": s["lon"], "t": s["t"], "course": leg["course"]})
    return out


if __name__ == "__main__":
    main()
