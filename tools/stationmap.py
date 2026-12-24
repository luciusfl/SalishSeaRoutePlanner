"""Nearest station by water, read from a map: for each cell of the path finder's 75 m lattice, the station
nearest by water and how far, per kind of station (tide heights, currents, the NOAA datums a check
needs, the CHS HHWLT). Built from the painted chart tiles (pathfinder.tile: water, land, the stored pass
lines opened), kept in .cache/station_maps.npz (in git), so a plan reads the station instead of
working out a way by water around the land.

    python -m tools.stationmap --build      # (re)build every kind; prime does it when a station list changed
    python -m tools.stationmap LAT LON      # what each kind gives at a point

water.nearest(kind=...) asks lookup() first; it falls back to its own search by water when the map
does not answer: no map, a station list changed since the map was built, a point off the map or not
within SNAP_M of water, or a station the caller rejects (no prediction in this run).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math

from .common import CACHE_DIR, distance_m

MAP_FILE = CACHE_DIR / "station_maps.npz"
MAP_VERSION = 1
CELL_M = 75                 # the path finder's lattice
ORTH, DIAG = 10, 14         # chamfer steps (a cell, a diagonal): within 1.5 % of the true distance
UNIT_M = 100                # stored distance unit
NONE = 0xFFFF               # no station within the kind's reach
SNAP_M = 400                # a point (or station) on land moves to the nearest water cell this near
_SHIFT = 12                 # a key is distance << _SHIFT | station index (≤ 4095 stations)
_INF = 1 << 44


def _kinds():
    """{kind: (station list, ok(station) or None, reach km)}: the lookups the plans make."""
    from . import currents, tides

    def has(need):
        return lambda st: all(n in tides._datum_values(st["id"]) for n in need)

    def chs_has(need):
        return lambda st: all(n in tides._chs_heights(st["id"]) for n in need)

    return {
        "tide": (tides.tide_stations, None, tides.MAX_STATION_KM),
        "current": (currents.current_stations, None, currents.MAX_STATION_DIST_M / 1000),
        "noaa:MHW+MLLW": (tides._noaa_tide_stations, has(("MHW", "MLLW")), 80),
        "noaa:MLLW+NAVD88": (tides._noaa_tide_stations, has(("NAVD88", "MLLW")), 80),
        "chs:HHWLT": (lambda: [s for s in tides.tide_stations() if s["agency"] == "CHS"], chs_has(("HHWLT",)), 80),
    }


def kind_of(prefix: str, need) -> str:
    return f"{prefix}:{'+'.join(sorted(need))}"


def list_hash(items: list[dict], key_lat="lat", key_lon="lng") -> str:
    """Identifies a station list: ids and positions."""
    s = json.dumps(sorted((str(it["id"]), round(it[key_lat], 5), round(it[key_lon], 5)) for it in items))
    return hashlib.sha1(s.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- distance from one point

FIELD_DB = CACHE_DIR / "pathgrid" / "water_fields.sqlite"   # local only, with the chart tiles it is made from
FIELD_VERSION = 1


def tiles_made(grid) -> float:
    """When the newest painted tile of the window was written (epoch s; 0 when none is painted)."""
    from . import pathfinder as pf
    t = 0.0
    for ti in range(grid.r0 // pf.TILE, (grid.r0 + grid.nrow - 1) // pf.TILE + 1):
        for tj in range(grid.c0 // pf.TILE, (grid.c0 + grid.ncol - 1) // pf.TILE + 1):
            f = pf._tile_file(ti, tj, CELL_M)
            if f.exists():
                t = max(t, f.stat().st_mtime)
    return t


def _field_db():
    import sqlite3
    FIELD_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(FIELD_DB, timeout=60)
    con.execute("create table if not exists fields (key text primary key, made real, data blob)")
    return con


def distance_field(key: str, lat: float, lon: float, reach_m: float, water, grid):
    """The distance by water from the point to every cell within reach_m, on the lattice: (Grid of the
    field's window, dist[row, col] in m as float32, inf where not reached), or None when the point is
    not within SNAP_M of water. water, grid: the water of a window holding the point and reach_m around
    it (water_window, with whatever passes closed); key names the point and what was closed, and the
    field is kept under it in FIELD_DB until a painted tile of its window changes. Seeded as the
    stations are: the nearest water cell within SNAP_M, and a point in a pocket (fewer than
    POCKET_CELLS, closed all round) also from the open water within POCKET_REACH_M."""
    import io
    import numpy as np
    from . import pathfinder as pf
    k = math.ceil(reach_m / CELL_M) + 2
    r, c = grid.cell(lat, lon)
    a0, b0 = max(0, r - k), max(0, c - k)
    a1, b1 = min(grid.nrow, r + k + 1), min(grid.ncol, c + k + 1)
    sub = pf.Grid(grid.r0 + a0, grid.c0 + b0, a1 - a0, b1 - b0, CELL_M)
    made = tiles_made(sub)
    full = f"v{FIELD_VERSION}|{key}|{lat:.5f},{lon:.5f}|{reach_m:.0f}"
    con = _field_db()
    try:
        row = con.execute("select made, data from fields where key = ?", (full,)).fetchone()
        if row is not None and row[0] >= made:
            d = np.load(io.BytesIO(row[1]))["d"]
            return (sub, None) if d.size == 0 else (sub, np.where(d == NONE, np.inf, d.astype(np.float32) * UNIT_FIELD_M))
        w = water[a0:a1, b0:b1]
        seeds = []
        snap = _snap_cell(w, sub, lat, lon)
        if snap is not None:
            sr, sc, m = snap
            seeds.append((sr, sc, round(m / CELL_M * ORTH), 0))
            pocket = _pocket(w, sr, sc)
            if pocket is not None:
                op = _open_water(w, sub, lat, lon, pocket)
                if op is not None:
                    seeds.append((op[0], op[1], round(op[2] / CELL_M * ORTH), 0))
        if not seeds:
            d = np.zeros(0, dtype=np.uint16)
            out = None
        else:
            key_arr = spread(w, seeds, math.ceil(reach_m / CELL_M * ORTH), log=lambda *a: None)
            units = key_arr >> _SHIFT
            d = np.where(key_arr >= _INF, NONE, np.minimum(units, NONE - 1)).astype(np.uint16)
            out = np.where(d == NONE, np.inf, d.astype(np.float32) * UNIT_FIELD_M)
        b = io.BytesIO()
        np.savez_compressed(b, d=d)
        con.execute("insert or replace into fields values (?, ?, ?)", (full, made, b.getvalue()))
        con.commit()
        return (sub, None) if out is None else (sub, out)
    finally:
        con.close()


UNIT_FIELD_M = CELL_M / ORTH     # a field's distance unit: a chamfer unit, 7.5 m


# ---------------------------------------------------------------- building

def _window():
    """(r0, c0, nrow, ncol) of the built tiles on the lattice."""
    from . import pathfinder as pf
    tiles = pf.all_tiles(CELL_M)
    _, _, nr, nc = pf.lattice(CELL_M)
    r0 = min(t[0] for t in tiles) * pf.TILE
    c0 = min(t[1] for t in tiles) * pf.TILE
    r1 = min(nr, (max(t[0] for t in tiles) + 1) * pf.TILE)
    c1 = min(nc, (max(t[1] for t in tiles) + 1) * pf.TILE)
    return r0, c0, r1 - r0, c1 - c0


def water_mask(log=print):
    """(water[row, col] bool over the window, Grid of the window): the painted tiles' water, with every
    stored pass line opened (a pass narrower than a cell is not closed)."""
    from . import pathfinder as pf
    r0, c0, nrow, ncol = _window()
    grid = pf.Grid(r0, c0, nrow, ncol, CELL_M)
    return water_window(grid, paint=True, log=log), grid


def water_window(grid, paint: bool = False, log=print):
    """water[row, col] over a window of the lattice (a pathfinder.Grid): the painted tiles' water, with
    every stored pass line opened. A tile not painted is land, or painted now with paint."""
    import numpy as np
    from . import pathfinder as pf
    r0, c0, nrow, ncol = grid.r0, grid.c0, grid.nrow, grid.ncol
    water = np.zeros((nrow, ncol), dtype=bool)
    built = set(pf.all_tiles(CELL_M))
    for ti in range(r0 // pf.TILE, (r0 + nrow - 1) // pf.TILE + 1):
        for tj in range(c0 // pf.TILE, (c0 + ncol - 1) // pf.TILE + 1):
            if (ti, tj) not in built:
                continue
            f = pf._tile_file(ti, tj, CELL_M)
            if f.exists():
                b = np.load(f)["base"]                       # kept tiles as they are
            elif paint:
                b = pf.tile(ti, tj, CELL_M, log=log)["base"]
            else:
                continue
            a, c = ti * pf.TILE - r0, tj * pf.TILE - c0
            ya, xa = max(0, -a), max(0, -c)
            yb, xb = min(b.shape[0], nrow - a), min(b.shape[1], ncol - c)
            if ya < yb and xa < xb:
                water[a + ya:a + yb, c + xa:c + xb] = b[ya:yb, xa:xb] == pf.WATER
    try:
        passes = json.loads(pf.PASSES.read_text(encoding="utf-8"))["passes"]
    except (OSError, ValueError, KeyError):
        passes = []
    for p in passes:
        pts = p.get("line") or []
        for a, b in zip(pts, pts[1:]):
            ca, cb = grid.cell(*a), grid.cell(*b)
            n = 2 * max(abs(cb[0] - ca[0]), abs(cb[1] - ca[1]), 1)
            for i in range(n + 1):
                r, c = round(ca[0] + (cb[0] - ca[0]) * i / n), round(ca[1] + (cb[1] - ca[1]) * i / n)
                if grid.inside(r, c):
                    water[r, c] = True
    return water


def _snap_cell(water, grid, lat, lon, max_m=SNAP_M):
    """(row, col, m moved) of the water cell nearest the point within max_m, or None."""
    import numpy as np
    r, c = grid.cell(lat, lon)
    k = math.ceil(max_m / CELL_M)
    a0, a1, b0, b1 = max(0, r - k), min(grid.nrow, r + k + 1), max(0, c - k), min(grid.ncol, c + k + 1)
    if a0 >= a1 or b0 >= b1:
        return None
    if grid.inside(r, c) and water[r, c]:
        return r, c, 0.0
    sub = water[a0:a1, b0:b1]
    rr, cc = np.nonzero(sub)
    if not len(rr):
        return None
    d = ((rr + a0 - r) ** 2 + (cc + b0 - c) ** 2) * CELL_M ** 2
    i = int(np.argmin(d))
    m = math.sqrt(d[i])
    return (int(rr[i] + a0), int(cc[i] + b0), m) if m <= max_m else None


POCKET_CELLS = 400          # a station's water with fewer cells than this, closed all round, is a pocket ...
POCKET_REACH_M = 1500       # ... and the station also starts from the open water this near


def _pocket(water, r, c, limit=POCKET_CELLS):
    """The cells of the water around (r, c) when it is closed all round and smaller than limit cells
    (a waterway the 75 m cells cut off from its bay), else None."""
    nrow, ncol = water.shape
    seen, todo = {(r, c)}, [(r, c)]
    while todo:
        y, x = todo.pop()
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                q = (y + dy, x + dx)
                if q not in seen and 0 <= q[0] < nrow and 0 <= q[1] < ncol and water[q]:
                    seen.add(q)
                    if len(seen) >= limit:
                        return None
                    todo.append(q)
    return seen


def _open_water(water, grid, lat, lon, pocket, max_m=POCKET_REACH_M):
    """(row, col, m) of the water cell nearest the point outside the pocket within max_m, or None."""
    import numpy as np
    r, c = grid.cell(lat, lon)
    k = math.ceil(max_m / CELL_M)
    a0, a1, b0, b1 = max(0, r - k), min(grid.nrow, r + k + 1), max(0, c - k), min(grid.ncol, c + k + 1)
    sub = water[a0:a1, b0:b1].copy()
    for y, x in pocket:
        if a0 <= y < a1 and b0 <= x < b1:
            sub[y - a0, x - b0] = False
    rr, cc = np.nonzero(sub)
    if not len(rr):
        return None
    d = ((rr + a0 - r) ** 2 + (cc + b0 - c) ** 2) * CELL_M ** 2
    i = int(np.argmin(d))
    m = math.sqrt(d[i])
    return (int(rr[i] + a0), int(cc[i] + b0), m) if m <= max_m else None


def _row_pass(row, land_seg, offs):
    """Propagate keys along one row, left to right, not across land: row[c] = min over k ≤ c in the same
    run of water of row[k] + ORTH (c - k)."""
    import numpy as np
    a = row - offs - land_seg
    np.minimum.accumulate(a, out=a)
    return a + offs + land_seg


def spread(water, seeds: list[tuple[int, int, int, int]], reach_units: int, log=print):
    """Multi-source distance by water on the mask: seeds [(row, col, start distance in chamfer units,
    station index)]. Returns key[row, col] (distance << _SHIFT | index; _INF where none reaches)."""
    import numpy as np
    nrow, ncol = water.shape
    key = np.full((nrow, ncol), _INF, dtype=np.int64)
    for r, c, d0, i in seeds:
        k = (d0 << _SHIFT) | i
        if k < key[r, c]:
            key[r, c] = k
    cols = np.arange(ncol, dtype=np.int64)
    offs = cols * (ORTH << _SHIFT)
    big = np.int64(1) << 46
    land = ~water
    offs_r = offs
    orth, diag = np.int64(ORTH << _SHIFT), np.int64(DIAG << _SHIFT)
    cap = np.int64((reach_units + 1) << _SHIFT)
    for sweep in range(200):
        changed = 0
        for order in (range(nrow), range(nrow - 1, -1, -1)):
            prev = None
            for r in order:
                row = key[r]
                if prev is not None:
                    cand = prev + orth
                    cand[1:] = np.minimum(cand[1:], prev[:-1] + diag)
                    cand[:-1] = np.minimum(cand[:-1], prev[1:] + diag)
                    new = np.minimum(row, cand)
                else:
                    new = row.copy()
                new[land[r]] = _INF
                if np.any(new < _INF):
                    seg = np.cumsum(land[r], dtype=np.int64) * big      # a run of water: one value
                    segr = np.cumsum(land[r][::-1], dtype=np.int64) * big
                    new = _row_pass(new, seg, offs)
                    new = _row_pass(new[::-1], segr, offs_r)[::-1]
                    new[land[r]] = _INF
                    new[new >= cap] = _INF
                n = int(np.count_nonzero(new < row))
                if n:
                    changed += n
                    key[r] = new
                prev = key[r]
        log(f"  sweep {sweep + 1}: {changed} cells changed")
        if not changed:
            break
    return key


def build(log=print) -> dict:
    """Build every kind's map and write MAP_FILE: per tile of the window, the station index (uint16,
    NONE) and its distance by water (uint16, UNIT_M) of every cell."""
    import numpy as np
    from . import pathfinder as pf
    water, grid = water_mask(log)
    log(f"water mask {water.shape[0]} x {water.shape[1]} cells, {water.mean():.0%} water")
    meta = {"version": MAP_VERSION, "cell_m": CELL_M, "r0": grid.r0, "c0": grid.c0,
            "nrow": grid.nrow, "ncol": grid.ncol, "tile": pf.TILE, "kinds": {}}
    arrays = {}
    for kind, (get, ok, reach_km) in _kinds().items():
        items = get()
        use = [it for it in items if ok is None or ok(it)]
        seeds, ids, off_map, pockets = [], [], [], []
        for it in use:
            s = _snap_cell(water, grid, it["lat"], it["lng"])
            if s is None:
                off_map.append(it["name"])
                continue
            r, c, m = s
            seeds.append((r, c, round(m / CELL_M * ORTH), len(ids)))
            pocket = _pocket(water, r, c)
            if pocket is not None:
                o = _open_water(water, grid, it["lat"], it["lng"], pocket)
                if o is not None:
                    seeds.append((o[0], o[1], round(o[2] / CELL_M * ORTH), len(ids)))
                    pockets.append(it["name"])
            ids.append(str(it["id"]))
        reach = math.ceil(reach_km * 1000 / CELL_M * ORTH)
        log(f"{kind}: {len(ids)} stations on the map ({len(off_map)} not within {SNAP_M} m of water, "
            f"{len(pockets)} in a pocket: {', '.join(pockets)}), reach {reach_km:g} km")
        key = spread(water, seeds, reach, log)
        idx = np.empty(key.shape, dtype=np.uint16)
        du = np.empty(key.shape, dtype=np.uint16)
        for a in range(0, grid.nrow, 256):                 # in bands of rows: little memory beside the keys
            kb = key[a:a + 256]
            none = kb >= _INF
            ib = (kb & ((1 << _SHIFT) - 1)).astype(np.uint16)
            ib[none] = NONE
            db = np.minimum(np.round((kb >> _SHIFT) * (CELL_M / ORTH) / UNIT_M), NONE - 1).astype(np.uint16)
            db[none] = NONE
            idx[a:a + 256], du[a:a + 256] = ib, db
        del key
        for a in range(0, grid.nrow, pf.TILE):
            for b in range(0, grid.ncol, pf.TILE):
                arrays[f"{kind}|{a // pf.TILE}|{b // pf.TILE}|i"] = idx[a:a + pf.TILE, b:b + pf.TILE]
                arrays[f"{kind}|{a // pf.TILE}|{b // pf.TILE}|d"] = du[a:a + pf.TILE, b:b + pf.TILE]
        meta["kinds"][kind] = {"ids": ids, "list": list_hash(items), "reach_km": reach_km,
                               "eligible": len(use), "off_map": off_map, "pockets": pockets}
    arrays["meta"] = np.frombuffer(json.dumps(meta).encode(), dtype=np.uint8)
    tmp = MAP_FILE.with_name("station_maps.tmp.npz")
    np.savez_compressed(tmp, **arrays)
    tmp.replace(MAP_FILE)
    _cache.clear()
    log(f"wrote {MAP_FILE} ({MAP_FILE.stat().st_size / 1e6:.1f} MB)")
    return meta


def due() -> list[str]:
    """The kinds whose station list changed since the map was built (every kind without a map)."""
    m = _meta()
    out = []
    for kind, (get, _ok, _r) in _kinds().items():
        k = (m or {}).get("kinds", {}).get(kind)
        if not k or m.get("version") != MAP_VERSION or k["list"] != list_hash(get()):
            out.append(kind)
    return out


# ---------------------------------------------------------------- lookups

_cache: dict = {}


def _meta():
    if "meta" not in _cache:
        import numpy as np
        try:
            z = np.load(MAP_FILE)
            _cache["z"] = z
            _cache["meta"] = json.loads(bytes(z["meta"]).decode())
        except (OSError, ValueError, KeyError):
            _cache["meta"] = None
    return _cache["meta"]


def _tile(kind, ti, tj):
    k = (kind, ti, tj)
    if k not in _cache:
        z = _cache["z"]
        name = f"{kind}|{ti}|{tj}"
        _cache[k] = (z[name + "|i"], z[name + "|d"]) if name + "|i" in z.files else None
    return _cache[k]


def _cell(kind, m, r, c):
    t = m["tile"]
    if not (0 <= r < m["nrow"] and 0 <= c < m["ncol"]):
        return None
    got = _tile(kind, r // t, c // t)
    if got is None:
        return None
    i, d = got
    return int(i[r % t, c % t]), int(d[r % t, c % t])


MISS = object()      # the map does not answer: the caller searches by water itself


def lookup(kind: str, items: list[dict], lat: float, lon: float, max_m: float, ok=None,
           key_lat="lat", key_lon="lng"):
    """(distance by water m, item, straight m) of the station nearest by water within max_m, None if the
    map has none within max_m, or MISS (see the module text)."""
    m = _meta()
    if not m or m.get("version") != MAP_VERSION or kind not in m["kinds"]:
        return MISS
    k = m["kinds"][kind]
    lk = (kind, "list", id(items), len(items))
    if lk not in _cache:
        _cache[lk] = list_hash(items, key_lat, key_lon) == k["list"]
    if not _cache[lk]:
        return MISS
    from . import pathfinder as pf
    grid = pf.Grid(m["r0"], m["c0"], m["nrow"], m["ncol"], m["cell_m"])
    r, c = grid.cell(lat, lon)
    got = _cell(kind, m, r, c)
    moved = 0.0
    if got is None or got[0] == NONE:
        # on land (a pier, a marina's edge): the nearest cell within SNAP_M that the map gives a station
        kk = math.ceil(SNAP_M / CELL_M)
        best = None
        for dr in range(-kk, kk + 1):
            for dc in range(-kk, kk + 1):
                mm = math.hypot(dr, dc) * CELL_M
                if mm > SNAP_M or (best and mm >= best[0]):
                    continue
                g = _cell(kind, m, r + dr, c + dc)
                if g is not None and g[0] != NONE:
                    best = (mm, g)
        if best is None:
            # off the map, or no station within the reach the map was built for
            return MISS if got is None or max_m > k["reach_km"] * 1000 else None
        moved, got = best
    i, du = got
    by_id = _cache.setdefault((kind, "ids", id(items)), {str(it["id"]): it for it in items})
    it = by_id.get(k["ids"][i])
    if it is None or (ok is not None and not ok(it)):
        return MISS
    straight = distance_m(lat, lon, it[key_lat], it[key_lon])
    w = max(du * UNIT_M + moved, straight)
    if w > max_m:
        return None
    return w, it, straight


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", action="store_true", help="build every kind's map")
    ap.add_argument("lat", type=float, nargs="?")
    ap.add_argument("lon", type=float, nargs="?")
    a = ap.parse_args()
    if a.build:
        build()
    if a.lat is not None:
        for kind, (get, _ok, reach) in _kinds().items():
            got = lookup(kind, get(), a.lat, a.lon, reach * 1000)
            if got is MISS:
                print(f"{kind}: not on the map")
            elif got is None:
                print(f"{kind}: none within {reach:g} km by water")
            else:
                print(f"{kind}: {got[1]['name']} ({got[1]['id']}) {got[0] / 1000:.1f} km by water, {got[2] / 1000:.1f} km straight")


if __name__ == "__main__":
    main()
