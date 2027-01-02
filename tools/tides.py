"""Tide heights and tidal datums anywhere in the Salish Sea.

US waters: NOAA predictions in ft above MLLW. Harmonic stations give a 6-min series; subordinate
stations only high/low times, which are interpolated with a cosine curve.
Canadian waters: CHS predictions in m above chart datum (LLWLT), converted to ft.
The nearest station of either agency is used.

CLI:  uv run -m tools.tides LAT LON [--start ISO] [--hours 24] [--step 1]
      uv run -m tools.tides LAT LON --datums
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .common import (CACHE_DIR, utf8_console, SERVER_DOWN, data_missing, UTC, cached_json, distance_m, floor_hour, hours, local_str, nearest, now_utc,
                     parse_time, prediction_json)
from .units import feet_from_metres
from .services import COOPS
from . import currents, surge
from .currents import CHS_API, NOAA_DATA, NOAA_MDAPI, _in_bbox, chs_stations


# The largest recorded difference between the observed water level and the harmonic prediction in
# the Salish Sea: +3 ft (observed above predicted: storm surge, low air pressure, river runoff). The
# water can stand this much higher than predicted, so the clearance under a bridge can be this much less.
RESIDUAL_FT = 3.0
# Under a bridge also: the boat lifting and pitching in swell or a wake, and the charted clearance's
# own error (published to the foot). The user's rule, 2026-12-18.
SWELL_CHART_FT = 3.0
# The safety margin taken off every bridge and cable clearance: 6 ft.
BRIDGE_MARGIN_FT = RESIDUAL_FT + SWELL_CHART_FT


@dataclass
class Tide:
    time: datetime
    height_ft: float
    datum: str          # "MLLW" (NOAA) or "chart datum (LLWLT)" (CHS)
    station: str
    forecast_ft: float = 0.0    # of height_ft, what the forecast takes off or adds (depth_tide, clearance_tide)


_stations: list[dict] | None = None


def tide_stations() -> list[dict]:
    """NOAA and CHS tide-prediction stations in the Salish Sea, built once per run (read-only)."""
    global _stations
    if _stations is None:
        _stations = _tide_stations()
    return _stations


def _tide_stations() -> list[dict]:
    noaa = cached_json("noaa_tide_stations.json", f"{NOAA_MDAPI}/stations.json", {"type": "tidepredictions"})
    out = [{"id": s["id"], "name": s["name"], "lat": s["lat"], "lng": s["lng"], "agency": "NOAA",
            "harmonic": s.get("type") == "R"}
           for s in noaa["stations"] if _in_bbox(s["lat"], s["lng"])]
    for s in chs_stations():
        codes = {t["code"] for t in s.get("timeSeries", [])}
        if "wlp" in codes and _in_bbox(s["latitude"], s["longitude"]):
            out.append({"id": s["id"], "name": s["officialName"].strip(), "lat": s["latitude"],
                        "lng": s["longitude"], "agency": "CHS", "harmonic": True})
    return out


MAX_STATION_KM = 20      # tide station search by water; beyond it the nearest in a straight line
_series: dict[tuple[str, str], list[tuple[datetime, float]]] = {}
_hilo: dict[tuple[str, str], list[tuple[datetime, float]]] = {}


def _noaa(sid: str, day: datetime, interval: str) -> list[tuple[datetime, float]]:
    """Predictions in ft above MLLW for 48 h (asked again on a spurious "No Predictions": services.CoopsApi)."""
    try:
        d = COOPS.predictions(NOAA_DATA, {"station": sid, "product": "predictions", "datum": "MLLW", "time_zone": "gmt",
                                          "units": "english", "format": "json", "interval": interval,
                                          "begin_date": day.strftime("%Y%m%d %H:%M"), "range": "48"}, f"NOAA station {sid}")
    except LookupError:
        raise
    except SERVER_DOWN as ex:              # the server down: this station skipped (tide_at), and a warning
        data_missing("the tide predictions of the NOAA stations", NOAA_DATA)
        raise LookupError(str(ex)) from ex
    return [(datetime.strptime(r["t"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC), float(r["v"])) for r in d["predictions"]]


_chs_blocks: dict[tuple[str, int], list[tuple[datetime, float]]] = {}


def _chs_block(sid: str, block: int) -> list[tuple[datetime, float]]:
    """CHS tide predictions (wlp, ft above chart datum) for one fixed 3-day UTC block (+ 1 h), the
    blocks of the current predictions (currents.BLOCK_DAYS): the passage, the bridges, the anchorages
    and the minus tides share one request per station, and so do the next plans (.cache/predictions/)."""
    key = (sid, block)
    if key not in _chs_blocks:
        start = currents._BLOCK_EPOCH + timedelta(days=block * currents.BLOCK_DAYS)
        try:
            rows = prediction_json(f"{CHS_API}/{sid}/data", {"time-series-code": "wlp",
                                                        "from": start.strftime("%Y-%m-%dT00:00:00Z"),
                                                        "to": (start + timedelta(hours=24 * currents.BLOCK_DAYS + 1)).strftime("%Y-%m-%dT%H:00:00Z")})
        except SERVER_DOWN as ex:
            data_missing("the tide predictions of the CHS stations", CHS_API)
            raise LookupError(str(ex)) from ex
        _chs_blocks[key] = [(datetime.fromisoformat(r["eventDate"].replace("Z", "+00:00")), feet_from_metres(float(r["value"])))
                            for r in rows]
    return _chs_blocks[key]


class NoPredictions(LookupError):
    """The server answered, but its station has no predictions (a station no longer kept up, though
    listed with them: North Galiano): not an outage, so the next nearest station is the one to use."""


def _chs(sid: str, t0: datetime, t1: datetime) -> list[tuple[datetime, float]]:
    """CHS tide predictions from t0 to t1, from the fixed blocks that cover them; NoPredictions
    when they are all empty."""
    out: dict[datetime, float] = {}
    for b in range(currents._block(t0.astimezone(UTC)), currents._block(t1.astimezone(UTC)) + 1):
        out.update(_chs_block(sid, b))
    if not out:
        _empty.add(sid)
        raise NoPredictions(f"CHS station {sid} has no predictions")
    return sorted(out.items())


def _cosine(hilo: list[tuple[datetime, float]], t: datetime) -> float | None:
    for (t0, h0), (t1, h1) in zip(hilo, hilo[1:]):
        if t0 <= t <= t1:
            f = (t - t0) / (t1 - t0)
            return h0 + (h1 - h0) * (1 - math.cos(math.pi * f)) / 2
    return None


def _linear(series: list[tuple[datetime, float]], t: datetime) -> float | None:
    for (t0, h0), (t1, h1) in zip(series, series[1:]):
        if t0 <= t <= t1:
            return h0 + (h1 - h0) * (t - t0) / (t1 - t0)
    return None


class _Skip:
    """ok() filter for water.nearest: stations whose predictions failed in this run are skipped.
    Hashed by the station ids, so water.nearest's memo tells one set of skipped stations from another."""

    def __init__(self, ids):
        self.ids = frozenset(ids)

    def __call__(self, st: dict) -> bool:
        return st["id"] not in self.ids

    def __hash__(self):
        return hash(self.ids)

    def __eq__(self, other):
        return isinstance(other, _Skip) and other.ids == self.ids


