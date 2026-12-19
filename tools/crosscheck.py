"""Crosschecks for a planned passage: what is out of the ordinary and changes how it is sailed.

route.py runs these after the timing, on the boat's own track (each spot at the time it is passed):

1. Wind model against the NWS hourly point forecast. Each full hour of the passage is compared at
   the boat's position then. A clear difference (speed by MODEL_DIFF_KN and 40 %, or direction by
   60° when both blow 10 kn or more) on consecutive hours becomes one warning naming both forecasts
   and the NWS wave height. Where they agree, nothing is said. Hours whose positions lie within
   NWS_SHARE_M of each other share one request (the NWS grid is 2.5 km). The NWS site gets one try
   per request and a time allowance for the whole check, and is not asked again in the run after a
   few failures (services.NwsPoint); a note says how many hours went unchecked.
2. SSCOFS against the NOAA/CHS station prediction, for every current station within STATION_NM of
   the track, at the time the boat passes it (±30 min). A difference of more than 0.5 kn, or set
   more than 90° apart while both run 0.4 kn or more (the slack comes at a different time), is
   reported: a warning if the station's current is foul for the boat and SSCOFS's is not, else a
   note.
3. Wind against tidal current: wind of 15 kn or more blowing against a current of 1.5 kn or more
   (directions more than 120° apart) makes steep, short seas: a warning per stretch. 10 kn against
   1 kn: a note. Each step is tested with the wind model's wind and with the NWS point forecast's
   (fetched by check 1 for the hour and place), and the stronger that meets the rule decides, so
   a model that has the wind much lighter than the NWS does not hide the sea; the message names
   the forecast.
4. Wind shifts the boat sails into: within an hour, the direction changes by 60° or more (both
   10 kn or more) or the speed by 10 kn or more: a front or squall line, a warning.
5. The wind model changes along the track (HRRR to RRFS or GFS): a note, the forecast gets coarser.

Official advisories (NWS, Environment Canada) are not read here: the agent checks them and passes
them to route.py with --warn.
"""
from __future__ import annotations

import math
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta

from .common import LOCAL_TZ, clock, clock_span, M_PER_NM, UTC, angle_diff, distance_m, forecast_bytes, SLOWDOWN
from .services import NWS_POINT as NWS

NWS_POINT = "https://forecast.weather.gov/MapClick.php"
MODEL_DIFF_KN = 6.0          # wind speeds this far apart (and 40 %) count as a clear difference
DIR_DIFF_DEG = 60.0
STATION_NM = 1.0             # current stations this close to the track are compared
CUR_DIFF_KN = 0.5
SEA_WIND_KN, SEA_CUR_KN = 15.0, 1.5      # wind against current: warning
SEA_WIND_NOTE, SEA_CUR_NOTE = 10.0, 1.0  # note
SHIFT_DEG, SHIFT_KN = 60.0, 10.0
LOW_CONF_DAYS = 5            # GFS further ahead than this: a wind warning says it is of low confidence


def model_label(steps) -> str:
    """The wind models of these steps ("HRRR", "RRFS/GFS"), and where GFS is used more than LOW_CONF_DAYS
    ahead of now, how far: "GFS, 14 days ahead: low confidence"."""
    models = "/".join(dict.fromkeys(m for s in steps for m in s.wind_model.split("/") if m))
    far = [s for s in steps if "GFS" in s.wind_model.split("/")]
    if far:
        days = round(max((s.t - datetime.now(UTC)).total_seconds() for s in far) / 86400)
        if days > LOW_CONF_DAYS:
            return f"{models}, {days} days ahead: low confidence"
    return models

SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
_nws: dict[tuple[float, float], dict[datetime, tuple]] = {}
NWS_SHARE_M = 2000           # hourly positions this close share one NWS point forecast
NWS_TIMEOUT_S = 15


def _sector(deg: float) -> str:
    return SECTORS[round(deg / 45) % 8]


def _hm(t: datetime) -> str:
    return clock(t)


def _rng(vals, unit="", nd=0) -> str:
    vals = [v for v in vals if v is not None]
    if not vals:
        return "-"
    lo, hi = min(vals), max(vals)
    a, b = f"{lo:.{nd}f}", f"{hi:.{nd}f}"
    return f"{a}{unit}" if a == b else f"{a}–{b}{unit}"


