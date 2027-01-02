"""Point wind forecasts, always from the most precise model that covers the hour.

Order: HRRR (3 km) -> RRFS (3 km) -> GFS (0.25 deg). Data via Open-Meteo, which republishes the
NOAA model output. A model has no value (null) for hours beyond its range, so the choice is made
hour by hour and the cutoffs follow whatever runs are currently available.

CLI:  uv run -m tools.wind LAT LON [--start "2026-12-16 08:00"] [--hours 24]
"""
from __future__ import annotations

import argparse
import contextlib
import json
import math
import sqlite3
import threading
import time
import zlib
from dataclasses import dataclass
from datetime import datetime

from . import common
from .common import (FORECAST_CACHE, utf8_console, distance_m, floor_hour, hours, local_str, now_utc,
                     parse_time, record_forecast_time, stale_used, UTC, M_PER_DEG_LAT, vec_dir)
from .units import metres_from_nm
from .services import OPEN_METEO, WindUnavailable

API = "https://api.open-meteo.com/v1/gfs"
MODELS = ["ncep_hrrr_conus", "ncep_rrfs_conus", "gfs_global"]  # most precise first
MODEL_LABEL = {"ncep_hrrr_conus": "HRRR", "ncep_rrfs_conus": "RRFS", "gfs_global": "GFS"}
BATCH = 40  # points per request
# Open-Meteo's allowance (datasources.md) is kept by common.http_bytes, counted in calls across runs
# (services.OpenMeteo, which also handles a refusal); requests go one at a time.
DAYS = 16                  # forecast days asked; for_departure sets it (same for the whole run)
# To spare the allowance (the user, 2026-12-27): every caller asks for points of one grid, as wide as the finest
# models' (grid), and a point fetched by an earlier plan is taken from the store below while it is recent (REUSE_H).
GRID_LAT, GRID_LON = 0.027, 0.04     # deg: 3 km either way at 48° N
REUSE_H = 1.0                        # for_departure sets it: how old a kept series may be to be used as the forecast
REUSE_SOON_H, REUSE_LATER_H = 1.0, 3.0     # departing within SOON_H, and later: the runs that reach further come every 6 h
SOON_H = 18.0
# Every point's series is kept KEEP_DAYS in a database in .cache/forecast/wind/ (local only), the newest of
# each position, for later plans and for a server that is down; every save deletes the wind past its days, the background download shrinks the file weekly:
# when Open-Meteo gives none (down, refusing, the allowance used up), each point takes the series kept
# for the nearest point within NEAR_M, the newest such, and the plan warns that it is out of date.
KEPT = FORECAST_CACHE / "wind"
STORE = "kept.sqlite"
KEEP_DAYS = 3
NEAR_M = metres_from_nm(5)          # 5 nm
_kept_lock = threading.Lock()
_store_ready = None              # the folder whose store this run has made ready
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


def grid(lat: float, lon: float) -> tuple[float, float]:
    """The point of the shared grid nearest to a position: route, map arrows and anchorages ask for these only."""
    return _key(round(lat / GRID_LAT) * GRID_LAT, round(lon / GRID_LON) * GRID_LON)


def for_departure(depart: datetime) -> None:
    """Set what a plan asks: forecast days to the departure and 6 days on (a long passage, the departure
    window, a night at anchor; up to 14 days count as one call per point, 16 as 1.14), and how old wind
    fetched by an earlier plan may be."""
    global DAYS, REUSE_H
    ahead_h = (depart - now_utc()).total_seconds() / 3600
    DAYS = min(16, max(0, math.ceil(ahead_h / 24)) + 6)
    REUSE_H = REUSE_SOON_H if ahead_h <= SOON_H else REUSE_LATER_H


