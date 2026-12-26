"""Boat speed for the active boat (tools/boat.py): the speed table of its sail configuration (or a
polar spreadsheet), or a fixed speed.

Polar spreadsheet layout (one sheet): a row "TWA / TWS" with the wind speeds, rows "Beat angle (TWA)"
and "Beat speed", then a row starting "Boat speed (kt) by true wind angle" followed by one row per
TWA (angle in the first column, then a speed per wind speed).

speed(twa, tws) interpolates linearly in TWA, then in TWS. Below the beat angle the boat cannot
sail (it tacks); above the boat's max TWA (180 deg less its downwind safety angle) it gybes, so TWA is clamped to that range.
Below the lowest TWS column speeds are scaled down linearly toward 0; above the highest, its values
are used. Speeds are the polar's own values: route.py takes off its own losses (tacking and gybing, waves).

Without a speed table (or when the spreadsheet is not found): the boat's avg_speed_under_sail_no_polar between beat_angle_deg and the max TWA, scaled down
linearly below light_air_kn.

CLI:  uv run -m tools.polar [TWS] [--boat NAME] [--sails N]     print the table, or speeds at one wind speed
"""
from __future__ import annotations

import argparse
from bisect import bisect_right
from functools import lru_cache

from . import boat as boat_mod
from .common import utf8_console


def _interp(x: float, xs: list[float], ys: list[float]) -> float:
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


class Polar:
    def __init__(self, tws: list[float], beat_angle: list[float], beat_speed: list[float],
                 rows: list[tuple[float, list[float]]], max_twa: float = 150.0):
        self.max_twa = max_twa
        self.tws = tws
        self.beat_angles = beat_angle
        self.beat_speeds = beat_speed
        self.rows = sorted(rows)               # [(twa, [speed per tws]), ...]

    # one TWS column: speed by TWA, starting at the beat angle
    def _column(self, j: int, twa: float) -> float:
        xs = [self.beat_angles[j]] + [a for a, _ in self.rows if a > self.beat_angles[j]]
        ys = [self.beat_speeds[j]] + [s[j] for a, s in self.rows if a > self.beat_angles[j]]
        return _interp(twa, xs, ys)

    def beat_angle(self, tws: float) -> float:
        return _interp(tws, self.tws, self.beat_angles)

    def speed(self, twa: float, tws: float) -> float:
        """Polar boat speed (kn) at |TWA| (clamped to beat angle..max TWA) and TWS."""
        twa = min(max(abs(twa), self.beat_angle(tws)), self.max_twa)
        lo, hi = self.tws[0], self.tws[-1]
        if tws < lo:
            return self.speed(twa, lo) * max(tws, 0) / lo
        t = min(tws, hi)
        j = max(1, bisect_right(self.tws, t)) if t < hi else len(self.tws) - 1
        j = min(j, len(self.tws) - 1)
        t0, t1 = self.tws[j - 1], self.tws[j]
        s0, s1 = self._column(j - 1, twa), self._column(j, twa)
        return s0 + (s1 - s0) * (t - t0) / (t1 - t0)


class FixedSpeed:
    """A boat without a polar: one speed on every point of sail."""

    def __init__(self, speed_kn: float, beat_angle: float, max_twa: float, light_air_kn: float):
        self.kn, self.beat, self.max_twa, self.light = speed_kn, beat_angle, max_twa, light_air_kn
        self.tws = [light_air_kn]

    def beat_angle(self, tws: float) -> float:
        return self.beat

    def speed(self, twa: float, tws: float) -> float:
        return self.kn * min(1.0, max(tws, 0) / self.light) if self.light > 0 else self.kn


def load(boat: boat_mod.Boat | None = None, sails: boat_mod.Sails | None = None) -> Polar | FixedSpeed:
    """The speeds of the boat with the sail configuration in use, or with another one (sails)."""
    b = boat or boat_mod.current()
    s = sails or b.sails
    max_twa = 180.0 - s.downwind_safety_angle_deg if s else b.max_true_wind_angle_deg
    if s and not b.constant:
        return Polar(s.tws, s.beat_angles, s.beat_speeds, s.rows, max_twa)
    if b.polar_filename is None:
        return FixedSpeed(b.avg_speed_under_sail_no_polar, b.beat_angle_deg, max_twa, b.light_air_kn)
    return _read(str(b.polar_filename), b.polar_sheet_name, b.max_true_wind_angle_deg)


@lru_cache(maxsize=4)
def _read(path: str, sheet: str, max_twa: float) -> Polar:
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    ws = wb[sheet] if sheet else wb.worksheets[0]
    rows = [r for r in ws.iter_rows(values_only=True)]
    wb.close()
    label = lambda r: str(r[0]).strip() if r and r[0] is not None else ""
    head = next(r for r in rows if label(r).startswith("TWA / TWS"))
    tws = [float(v) for v in head[1:] if isinstance(v, (int, float))]
    n = len(tws)
    beat_a = next(r for r in rows if label(r) == "Beat angle (TWA)")
    beat_s = next(r for r in rows if label(r) == "Beat speed")
    start = next(i for i, r in enumerate(rows) if label(r).startswith("Boat speed (kt) by true wind angle"))
    table = []
    for r in rows[start + 1:]:
        if not isinstance(r[0], (int, float)):
            break
        table.append((float(r[0]), [float(v) for v in r[1:1 + n]]))
    return Polar(tws, [float(v) for v in beat_a[1:1 + n]], [float(v) for v in beat_s[1:1 + n]], table, max_twa)


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tws", type=float, nargs="?")
    boat_mod.add_argument(ap)
    ap.add_argument("--sails", type=int, metavar="N", help="another sail configuration of the boat file")
    a = ap.parse_args()
    boat_mod.select(a.boat)
    if a.sails is not None:
        boat_mod.use_sails(a.sails)
    print(boat_mod.current().summary())
    p = load()
    winds = [a.tws] if a.tws is not None else p.tws
    print("TWA  " + " ".join(f"{w:6.1f}" for w in winds))
    print("beat " + " ".join(f"{p.beat_angle(w):5.1f}°" for w in winds))
    for twa in [p.beat_angle(winds[0])] + [x for x in (52, 60, 75, 90, 110, 120, 135, 150, 165, 180) if x <= boat_mod.current().max_true_wind_angle_deg]:
        print(f"{twa:4.0f} " + " ".join(f"{p.speed(twa, w):6.2f}" for w in winds))


if __name__ == "__main__":
    main()
