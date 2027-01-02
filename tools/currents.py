"""Tidal currents at any point and time in the Salish Sea.

1. SSCOFS (NOAA ocean model, whole Salish Sea incl. Canadian side, ~72 h ahead): surface current at
   the model element nearest the point, interpolated between forecast hours. Fetched over OPeNDAP,
   only the elements needed, never whole files.
2. Beyond SSCOFS's range: nearest station prediction, NOAA (US) or CHS (Canada), whichever is closer.

CLI:  uv run -m tools.currents LAT LON [--start ISO] [--hours 6] [--compare]
      --compare also prints the nearest station prediction next to SSCOFS.
"""
from __future__ import annotations

import argparse
import functools
import math
import re
import sys
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from .common import (utf8_console, SERVER_DOWN, data_missing, CACHE_DIR, UTC, cached_json, floor_hour, forecast_bytes, hours, http_bytes, http_json,
                     distance_m, local_str, nearest, now_utc, parse_time, prediction_json, vec_dir)
from .units import knots_from_ms

THREDDS = "https://opendap.co-ops.nos.noaa.gov/thredds"
SSCOFS_PATH = "NOAA/SSCOFS/MODELS"
CYCLES = (3, 9, 15, 21)
MAX_FH = 72
EPOCH = datetime(2018, 1, 1, tzinfo=UTC)      # SSCOFS 'time' is seconds since this
MAX_ELEMENT_DIST_M = 6000                    # farther than this: point is outside the model mesh
                                             # (mesh is ~100 m near shore, several km in open water)
MAX_STATION_DIST_M = 10_000                  # don't borrow a station prediction from farther away

NOAA_MDAPI = "https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi"
NOAA_DATA = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
CHS_API = "https://api-iwls.dfo-mpo.gc.ca/api/v1/stations"
SALISH_BBOX = (46.9, 50.6, -125.6, -121.9)  # lat min, lat max, lon min, lon max


@dataclass
class Current:
    time: datetime      # UTC
    speed_kn: float
    set_deg: float      # direction the water flows TOWARD, degrees true
    source: str         # e.g. "SSCOFS 15z" or "NOAA PUG1606 (2.1 km)"


# ================================================================ OPeNDAP (.dods) reader

_DECL = re.compile(r"(Float32|Float64|Int32)\s+(\w+)((?:\[[^\]]+\])+);")
_DTYPE = {"Float32": ">f4", "Float64": ">f8", "Int32": ">i4"}


def _read_dods(raw: bytes) -> dict[str, np.ndarray]:
    """Parse a DAP2 .dods response with plain arrays (no Grids/Structures)."""
    head, sep, data = raw.partition(b"\nData:\n")
    if not sep:
        raise RuntimeError("Unexpected OPeNDAP response: " + raw[:300].decode(errors="replace"))
    out, pos = {}, 0
    for typ, name, dims in _DECL.findall(head.decode()):
        shape = [int(n) for n in re.findall(r"=\s*(\d+)", dims)]
        n = int(np.frombuffer(data, ">u4", 1, pos)[0])
        pos += 8                                            # count is written twice
        arr = np.frombuffer(data, _DTYPE[typ], n, pos)
        pos += n * arr.itemsize
        out[name] = arr.reshape(shape)
    return out


def _enc(constraint: str) -> str:
    return constraint.replace("[", "%5B").replace("]", "%5D")


# ================================================================ SSCOFS

_grid: tuple[np.ndarray, np.ndarray] | None = None
_grid_lock = threading.RLock()                 # the prefetch and the plan ask for the mesh at once: read once
_available: dict[str, set[str]] = {}
_uv: dict[str, dict[int, tuple[float, float]]] = {}    # per forecast file: element -> (u, v) m/s


def _file_url(cycle: datetime, fh: int) -> str:
    d = cycle.strftime("%Y%m%d")
    return (f"{THREDDS}/dodsC/{SSCOFS_PATH}/{cycle:%Y/%m/%d}/"
            f"sscofs.t{cycle:%H}z.{d}.fields.f{fh:03d}.nc")