def fetch(points: list[tuple[float, float]], days: int | None = None) -> None:
    """Load hourly series for many points into the cache: from the store what an earlier plan fetched in
    the last REUSE_H, the rest from Open-Meteo (one request per BATCH points, one at a time)."""
    todo = list({_key(*p): p for p in points if _key(*p) not in _cache}.values())     # each point once
    if not todo:                                  # wind_at asks here for every step: the store is not opened then
        return
    if OFF:                                       # no wind asked for: an empty series for every point
        for p in todo:
            _cache[_key(*p)] = {}
        return
    todo = _reuse(todo, days or DAYS)
    for i in range(0, len(todo), BATCH):
        _fetch_chunk(todo[i:i + BATCH], days)


def _wind_series(s: dict) -> dict[datetime, Wind]:
    """A series as the store keeps it, as Wind by hour."""
    return {(d := datetime.fromisoformat(t)): Wind(d, v[0], v[1], v[2], v[3]) for t, v in s.items()}


def _reuse(todo: list[tuple[float, float]], days: int) -> list[tuple[float, float]]:
    """Take from the store the points fetched in the last REUSE_H (with --fresh, since this run began) whose
    series reaches far enough: a day short of what would be asked at most. Returns the points still to fetch."""
    since = common._RUN_STARTED if common.FORECAST_FRESH else time.time() - REUSE_H * 3600
    until = now_utc() + hours(24 * (days - 2))
    left = []
    try:
        with _store() as con:
            for p in todo:
                row = con.execute("select fetched, series from wind where lat = ? and lon = ? and fetched >= ?",
                                  (round(p[0], 4), round(p[1], 4), since)).fetchone()
                s = _wind_series(json.loads(zlib.decompress(row[1]))) if row else {}
                if s and max(s) >= until:
                    _cache[_key(*p)] = s
                    record_forecast_time(row[0])
                else:
                    left.append(p)
    except (OSError, sqlite3.Error, zlib.error, ValueError):
        return [p for p in todo if _key(*p) not in _cache]
    return left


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
    record_forecast_time(time.time())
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


@contextlib.contextmanager
def _store():
    """The database of the kept wind (KEPT/STORE), made ready once a run; committed whole at the end, or not at all."""
    global _store_ready
    KEPT.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(KEPT / STORE, timeout=30)
    try:
        with _kept_lock:
            if _store_ready != KEPT:
                con.execute("create table if not exists wind (lat real, lon real, fetched real, series blob, "
                            "primary key (lat, lon)) without rowid")
                con.execute("create index if not exists wind_fetched on wind (fetched)")
                con.commit()
                _move_files(con)
                _store_ready = KEPT
        with con:
            yield con
    finally:
        con.close()


def _put(con, fetched: float, points) -> None:
    """Points (lat, lon, series as text-keyed lists) into the store: the newest of a position replaces the older."""
    con.executemany("insert into wind values (?, ?, ?, ?) on conflict (lat, lon) do update set fetched = excluded.fetched, "
                    "series = excluded.series where excluded.fetched >= fetched",
                    [(round(la, 4), round(lo, 4), fetched, zlib.compress(json.dumps(s).encode(), 6)) for la, lo, s in points])


def _purge(con) -> None:
    con.execute("delete from wind where fetched < ?", (time.time() - KEEP_DAYS * 86400,))


def _move_files(con) -> None:
    """The wind kept one file per request (before 2026-12-26) into the store, a batch committed before its files go."""
    files = sorted(KEPT.glob("*.json"))
    for i in range(0, len(files), 200):
        for f in files[i:i + 200]:
            try:
                rec = json.loads(f.read_text(encoding="utf-8"))
                if time.time() - rec["fetched"] <= KEEP_DAYS * 86400:
                    _put(con, rec["fetched"], rec["points"])
            except (OSError, ValueError, KeyError, TypeError):
                pass                                 # a broken file is dropped
        con.commit()
        for f in files[i:i + 200]:
            with contextlib.suppress(OSError):
                f.unlink()