_failed: set[str] = set()       # stations with no predictions in this run (API error after retries, or empty)
_empty: set[str] = set()        # those of them that answered, with nothing (NoPredictions)


def tide_at(lat: float, lon: float, t: datetime | str) -> Tide | None:
    """Predicted tide height at the station nearest by water (tools/water.py: a station across
    land is not used), within MAX_STATION_KM; beyond, the nearest in a straight line, so labelled.
    A station that gives no predictions is skipped for the rest of the run and the next nearest used."""
    from . import water
    t = parse_time(t)
    skipped = []
    for _ in range(4):
        ok = _Skip(_failed) if _failed else None
        found = water.nearest(tide_stations(), lat, lon, MAX_STATION_KM * 1000, ok=ok, kind="tide")
        if found is not None:
            dist, st, _s = found
            how = "by water"
        else:
            pool = [x for x in tide_stations() if x["id"] not in _failed]
            if not pool:
                return None
            dist, st = nearest(pool, lat, lon)[0]
            how = "straight line, none by water within %d km" % MAX_STATION_KM
        try:
            tide = _tide(st, t, dist, how)
        except LookupError:
            _failed.add(st["id"])
            skipped.append(st["name"])
            continue
        if tide and skipped:
            tide.station += f"; {', '.join(skipped)} gave no prediction"
        return tide
    return None