def _day_files(day: datetime) -> set[str]:
    key = day.strftime("%Y%m%d")
    if key not in _available:
        try:
            xml = forecast_bytes(f"{THREDDS}/catalog/{SSCOFS_PATH}/{day:%Y/%m/%d}/catalog.xml")
            _available[key] = {e.get("name") for e in ET.fromstring(xml).iter() if e.get("name", "").endswith(".nc")}
        except Exception:
            _available[key] = set()
    return _available[key]


def _cycles_newest_first() -> list[datetime]:
    """Cycles that have at least their f000 file published, newest first (last 2 days)."""
    out = []
    today = now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(3):
        day = today - timedelta(days=back)
        files = _day_files(day)
        for c in sorted(CYCLES, reverse=True):
            if f"sscofs.t{c:02d}z.{day:%Y%m%d}.fields.f000.nc" in files:
                out.append(day.replace(hour=c))
    return sorted(out, reverse=True)


def _has(cycle: datetime, fh: int) -> bool:
    return f"sscofs.t{cycle:%H}z.{cycle:%Y%m%d}.fields.f{fh:03d}.nc" in _day_files(cycle)


def grid() -> tuple[np.ndarray, np.ndarray]:
    """Element-center lon/lat (lon in -180..180), cached in .cache/sscofs_grid.npz."""
    with _grid_lock:
        return _read_grid()


def _read_grid() -> tuple[np.ndarray, np.ndarray]:
    global _grid
    if _grid is None:
        path = CACHE_DIR / "sscofs_grid.npz"
        cyc = _cycles_newest_first()[0]
        # The cached grid is valid only while the model mesh is unchanged: compare element counts.
        try:
            dds = http_bytes(_file_url(cyc, 0) + ".dds?lonc").decode()
            m = re.search(r"lonc\[nele = (\d+)\]", dds)
            nele = int(m.group(1)) if m else -1
        except Exception:                      # the server not answering: the saved mesh, if any
            if not path.exists():
                raise
            nele = None
        if path.exists():
            z = np.load(path)
            if nele is None or len(z["lonc"]) == nele:
                _grid = (z["lonc"], z["latc"])
        if _grid is None:
            d = _read_dods(http_bytes(_file_url(cyc, 0) + ".dods?lonc,latc"))
            lonc = np.where(d["lonc"] > 180, d["lonc"] - 360, d["lonc"]).astype(np.float32)
            CACHE_DIR.mkdir(exist_ok=True)
            np.savez(path, lonc=lonc, latc=d["latc"])
            from .common import record_fetch
            record_fetch(path, refresh="fetched again when the SSCOFS mesh changes (element count)")
            _grid = (lonc, d["latc"])
    return _grid


INDEX_DLAT, INDEX_DLON = 0.01, 0.015      # buckets of the element index, about 1.1 x 1.1 km
_index: tuple[np.ndarray, dict[tuple[int, int], tuple[int, int]]] | None = None


def _element_index():
    """Element numbers sorted by bucket, and each bucket's (start, end) in that order: a lookup
    then measures only the elements in the buckets around the point, not all 433,000."""
    with _grid_lock:
        return _make_index()


def _make_index():
    global _index
    if _index is None:
        lonc, latc = grid()
        by = np.floor(latc / INDEX_DLAT).astype(np.int64)
        bx = np.floor(lonc / INDEX_DLON).astype(np.int64)
        key = by * 100_000 + bx
        order = np.argsort(key, kind="stable")
        k = key[order]
        starts = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
        ends = np.r_[starts[1:], len(k)]
        buckets = {(int(by[order[a]]), int(bx[order[a]])): (int(a), int(b)) for a, b in zip(starts, ends)}
        _index = (order, buckets)
    return _index


