"""Tidal gates: the narrow passes where the tidal current decides when to go.

A gate is a current station in a pass, with a radius around it. A route traverses the gate when its
track comes within that radius of the station, by water. For each gate traversed: the time the boat
passes, the station's predicted current then (fair or foul for the boat's course), and the slack
before, the strongest current between, and the slack after.

The predictions are the stations' (NOAA or CHS, tide only), as the gates are timed by them in the
tide and current tables; SSCOFS does not report slack and max events.

CLI: uv run -m tools.gates track.json   (route.py --json output)
"""
from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .common import utf8_console, clock, distance_m, parse_time, LOCAL_TZ
from .units import metres_from_nm

WINDOW_H = 10         # slack and max events are searched this far either side of the passing time

def _gates() -> list[tuple[str, str, float]]:
    """(name, station id (currents.current_stations), radius nm) of each pass in .cache/passes.json
    with a current station, in the file's order. The radius covers the pass, not its approaches; the
    next gate along a channel is farther than the sum of both radii."""
    from .common import records
    return [(p["name"], p["gate"]["station"], p["gate"]["radius_nm"]) for p in records("passes") if "gate" in p]


GATES = _gates()

NARROW_GATE_NM = 0.7      # a tidal gate of this radius or less is a narrow pass (wider: Admiralty Inlet, Rosario Strait …)
_narrow: list | None = None
_narrow_st: list | None = None    # narrow_stations, once per run
_by_id: dict | None = None        # current stations by id, once per run


def narrow_passes() -> list[dict]:
    """The narrow passes of .cache/passes.json: each tidal gate of radius NARROW_GATE_NM or less, as
    {name, lat, lon, radius_m} at its station, and each pass with an area (dredged channel, named
    water), as {name, areas} (Esri rings of [lon, lat]); a pass with both gives both. There route.py
    motors instead of tacking, and the way by water to an anchorage does not go through one the track
    does not take (anchorages.along_route)."""
    global _narrow
    if _narrow is None:
        from . import currents
        from .common import records
        passes = records("passes")
        sts = {s["id"]: s for s in currents.current_stations()}
        out = []
        for p in passes:
            g = p.get("gate")
            if g and g["radius_nm"] <= NARROW_GATE_NM and g["station"] in sts:
                s = sts[g["station"]]
                out.append({"name": p["name"], "lat": s["lat"], "lon": s["lng"], "radius_m": metres_from_nm(g["radius_nm"])})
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
    """Slack (sign change, interpolated; a predicted 0.00 kn is the slack itself, a row of them one slack,
    at its middle) and the strongest current between two slacks (parabola through the three samples around
    the largest one). Nothing is read into a gap in the series (currents.MAX_GAP)."""
    from .currents import MAX_GAP
    out: list[Event] = []
    seg: list[tuple[datetime, float, float]] = []

    def close_segment():
        if len(seg) < 2 or not any(v for _, v, _ in seg):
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

    i = 0
    while i < len(series):
        t, v, d = series[i]
        if i and t - series[i - 1][0] > MAX_GAP:
            close_segment()
            seg = []
        elif i and v * series[i - 1][1] < 0:
            close_segment()
            seg = []
            out.append(Event("slack", _zero(*series[i - 1][:2], t, v)))
        seg.append((t, v, d))
        if v == 0:
            j = i
            while j + 1 < len(series) and series[j + 1][1] == 0 and series[j + 1][0] - series[j][0] <= MAX_GAP:
                j += 1
            close_segment()
            seg = [series[j]]
            out.append(Event("slack", t + (series[j][0] - t) / 2))
            i = j
        i += 1
    close_segment()
    return out


def narrow_stations() -> list[tuple[str, dict, float]]:
    """(gate name, current station, radius in m) of each narrow tidal gate (radius NARROW_GATE_NM or
    less: Deception Pass, Agate Passage, Rich Passage, Thatcher Pass, Dodd Narrows, the rapids …). In
    such a pass the station, measured in it, times the current better than SSCOFS, whose mesh is too
    coarse for the jet (the user's decision, 2026-12-20); route.py takes it there."""
    global _narrow_st
    if _narrow_st is None:
        out = []
        for name, sid, r_nm in GATES:
            st = _station(sid) if r_nm <= NARROW_GATE_NM else None
            if st is not None:
                out.append((name, st, metres_from_nm(r_nm)))
        _narrow_st = out
    return _narrow_st


def station_of(name: str) -> dict | None:
    """The current station of the gate of that name."""
    sid = next((sid for n, sid, _ in GATES if n == name), None)
    return _station(sid) if sid else None


def _station(sid: str) -> dict | None:
    global _by_id
    if _by_id is None:
        from . import currents
        _by_id = {s["id"]: s for s in currents.current_stations()}
    return _by_id.get(sid)