def depth_tide(lat: float, lon: float, t: datetime | str) -> Tide | None:
    """tide_at for water under the boat: lower where the forecast has the water below the tide tables
    (surge.py, US stations), never higher: extra water does not make a shoal passable."""
    return _with_forecast(tide_at(lat, lon, t), lat, lon, lambda ft: min(0.0, ft))


def clearance_tide(lat: float, lon: float, t: datetime | str) -> Tide | None:
    """tide_at for the room under a bridge or cable: higher where the forecast has the water more than RESIDUAL_FT
    above the tide tables, by the rest. The margin has room for RESIDUAL_FT, which is not taken off twice (the
    user, 2027-01-01)."""
    return _with_forecast(tide_at(lat, lon, t), lat, lon, lambda ft: max(0.0, ft - RESIDUAL_FT))


def _with_forecast(tide: Tide | None, lat: float, lon: float, counts) -> Tide | None:
    """counts(ft above the tables) -> ft of it to add to the tide."""
    if tide is None or tide.datum != "MLLW":
        return tide
    d = counts(surge.difference(lat, lon, tide.time))
    return replace(tide, height_ft=tide.height_ft + d, forecast_ft=d) if d else tide


def _tide(st: dict, t: datetime, dist: float, how: str) -> Tide | None:
    day = t.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(hours=12)
    key = (st["id"], day.strftime("%Y%m%d%H"))
    label = f"{st['agency']} {st['name']} ({dist / 1000:.1f} km {how})"
    if st["agency"] == "NOAA":
        datum = "MLLW"
        if st["harmonic"]:
            if key not in _series:
                _series[key] = _noaa(st["id"], day, "6")
            h = _linear(_series[key], t)
        else:
            if key not in _hilo:
                _hilo[key] = _noaa(st["id"], day, "hilo")
            h = _cosine(_hilo[key], t)
            label += " hi/lo interpolated"
    else:
        datum = "chart datum (LLWLT)"
        h = _linear(_chs(st["id"], t - timedelta(hours=1), t + timedelta(hours=1)), t)
    return Tide(t, h, datum, label) if h is not None else None


def low_waters(points: list[tuple[float, float]], start: datetime, end: datetime, straight: bool = False) -> list[dict]:
    """Predicted low waters between start and end at the tide stations nearest by water to the
    points (each station once, in the order first met; one without predictions passed over for the
    next nearest, one whose server failed left out): [{"station", "agency", "datum", "lows":
    [(time, ft)]}]. NOAA heights in ft above MLLW, CHS above chart datum (LLWLT). straight: a point no
    station reaches by water (an entrance narrower than the raster, as Mitchell Bay's) gets the nearest
    in a straight line within DATUM_STRAIGHT_KM, the one tide_at uses; not when one by water only failed.
    A NOAA height is the lower of the tide table and the forecast (depth_tide)."""
    from . import water
    out: dict[str, dict] = {}
    todo = list(points)
    while todo:
        la, lo = todo.pop(0)
        found = water.nearest(tide_stations(), la, lo, MAX_STATION_KM * 1000, ok=_Skip(_empty) if _empty else None,
                              kind="tide")
        if found is None and straight:
            d, near = nearest([x for x in tide_stations() if x["id"] not in _empty], la, lo)[0]
            if d <= DATUM_STRAIGHT_KM * 1000:
                found = (d, near, None)
        # failed before in this run (or for another point): left out again, not passed over for the next
        if found is None or found[1]["id"] in out or found[1]["id"] in _failed - _empty:
            continue
        st = found[1]
        series, t = [], (start - timedelta(hours=24)).astimezone(UTC)   # padded: a low at either end has
        try:                                                              # its highs on both sides
            if st["agency"] != "NOAA":
                series = _chs(st["id"], t, end + timedelta(hours=24))
            while st["agency"] == "NOAA" and t < (end + timedelta(hours=24)).astimezone(UTC):
                series += _noaa(st["id"], t, "hilo")
                t += timedelta(hours=48)
        except NoPredictions:
            _failed.add(st["id"])
            _empty.add(st["id"])
            todo.insert(0, (la, lo))                                      # the next nearest
            continue
        except LookupError:
            _failed.add(st["id"])
            continue
        series = sorted(dict(series).items())
        series = [p for i, p in enumerate(series) if i == 0 or p[1] != series[i - 1][1]]   # a flat step (CHS: 1-min
        # values to the mm) counts once, so only the turn of the tide is a low
        lows = [(tm, h) for (_, h0), (tm, h), (_, h1) in zip(series, series[1:], series[2:])
                if h < h0 and h <= h1 and start <= tm < end]
        if st["agency"] == "NOAA":                       # as depth_tide
            lows = [(tm, h + min(0.0, surge.difference(st["lat"], st["lng"], tm))) for tm, h in lows]
        out[st["id"]] = {"station": st["name"], "agency": st["agency"],
                         "datum": "MLLW" if st["agency"] == "NOAA" else "chart datum (LLWLT)", "lows": lows}
    return list(out.values())