@functools.cache                              # every departure weighed asks for the same positions
def nearest_element(lat: float, lon: float) -> tuple[int, float] | None:
    """(element, distance m) of the element center nearest the point, None beyond MAX_ELEMENT_DIST_M.
    Searches rings of buckets outward; an element outside ring k is at least k bucket sizes away,
    so the search stops once the best distance found is within that."""
    lonc, latc = grid()
    order, buckets = _element_index()
    k = math.cos(math.radians(lat))
    cy, cx = math.floor(lat / INDEX_DLAT), math.floor(lon / INDEX_DLON)
    ring_m = min(INDEX_DLAT, INDEX_DLON * k) * 111_195
    best_i, best_d2 = -1, math.inf
    ring = 0
    while True:
        idx = []
        for dy in range(-ring, ring + 1):
            for dx in range(-ring, ring + 1):
                if max(abs(dy), abs(dx)) == ring and (cy + dy, cx + dx) in buckets:
                    a, b = buckets[(cy + dy, cx + dx)]
                    idx.append(order[a:b])
        if idx:
            e = np.concatenate(idx)
            d2 = ((lonc[e] - lon) * k) ** 2 + (latc[e] - lat) ** 2
            j = int(np.argmin(d2))
            if float(d2[j]) < best_d2:
                best_i, best_d2 = int(e[j]), float(d2[j])
        reach = ring * ring_m                 # everything farther out is at least this far away
        if best_i >= 0 and math.sqrt(best_d2) * 111_195 <= reach:
            break
        if reach > MAX_ELEMENT_DIST_M:
            break
        ring += 1
    if best_i < 0:
        return None
    dist = math.sqrt(best_d2) * 111_195
    return (best_i, dist) if dist <= MAX_ELEMENT_DIST_M else None


SSCOFS_CACHE = CACHE_DIR / "sscofs"   # u, v already fetched, per forecast file: local only (in .gitignore)
SSCOFS_KEEP_DAYS = 4                   # a run is no longer used after 3 days (72 h forecast)
_disk_loaded: set[str] = set()
_disk_pruned = False


def _disk_file(url: str):
    return SSCOFS_CACHE / (url.rsplit("/", 1)[-1].removesuffix(".nc") + ".npz")


def _disk_load(url: str) -> None:
    """Read the values of this forecast file fetched in earlier runs. A published SSCOFS file
    never changes, so they stay valid; files of runs older than SSCOFS_KEEP_DAYS are deleted."""
    global _disk_pruned
    if not _disk_pruned:
        _disk_pruned = True
        if SSCOFS_CACHE.exists():
            for f in SSCOFS_CACHE.glob("*.npz"):
                try:
                    if time.time() - f.stat().st_mtime > SSCOFS_KEEP_DAYS * 86400:
                        f.unlink()
                except OSError:
                    pass
    if url in _disk_loaded:
        return
    _disk_loaded.add(url)
    f = _disk_file(url)
    vals = _uv.setdefault(url, {})
    if f.exists():
        try:
            z = np.load(f)
            for e, u, v in zip(z["elem"].tolist(), z["u"].tolist(), z["v"].tolist()):
                vals.setdefault(e, (u, v))
        except (OSError, ValueError, KeyError):
            pass


def _disk_save(url: str) -> None:
    items = sorted(_uv.get(url, {}).items())
    if not items:
        return
    from .common import save_npz
    save_npz(_disk_file(url), compressed=False, elem=np.array([e for e, _ in items], dtype=np.int32),
             u=np.array([uv[0] for _, uv in items], dtype=np.float32),
             v=np.array([uv[1] for _, uv in items], dtype=np.float32))


_file_locks: dict[str, "threading.Lock"] = {}


def _fetch_uv(url: str, elems: set[int]) -> None:
    """Surface u, v for the given elements of one file. Contiguous index ranges, one request each.
    Values fetched before (this run or an earlier one, see _disk_load) are not fetched again.
    One thread at a time per file (its values and its .npz)."""
    with _file_locks.setdefault(url, threading.Lock()):
        _fetch_uv_locked(url, elems)


