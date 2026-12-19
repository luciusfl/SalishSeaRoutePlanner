"""Point wind forecasts, always from the most precise model that covers the hour.

Order: HRRR (3 km) -> RRFS (3 km) -> GFS (0.25 deg). Data via Open-Meteo, which republishes the
NOAA model output. A model has no value (null) for hours beyond its range, so the choice is made
hour by hour and the cutoffs follow whatever runs are currently available.

CLI:  python -m tools.wind LAT LON [--start "2026-12-16 08:00"] [--hours 24]
"""
from __future__ import annotations

import argparse
import json
import math
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime

from .common import (FORECAST_CACHE, utf8_console, distance_m, floor_hour, hours, local_str, now_utc,
                     parse_time, record_forecast_time, stale_used, UTC)
from .services import OPEN_METEO, WindUnavailable

API = "https://api.open-meteo.com/v1/gfs"
MODELS = ["ncep_hrrr_conus", "ncep_rrfs_conus", "gfs_global"]  # most precise first
MODEL_LABEL = {"ncep_hrrr_conus": "HRRR", "ncep_rrfs_conus": "RRFS", "gfs_global": "GFS"}
BATCH = 40  # points per request
# Open-Meteo's allowance (datasources.md) is kept by common.http_bytes, counted in calls across runs
# (services.OpenMeteo, which also handles a refusal); requests go one at a time.
DAYS = 16                  # forecast days asked; route.py sets it from the departure (same for the whole run)
# Every point's series is also kept KEEP_DAYS in .cache/forecast/wind/ (local only), one file per request:
# when Open-Meteo gives none (down, refusing, the allowance used up), each point takes the series kept
# for the nearest point within NEAR_M, the newest such, and the plan warns that it is out of date.
KEPT = FORECAST_CACHE / "wind"
KEEP_DAYS = 3
NEAR_M = 5 * 1852          # 5 nm
_kept_lock = threading.Lock()
_kept_list: list | None = None
OFF = False                      # route.py --no-wind: ask no wind forecast at all; every point has none
UNAVAILABLE: str | None = None   # why Open-Meteo gave no wind this run, when a point had no kept wind either


@dataclass
class Wind:
    time: datetime          # UTC
    speed_kn: float
    dir_from: float         # degrees true, direction the wind blows FROM
    gust_kn: float | None
    model: str


_cache: dict[tuple[float, float], dict[datetime, Wind]] = {}


def _key(lat: float, lon: float) -> tuple[float, float]:
    return round(lat, 3), round(lon, 3)


def fetch(points: list[tuple[float, float]], days: int | None = None) -> None:
    """Load hourly series for many points into the cache (one request per BATCH points, one at a time)."""
    todo = [p for p in points if _key(*p) not in _cache]
    if OFF:                                       # no wind asked for: an empty series for every point
        for p in todo:
            _cache[_key(*p)] = {}
        return
    for i in range(0, len(todo), BATCH):
        _fetch_chunk(todo[i:i + BATCH], days)


def _fetch_chunk(chunk: list[tuple[float, float]], days: int | None = None) -> None:
    """Hourly series for up to BATCH points, one request."""
    days = days or DAYS
    params = {
        "latitude": ",".join(f"{p[0]:.4f}" for p in chunk),
        "longitude": ",".join(f"{p[1]:.4f}" for p in chunk),
        "hourly": "wind_speed_10m,wind_direction_10m,wind_gusts_10m",
        "wind_speed_unit": "kn", "timezone": "GMT", "forecast_days": days,
        "models": ",".join(MODELS),
    }
    try:
        data = OPEN_METEO.forecast(API, params)
    except WindUnavailable as ex:
        _from_kept(chunk, ex)
        return
    if isinstance(data, dict):
        data = [data]
    got = []
    for p, d in zip(chunk, data):
        h = d["hourly"]
        series: dict[datetime, Wind] = {}
        # A model with no data at the point (beyond HRRR's and RRFS's domain: north of about
        # 50.05 N at Sarah Point) has no series at all; when only one model is left, Open-Meteo
        # names its series without the model suffix, and that one is GFS, the only global model.
        if not any(f"wind_speed_10m_{m}" in h for m in MODELS) and "wind_speed_10m" in h:
            for v in ("wind_speed_10m", "wind_direction_10m", "wind_gusts_10m"):
                if v in h:
                    h[f"{v}_{MODELS[-1]}"] = h[v]
        def at(name, i):
            v = h.get(name) or []
            return v[i] if i < len(v) else None
        for i_t, t in enumerate(h["time"]):
            ts = datetime.fromisoformat(t).replace(tzinfo=UTC)
            for m in MODELS:
                spd = at(f"wind_speed_10m_{m}", i_t)
                dr = at(f"wind_direction_10m_{m}", i_t)
                if spd is None or dr is None:
                    continue
                gust = at(f"wind_gusts_10m_{m}", i_t)
                series[ts] = Wind(ts, spd, dr, gust, MODEL_LABEL[m])
                break
        _cache[_key(*p)] = series
        got.append((p, series))
    _keep(got)


