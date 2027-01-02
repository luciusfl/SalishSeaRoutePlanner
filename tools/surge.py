"""Water above or below the tide tables in the next three days (US waters).

The tide tables know the moon and the sun, not the weather: low air pressure, wind and river water
lift the Salish Sea by up to 3 ft, high pressure lowers it by up to about 1 ft. NOAA's ocean model
SSCOFS foresees the water level at its station points. This module keeps, for each of NOAA's gauges
in the region, how far the water will stand from the tables:

    difference = 25 h average of (SSCOFS level - its own reference - tide table)

- its own reference: the model's heights are not above MLLW. The mean of (model - gauge reading)
  over the two days before the run gives the step between them, for each gauge (`reference`).
- 25 h average: the tide itself is better in the tables than in the model, so only the slow part is
  taken from the model (`slow_part`).

A place takes the difference of the gauge nearest to it. tides.depth_tide and tides.clearance_tide
use it on the safe side only: for depths when it lowers the water, for bridges when it raises it by
more than the bridge margin has room for.

Kept in .cache/surge.json (local only), fetched again by the background download
(prime._levels_ahead). A plan uses what is kept; with nothing recent enough kept it fetches beside its
other work (start) and waits for it WAIT_S at most, then goes on with the tide tables alone.

    uv run -m tools.surge            the differences kept
    uv run -m tools.surge --fetch    fetch them now
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from . import common, currents
from .common import UTC, distance_m, http_bytes, http_json, now_utc, prediction_json, write_atomic
from .units import feet_from_metres

FILE = common.CACHE_DIR / "surge.json"
# NOAA's gauges whose level SSCOFS gives too, tried in design/tests/TidesAndCurrents.md
GAUGES = {"9443090": ("Neah Bay", 48.3703, -124.6019), "9444090": ("Port Angeles", 48.1247, -123.4411),
          "9444900": ("Port Townsend", 48.1129, -122.7595), "9447130": ("Seattle", 47.6026, -122.3393),
          "9446484": ("Tacoma", 47.2671, -122.4133), "9449880": ("Friday Harbor", 48.5453, -123.0125),
          "9449424": ("Cherry Point", 48.8633, -122.7583)}
STEP = timedelta(minutes=30)
HOURS = 72                       # a run's forecast
AVERAGE = 51                     # values in 25 h, both ends counted: two tides, so the tide itself drops out
BACK = timedelta(hours=48)       # the earlier run that is held against the gauges
MIN_READINGS = 72                # of the 97 half-hours of BACK: fewer, and the gauge is left out
MAX_FT = 4.0                     # a larger difference than ever recorded (3 ft): a fault, the gauge left out
MAX_APART_FT = 1.5               # as far from the other gauges' middle: a fault of this gauge
MAX_POINT_M = 1_000              # the model's station point and the gauge are the same place
MAX_PLACE_M = 100_000            # farther from every gauge: no difference
DUE = timedelta(hours=9)         # a run this old has a successor (one every 6 h, out 1 h 45 min after its hour)
MAX_AGE = timedelta(hours=24)    # an older run is not used
WAIT_S = 5.0


# ================================================================ the rules, without a server

def slow_part(values: list[float]) -> list[float]:
    """The average over the 25 h around each value of a half-hourly series; near the ends, where 25 h
    are not to be had, that of the first or last 25 h. [] for a series shorter than that."""
    n, half = len(values), AVERAGE // 2
    if n < AVERAGE:
        return []
    means = [sum(values[i:i + AVERAGE]) / AVERAGE for i in range(n - AVERAGE + 1)]
    return [means[min(max(i - half, 0), len(means) - 1)] for i in range(n)]


def reference(model: dict[datetime, float], readings: dict[datetime, float]) -> float | None:
    """How far the model's heights stand from MLLW at a gauge: the mean of model - reading over the
    times both have; None with fewer than MIN_READINGS."""
    both = [model[t] - readings[t] for t in model if t in readings]
    return sum(both) / len(both) if len(both) >= MIN_READINGS else None


def differences(model: dict[datetime, float], ref: float, tables: dict[datetime, float]) -> list[float]:
    """The difference from the tables at each time of the model's run (both half-hourly); [] when a
    time has no table height or the run is short."""
    if any(t not in tables for t in model):
        return []
    return slow_part([model[t] - ref - tables[t] for t in sorted(model)])


def without_faults(series: dict[str, list[float]]) -> dict[str, list[float]]:
    """The gauges that can be right: none more than MAX_FT from the tables, nor, where three or more
    gauges are there to compare, more than MAX_APART_FT from the middle one at any time."""
    ok = {g: v for g, v in series.items() if v and all(abs(x) <= MAX_FT for x in v)}   # nan fails too
    if len(ok) < 3:
        return ok
    middle = [sorted(x)[len(x) // 2] for x in zip(*ok.values())]
    return {g: v for g, v in ok.items() if all(abs(x - m) <= MAX_APART_FT for x, m in zip(v, middle))}


def value_at(kept: dict, lat: float, lon: float, t: datetime) -> float | None:
    """The difference (ft, + above the tables) at the gauge nearest to a place; None outside the run's
    time or far from every gauge."""
    near = [(distance_m(lat, lon, *GAUGES[g][1:]), g) for g in kept["ft"] if g in GAUGES]
    if not near or min(near)[0] > MAX_PLACE_M:
        return None
    v = kept["ft"][min(near)[1]]
    x = (t - datetime.fromisoformat(kept["run"])) / STEP
    i = math.floor(x)
    if x < 0 or x > len(v) - 1:
        return None
    return v[i] if i == x else v[i] + (v[i + 1] - v[i]) * (x - i)


# ================================================================ NOAA

def _model(run: datetime) -> dict[str, dict[datetime, float]]:
    """gauge -> {time: level, ft above the model's reference} of one run, half-hourly."""
    n = HOURS * 10                                       # the file has a value every 6 min
    url = (f"{currents.THREDDS}/dodsC/{currents.SSCOFS_PATH}/{run:%Y/%m/%d}/"
           f"sscofs.t{run:%H}z.{run:%Y%m%d}.stations.forecast.nc.dods?")
    d = currents._read_dods(http_bytes(url + currents._enc(f"lon,lat,time[0:5:{n}],zeta[0:5:{n}][0:1:319]")))
    times = [run + timedelta(minutes=30 * i) for i in range(n // 5 + 1)]
    for t, s in zip(times, d["time"]):                   # the file's own times must be these
        if abs((currents.EPOCH + timedelta(seconds=float(s)) - t).total_seconds()) > 120:
            raise LookupError("SSCOFS station file: other times than expected")
    out = {}
    for g, (_name, la, lo) in GAUGES.items():
        dist, i = min((distance_m(la, lo, float(y), float(x) - 360 if x > 180 else float(x)), i)
                      for i, (x, y) in enumerate(zip(d["lon"], d["lat"])))
        if dist <= MAX_POINT_M:
            out[g] = {t: feet_from_metres(float(z)) for t, z in zip(times, d["zeta"][:, i])}
    return out


def _heights(rows: list[dict]) -> dict[datetime, float]:
    return {datetime.strptime(r["t"], "%Y-%m-%d %H:%M").replace(tzinfo=UTC): float(r["v"]) for r in rows if r.get("v")}


def _noaa(gauge: str, run: datetime) -> tuple[dict, dict]:
    """(readings of the two days before the run, tide table over the run) at a gauge, ft above MLLW."""
    ask = {"station": gauge, "datum": "MLLW", "time_zone": "gmt", "units": "english", "format": "json"}
    r = http_json(currents.NOAA_DATA, {**ask, "product": "water_level", "range": "48",
                                       "begin_date": f"{run - BACK:%Y%m%d %H:%M}"})
    p = prediction_json(currents.NOAA_DATA, {**ask, "product": "predictions", "interval": "30", "range": "96",
                                             "begin_date": f"{run:%Y%m%d} 00:00"})
    return _heights(r.get("data", [])), _heights(p.get("predictions", []))


def _published(run: datetime) -> bool:
    return f"sscofs.t{run:%H}z.{run:%Y%m%d}.stations.forecast.nc" in currents._day_files(run.replace(hour=0))


def newest_run() -> datetime | None:
    """The newest SSCOFS run whose station file is published, and that of the run two days before it."""
    today = now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
    for back in range(2):
        for h in sorted(currents.CYCLES, reverse=True):
            run = today - timedelta(days=back) + timedelta(hours=h)
            if _published(run) and _published(run - BACK):
                return run
    return None


def fetch() -> dict:
    """The differences of the newest run, kept in FILE and returned; LookupError when none can be had."""
    run = newest_run()
    if run is None:
        raise LookupError("no SSCOFS run with station levels published")
    with ThreadPoolExecutor(max_workers=4) as ex:
        model, before = ex.submit(_model, run), ex.submit(_model, run - BACK)
        noaa = {g: ex.submit(_noaa, g, run) for g in GAUGES}
    now_, earlier = model.result(), before.result()
    series = {}
    for g in now_:
        try:
            readings, tables = noaa[g].result()
        except Exception:                                # this gauge not answering: the others serve
            continue
        ref = reference(earlier.get(g, {}), readings)
        if ref is not None:
            series[g] = [round(x, 2) for x in differences(now_[g], ref, tables)]
    series = without_faults(series)
    if not series:
        raise LookupError("no gauge with readings and a forecast")
    kept = {"run": run.isoformat(), "ft": series}
    write_atomic(FILE, json.dumps(kept))
    return kept


def load() -> dict | None:
    """What is kept, unless it is older than MAX_AGE or can't be read."""
    try:
        kept = json.loads(FILE.read_text(encoding="utf-8"))
        return kept if age(kept) <= MAX_AGE and all(len(v) > 1 for v in kept["ft"].values()) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def age(kept: dict) -> timedelta:
    return now_utc() - datetime.fromisoformat(kept["run"])


def due() -> bool:
    """Whether a newer run than the one kept is to be had."""
    kept = load()
    return kept is None or age(kept) > DUE


# ================================================================ in a plan

class _Plan:
    """The differences one plan uses: the same ones from its first question to its last."""

    def __init__(self):
        self.kept, self.settled, self.lock = load(), False, threading.Lock()
        self.thread = None
        if self.kept is None or age(self.kept) > DUE:
            self.thread = threading.Thread(target=self._fetch, daemon=True)
            self.thread.start()

    def _fetch(self):
        try:
            got = fetch()
        except Exception as ex:                          # not had: what is kept, else the tide tables alone
            print(f"water level forecast not had ({str(ex)[:100]}): what is kept, or the tide tables", file=sys.stderr)
            return
        with self.lock:
            if not self.settled:
                self.kept = got

    def use(self) -> dict | None:
        """What is kept; with nothing recent enough, the fetch is waited for, WAIT_S at most, once."""
        if not self.settled:
            if self.kept is None and self.thread is not None:
                self.thread.join(WAIT_S)
            with self.lock:
                self.settled = True
        return self.kept


_plan: _Plan | None = None       # None: no plan asked for it (start), the tide tables alone


def start() -> None:
    """Called when a plan begins: what is kept is read, and a newer run fetched beside the other work."""
    global _plan
    _plan = _Plan()


def in_use() -> bool:
    """Whether the plan under way has a forecast to go by."""
    return _plan is not None and _plan.use() is not None


def difference(lat: float, lon: float, t: datetime) -> float:
    """How far (ft) the water is forecast to stand above (+) or below (-) the tide tables; 0 where or
    when it is not known."""
    return (value_at(_plan.use(), lat, lon, t) or 0.0) if in_use() else 0.0


def main() -> None:
    common.utf8_console()
    ap = argparse.ArgumentParser(description="Water above or below the tide tables in the next three days, at NOAA's gauges.")
    ap.add_argument("--fetch", action="store_true", help="fetch the newest forecast now")
    a = ap.parse_args()
    kept = fetch() if a.fetch else load()
    if kept is None:
        print("no forecast kept: --fetch gets it")
        return
    print(f"SSCOFS run {common.local_str(datetime.fromisoformat(kept['run']))}; ft above (+) or below (-) the tide tables")
    for g, v in kept["ft"].items():
        print(f"{GAUGES[g][0]:15}" + "".join(f"  +{h} h {v[h * 2]:+.1f}" for h in range(0, HOURS + 1, 12)))


if __name__ == "__main__":
    main()