def _fetch_uv_locked(url: str, elems: set[int]) -> None:
    _disk_load(url)
    vals = _uv[url]
    need = sorted(e for e in elems if e not in vals)
    if not need:
        return
    if url in _raw:                             # brought in by prefetch(): only what is used is kept on disk
        a, u, v = _raw[url]
        for e in need:
            if a <= e < a + len(u):
                vals[e] = (float(u[e - a]), float(v[e - a]))
        need = [e for e in need if e not in vals]
        if not need:
            _disk_save(url)
            return
    groups, start, prev = [], need[0], need[0]
    for e in need[1:]:
        if e - prev > 20_000:              # big gap: start a new request rather than fetch the gap
            groups.append((start, prev))
            start = e
        prev = e
    groups.append((start, prev))
    for a, b in groups:
        c = f"u[0:1:0][0:1:0][{a}:1:{b}],v[0:1:0][0:1:0][{a}:1:{b}]"
        d = _read_dods(http_bytes(url + ".dods?" + _enc(c)))
        u, v = d["u"].ravel(), d["v"].ravel()
        for e in need:
            if a <= e <= b:
                vals[e] = (float(u[e - a]), float(v[e - a]))
    _disk_save(url)


SSCOFS_FAILED: set[str] = set()   # forecast files that could not be read in this run


def _files_at(t: datetime, cycles: list[datetime]) -> tuple[datetime, list[tuple[str, float]]] | None:
    """(run, [(forecast file, weight)]) for a time: the newest run with the hours on both sides of it."""
    for cyc in cycles:
        x = (t - cyc).total_seconds() / 3600
        f0 = math.floor(x)
        if f0 < 0 or f0 > MAX_FH:
            continue
        frac = x - f0
        parts = [(f0, 1 - frac)] + ([(f0 + 1, frac)] if frac > 1e-6 else [])
        if all(fh <= MAX_FH and _has(cyc, fh) for fh, _ in parts):
            return cyc, [(_file_url(cyc, fh), w) for fh, w in parts]
    return None


PREFETCH_MARGIN = (0.10, 0.15)     # degrees of latitude and longitude around the points given: about 6 nm
_raw: dict[str, tuple[int, np.ndarray, np.ndarray]] = {}   # per forecast file: (first element, u, v), this run only


def prefetch(points: list[tuple[float, float]], t0: datetime, t1: datetime) -> None:
    """Start fetching, in the background, the SSCOFS currents of the box around the points (start, via
    points and end of a route not yet found) for every hour from t0 to t1, so they are there when the
    passage is timed. Kept in memory; _fetch_uv takes its values from there and fetches what is
    missing. Each file is held by its lock, so a lookup waits for one on its way instead of asking for
    it again. The first failure ends it: the lookups then ask by themselves. Daemon threads."""
    t0 = max(floor_hour(parse_time(t0)), floor_hour(now_utc()))
    threading.Thread(target=_prefetch, args=(list(points), t0, parse_time(t1)), daemon=True).start()


def _prefetch(points, t0: datetime, t1: datetime) -> None:
    stop = threading.Event()
    try:
        cycles = _cycles_newest_first()
        urls: list[str] = []
        t = t0
        while cycles and t <= t1:
            f = _files_at(t + timedelta(minutes=30), cycles)
            urls += [u for u, _ in (f[1] if f else []) if u not in urls]
            t += timedelta(hours=1)
        if not urls:
            return
        lonc, latc = grid()
        la, lo = [p[0] for p in points], [p[1] for p in points]
        dy, dx = PREFETCH_MARGIN
        box = np.flatnonzero((latc >= min(la) - dy) & (latc <= max(la) + dy)
                             & (lonc >= min(lo) - dx) & (lonc <= max(lo) + dx))
        if not len(box):
            return
        a, b = int(box[0]), int(box[-1])
        inside = set(box.tolist())
        _element_index()
    except Exception:                            # the plan's own lookups say what is wrong
        return
    lock = threading.Lock()

    def work():
        while not stop.is_set():
            with lock:
                if not urls:
                    return
                url = urls.pop(0)
            try:
                with _file_locks.setdefault(url, threading.Lock()):
                    _disk_load(url)
                    if any(e in inside for e in _uv[url]):   # this water was planned before: kept on disk
                        continue
                    c = f"u[0:1:0][0:1:0][{a}:1:{b}],v[0:1:0][0:1:0][{a}:1:{b}]"
                    d = _read_dods(http_bytes(url + ".dods?" + _enc(c), retries=1))
                    _raw[url] = (a, d["u"].ravel(), d["v"].ravel())
            except Exception:
                stop.set()
    for _ in range(4):
        threading.Thread(target=work, daemon=True).start()