def along_route(steps: list[dict]) -> list[dict]:
    """The gates the track traverses, in order of passing. steps: [{lat, lon, t, course}] (route.py
    track steps; course = the leg's course). A gate whose station gives no prediction has None for its current,
    slacks and max."""
    from . import currents, water
    found = []
    for name, sid, r_nm in GATES:
        st = _station(sid)
        if st is None or not steps:
            continue
        i = min(range(len(steps)), key=lambda k: distance_m(st["lat"], st["lng"], steps[k]["lat"], steps[k]["lon"]))
        s = steps[i]
        if distance_m(st["lat"], st["lng"], s["lat"], s["lon"]) > metres_from_nm(r_nm):
            continue
        # by water: a track on the far side of a point or island has not passed through the gate
        if water.distance(st["lat"], st["lng"], s["lat"], s["lon"], metres_from_nm(r_nm) * 1.5) is None:
            continue
        t = parse_time(s["t"])
        series = currents.station_series(st, t - timedelta(hours=WINDOW_H), t + timedelta(hours=WINDOW_H))
        if len(series) < 3:            # no prediction: still a gate on the way, its cautions and its row say so
            found.append({"name": name, "station": f"{st['agency']} {st['name']}", "station_id": sid, "narrow": r_nm <= NARROW_GATE_NM,
                          "slacks": None, "lat": st["lat"], "lon": st["lng"], "t": t.isoformat(), "current": None,
                          "slack_before": None, "max": None, "slack_after": None, "_i": i})
            continue
        noaa = st["agency"] == "NOAA"
        ev = events(series, noaa)
        now = currents.station_value(st, t)
        cur = None
        if now is not None:
            along = currents.along_course(now, s["course"])
            k = next((k for k, (tt, _, _) in enumerate(series) if tt >= t), len(series) - 1)
            (t0, v0, _), (t1, v1, _) = series[max(k - 1, 0)], series[k]   # the signed series at t, not after it
            sign = v0 + (v1 - v0) * ((t - t0).total_seconds() / (t1 - t0).total_seconds()) if t1 > t0 else v1
            phase = ("flood" if sign >= 0 else "ebb") if noaa else ""
            cur = {"kn": round(now.speed_kn, 1), "set": round(now.set_deg), "along": round(along, 1),
                   "phase": phase, "fair": along >= 0}
        before = [e for e in ev if e.kind == "slack" and e.t <= t]
        after = [e for e in ev if e.kind == "slack" and e.t > t]
        s0 = before[-1].t if before else None
        s1 = after[0].t if after else None
        maxes = [e for e in ev if e.kind != "slack" and (s0 is None or e.t >= s0) and (s1 is None or e.t <= s1)]
        mx = max(maxes, key=lambda e: e.kn) if maxes else None
        slacks = None
        if r_nm <= NARROW_GATE_NM:            # a narrow pass: the slack times of the day of passing, for its map box
            day = t.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
            full = currents.station_series(st, day - timedelta(hours=1), day + timedelta(hours=25))
            slacks = [e.t.isoformat() for e in events(full, noaa)
                      if e.kind == "slack" and day <= e.t < day + timedelta(days=1)]
        found.append({
            "name": name, "station": f"{st['agency']} {st['name']}", "station_id": sid,
            "narrow": r_nm <= NARROW_GATE_NM, "slacks": slacks,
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


def hm(iso: str | None) -> str:
    return clock(parse_time(iso), zone=True) if iso else "–"


def current_text(g: dict) -> str:
    """The current at passing that the plan was timed with (route.tidal_gates): "slack (0.1 kn)",
    "flood 1.2 kn, fair (+1.1 kn along)"."""
    c = g["current"]
    if c is None:
        return "–"
    if c["kn"] < 0.3:
        return f"slack ({c['kn']:.1f} kn)"
    phase = f"{c['phase']} " if c["phase"] else ""
    return f"{phase}{c['kn']:.1f} kn, {'fair' if c['fair'] else 'foul'} ({c['along']:+.1f} kn along)"


def max_text(g: dict) -> str:
    """The strongest current between the slacks, for the column "Max": "flood 3.9 kn at 17:13" (a CHS
    station, which gives no direction: "3.9 kn at 17:13")."""
    m = g["max"]
    if not m:
        return "–"
    kind = m["kind"].removeprefix("max").strip()
    return f"{kind + ' ' if kind else ''}{m['kn']:.1f} kn at {hm(m['t'])}"


def lines(gates: list[dict]) -> list[str]:
    """The Tidal Gates section of the text report; [] when the route traverses none."""
    if not gates:
        return []
    out = ["**Tidal Gates**", "",
           "| Gate | Slack | Passing at | Current then | Max | Next Slack |",
           "|---|---|---|---|---|---|"]
    for g in gates:
        out.append(f"| {g['name']} | {hm(g['slack_before'])} | {hm(g['t'])} | {current_text(g)} | "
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