def _dirs(degs) -> str:
    return "/".join(dict.fromkeys(_sector(d) for d in degs))


# ================================================================ NWS point forecast

def _is_dwml(body: bytes) -> bool:
    try:
        return ET.fromstring(body).find(".//time-layout") is not None
    except ET.ParseError:
        return False


def nws_point(lat: float, lon: float) -> dict[datetime, tuple]:
    """NWS hourly point forecast (digital DWML): {hour UTC: (kn, gust kn or None, dir from, waves ft or None)}."""
    key = (round(lat, 2), round(lon, 2))
    if key in _nws:
        return _nws[key]
    out = {}
    if not NWS.available():
        return out                             # the site is down or slow: not asked again (not stored)
    try:
        r = ET.fromstring(forecast_bytes(NWS_POINT, {"lat": f"{lat:.4f}", "lon": f"{lon:.4f}", "FcstType": "digitalDWML"},
                                         timeout=NWS_TIMEOUT_S * SLOWDOWN, ok=_is_dwml))
        times = [datetime.fromisoformat(x.text).astimezone(UTC) for x in r.find(".//time-layout").findall("start-valid-time")]

        def vals(path):
            el = r.find(path)
            return [] if el is None else [None if v.text is None else float(v.text) for v in el.findall("value")]
        spd, gust, dr = vals(".//wind-speed[@type='sustained']"), vals(".//wind-speed[@type='gust']"), vals(".//direction")
        ws = r.find(".//water-state")
        waves = [] if ws is None else [None if (w.find("value") is None or w.find("value").text is None) else float(w.find("value").text)
                                       for w in ws.findall("waves[@type='significant']")]
        for i, t in enumerate(times):
            if i < len(spd) and i < len(dr) and spd[i] is not None and dr[i] is not None:
                out[t] = (spd[i], gust[i] if i < len(gust) else None, dr[i], waves[i] if i < len(waves) else None)
    except Exception:
        NWS.failed()
        return {}
    _nws[key] = out
    return out


# ================================================================ helpers

def _where(legs_of, a, b) -> str:
    la, lb = legs_of[id(a)], legs_of[id(b)]
    if la is lb:
        return f"on {la.a.name or 'start'} → {la.b.name or 'end'}"
    return f"between {la.a.name or 'start'} and {lb.b.name or 'end'}"


def _runs(flags: list[bool]) -> list[tuple[int, int]]:
    """Index ranges (first, last) of consecutive True values."""
    out, start = [], None
    for i, f in enumerate(flags + [False]):
        if f and start is None:
            start = i
        elif not f and start is not None:
            out.append((start, i - 1))
            start = None
    return out


def hourly_samples(legs) -> list:
    """The step the boat is on at each full hour of the passage (and at the start)."""
    steps = [s for l in legs for s in l.steps]
    out, next_t = [], None
    for s in steps:
        if next_t is None or s.t >= next_t:
            out.append(s)
            base = s.t.replace(minute=0, second=0, microsecond=0)
            next_t = base + timedelta(hours=1)
    return out


# ================================================================ the checks