def sscofs_currents(queries: list[tuple[float, float, datetime]]) -> list[Current | None]:
    """SSCOFS surface current for many (lat, lon, time) at once. None where SSCOFS has no data."""
    try:
        cycles = _cycles_newest_first()
        if not cycles:
            raise RuntimeError("its list of forecast runs did not answer")
        grid()
    except Exception as ex:                    # no SSCOFS at all: every point takes the stations
        if "mesh" not in SSCOFS_FAILED:        # once per run
            print(f"SSCOFS not reached ({str(ex)[:100]}): the current station predictions are used", file=sys.stderr)
        SSCOFS_FAILED.add("mesh")
        return [None] * len(queries)
    plan = []                                   # per query: (elem, [(url, weight)], cycle) or None
    wanted: dict[str, set[int]] = {}
    for lat, lon, t in queries:
        t = parse_time(t)
        ne = nearest_element(lat, lon)
        chosen = None
        if ne:
            f = _files_at(t, cycles)
            if f:
                chosen = (ne[0], f[1], f[0])
        plan.append(chosen)
        if chosen:
            for url, _ in chosen[1]:
                wanted.setdefault(url, set()).add(chosen[0])
    # one forecast file per thread (the values of each file are kept apart, so threads don't share a
    # dict); at most Sscofs.at_once requests to the server run at once anyway (tools/services.py)
    from concurrent.futures import ThreadPoolExecutor
    def fetch(kv):
        try:
            _fetch_uv(*kv)
            return None
        except Exception as ex:                # the server down (504 …): those points take the stations
            return kv[0], str(ex)[:100]
    with ThreadPoolExecutor(max_workers=4) as ex:
        failed = dict(f for f in ex.map(fetch, wanted.items()) if f)
    for url, why in failed.items():
        SSCOFS_FAILED.add(url)
        print(f"SSCOFS file not read ({why}): the current station predictions are used there", file=sys.stderr)
    out = []
    for (lat, lon, t), p in zip(queries, plan):
        if p is None or any(url in failed for url, _ in p[1]):
            out.append(None)
            continue
        elem, parts, cyc = p
        if any(_uv[url][elem] == (0.0, 0.0) for url, _ in parts):   # fallen dry in the model (wet_cells 0): it
            out.append(None)                                        # gives exactly 0, 0 there, which is no current
            continue                                                # known, not slack; the station is asked
        u = sum(_uv[url][elem][0] * w for url, w in parts)
        v = sum(_uv[url][elem][1] * w for url, w in parts)
        out.append(Current(parse_time(t), knots_from_ms(math.hypot(u, v)),
                           vec_dir(u, v), f"SSCOFS run {cyc:%m-%d %H}z"))
    return out


# ================================================================ station predictions

def _in_bbox(lat, lon) -> bool:
    return SALISH_BBOX[0] <= lat <= SALISH_BBOX[1] and SALISH_BBOX[2] <= lon <= SALISH_BBOX[3]


_stations: list[dict] | None = None


def current_stations() -> list[dict]:
    """NOAA and CHS current-prediction stations in the Salish Sea: {id, name, lat, lng, agency}.
    Built once per run (read-only)."""
    global _stations
    if _stations is None:
        _stations = _current_stations()
    return _stations


def _current_stations() -> list[dict]:
    noaa = cached_json("noaa_current_stations.json", f"{NOAA_MDAPI}/stations.json", {"type": "currentpredictions"})
    seen, out = set(), []
    for s in noaa["stations"]:
        if _in_bbox(s["lat"], s["lng"]) and s["id"] not in seen:
            seen.add(s["id"])
            out.append({"id": s["id"], "name": s["name"], "lat": s["lat"], "lng": s["lng"], "agency": "NOAA",
                        "table": s.get("type") == "S"})        # publishes only slack and strongest current
    for s in chs_stations():
        codes = {t["code"] for t in s.get("timeSeries", [])}
        if "wcsp1" in codes and _in_bbox(s["latitude"], s["longitude"]):
            out.append({"id": s["id"], "name": s["officialName"].strip(), "lat": s["latitude"],
                        "lng": s["longitude"], "agency": "CHS"})
    return out