def _keep(got: list) -> None:
    """Keep the series of one request for KEEP_DAYS (the fallback when Open-Meteo gives none)."""
    try:
        KEPT.mkdir(parents=True, exist_ok=True)
        rec = {"fetched": time.time(), "points": [
            [p[0], p[1], {t.isoformat(): [w.speed_kn, w.dir_from, w.gust_kn, w.model] for t, w in s.items()}]
            for p, s in got]}
        path = KEPT / f"{int(rec['fetched'])}_{os.getpid()}_{threading.get_ident()}_{len(got)}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def _kept() -> list:
    """[(lat, lon, fetched epoch s, file, index)] of every point kept, the old files deleted (read once a run)."""
    global _kept_list
    with _kept_lock:
        if _kept_list is None:
            _kept_list = []
            now = time.time()
            for f in sorted(KEPT.glob("*.json")) if KEPT.exists() else []:
                try:
                    rec = json.loads(f.read_text(encoding="utf-8"))
                    if now - rec["fetched"] > KEEP_DAYS * 86400:
                        f.unlink()
                        continue
                except (OSError, ValueError, KeyError):
                    continue
                for i, (la, lo, _) in enumerate(rec["points"]):
                    _kept_list.append((la, lo, rec["fetched"], f, i))
        return _kept_list


def _from_kept(chunk: list[tuple[float, float]], why: WindUnavailable) -> None:
    """Each point's series from the kept point nearest to it within NEAR_M (the newest of equals), as
    out-of-date data (common.stale_used); a point with none kept gets no wind (wind_at None: route.py
    times it at the boat's average speed under sail, with a note), and UNAVAILABLE says why."""
    global UNAVAILABLE
    kept, files, oldest = _kept(), {}, None
    for p in chunk:
        near = [(round(distance_m(p[0], p[1], la, lo) / 500), -ft, f, i, ft) for la, lo, ft, f, i in _kept()
                if abs(la - p[0]) < 0.1 and distance_m(p[0], p[1], la, lo) <= NEAR_M] if kept else []
        if not near:
            _cache[_key(*p)] = {}
            if UNAVAILABLE is None:
                import sys
                print(f"{why} No wind kept from an earlier plan near {p[0]:.3f}, {p[1]:.3f}: timed without wind "
                      "there.", file=sys.stderr)
            UNAVAILABLE = str(why)
            continue
        _, _, f, i, ft = min(near, key=lambda x: x[:2])
        if f not in files:
            files[f] = json.loads(f.read_text(encoding="utf-8"))
        s = files[f]["points"][i][2]
        _cache[_key(*p)] = {datetime.fromisoformat(t): Wind(datetime.fromisoformat(t), v[0], v[1], v[2], v[3])
                            for t, v in s.items()}
        oldest = ft if oldest is None else min(oldest, ft)
        record_forecast_time(ft)
    if oldest is not None:
        stale_used("the wind forecasts (HRRR, RRFS, GFS)", oldest, "wind forecast service")


def wind_at(lat: float, lon: float, t: datetime | str) -> Wind | None:
    """Wind at a point and time, interpolated between the two surrounding hours (as vectors)."""
    t = parse_time(t)
    fetch([(lat, lon)])
    series = _cache[_key(lat, lon)]
    t0 = floor_hour(t)
    a, b = series.get(t0), series.get(t0 + hours(1))
    if a is None or b is None:
        return a or b
    f = (t - t0).total_seconds() / 3600
    ua, va = _uv(a.speed_kn, a.dir_from)
    ub, vb = _uv(b.speed_kn, b.dir_from)
    u, v = ua + (ub - ua) * f, va + (vb - va) * f
    gust = None if a.gust_kn is None or b.gust_kn is None else a.gust_kn + (b.gust_kn - a.gust_kn) * f
    return Wind(t, math.hypot(u, v), (math.degrees(math.atan2(-u, -v))) % 360, gust,
                a.model if a.model == b.model else f"{a.model}/{b.model}")


def _uv(speed: float, dir_from: float) -> tuple[float, float]:
    r = math.radians(dir_from)
    return -speed * math.sin(r), -speed * math.cos(r)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lat", type=float)
    ap.add_argument("lon", type=float)
    ap.add_argument("--start", help="ISO time; Pacific if no offset (default: now)")
    ap.add_argument("--hours", type=int, default=24)
    a = ap.parse_args()
    utf8_console()
    start = floor_hour(parse_time(a.start) if a.start else now_utc())
    print(f"{'time (local)':22} {'model':6} {'kn':>5} {'from':>5} {'gust':>5}")
    for i in range(a.hours + 1):
        w = wind_at(a.lat, a.lon, start + hours(i))
        if w is None:
            print(f"{local_str(start + hours(i)):22} no data")
            continue
        g = f"{w.gust_kn:5.1f}" if w.gust_kn is not None else "    -"
        print(f"{local_str(w.time):22} {w.model:6} {w.speed_kn:5.1f} {w.dir_from:5.0f} {g}")


if __name__ == "__main__":
    main()
