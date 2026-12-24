"""Tide heights and tidal datums anywhere in the Salish Sea.

US waters: NOAA predictions in ft above MLLW. Harmonic stations give a 6-min series; subordinate
stations only high/low times, which are interpolated with a cosine curve.
Canadian waters: CHS predictions in m above chart datum (LLWLT), converted to ft.
The nearest station of either agency is used.

CLI:  python -m tools.tides LAT LON [--start ISO] [--hours 24] [--step 1]
      python -m tools.tides LAT LON --datums
      python -m tools.tides --bridges   (the reference level of every charted bridge and cable, kept in
                                         .cache/bridge_datums.json: no plan works one out again)
"""
from __future__ import annotations

import argparse
import math
from dataclasses import dataclass
from datetime import datetime, timedelta

from .common import (CACHE_DIR, utf8_console, SERVER_DOWN, data_missing, FT_PER_M, UTC, cached_json, distance_m, floor_hour, hours, local_str, nearest, now_utc,
                     parse_time, prediction_json)
from .services import COOPS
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


def _chs(sid: str, day: datetime, code: str) -> list[tuple[datetime, float]]:
    try:
        rows = prediction_json(f"{CHS_API}/{sid}/data", {"time-series-code": code,
                                                    "from": day.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                                    "to": (day + timedelta(hours=48)).strftime("%Y-%m-%dT%H:%M:%SZ")})
    except SERVER_DOWN as ex:
        data_missing("the tide predictions of the CHS stations", CHS_API)
        raise LookupError(str(ex)) from ex
    return [(datetime.fromisoformat(r["eventDate"].replace("Z", "+00:00")), float(r["value"]) * FT_PER_M) for r in rows]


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


_failed: set[str] = set()       # stations with no predictions in this run (API error after retries)


def tide_at(lat: float, lon: float, t: datetime | str) -> Tide | None:
    """Predicted tide height at the station nearest by water (tools/water.py: a station across
    land is not used), within MAX_STATION_KM; beyond, the nearest in a straight line, so labelled.
    A station that gives no predictions is skipped for the rest of the run and the next nearest used."""
    from . import water
    t = parse_time(t)
    skipped = []
    for _ in range(4):
        ok = _Skip(_failed) if _failed else None
        found = water.nearest(tide_stations(), lat, lon, MAX_STATION_KM * 1000, ok=ok)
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
        if key not in _series:
            _series[key] = _chs(st["id"], day, "wlp")
        h = _linear(_series[key], t)
    return Tide(t, h, datum, label) if h is not None else None


def low_waters(points: list[tuple[float, float]], start: datetime, end: datetime) -> list[dict]:
    """Predicted low waters between start and end at the tide stations nearest by water to the
    points (each station once, in the order first met): [{"station", "agency", "datum", "lows":
    [(time, ft)]}]. NOAA heights in ft above MLLW, CHS above chart datum (LLWLT)."""
    from . import water
    out: dict[str, dict] = {}
    for la, lo in points:
        found = water.nearest(tide_stations(), la, lo, MAX_STATION_KM * 1000, ok=_Skip(_failed) if _failed else None)
        if found is None or found[1]["id"] in out:
            continue
        st = found[1]
        series, t = [], (start - timedelta(hours=24)).astimezone(UTC)   # padded: a low at either end has
        try:                                                              # its highs on both sides
            while t < (end + timedelta(hours=24)).astimezone(UTC):
                series += _noaa(st["id"], t, "hilo") if st["agency"] == "NOAA" else _chs(st["id"], t, "wlp")
                t += timedelta(hours=48)
        except LookupError:
            _failed.add(st["id"])
            continue
        series = sorted(dict(series).items())
        lows = [(tm, h) for (_, h0), (tm, h), (_, h1) in zip(series, series[1:], series[2:])
                if h < h0 and h <= h1 and start <= tm < end]
        out[st["id"]] = {"station": st["name"], "agency": st["agency"],
                         "datum": "MLLW" if st["agency"] == "NOAA" else "chart datum (LLWLT)", "lows": lows}
    return list(out.values())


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
    from . import water
    key = tuple(need)
    if key not in _datum_ok:
        def ok(st, need=need):
            vals = _datum_values(st["id"])
            return all(n in vals for n in need)
        _datum_ok[key] = ok
    noaa = _noaa_tide_stations()
    found = water.nearest(noaa, lat, lon, max_km * 1000, ok=_datum_ok[key])
    line = ""
    if found is None:
        # a channel narrower than the raster's cells (Swinomish Channel) closes it: the nearest in a
        # straight line within DATUM_STRAIGHT_KM, so labelled, as tide_at does
        near = sorted((distance_m(lat, lon, st["lat"], st["lng"]), i) for i, st in enumerate(noaa))
        near = [noaa[i] for d, i in near if d <= (straight_km or DATUM_STRAIGHT_KM) * 1000][:MAX_STRAIGHT]
        st = next((x for x in near if _datum_ok[key](x)), None)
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