def wind_vs_nws(legs, legs_of) -> tuple[list[str], list[str]]:
    from concurrent.futures import ThreadPoolExecutor
    from .ecmarine import canadian
    # the NWS forecasts US waters only: the hours in Canadian waters are not asked (nor counted as missing)
    samples = [s for s in hourly_samples(legs) if not canadian(s.lat, s.lon)]
    if not samples:                            # no model wind (a no-wind plan) or all in Canada: nothing to compare, no note
        return [], []
    centers, which = [], []                   # positions within NWS_SHARE_M share one forecast
    for s in samples:
        k = next((i for i, c in enumerate(centers) if distance_m(c[0], c[1], s.lat, s.lon) <= NWS_SHARE_M), None)
        if k is None:
            k = len(centers)
            centers.append((s.lat, s.lon))
        which.append(k)
    NWS.start()
    with ThreadPoolExecutor(max_workers=4) as ex:      # one forecast per position, fetched in parallel
        fc = list(ex.map(lambda c: nws_point(*c), centers))
    rows = [(s, fc[k].get(s.t.replace(minute=0, second=0, microsecond=0))) for s, k in zip(samples, which)]
    have = [(s, n) for s, n in rows if n]
    if not have:
        if NWS.gave_up():
            return [], ["NWS point forecast did not answer in time: the model wind could not be compared with it."]
        return [], ["NWS point forecast not available for the passage (US waters only, about 7 days ahead): "
                    "the model wind could not be compared with it."]
    missing = [] if len(have) == len(rows) or not any(not p for p in fc) else [
        f"NWS point forecast not available for {len(rows) - len(have)} of {len(rows)} hours of the passage "
        "(US waters only, about 7 days ahead): the model wind not compared with it there."]

    def differs(s, n):
        hi = max(s.tws, n[0])
        speed = abs(s.tws - n[0]) >= MODEL_DIFF_KN and abs(s.tws - n[0]) >= 0.4 * hi
        dirn = min(s.tws, n[0]) >= 10 and abs(angle_diff(s.twd, n[2])) >= DIR_DIFF_DEG
        return speed or dirn
    flags = [bool(n) and differs(s, n) for s, n in rows]
    warns = []
    for i, j in _runs(flags):
        part = [x for x in rows[i:j + 1] if x[1]]
        s0, s1 = part[0][0], part[-1][0]
        model = "/".join(dict.fromkeys(s.wind_model for s, _ in part))
        label = model_label([s for s, _ in part])
        mg = [s.gust for s, _ in part]
        ng = [n[1] for _, n in part]
        wv = [n[3] for _, n in part]
        warns.append(
            f"Wind forecasts differ {_where(legs_of, s0, s1)} ({clock_span(s0.t, s1.t + timedelta(minutes=59))}): "
            f"{model} {_rng([s.tws for s, _ in part], ' kn')} from {_dirs(s.twd for s, _ in part)}"
            + (f" ({label})" if label != model else "")
            + (f", gusts {_rng(mg)}" if any(g is not None for g in mg) else "")
            + f"; NWS point forecast {_rng([n[0] for _, n in part], ' kn')} from {_dirs(n[2] for _, n in part)}"
            + (f", gusts {_rng(ng)}" if any(g is not None for g in ng) else "")
            + (f", waves {_rng(wv, ' ft')}" if any(w is not None for w in wv) else "")
            + f". The ETA uses {model}; plan for either.")
    return warns, missing                      # where they agree, nothing is said