def _keep(got: list) -> None:
    """Keep the series of one request (the fallback when Open-Meteo gives none), and delete those past KEEP_DAYS."""
    try:
        with _store() as con:
            _purge(con)
            _put(con, time.time(), [(p[0], p[1], {t.isoformat(): [w.speed_kn, w.dir_from, w.gust_kn, w.model]
                                                  for t, w in s.items()}) for p, s in got])
    except (OSError, sqlite3.Error):
        pass


def shrink_store() -> None:
    """Give the room of deleted wind back to the disk (weekly, by the background download: the file only grows else)."""
    if (KEPT / STORE).exists():
        with _store() as con:
            _purge(con)
        con = sqlite3.connect(KEPT / STORE, timeout=30)
        try:
            con.execute("vacuum")
        finally:
            con.close()


def _nearest_kept(con, lat: float, lon: float):
    """(fetched, series) kept for the position nearest within NEAR_M, of those as near (by 500 m) the newest; or None.
    Wind past KEEP_DAYS is not taken, also when it is still in the store."""
    dlat = NEAR_M / M_PER_DEG_LAT * 1.01
    dlon = dlat / math.cos(math.radians(min(abs(lat) + dlat, 89.0)))
    near = []
    for la, lo, ft in con.execute("select lat, lon, fetched from wind where lat between ? and ? and lon between ? and ? "
                                  "and fetched >= ?", (lat - dlat, lat + dlat, lon - dlon, lon + dlon,
                                                       time.time() - KEEP_DAYS * 86400)):
        d = distance_m(lat, lon, la, lo)
        if d <= NEAR_M:
            near.append((round(d / 500), -ft, d, la, lo))
    if not near:
        return None
    _, ft, _, la, lo = min(near)
    blob = con.execute("select series from wind where lat = ? and lon = ?", (la, lo)).fetchone()[0]
    return -ft, json.loads(zlib.decompress(blob))


def _from_kept(chunk: list[tuple[float, float]], why: WindUnavailable) -> None:
    """Each point's series from the kept point nearest to it (_nearest_kept), as out-of-date data
    (common.stale_used); a point with none kept gets no wind (wind_at None: route.py times it at the
    boat's average speed under sail, with a note), and UNAVAILABLE says why."""
    global UNAVAILABLE
    oldest = None
    try:
        with _store() as con:
            con.execute("begin")                     # one state of the store for the whole chunk
            found = [_nearest_kept(con, *p) for p in chunk]
    except (OSError, sqlite3.Error, zlib.error, ValueError):
        found = [None] * len(chunk)
    for p, hit in zip(chunk, found):
        if hit is None:
            _cache[_key(*p)] = {}
            if UNAVAILABLE is None:
                import sys
                print(f"{why} No wind kept from an earlier plan near {p[0]:.3f}, {p[1]:.3f}: timed without wind "
                      "there.", file=sys.stderr)
            UNAVAILABLE = str(why)
            continue
        ft, s = hit
        _cache[_key(*p)] = _wind_series(s)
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
    if a is None or b is None or t == t0:      # on the hour that hour's alone, model and gust too
        return a or b
    f = (t - t0).total_seconds() / 3600
    ua, va = _uv(a.speed_kn, a.dir_from)
    ub, vb = _uv(b.speed_kn, b.dir_from)
    u, v = ua + (ub - ua) * f, va + (vb - va) * f
    gust = None if a.gust_kn is None or b.gust_kn is None else a.gust_kn + (b.gust_kn - a.gust_kn) * f
    return Wind(t, math.hypot(u, v), vec_dir(-u, -v), gust,
                a.model if a.model == b.model else f"{a.model}/{b.model}")


def _uv(speed: float, dir_from: float) -> tuple[float, float]:
    r = math.radians(dir_from)
    return -speed * math.sin(r), -speed * math.cos(r)


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lat", type=float)
    ap.add_argument("lon", type=float)
    ap.add_argument("--start", help="ISO time; Pacific if no offset (default: now)")
    ap.add_argument("--hours", type=int, default=24)
    a = ap.parse_args()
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