_datum_ok: dict = {}
_noaa_list: list = []
_chs_heights_ok: dict = {}


CHS_LINE_KM = 20          # chs_datums: a station this near in a straight line, when none is reachable by water


def chs_datums(lat: float, lon: float, need: tuple[str, ...] = ("HHWLT",), max_km: float = 80.0) -> dict:
    """Heights (ft above chart datum, LLWLT) from the nearest CHS station by water that publishes
    all of `need` (HHWLT, MHHW, MWL, HAT ...): the reference of the clearances on Canadian charts
    (HHWLT), on the same datum as the CHS tide predictions. Returns e.g.
    {"station": "Point Atkinson", "distance_km": 3.1, "HHWLT": 16.4}."""
    from . import water
    key = tuple(need)
    if key not in _chs_heights_ok:
        def ok(st, need=need):
            vals = _chs_heights(st["id"])
            return all(n in vals for n in need)
        _chs_heights_ok[key] = ok
    chs = [s for s in tide_stations() if s["agency"] == "CHS"]
    found = water.nearest(chs, lat, lon, max_km * 1000, ok=_chs_heights_ok[key])
    label = ""
    if found is None:
        # no way by water on the 50 m raster (a channel narrower than a cell, as under the Johnson Street
        # Bridge into Victoria's Upper Harbour): the nearest in a straight line within CHS_LINE_KM, so labelled;
        # HHWLT changes little over a few km
        near = sorted((distance_m(lat, lon, s["lat"], s["lng"]), i, s) for i, s in enumerate(chs))
        near = [(d, s) for d, _, s in near if d <= CHS_LINE_KM * 1000 and _chs_heights_ok[key](s)][:1]
        if not near:
            raise LookupError("No CHS station with those heights nearby by water")
        found = (near[0][0], near[0][1], None)
        label = ", in a straight line"
    dist, st, _ = found
    vals = _chs_heights(st["id"])
    return {"station": st["name"] + label, "distance_km": round(dist / 1000, 1),
            **{n: round(vals[n] * FT_PER_M, 2) for n in need}}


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


BRIDGE_DATUMS = "bridge_datums.json"   # in .cache/, in git: the reference level at each charted bridge and cable
BRIDGE_DATUM_M = 300                   # a lookup this near an entry uses it (route.MERGE_M: one structure)
BRIDGE_DATUM_DAYS = 365                # an entry is worked out again after this
_bd_lock = __import__("threading").Lock()
_bd: dict = {}


def _bd_load() -> list:
    if "entries" not in _bd:
        import json
        p = CACHE_DIR / BRIDGE_DATUMS
        try:
            _bd["entries"] = json.loads(p.read_text(encoding="utf-8"))["entries"] if p.exists() else []
        except (OSError, ValueError, KeyError):
            _bd["entries"] = []
    return _bd["entries"]


def _bd_save() -> None:
    import json
    import os
    p = CACHE_DIR / BRIDGE_DATUMS
    tmp = p.with_suffix(f".{os.getpid()}.tmp")
    rows = sorted((e for e in _bd["entries"] if not e.get("run_only")), key=lambda e: (e["ref"], e["lat"], e["lon"]))
    tmp.write_text('{"entries": [\n' + ",\n".join(json.dumps(e, separators=(",", ":")) for e in rows) + "\n]}\n",
                   encoding="utf-8")
    os.replace(tmp, p)