def currents_vs_stations(legs, legs_of) -> tuple[list[str], list[str]]:
    """One warning listing the stations whose prediction is foul for the boat where SSCOFS is not,
    one note listing the other stations that differ."""
    from . import currents as cur_mod
    steps = [s for l in legs for s in l.steps if s.cur_source.startswith("SSCOFS")]
    if not steps:
        return [], []
    from concurrent.futures import ThreadPoolExecutor
    from . import water
    foul, other, checked = [], [], 0
    pts = [(s.lat, s.lon) for s in steps]
    import numpy as np
    plat, plon = np.radians([p[0] for p in pts]), np.radians([p[1] for p in pts])
    near = []                                  # (station, track step, nm by water, times)
    for st in cur_mod.current_stations():
        la, lo = math.radians(st["lat"]), math.radians(st["lng"])
        # straight distance to the nearest step (haversine, as common.distance_m), all steps at once
        h = np.sin((plat - la) / 2) ** 2 + np.cos(la) * np.cos(plat) * np.sin((plon - lo) / 2) ** 2
        if 2 * 6371008.8 * math.asin(math.sqrt(float(h.min()))) > STATION_NM * M_PER_NM:
            continue
        # within STATION_NM by water: a station across a spit or an island is not compared
        found = water.to_track(st["lat"], st["lng"], pts, STATION_NM * M_PER_NM)
        if found is None:
            continue
        best = steps[found[1]]
        near.append((st, best, found[0] / M_PER_NM, [best.t + timedelta(minutes=m) for m in (-30, 0, 30)]))
    # SSCOFS for all stations in one batch (one request per forecast file), the station predictions in parallel
    model_all = cur_mod.sscofs_currents([(st["lat"], st["lng"], t) for st, _, _, times in near for t in times])
    with ThreadPoolExecutor(max_workers=4) as ex:
        stat_all = list(ex.map(lambda q: cur_mod.station_value(*q), [(st, t) for st, _, _, times in near for t in times]))
    for k, (st, best, d_nm, times) in enumerate(near):
        model, stat = model_all[3 * k:3 * k + 3], stat_all[3 * k:3 * k + 3]
        pairs = [(m, s) for m, s in zip(model, stat) if m and s]
        if not pairs:
            continue
        checked += 1
        big = any(abs(m.speed_kn - s.speed_kn) > CUR_DIFF_KN for m, s in pairs)
        turned = any(m.speed_kn >= 0.4 and s.speed_kn >= 0.4 and abs(angle_diff(m.set_deg, s.set_deg)) > 90 for m, s in pairs)
        if not (big or turned):
            continue
        course = legs_of[id(best)].course
        foul_st = min(cur_mod.along_course(s, course) for _, s in pairs)
        foul_m = min(cur_mod.along_course(m, course) for m, _ in pairs)
        item = (best.t, f"{st['name']} ({d_nm:.1f} nm off, {clock_span(times[0], times[-1])}): SSCOFS "
                        f"{_rng([m.speed_kn for m, _ in pairs], ' kn', 1)} toward {_dirs(m.set_deg for m, _ in pairs)}, station "
                        f"{_rng([s.speed_kn for _, s in pairs], ' kn', 1)} toward {_dirs(s.set_deg for _, s in pairs)}"
                        + (", slack at a different time" if turned else ""))
        if foul_st < -CUR_DIFF_KN and foul_st < foul_m - CUR_DIFF_KN:
            foul.append((item[0], item[1] + f"; up to {-foul_st:.1f} kn against the boat"))
        else:
            other.append(item)
    warns, notes = [], []
    if foul:
        foul.sort()
        warns.append("Tidal currents: NOAA/CHS station predictions run against the boat where SSCOFS has slack or a fair "
                     "current. " + "; ".join(x for _, x in foul) + ". The ETA uses SSCOFS: if the stations are right, "
                     "expect to be later there.")
    if other:
        other.sort()
        notes.append("Tidal currents differ by more than 0.5 kn (or in timing) between SSCOFS and the station predictions, "
                     "without turning against the boat: " + "; ".join(x for _, x in other) + ". The ETA uses SSCOFS.")
    return warns, notes


def _nws_at(s):
    """The NWS point forecast (kn, gust, dir from, waves) for the step's hour, from the forecasts
    check 1 fetched (the nearest within NWS_SHARE_M); None if there is none. Asks nothing new."""
    hour = s.t.replace(minute=0, second=0, microsecond=0)
    best = None
    for (la, lo), fc in list(_nws.items()):
        d = distance_m(la, lo, s.lat, s.lon)
        if d <= NWS_SHARE_M * 1.5 and hour in fc and (best is None or d < best[0]):
            best = (d, fc[hour])
    return best[1] if best else None