_publishes_kept: dict = {}


def _publishes(agency: str, need: tuple[str, ...]):
    """ok(station) -> whether a station of the agency ("NOAA" or "CHS") publishes every height of `need`. The same
    function each time it is asked for, as the search by water keeps its answers by it."""
    key = (agency, tuple(need))
    if key not in _publishes_kept:
        def ok(st):
            vals = (_datum_values if agency == "NOAA" else _chs_heights)(st["id"])
            return all(n in vals for n in need)
        _publishes_kept[key] = ok
    return _publishes_kept[key]


def datums(lat: float, lon: float, need: tuple[str, ...] = ("MHHW", "MHW", "MLLW", "NAVD88"),
           max_km: float = 80.0, straight_km: float | None = None) -> dict:
    """Datums (ft above MLLW) from the nearest NOAA station that publishes all of `need`.

    Subordinate stations often publish none, so the search moves outward, up to max_km
    (no station in the San Juan Islands publishes NAVD88: the nearest is NAS Whidbey, ~30 km).
    US waters only.
    Distance is by water (tools/water.py): a station across land is not used. Where none is found by
    water (a channel narrower than the raster closes it), the nearest in a straight line within
    straight_km (default DATUM_STRAIGHT_KM), so labelled.
    Returns e.g. {"station": ..., "distance_km": ..., "MHHW": 11.36, "MHW": 10.5, "NAVD88": 2.34}.
    """
    from . import stationmap, water
    ok = _publishes("NOAA", need)
    noaa = _noaa_tide_stations()
    found = water.nearest(noaa, lat, lon, max_km * 1000, ok=ok, kind=stationmap.kind_of("noaa", need))
    line = ""
    if found is None:
        # a channel narrower than the raster's cells (Swinomish Channel) closes it: the nearest in a
        # straight line within DATUM_STRAIGHT_KM, so labelled, as tide_at does
        near = sorted((distance_m(lat, lon, st["lat"], st["lng"]), i) for i, st in enumerate(noaa))
        near = [noaa[i] for d, i in near if d <= (straight_km or DATUM_STRAIGHT_KM) * 1000][:MAX_STRAIGHT]
        st = next((x for x in near if ok(x)), None)
        if st is None:
            raise LookupError("No NOAA station with those datums nearby by water (Canadian waters?)")
        found, line = (distance_m(lat, lon, st["lat"], st["lng"]), st, None), ", in a straight line"
    dist, st, _ = found
    vals = _datum_values(st["id"])
    base = vals["MLLW"]
    out = {n: round(vals[n] - base, 2) for n in need if n != "MLLW"}
    return {"station": f"{st['name']} ({st['id']}{line})", "distance_km": round(dist / 1000, 1), **out}


DATUM_STRAIGHT_KM = 10      # datums() without a station by water: the nearest in a straight line this near
MAX_STRAIGHT = 40


_noaa_list: list = []


CHS_LINE_KM = 20          # chs_datums: a station this near in a straight line, when none is reachable by water