def chs_stations() -> list[dict]:
    return cached_json("chs_stations.json", CHS_API, {"chs-region-code": "PAC"})


_station_cache: dict[tuple[str, int], list[tuple[datetime, float, float, float]]] = {}
MAX_GAP = timedelta(hours=1)                     # predictions further apart than this (every 30 or 15 min) have a gap: no current in it
BLOCK_DAYS = 3                                   # station predictions fetched in 3-day blocks: one request per passage
_BLOCK_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


def _block(t: datetime) -> int:
    return (t - _BLOCK_EPOCH).days // BLOCK_DAYS


TABLE_MARGIN = timedelta(hours=12)               # asked either side of a block where only slack and maximum are published
TABLE_STEP = timedelta(minutes=10)


def between_slack_and_max(t0: datetime, v0: float, t1: datetime, v1: float, t: datetime) -> float:
    """The signed speed at t between two entries of a slack and maximum table: a quarter of a sine from
    slack to maximum, as NOAA's Tidal Current Tables give it (table 3 A, "Speed of current at any time");
    between two maxima without a slack a half cosine from one to the other."""
    f = (t - t0) / (t1 - t0)
    if v0 == 0:
        return v1 * math.sin(math.pi / 2 * f)
    if v1 == 0:
        return v0 * math.cos(math.pi / 2 * f)
    return v0 + (v1 - v0) * (1 - math.cos(math.pi * f)) / 2


def _from_table(rows: list[tuple[datetime, float, float, float]]) -> list[tuple[datetime, float, float, float]]:
    """A series every TABLE_STEP out of a slack and maximum table."""
    out = []
    for (t0, v0, fl, eb), (t1, v1, _, _) in zip(rows, rows[1:]):
        t = datetime.fromtimestamp(math.ceil(t0.timestamp() / TABLE_STEP.total_seconds()) * TABLE_STEP.total_seconds(), UTC)
        while t < t1:
            out.append((t, between_slack_and_max(t0, v0, t1, v1, t), fl, eb))
            t += TABLE_STEP
    return out