def wind_against_current(legs, legs_of) -> tuple[list[str], list[str]]:
    steps = [s for l in legs for s in l.steps]
    nws = [_nws_at(s) for s in steps]

    def against(s, n, wmin, cmin):
        """The (kn, dir from, source) that blows against the current here, the stronger of the
        model's and the NWS point forecast's; None if neither does."""
        if s.cur_speed is None or s.cur_set is None or s.cur_speed < cmin:
            return None
        found = None
        for kn, frm, src in ((s.tws, s.twd, s.wind_model), *(((n[0], n[2], "NWS point forecast"),) if n else ())):
            if kn >= wmin and abs(angle_diff((frm + 180) % 360, s.cur_set)) > 120 and (found is None or kn > found[0]):
                found = (kn, frm, src)
        return found

    def text(part, hits):
        model = model_label(part)
        srcs = list(dict.fromkeys(model if h[2] != "NWS point forecast" else h[2] for h in hits))
        wind = f"{_rng([h[0] for h in hits], ' kn')} from {_dirs(h[1] for h in hits)}"
        other = ("" if srcs != ["NWS point forecast"] else
                 f" ({model}, which the ETA uses, has {_rng([s.tws for s in part], ' kn')})")
        return f"{wind} ({' and '.join(srcs)}){other}"
    warns, notes = [], []
    strong = [against(s, n, SEA_WIND_KN, SEA_CUR_KN) for s, n in zip(steps, nws)]
    for i, j in _runs([h is not None for h in strong]):
        part = steps[i:j + 1]
        if sum(s.dist_nm for s in part) < 0.3:
            continue
        warns.append(f"Wind against tidal current {_where(legs_of, part[0], part[-1])} ({clock_span(part[0].t, part[-1].t)}): "
                     f"{text(part, strong[i:j + 1])} over "
                     f"{_rng([s.cur_speed for s in part], ' kn', 1)} toward {_dirs(s.cur_set for s in part)}: "
                     f"steep, short seas, worse than the wind alone suggests.")
    mild = [None if f else against(s, n, SEA_WIND_NOTE, SEA_CUR_NOTE) for s, n, f in zip(steps, nws, strong)]
    for i, j in _runs([h is not None for h in mild]):
        part = steps[i:j + 1]
        if sum(s.dist_nm for s in part) < 0.5:
            continue
        notes.append(f"Wind against tidal current {_where(legs_of, part[0], part[-1])} ({clock_span(part[0].t, part[-1].t)}): "
                     f"{text(part, mild[i:j + 1])} over {_rng([s.cur_speed for s in part], ' kn', 1)}: choppy.")
    return warns, notes


def wind_shifts(legs, legs_of) -> list[str]:
    """Hourly wind at the boat changing by SHIFT_DEG or SHIFT_KN within an hour; consecutive
    changes (a front passing, gusty squalls) are one warning with the sequence of winds."""
    samples = hourly_samples(legs)
    flags = []
    for a, b in zip(samples, samples[1:]):
        turn = min(a.tws, b.tws) >= 10 and abs(angle_diff(a.twd, b.twd)) >= SHIFT_DEG
        jump = abs(a.tws - b.tws) >= SHIFT_KN
        flags.append(turn or jump)
    out = []
    for i, j in _runs(flags):
        seq = samples[i:j + 2]
        winds = " → ".join(f"{s.tws:.0f} kn {_sector(s.twd)} ({_hm(s.t)})" for s in seq)
        model = model_label(seq)
        out.append(f"Wind changes fast {_where(legs_of, seq[0], seq[-1])}: {winds} ({model}). "
                   f"A front or squalls: reef early and expect a confused sea.")
    return out


def model_changes(legs, legs_of) -> list[str]:
    steps = [s for l in legs for s in l.steps]
    out = []
    for a, b in zip(steps, steps[1:]):
        base = lambda m: m.split("/")[0]
        if base(a.wind_model) and base(b.wind_model) and base(a.wind_model) != base(b.wind_model):
            out.append(f"Wind model changes from {base(a.wind_model)} to {base(b.wind_model)} at {_hm(b.t)} "
                       f"({_where(legs_of, b, b)}): beyond that the forecast is coarser.")
    return out


def run(legs) -> tuple[list[str], list[str]]:
    """(warnings, notes) for the passage. Each check that fails (a service down) is skipped with a note."""
    import copy
    legs = [copy.copy(l) for l in legs]           # only the steps with wind data (route.NO_WIND: none to check)
    for l in legs:
        l.steps = [s for s in l.steps if s.wind_model != "none"]
    legs = [l for l in legs if l.steps]
    legs_of = {id(s): l for l in legs for s in l.steps}
    warns, notes = [], []
    for name, fn in (("wind", wind_vs_nws), ("current", currents_vs_stations), ("wind against current", wind_against_current)):
        try:
            w, n = fn(legs, legs_of)
            warns += w
            notes += n
        except Exception as e:
            notes.append(f"{name.capitalize()} crosscheck skipped: {e}")
    try:
        warns += wind_shifts(legs, legs_of)
        notes += model_changes(legs, legs_of)
    except Exception as e:
        notes.append(f"Wind shift check skipped: {e}")
    return warns, notes