def bridge_datum(lat: float, lon: float, ref: str) -> dict:
    """The reference level of a bridge or overhead cable: ref "MHW" (US: datums(need=("MHW", "MLLW")),
    ft above MLLW) or "HHWLT" (Canadian: chs_datums, ft above chart datum). Kept in
    .cache/bridge_datums.json, one entry per structure: a lookup within BRIDGE_DATUM_M of an entry
    uses it, so no plan works out a station by water for a bridge again (python -m tools.tides
    --bridges fills it for every charted one). An entry older than BRIDGE_DATUM_DAYS is worked out
    again; when that fails it is used as kept. Raises LookupError where no station is found (kept too)."""
    from datetime import date
    today = date.today().isoformat()
    with _bd_lock:
        near = [e for e in _bd_load() if e["ref"] == ref and distance_m(lat, lon, e["lat"], e["lon"]) <= BRIDGE_DATUM_M]
        hit = min(near, key=lambda e: distance_m(lat, lon, e["lat"], e["lon"])) if near else None
        if hit and (date.today() - date.fromisoformat(hit["at"])).days < BRIDGE_DATUM_DAYS:
            if "none" in hit:
                raise LookupError(hit["none"])
            return {k: v for k, v in hit.items() if k not in ("lat", "lon", "ref", "at", "run_only")}
        try:
            d = chs_datums(lat, lon) if ref == "HHWLT" else datums(lat, lon, need=("MHW", "MLLW"))
            new = {"lat": round(lat, 5), "lon": round(lon, 5), "ref": ref, "at": today, **d}
        except LookupError as ex:
            new = {"lat": round(lat, 5), "lon": round(lon, 5), "ref": ref, "at": today, "none": str(ex)}
        except SERVER_DOWN:
            if hit is None:
                raise
            new = None                           # due, and the server does not answer: the entry as kept
        if new is not None:
            from . import water
            if water._no_land:               # worked out in a straight line, not by water: this run only
                new["run_only"] = True
            if hit is not None:
                _bd["entries"].remove(hit)
            _bd["entries"].append(new)
            try:
                _bd_save()
            except OSError:
                pass
            hit = new
        if "none" in hit:
            raise LookupError(hit["none"])
        return {k: v for k, v in hit.items() if k not in ("lat", "lon", "ref", "at", "run_only")}


def fill_bridge_datums(log=print) -> tuple[int, int]:
    """Work out bridge_datum for every charted bridge and overhead cable with a clearance (NOAA ENC, all
    scales, and the Canadian charts: depth.clearance_features), at its centre. Returns (entries, new)."""
    from . import depth
    before = len(_bd_load())
    n = 0
    for (scale, key), layer in depth.clearance_features().items():
        for f in layer:
            a = f["raw"]["attributes"]
            if (a.get("VERCLR") if key != "cable" else (a.get("VERCCL") or a.get("VERCLR"))) is None:
                continue
            cy, cx = (f["bbox"][1] + f["bbox"][3]) / 2, (f["bbox"][0] + f["bbox"][2]) / 2
            try:
                bridge_datum(cy, cx, "HHWLT" if scale == "chs" else "MHW")
            except LookupError:
                pass
            n += 1
            if n % 50 == 0:
                log(f"{n} structures, {len(_bd_load())} entries")
    return len(_bd_load()), len(_bd_load()) - before


def main() -> None:
    from .common import mark_busy
    mark_busy()                                  # the background download waits while this runs
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lat", type=float, nargs="?")
    ap.add_argument("lon", type=float, nargs="?")
    ap.add_argument("--start", help="ISO time; Pacific if no offset (default: now)")
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--step", type=float, default=1.0)
    ap.add_argument("--datums", action="store_true", help="print datums (ft above MLLW) and exit")
    ap.add_argument("--bridges", action="store_true",
                    help="work out the reference level (MHW, HHWLT) of every charted bridge and cable and keep it "
                         "in .cache/bridge_datums.json, so plans never look one up")
    a = ap.parse_args()
    utf8_console()
    if a.bridges:
        n, new = fill_bridge_datums()
        print(f"{n} entries in .cache/{BRIDGE_DATUMS} ({new} new)")
        return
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