def _noaa_series(sid: str, block: int, table: bool = False) -> list[tuple[datetime, float, float, float]]:
    """(time, signed speed kn: flood +, ebb -, flood dir, ebb dir) every 30 min for one 3-day UTC block (+ 1 h).
    table: a station that publishes only slack and maximum, whatever interval is asked (NOAA's type S):
    every 10 min out of its table, asked TABLE_MARGIN wider, as its entries are hours apart."""
    key = (sid, block)
    if key not in _station_cache:
        first = _BLOCK_EPOCH + timedelta(days=block * BLOCK_DAYS)
        last = first + timedelta(hours=24 * BLOCK_DAYS + 1)
        start, end = (first - TABLE_MARGIN, last + TABLE_MARGIN) if table else (first, last)
        try:
            d = prediction_json(NOAA_DATA, {"station": sid, "product": "currents_predictions", "time_zone": "gmt",
                                      "units": "english", "format": "json", "interval": "30",
                                      "begin_date": start.strftime("%Y%m%d %H:%M"), "range": str(round((end - start) / timedelta(hours=1)))})
        except SERVER_DOWN:                    # the server down: no prediction there (SSCOFS kept, or no current)
            data_missing("the tidal current predictions of the NOAA stations", NOAA_DATA)
            d = {}
        rows = []
        cp = (d.get("current_predictions") or {}).get("cp", [])
        # some stations publish no table, only a remark (e.g. PUG1504 "Currents are weak and variable")
        for r in cp if isinstance(cp, list) else []:
            if not isinstance(r, dict):
                continue
            v = 0.0 if r.get("Type") == "slack" else float(r["Velocity_Major"])      # a table's slack is given as up to ±0.03 kn
            t = datetime.strptime(r["Time"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            rows.append((t, v, float(r["meanFloodDir"]), float(r["meanEbbDir"])))
        if table:
            rows = [r for r in _from_table(rows) if first <= r[0] <= last]
        _station_cache[key] = rows
    return _station_cache[key]


def _chs_series(sid: str, block: int) -> list[tuple[datetime, float, float]]:
    """(time, speed kn, set deg) every 15 min for one 3-day UTC block (+ 1 h)."""
    key = (sid, block)
    if key not in _station_cache:
        start = _BLOCK_EPOCH + timedelta(days=block * BLOCK_DAYS)
        rng = {"from": start.strftime("%Y-%m-%dT00:00:00Z"),
               "to": (start + timedelta(hours=24 * BLOCK_DAYS + 1)).strftime("%Y-%m-%dT%H:00:00Z")}
        try:
            spd = prediction_json(f"{CHS_API}/{sid}/data", {"time-series-code": "wcsp1", **rng})
            drc = {r["eventDate"]: r["value"] for r in prediction_json(f"{CHS_API}/{sid}/data", {"time-series-code": "wcdp1", **rng})}
        except SERVER_DOWN:
            data_missing("the tidal current predictions of the CHS stations", CHS_API)
            spd, drc = [], {}
        rows = []
        for r in spd:
            if r["eventDate"] in drc:
                t = datetime.fromisoformat(r["eventDate"].replace("Z", "+00:00"))
                rows.append((t, float(r["value"]), float(drc[r["eventDate"]])))
        _station_cache[key] = rows
    return _station_cache[key]


def station_series(st: dict, t0: datetime, t1: datetime) -> list[tuple[datetime, float, float]]:
    """A station's prediction from t0 to t1 as (time, signed speed kn, set deg). NOAA: flood positive.
    CHS (no flood/ebb in the feed): positive along the set of the strongest current in the span."""
    rows, seen = [], set()
    for b in range(_block(t0), _block(t1) + 1):
        if st["agency"] == "NOAA":
            for t, v, fl, eb in _noaa_series(st["id"], b, st.get("table", False)):
                if t0 <= t <= t1 and t not in seen:
                    seen.add(t)
                    rows.append((t, v, fl if v >= 0 else eb))
        else:
            for t, v, d in _chs_series(st["id"], b):
                if t0 <= t <= t1 and t not in seen:
                    seen.add(t)
                    rows.append((t, v, d))
    rows.sort()
    if st["agency"] != "NOAA" and rows:
        axis = max(rows, key=lambda r: r[1])[2]
        rows = [(t, v if math.cos(math.radians(d - axis)) >= 0 else -v, d) for t, v, d in rows]
    return rows


_open: list[dict] | None = None


def open_water_stations() -> list[dict]:
    """The current stations outside the narrow passes: every station but those of the narrow tidal
    gates (gates.narrow_stations). A pass station's jet (Porlier Pass, Dodd Narrows: 8-9 kn) is not the
    current of the channel beside it, so it is used only inside its pass (pass_station)."""
    global _open
    if _open is None:
        from . import gates
        narrow = {st["id"] for _, st, _ in gates.narrow_stations()}
        _open = [s for s in current_stations() if s["id"] not in narrow]
    return _open


@functools.cache                              # as nearest_element: once a run for each position
def pass_station(lat: float, lon: float) -> tuple[dict, float] | None:
    """(station, distance by water m) of the narrow tidal gate whose radius holds the point, by water
    (gates.narrow_stations), or None."""
    from . import gates, water
    for _, st, r in gates.narrow_stations():
        if distance_m(lat, lon, st["lat"], st["lng"]) <= r:
            d = water.distance(st["lat"], st["lng"], lat, lon, r * 1.5)
            if d is not None and d <= r:
                return st, d
    return None


def station_current(lat: float, lon: float, t: datetime | str) -> Current | None:
    """Prediction of the station for the point: inside a narrow pass (pass_station), the pass's own;
    elsewhere the open-water station nearest by water (open_water_stations), within
    MAX_STATION_DIST_M by water: a station across land is not used (tools/water.py). CHS speeds are
    knots (the IWLS says so, and they match the CHS tables)."""
    from . import water
    found = pass_station(lat, lon)
    if found is not None:
        return station_value(found[0], t, found[1])
    found = water.nearest(open_water_stations(), lat, lon, MAX_STATION_DIST_M, kind="current")
    if found is None:
        return None
    dist, st, _ = found
    return station_value(st, t, dist)


def station_value(st: dict, t: datetime | str, dist: float | None = None) -> Current | None:
    """The prediction of one station at time t; dist (m by water) goes into the label."""
    t = parse_time(t)
    label = f"{st['agency']} {st['name']}" + (f" ({dist / 1000:.1f} km by water)" if dist is not None else "")
    if st["agency"] == "NOAA":
        rows = _noaa_series(st["id"], _block(t), st.get("table", False))
        for (t0, v0, fl, eb), (t1, v1, _, _) in zip(rows, rows[1:]):
            if t0 <= t <= t1 and t1 - t0 <= MAX_GAP:
                v = v0 + (v1 - v0) * (t - t0) / (t1 - t0)
                return Current(t, abs(v), fl if v >= 0 else eb, label)
    else:
        rows = _chs_series(st["id"], _block(t))
        if rows:
            r = min(rows, key=lambda r: abs(r[0] - t))
            if abs(r[0] - t) <= MAX_GAP / 2:
                return Current(t, r[1], r[2], label)
    return None


def flood_dir(st: dict, t: datetime | str) -> float | None:
    """The direction a NOAA station's flood sets toward around time t (None for a CHS station, which
    names no flood or ebb), to call another source's current at the station flood or ebb."""
    if st["agency"] != "NOAA":
        return None
    rows = _noaa_series(st["id"], _block(parse_time(t)), st.get("table", False))
    return rows[0][2] if rows else None


# ================================================================ combined

def currents_at(queries: list[tuple[float, float, datetime | str]]) -> list[Current | None]:
    """Best available current per (lat, lon, time): SSCOFS, else nearest station prediction."""
    q = [(la, lo, parse_time(t)) for la, lo, t in queries]
    res = sscofs_currents(q)
    return [r if r is not None else station_current(la, lo, t) for r, (la, lo, t) in zip(res, q)]


def station_currents(queries: list[tuple[float, float, datetime | str]]) -> list[Current | None]:
    """Station predictions only (tide only, no SSCOFS), per (lat, lon, time)."""
    return [station_current(la, lo, parse_time(t)) for la, lo, t in queries]


def current_at(lat: float, lon: float, t: datetime | str) -> Current | None:
    return currents_at([(lat, lon, t)])[0]


def along_course(c: Current, course_deg: float) -> float:
    """Current component along a course, kn (positive = helping)."""
    return c.speed_kn * math.cos(math.radians(c.set_deg - course_deg))


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("lat", type=float)
    ap.add_argument("lon", type=float)
    ap.add_argument("--start", help="ISO time; Pacific if no offset (default: now)")
    ap.add_argument("--hours", type=int, default=6)
    ap.add_argument("--step", type=float, default=1.0, help="hours between rows")
    ap.add_argument("--compare", action="store_true", help="also show nearest station prediction")
    a = ap.parse_args()
    start = floor_hour(parse_time(a.start) if a.start else now_utc())
    times = [start + hours(i * a.step) for i in range(int(a.hours / a.step) + 1)]
    res = currents_at([(a.lat, a.lon, t) for t in times])
    for t, c in zip(times, res):
        line = f"{local_str(t):22} " + (f"{c.speed_kn:4.1f} kn toward {c.set_deg:3.0f}  {c.source}" if c else "no data")
        if a.compare:
            s = station_current(a.lat, a.lon, t)
            line += f"   | station: {s.speed_kn:4.1f} kn toward {s.set_deg:3.0f}  {s.source}" if s else "   | station: no data"
        print(line)


if __name__ == "__main__":
    main()