def chs_datums(lat: float, lon: float, need: tuple[str, ...] = ("HHWLT",), max_km: float = 80.0) -> dict:
    """Heights (ft above chart datum, LLWLT) from the nearest CHS station by water that publishes
    all of `need` (HHWLT, MHHW, MWL, HAT ...): the reference of the clearances on Canadian charts
    (HHWLT), on the same datum as the CHS tide predictions. Returns e.g.
    {"station": "Point Atkinson", "distance_km": 3.1, "HHWLT": 16.4}."""
    from . import stationmap, water
    ok = _publishes("CHS", need)
    chs = [s for s in tide_stations() if s["agency"] == "CHS"]
    found = water.nearest(chs, lat, lon, max_km * 1000, ok=ok, kind=stationmap.kind_of("chs", need))
    label = ""
    if found is None:
        # no way by water on the 50 m raster (a channel narrower than a cell, as under the Johnson Street
        # Bridge into Victoria's Upper Harbour): the nearest in a straight line within CHS_LINE_KM, so labelled;
        # HHWLT changes little over a few km
        near = sorted((distance_m(lat, lon, s["lat"], s["lng"]), i, s) for i, s in enumerate(chs))
        near = [(d, s) for d, _, s in near if d <= CHS_LINE_KM * 1000 and ok(s)][:1]
        if not near:
            raise LookupError("No CHS station with those heights nearby by water")
        found = (near[0][0], near[0][1], None)
        label = ", in a straight line"
    dist, st, _ = found
    vals = _chs_heights(st["id"])
    return {"station": st["name"] + label, "distance_km": round(dist / 1000, 1),
            **{n: round(feet_from_metres(vals[n]), 2) for n in need}}


def _chs_heights(sid: str) -> dict:
    """A CHS station's published heights in m above chart datum, by code (HHWLT, MHHW, MWL ...)."""
    types = cached_json("chs_height_types.json", "https://api-iwls.dfo-mpo.gc.ca/api/v1/height-types", max_age_days=365)
    code = {t["id"]: t["code"] for t in types}
    m = cached_json(f"chs_metadata/{sid}.json", f"{CHS_API}/{sid}/metadata", max_age_days=90)
    return {code[h["heightTypeId"]]: h["value"] for h in m.get("heights") or []
            if h.get("heightTypeId") in code and h.get("value") is not None}


def _noaa_tide_stations() -> list[dict]:
    if not _noaa_list:
        _noaa_list.extend(s for s in tide_stations() if s["agency"] == "NOAA")
    return _noaa_list


def _datum_values(sid: str) -> dict:
    d = cached_json(f"datums/{sid}.json", f"{NOAA_MDAPI}/stations/{sid}/datums.json", max_age_days=90)
    return {x["name"]: x["value"] for x in (d.get("datums") or [])}


def bridge_datum(lat: float, lon: float, ref: str) -> dict:
    """The reference level of a bridge or overhead cable: ref "MHW" (US: datums(need=("MHW", "MLLW")),
    ft above MLLW) or "HHWLT" (Canadian: chs_datums, ft above chart datum), from the station the
    station map (tools/stationmap.py) gives nearest by water. Raises LookupError where none is found."""
    return chs_datums(lat, lon) if ref == "HHWLT" else datums(lat, lon, need=("MHW", "MLLW"))


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lat", type=float, nargs="?")
    ap.add_argument("lon", type=float, nargs="?")
    ap.add_argument("--start", help="ISO time; Pacific if no offset (default: now)")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--step", type=float, default=1.0)
    ap.add_argument("--datums", action="store_true", help="print datums (ft above MLLW) and exit")
    a = ap.parse_args()
    if a.lat is None or a.lon is None:
        ap.error("LAT LON needed")
    if a.datums:
        print(datums(a.lat, a.lon))
        return
    start = floor_hour(parse_time(a.start) if a.start else now_utc())
    for i in range(int(a.hours / a.step) + 1):
        tt = tide_at(a.lat, a.lon, start + hours(i * a.step))
        print(f"{local_str(start + hours(i * a.step)):22} " +
              (f"{tt.height_ft:6.2f} ft {tt.datum:6}  {tt.station}" if tt else "no data"))


if __name__ == "__main__":
    main()
