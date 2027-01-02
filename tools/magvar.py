"""Magnetic variation (declination) for the Salish Sea, from NOAA's World Magnetic Model.

`variation(lat, lon, t)`: degrees, east positive (about 15° E in Puget Sound in 2026). A magnetic
heading is the true heading minus the variation: true 150° = magnetic 135° with 15° E.

The variation changes by about 0.1° a year, so it is computed once a year on a 0.1° grid over the
whole Salish Sea (GRID_BOX) and kept in .cache/magvar/magnetic_variation_<year>.json (in git, like the other reference
data). A position is interpolated between the four grid points around it. The model is WMM2025
(valid 2025-2030), through the pygeomag package (pure Python, MIT license, NOAA's public-domain
coefficients); it runs only when the file for the year is missing; a year gone by gets no file. Outside the grid the model is
asked directly.

CLI:  uv run -m tools.magvar 47.68 -122.41 [--time "2026-12-17"]     (--build: write the year's grid)
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime

from .common import CACHE_DIR, now_utc, parse_time, utf8_console

COEFFICIENTS = "wmm/WMM_2025.COF"
GRID_BOX = (46.5, -126.5, 50.5, -121.5)    # south, west, north, east: the Salish Sea and its approaches
GRID_DEG = 0.1
_model = None
_grids: dict[int, dict] = {}


def _wmm(lat: float, lon: float, year: float) -> float:
    global _model
    if _model is None:
        from pygeomag import GeoMag
        _model = GeoMag(coefficients_file=COEFFICIENTS)
    return _model.calculate(glat=lat, glon=lon, alt=0, time=year).d


def _file(year: int):
    return CACHE_DIR / "magvar" / f"magnetic_variation_{year}.json"


def build(year: int) -> dict:
    """The grid for the middle of the year (1 July), written to .cache/magvar/magnetic_variation_<year>.json; that of a year gone by (the
    self-check's known days) is only worked out, as the file deleted with the old years would come back into git."""
    s, w, n, e = GRID_BOX
    nlat, nlon = round((n - s) / GRID_DEG) + 1, round((e - w) / GRID_DEG) + 1
    values = [[round(_wmm(s + i * GRID_DEG, w + j * GRID_DEG, year + 0.5), 3) for j in range(nlon)]
              for i in range(nlat)]
    data = {"model": "WMM2025", "year": year, "epoch": year + 0.5, "box": GRID_BOX, "step_deg": GRID_DEG,
            "note": "magnetic variation in degrees, east positive; rows south to north, columns west to east",
            "values": values}
    if year < now_utc().year:
        return data
    _file(year).parent.mkdir(parents=True, exist_ok=True)
    _file(year).write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    from .common import record_fetch
    record_fetch(_file(year), refresh="computed for each new year (WMM2025); old years go with refresh --ship")
    return data


def _grid(year: int) -> dict:
    if year not in _grids:
        f = _file(year)
        _grids[year] = json.loads(f.read_text(encoding="utf-8")) if f.exists() else build(year)
    return _grids[year]


def drop_old_years() -> list[str]:
    """Deletes the grids of the years gone by; their names. Only by tools.refresh --ship, before a commit: the files
    are in git, so a plan that deleted one would show as a change on every computer (the user, 2027-01-01)."""
    from .common import forget_fetch
    gone = [f for f in sorted((CACHE_DIR / "magvar").glob("*.json")) if f.stem[-4:] < str(now_utc().year)]
    for f in gone:
        f.unlink(missing_ok=True)
        forget_fetch(f)
    return [f.name for f in gone]


def variation(lat: float, lon: float, t: datetime | None = None) -> float:
    """Magnetic variation in degrees, east positive, at sea level."""
    t = t or now_utc()
    s, w, n, e = GRID_BOX
    if not (s <= lat <= n and w <= lon <= e):
        return _wmm(lat, lon, t.year + (t.timetuple().tm_yday - 0.5) / 366)
    g = _grid(t.year)["values"]
    y, x = (lat - s) / GRID_DEG, (lon - w) / GRID_DEG
    i, j = min(int(y), len(g) - 2), min(int(x), len(g[0]) - 2)
    fy, fx = y - i, x - j
    return ((1 - fy) * ((1 - fx) * g[i][j] + fx * g[i][j + 1])
            + fy * ((1 - fx) * g[i + 1][j] + fx * g[i + 1][j + 1]))


def magnetic(true_deg: float, lat: float, lon: float, t: datetime | None = None) -> float:
    """True bearing to magnetic, 0-360."""
    return (true_deg - variation(lat, lon, t)) % 360


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("lat", type=float, nargs="?")
    ap.add_argument("lon", type=float, nargs="?")
    ap.add_argument("--time", help="date (default now)")
    ap.add_argument("--build", action="store_true", help="write the grid for the year of --time")
    a = ap.parse_args()
    t = parse_time(a.time) if a.time else now_utc()
    if a.build:
        d = build(t.year)
        print(f"wrote {_file(t.year)}: {len(d['values'])} x {len(d['values'][0])} points")
    if a.lat is not None:
        v = variation(a.lat, a.lon, t)
        print(f"Variation {abs(v):.1f}° {'E' if v >= 0 else 'W'} at {a.lat:.4f}, {a.lon:.4f} ({t:%Y-%m-%d}, WMM2025)")


if __name__ == "__main__":
    main()
