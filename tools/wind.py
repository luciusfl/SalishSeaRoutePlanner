"""Point wind forecasts, always from the most precise model that covers the hour.

Order: HRRR (3 km) -> RRFS (3 km) -> GFS (0.25 deg). Data via Open-Meteo, which republishes the
NOAA model output. A model has no value (null) for hours beyond its range, so the choice is made
hour by hour and the cutoffs follow whatever runs are currently available.

CLI:  python -m tools.wind LAT LON [--start "2026-12-16 08:00"] [--hours 24]
"""
from __future__ import annotations

import argparse
import math
import sys
import threading
import time
import urllib.error
from collections import deque
from dataclasses import dataclass
from datetime import datetime

from .common import utf8_console, floor_hour, forecast_json, http_json, hours, local_str, now_utc, parse_time, UTC

API = "https://api.open-meteo.com/v1/gfs"
MODELS = ["ncep_hrrr_conus", "ncep_rrfs_conus", "gfs_global"]  # most precise first
MODEL_LABEL = {"ncep_hrrr_conus": "HRRR", "ncep_rrfs_conus": "RRFS", "gfs_global": "GFS"}
BATCH = 40  # points per request
# Open-Meteo's free service allows 600 calls a minute, 5,000 an hour and 10,000 a day; each point of
# a request counts as a call, and a forecast longer than 2 weeks as more (16 days: 1.14). Requests go
# one at a time, and none starts while it would bring the last minute's calls above CALLS_PER_MIN.
CALLS_PER_MIN = 500
DAYS = 16                  # forecast days asked; route.py sets it from the departure (same for the whole run)
_spent: deque = deque()    # (time, calls) of the requests of the last minute
_spent_lock = threading.Lock()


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
    for i in range(0, len(todo), BATCH):
        _fetch_chunk(todo[i:i + BATCH], days)


def _budget(calls: float) -> None:
    """Wait until this request keeps the calls of the last minute within CALLS_PER_MIN."""
    while True:
        with _spent_lock:
            now = time.monotonic()
            while _spent and now - _spent[0][0] > 60:
                _spent.popleft()
            used = sum(c for _, c in _spent)
            if not _spent or used + calls <= CALLS_PER_MIN:
                _spent.append((now, calls))
                return
            wait = 60 - (now - _spent[0][0]) + 0.1
        time.sleep(wait)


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
    _budget(len(chunk) * max(1.0, days / 14))
    try:
        data = forecast_json(API, params)
    except urllib.error.HTTPError as ex:
        if ex.code != 429:
            raise
        # refused after its own retries: a minute's allowance clears in 60 s; still refused, the
        # hour's (5,000) or the day's (10,000) is used up
        print("Open-Meteo: too many requests; waiting 60 s once", file=sys.stderr)
        time.sleep(60)
        try:
            data = forecast_json(API, params, retries=1)
        except urllib.error.HTTPError as ex2:
            if ex2.code != 429:
                raise
            raise RuntimeError("Open-Meteo, the wind forecast service, refuses more requests from this "
                               "computer today (its free allowance: 5,000 calls an hour, 10,000 a day). "
                               "Plan again in an hour, or tomorrow.") from ex2
    if isinstance(data, dict):
        data = [data]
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
