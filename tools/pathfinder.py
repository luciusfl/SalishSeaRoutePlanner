"""Path finder: waypoints from A to B that stay in water at least the boat's minimum depth.

route.py times and checks a route but does not find one. This script finds one:

1. Chart grid. One lattice of CELL_M (75 m) cells covers the US Salish Sea, in tiles of TILE
   cells, each painted once a week from NOAA ENC (all US scales) and kept in .cache/pathgrid/;
   the area around the start, the via points and the end is cut out of the tiles. Each cell
   takes its class from the most detailed chart scale that covers it (coarser scales
   generalize depths):
     open       depth area or dredged area at least the minimum depth (20 ft)
     band       a depth band that spans the minimum depth (e.g. 18-30 ft): allowed, but costly
     shoal      a depth area entirely under the minimum depth, an obstruction or wreck area
     land       land, or no chart data
   Soundings under the minimum depth, and rocks, wrecks and obstructions without a known depth
   at least the minimum depth, block a 100 m circle (as in depth.py); they come from the
   region's hazard list (depth.hazard_layers), selected by position and minimum depth.
2. Search. A* over the grid (8 neighbours), shortest path through open and band cells. Cells
   close to a blocked cell cost extra, so the path keeps off the shore where there is room.
3. Waypoints. The path is straightened: each waypoint is joined to the farthest later path point
   it can see along a line that keeps the same clearance from blocked cells.
4. Check. Every leg goes through depth.check_leg (chart, then depth grid where undecided). A leg
   that fails is split at the middle of its path, and the new legs are checked again.

A start or end in shallow water (a marina) is moved to the nearest cell in deep enough water,
and the move is reported: reach it on the marked channel. If that water is a pocket closed off
from the rest of the route by shallower water (a bay behind a 9 ft entrance bar, a dredged
turning basin), the end moves on to the nearest deep enough water connected to the rest.

The result is a starting point for route.py, which adds the wind, the tidal current, the
tack/gybe boards and their depth checks. In Canadian waters (where no NOAA chart covers) the
Canadian charts (chs.py) take the place of the NOAA charts, to Desolation Sound.

CLI:  python -m tools.pathfinder "lat,lon,Name" ["lat,lon,Via" ...] "lat,lon,Name" [-o wps.json]
      route.py runs it first with --find.
"""
from __future__ import annotations

import argparse
import heapq
import json
import math
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import boat as boat_mod
from .common import (CACHE_DIR, ENC_MAX_AGE_DAYS, FT_PER_M, M_PER_NM, distance_m, osm_link, point_in_rings,
                     utf8_console)

CELL_M = 75                # grid cell
MARGIN_NM = 3.0            # area searched: the box around the points plus this...
MARGIN_FRAC = 0.25         # ...or this share of the box size, whichever is larger
HAZARD_M = 100             # blocked circle around a shallow sounding, rock, wreck or obstruction
CLEAR_CELLS = 4            # clearance (cells) beyond which no extra cost applies
NEAR_COST = {1: 1.5, 2: 0.6, 3: 0.25}   # extra cost per step by cells to the nearest blocked cell
BAND_COST = 2.0            # extra cost per step in a band that spans the minimum depth
SPLIT_ROUNDS = 6           # rounds of splitting failed legs
SCALES = ["enc_general", "enc_coastal", "enc_approach", "enc_harbour"]   # coarse to fine
NODATA, OPEN, BAND, SHOAL, LAND = 0, 1, 2, 3, 4


@dataclass
class Point:
    lat: float
    lon: float
    name: str = ""


@dataclass
class Result:
    waypoints: list[Point]
    legs: list[dict] = field(default_factory=list)     # check result per leg
    notes: list[str] = field(default_factory=list)     # legs that still fail: for the plan
    moved: list[str] = field(default_factory=list)     # start or end moved out of shallow water: console only
    path_nm: float = 0.0                               # length of the waypoint route


# ================================================================ chart grid

# One lattice of cells for the whole Salish Sea, US and Canadian (to Desolation Sound), cut into
# square tiles of TILE cells. A tile is painted once a week (per boat minimum depth and cell size) and kept in
# GRID_CACHE; a route takes the window it needs from the tiles.
LAT_N, LAT_S, LON_W, LON_E = 50.5, 46.9, -125.4, -122.0
LAT_REF = 48.7             # cells are cell_m east-west at this latitude (±4 % at 46.9 and 50.5 N)
TILE = 1024                # cells per tile side: 77 km at 75 m
GRID_CACHE = CACHE_DIR / "pathgrid"     # painted tiles: local only (in .gitignore)
GRID_VERSION = 2           # bump when the painting changes, so old tiles are not used
GRID_MAX_AGE_DAYS = ENC_MAX_AGE_DAYS


def lattice(cell_m: float = CELL_M) -> tuple[float, float, int, int]:
    """(dlat, dlon, rows, cols) of the region's lattice for this cell size."""
    dlat = cell_m / 111_320.0
    dlon = cell_m / (111_320.0 * math.cos(math.radians(LAT_REF)))
    return dlat, dlon, math.ceil((LAT_N - LAT_S) / dlat), math.ceil((LON_E - LON_W) / dlon)


class Grid:
    """A window of the region's lattice: rows r0.., columns c0.., row 0 at the north edge."""

    def __init__(self, r0: int, c0: int, nrow: int, ncol: int, cell_m: float = CELL_M):
        self.cell_m = cell_m
        self.dlat, self.dlon, _, _ = lattice(cell_m)
        self.r0, self.c0 = r0, c0
        self.north, self.west = LAT_N - r0 * self.dlat, LON_W + c0 * self.dlon
        self.nrow, self.ncol = nrow, ncol

    @classmethod
    def around(cls, south, west, north, east, cell_m=CELL_M) -> "Grid":
        """The window of whole cells that covers the box, clipped to the region."""
        dlat, dlon, nr, nc = lattice(cell_m)
        r0 = max(0, math.floor((LAT_N - north) / dlat))
        r1 = min(nr, math.ceil((LAT_N - south) / dlat))
        c0 = max(0, math.floor((west - LON_W) / dlon))
        c1 = min(nc, math.ceil((east - LON_W) / dlon))
        if r1 <= r0 or c1 <= c0:
            raise LookupError("outside the US charts of the Salish Sea")
        return cls(r0, c0, r1 - r0, c1 - c0, cell_m)

    def cell(self, lat, lon):
        return int((self.north - lat) / self.dlat), int((lon - self.west) / self.dlon)

    def latlon(self, r, c):
        return self.north - (r + 0.5) * self.dlat, self.west + (c + 0.5) * self.dlon

    def inside(self, r, c):
        return 0 <= r < self.nrow and 0 <= c < self.ncol

    def transform(self):
        from rasterio.transform import Affine
        return Affine(self.dlon, 0, self.west, 0, -self.dlat, self.north)

    def envelope(self):
        return {"xmin": self.west, "ymin": self.north - self.nrow * self.dlat,
                "xmax": self.west + self.ncol * self.dlon, "ymax": self.north, "spatialReference": {"wkid": 4326}}


def _ring_area(ring):
    return sum(ring[i][0] * ring[i + 1][1] - ring[i + 1][0] * ring[i][1] for i in range(len(ring) - 1)) / 2


def _polygons(feature) -> list[dict]:
    """ESRI rings (outer clockwise, holes counter-clockwise) as GeoJSON polygons with holes."""
    rings = [r for r in (feature.get("geometry") or {}).get("rings", []) if len(r) >= 4]
    outers = [r for r in rings if _ring_area(r) < 0] or rings
    holes = [r for r in rings if r not in outers]
    polys = [[o] for o in outers]
    for h in holes:
        for p in polys:
            if point_in_rings(h[0][1], h[0][0], [p[0]]):
                p.append(h)
                break
    return [{"type": "Polygon", "coordinates": p} for p in polys]


def _paint(grid, shapes, all_touched):
    import numpy as np
    from rasterio.features import rasterize
    if not shapes:
        return np.zeros((grid.nrow, grid.ncol), dtype=bool)
    return rasterize(((s, 1) for s in shapes), out_shape=(grid.nrow, grid.ncol), transform=grid.transform(),
                     fill=0, dtype="uint8", all_touched=all_touched).astype(bool)


def chart_grid(grid: Grid, min_m: float):
    """(cls, hazard, n): cell classes from the finest scale covering each cell, the blocked
    circles around point hazards from all scales, and the number of point hazards. Polygons
    from ENC Direct for the window (cached in .cache/enc/), hazards from the region's list
    (depth.hazard_layers)."""
    import numpy as np
    from .anchorages import _enc_query
    from . import depth as depth_mod
    env = grid.envelope()
    off = grid.dlat / 4

    def fetch(job):
        svc, suffix = job
        return job, _enc_query(svc, suffix, env, "esriGeometryEnvelope", off)

    jobs = [(s, x) for s in SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")]
    with ThreadPoolExecutor(max_workers=8) as ex:
        polys = dict(ex.map(fetch, jobs))
    s, w, n, e = env["ymin"], env["xmin"], env["ymax"], env["xmax"]
    for (svc, key), feats in depth_mod.hazards_in((s, w, n, e), ("obstruction_area", "wreck_area")).items():
        polys[(svc, "Obstruction_area" if key == "obstruction_area" else "Wreck_area")] = feats
    # point hazards within the blocked radius of the window too: their circles reach into it
    pad = (HAZARD_M + 2 * grid.cell_m) / 111_320.0
    padx = pad / math.cos(math.radians(n))
    pts = {}
    for (svc, key), feats in depth_mod.hazards_in((s - pad, w - padx, n + pad, e + padx),
                                                  ("sounding", "rock", "wreck_pt", "obstruction_pt")).items():
        if key == "sounding":
            pts[(svc, key)] = [f for f in feats if f["attributes"].get("Z") is not None and f["attributes"]["Z"] < min_m]
        else:
            pts[(svc, key)] = [f for f in feats if f["attributes"].get("VALSOU") is None or f["attributes"]["VALSOU"] < min_m]

    cls = np.zeros((grid.nrow, grid.ncol), dtype=np.uint8)
    for svc in SCALES:
        cov = _paint(grid, [g for f in polys[(svc, "Coverage_area")]
                            if "no coverage" not in str(f["attributes"].get("CATCOV", ""))
                            for g in _polygons(f)], False)
        if not cov.any():
            continue
        groups = {OPEN: [], BAND: [], SHOAL: [], LAND: []}
        for f in polys[(svc, "Depth_Area")] + polys[(svc, "Dredged_Area")]:
            d1, d2 = f["attributes"].get("DRVAL1"), f["attributes"].get("DRVAL2")
            if d1 is None:
                continue
            k = OPEN if d1 >= min_m - 1e-6 else SHOAL if d2 is not None and d2 <= min_m + 1e-6 else BAND
            groups[k] += _polygons(f)
        for f in polys.get((svc, "Obstruction_area"), []) + polys.get((svc, "Wreck_area"), []):
            v = f["attributes"].get("VALSOU")
            if v is None or v < min_m:
                groups[SHOAL] += _polygons(f)
        groups[LAND] = [g for f in polys[(svc, "Land_Area")] for g in _polygons(f)]
        sc = np.zeros_like(cls)
        sc[_paint(grid, groups[OPEN], False)] = OPEN
        for k in (BAND, SHOAL, LAND):                 # the shallower class wins where cells touch
            sc[_paint(grid, groups[k], True)] = k
        m = cov & (sc > 0)
        cls[m] = sc[m]

    coords = []
    # Where no NOAA chart covers (cls still NODATA), the Canadian charts (chs.py): their depth areas
    # coarse to fine, their land, and their soundings, rocks, wrecks and obstructions as hazards.
    from . import chs
    if n > chs.REGION[0] and s < chs.REGION[2] and e > chs.REGION[1] and w < chs.REGION[3]:
        ccl = chs.grid_classes(s, w, n, e, grid.nrow, grid.ncol, grid.dlat, grid.dlon)
        if ccl is not None:
            ca = (cls == NODATA) & ((ccl == chs.WATER) | (ccl == chs.LAND))
            if ca.any():
                rr, cc = ca.any(axis=1).nonzero()[0], ca.any(axis=0).nonzero()[0]
                r0, r1, c0, c1 = int(rr.min()), int(rr.max()) + 1, int(cc.min()), int(cc.max()) + 1
                north_c, west_c = grid.north - r0 * grid.dlat, grid.west + c0 * grid.dlon
                try:
                    dcl, chz = chs.paint_depths(north_c, west_c, grid.dlat, grid.dlon, r1 - r0, c1 - c0, min_m)
                except Exception as ex:          # CHS service down: Canadian water stays blocked
                    grid.partial = f"Canadian charts not available ({str(ex)[:80]})"
                    dcl, chz = np.full((r1 - r0, c1 - c0), chs.D_NONE, dtype=np.uint8), []
                sub = np.full((r1 - r0, c1 - c0), LAND, dtype=np.uint8)
                sub[dcl == chs.D_OPEN] = OPEN
                sub[dcl == chs.D_BAND] = BAND
                sub[dcl == chs.D_SHOAL] = SHOAL
                sub[ccl[r0:r1, c0:c1] == chs.LAND] = LAND
                m = ca[r0:r1, c0:c1]
                cls[r0:r1, c0:c1][m] = sub[m]
                for h in chz:                            # only where the Canadian chart rules
                    if h["depth"] is not None and h["depth"] >= min_m:
                        continue
                    r = int((grid.north - h["y"]) / grid.dlat)
                    c = int((h["x"] - grid.west) / grid.dlon)
                    if not (0 <= r < grid.nrow and 0 <= c < grid.ncol) or ca[r, c]:
                        coords.append((h["x"], h["y"]))

    # Each hazard blocks the cells whose centre lies within HAZARD_M plus half a cell of its cell's
    # centre, with the true cell size at its latitude (the lattice's cells narrow toward the north).
    hazard = np.zeros_like(cls, dtype=bool)
    for fs in pts.values():
        for f in fs:
            g = f.get("geometry") or {}
            coords += [(g["x"], g["y"])] if "x" in g else [tuple(q[:2]) for q in g.get("points", [])]
    xy = np.array(coords, dtype=float).reshape(-1, 2)
    n_haz = len(xy)
    if n_haz:
        rows = np.floor((grid.north - xy[:, 1]) / grid.dlat).astype(np.int64)
        cols = np.floor((xy[:, 0] - grid.west) / grid.dlon).astype(np.int64)
        dy = grid.dlat * 111_320.0
        dxs = grid.dlon * 111_320.0 * np.cos(np.radians(xy[:, 1]))
        rad = int(math.ceil((HAZARD_M + max(dy, float(dxs.max()))) / min(dy, float(dxs.min()))))
        for dr in range(-rad, rad + 1):
            for dc in range(-rad, rad + 1):
                m = (dr * dy) ** 2 + (dc * dxs) ** 2 <= (HAZARD_M + np.maximum(dy, dxs) / 2) ** 2
                r, c = rows[m] + dr, cols[m] + dc
                ok = (r >= 0) & (r < grid.nrow) & (c >= 0) & (c < grid.ncol)
                hazard[r[ok], c[ok]] = True
    return cls, hazard, n_haz


def _tile_file(ti: int, tj: int, cell_m: float, min_m: float):
    return GRID_CACHE / f"v{GRID_VERSION}_{cell_m:g}m_{round(min_m * 100)}cm_{ti}_{tj}.npz"


_tile_pruned = False


def tile(ti: int, tj: int, cell_m: float, min_m: float, log=print):
    """(cls, hazard) of one tile: from GRID_CACHE when painted within GRID_MAX_AGE_DAYS, else
    painted now (chart polygons for the tile, hazards from the region's list) and kept."""
    import os
    import time
    import numpy as np
    global _tile_pruned
    GRID_CACHE.mkdir(parents=True, exist_ok=True)
    if not _tile_pruned:                       # old tiles (and tiles of an older painting) go
        _tile_pruned = True
        for f in GRID_CACHE.glob("*.npz"):
            try:
                if time.time() - f.stat().st_mtime > GRID_MAX_AGE_DAYS * 86400 or not f.name.startswith(f"v{GRID_VERSION}_"):
                    f.unlink()
            except OSError:
                pass
    path = _tile_file(ti, tj, cell_m, min_m)
    if path.exists():
        try:
            z = np.load(path)
            return z["cls"], z["hazard"]
        except (OSError, ValueError, KeyError):
            pass
    _, _, nr, nc = lattice(cell_m)
    g = Grid(ti * TILE, tj * TILE, min(TILE, nr - ti * TILE), min(TILE, nc - tj * TILE), cell_m)
    log(f"painting chart tile {ti},{tj} ({g.nrow} x {g.ncol} cells of {cell_m:g} m; kept for {GRID_MAX_AGE_DAYS} days) ...")
    cls, hazard, _ = chart_grid(g, min_m)
    if getattr(g, "partial", None):              # not kept: painted again once the CHS service answers
        log(f"chart tile {ti},{tj}: {g.partial}; Canadian water counts as land, tile not kept")
        return cls, hazard
    tmp = path.with_name(f"{path.stem}.{os.getpid()}.tmp.npz")
    np.savez_compressed(tmp, cls=cls, hazard=hazard)
    os.replace(tmp, path)
    return cls, hazard


def window(grid: Grid, min_m: float, log=print):
    """(cls, hazard) of the grid's window, put together from the tiles it overlaps."""
    import numpy as np
    cls = np.zeros((grid.nrow, grid.ncol), dtype=np.uint8)
    hazard = np.zeros((grid.nrow, grid.ncol), dtype=bool)
    r1, c1 = grid.r0 + grid.nrow, grid.c0 + grid.ncol
    for ti in range(grid.r0 // TILE, (r1 - 1) // TILE + 1):
        for tj in range(grid.c0 // TILE, (c1 - 1) // TILE + 1):
            tc, th = tile(ti, tj, grid.cell_m, min_m, log)
            a0, a1 = max(grid.r0, ti * TILE), min(r1, ti * TILE + tc.shape[0])
            b0, b1 = max(grid.c0, tj * TILE), min(c1, tj * TILE + tc.shape[1])
            if a1 <= a0 or b1 <= b0:
                continue
            cls[a0 - grid.r0:a1 - grid.r0, b0 - grid.c0:b1 - grid.c0] = tc[a0 - ti * TILE:a1 - ti * TILE, b0 - tj * TILE:b1 - tj * TILE]
            hazard[a0 - grid.r0:a1 - grid.r0, b0 - grid.c0:b1 - grid.c0] = th[a0 - ti * TILE:a1 - ti * TILE, b0 - tj * TILE:b1 - tj * TILE]
    return cls, hazard


def clearance(blocked, k=CLEAR_CELLS):
    """Cells to the nearest blocked cell (chessboard), capped at k; 0 on blocked cells."""
    import numpy as np
    dist = np.full(blocked.shape, k, dtype=np.uint8)
    front = blocked.copy()
    dist[front] = 0
    for d in range(1, k):
        grown = front.copy()
        grown[1:, :] |= front[:-1, :]
        grown[:-1, :] |= front[1:, :]
        grown[:, 1:] |= grown[:, :-1].copy()
        grown[:, :-1] |= grown[:, 1:].copy()
        dist[grown & ~front] = d
        front = grown
    return dist


# ================================================================ search

MOVES = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
         (-1, -1, math.sqrt(2)), (-1, 1, math.sqrt(2)), (1, -1, math.sqrt(2)), (1, 1, math.sqrt(2))]


def nearest_water(dist, r, c, max_cells):
    """Nearest cell with water (clearance ≥ 1) to (r, c), searching rings outward."""
    if dist[r, c] >= 1:
        return r, c
    n, m = dist.shape
    for k in range(1, max_cells + 1):
        best = None
        for dr in range(-k, k + 1):
            for dc in range(-k, k + 1):
                if max(abs(dr), abs(dc)) != k:
                    continue
                rr, cc = r + dr, c + dc
                if 0 <= rr < n and 0 <= cc < m and dist[rr, cc] >= 1:
                    d2 = dr * dr + dc * dc
                    if best is None or d2 < best[0]:
                        best = (d2, rr, cc)
        if best:
            return best[1], best[2]
    return None


def main_water(dist):
    """The largest body of water in the grid (cells with clearance ≥ 1, joined through their 8
    neighbours, as A* moves), as a bool mask: the open sea the route runs through."""
    lab, size = water_labels(dist)
    import numpy as np
    if not size:
        return np.zeros(dist.shape, dtype=bool)
    return lab == max(size, key=size.get)


def water_labels(dist):
    """Each cell's body of water (cells with clearance ≥ 1 joined through their 8 neighbours, as
    A* moves): an array of labels (0 on blocked cells) and each label's size in cells. Labelled by
    runs of water along each row, joined to the runs they touch in the row above (union-find), so
    that a search between two bodies, which A* would only give up on after visiting every cell it
    can reach, is known to fail at once."""
    import numpy as np
    water = dist >= 1
    n, m = water.shape
    runs, prev = [], []                        # runs: (row, first col, last col)
    parent = []

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for r in range(n):
        row = np.concatenate(([0], water[r].view(np.int8), [0]))
        edges = np.flatnonzero(np.diff(row))
        cur = []
        for a, b in zip(edges[::2], edges[1::2] - 1):
            k = len(runs)
            runs.append((r, int(a), int(b)))
            parent.append(k)
            for q in prev:                     # 8 neighbours: overlap or touch at a corner
                _, c, d = runs[q]
                if c <= b + 1 and d >= a - 1:
                    ra, rq = find(k), find(q)
                    if ra != rq:
                        parent[ra] = rq
            cur.append(k)
        prev = cur
    lab = np.zeros(water.shape, dtype=np.int32)
    size = {}
    for k, (r, a, b) in enumerate(runs):
        root = find(k) + 1
        size[root] = size.get(root, 0) + b - a + 1
        lab[r, a:b + 1] = root
    return lab, size


def same_water(lab, cells) -> bool:
    """True if all the cells lie in one body of water (labels from water_labels)."""
    return len({int(lab[c]) for c in cells}) == 1 and int(lab[cells[0]]) != 0


def reconnect(dist, cells, origins, max_cells):
    """A point whose cell is not in the open sea (a bay behind a shallow bar, a dredged basin) is
    moved to the cell of the open sea nearest its origin (the point as given), within max_cells.
    Returns {index: new cell}; empty if nothing could be moved."""
    main = main_water(dist)
    in_main = main.astype("uint8")
    moves = {}
    for k, c in enumerate(cells):
        if not main[c]:
            w = nearest_water(in_main, origins[k][0], origins[k][1], max_cells)
            if w is not None:
                moves[k] = w
    return moves


def astar(dist, band, start, goal):
    """Cheapest path of cells from start to goal, or None. Each cell is one number (row × width +
    column, in a grid with a border of blocked cells, so no edge checks), its step cost worked out
    once beforehand; the same costs, moves and tie-breaking as cell by cell (the heap orders equal
    costs by row, then column), so the same path, in about a third of the time."""
    import numpy as np
    n, m = dist.shape
    M = m + 2
    d = np.minimum(dist, 255).astype(np.uint8)
    code = np.zeros((n + 2, M), dtype=np.uint8)            # 0: blocked; else 1 + clearance * 2 + band
    code[1:-1, 1:-1] = np.where(d > 0, 1 + d * 2 + band.astype(np.uint8), 0)
    code = code.tobytes()
    step = [0.0] * 256
    for c in range(1, 256):
        k, b = divmod(c - 1, 2)
        step[c] = 1 + NEAR_COST.get(int(k), 0.0) + (BAND_COST if b else 0.0)
    moves = [(dr * M + dc, dr, dc, w) for dr, dc, w in MOVES]
    gr, gc = goal
    s0 = (start[0] + 1) * M + start[1] + 1
    gi = (gr + 1) * M + gc + 1
    gr, gc = gr + 1, gc + 1
    g = [1e18] * len(code)                                  # cost so far, per cell (a list: faster than a dict)
    g[s0] = 0.0
    came = {}
    hypot, push, pop = math.hypot, heapq.heappush, heapq.heappop
    heap = [(hypot(start[0] + 1 - gr, start[1] + 1 - gc), 0.0, s0)]
    while heap:
        f, gs, cur = pop(heap)
        if cur == gi:
            path = [cur]
            while cur in came:
                cur = came[cur]
                path.append(cur)
            return [(i // M - 1, i % M - 1) for i in reversed(path)]
        if gs > g[cur]:
            continue
        r, c = divmod(cur, M)
        for off, dr, dc, w in moves:
            nx = cur + off
            k = code[nx]
            if not k:
                continue
            ng = gs + w * step[k]
            if ng < g[nx]:
                g[nx] = ng
                came[nx] = cur
                push(heap, (ng + hypot(r + dr - gr, c + dc - gc), ng, nx))
    return None


def _line_cells(a, b):
    n = max(abs(b[0] - a[0]), abs(b[1] - a[1])) * 2 + 1
    return {(round(a[0] + (b[0] - a[0]) * i / n), round(a[1] + (b[1] - a[1]) * i / n)) for i in range(n + 1)}


def straighten(path, dist, band, lookahead=60):
    """Indexes into path of the waypoints: from each one, the farthest later path cell reachable
    along a straight line with no less clearance than the path has there, and no band cells
    unless the path crosses one too."""
    keep = [0]
    i = 0
    while i < len(path) - 1:
        best, need, has_band = i + 1, max(1, int(dist[path[i]])), bool(band[path[i]])
        for j in range(i + 1, len(path)):
            need = min(need, int(dist[path[j]]))
            has_band = has_band or bool(band[path[j]])
            ok = all(dist[x] >= need and (has_band or not band[x]) for x in _line_cells(path[i], path[j]))
            if ok:
                best = j
            elif j - best > lookahead:
                break
        keep.append(best)
        i = best
    # second pass: drop a waypoint where its neighbours see each other with at most one cell
    # less clearance than the path between them (in narrow channels the path zig-zags between
    # cells; the depth check of the legs comes after)
    changed = True
    while changed:
        changed, k = False, 1
        while k < len(keep) - 1:
            a, b = keep[k - 1], keep[k + 1]
            need = min(int(dist[path[x]]) for x in range(a, b + 1))
            has_band = any(band[path[x]] for x in range(a, b + 1))
            if all(dist[x] >= max(1, need - 1) and (has_band or not band[x]) for x in _line_cells(path[a], path[b])):
                del keep[k]
                changed = True
            else:
                k += 1
    return keep


# ================================================================ waypoints

NAME_NM = 1.0              # a waypoint is named after a charted land name this close


def land_names(grid) -> list[tuple[str, list, float]]:
    """Named land areas (points, bluffs, islands) in the box: (name, vertices, size). Fetched
    for the whole region (one query per scale, kept in .cache/enc/ for a week), not per route."""
    from .anchorages import _enc_query
    from .depth import SALISH_BOX
    e = grid.envelope()
    out = []
    for svc in ("enc_harbour", "enc_coastal"):
        for f in _enc_query(svc, "Land_Region_area", SALISH_BOX, "esriGeometryEnvelope", 0.0003):
            n = f["attributes"].get("OBJNAM")
            pts = [q for r in (f.get("geometry") or {}).get("rings", []) for q in r]
            if n and pts:
                xs, ys = [q[0] for q in pts], [q[1] for q in pts]
                if max(xs) < e["xmin"] or min(xs) > e["xmax"] or max(ys) < e["ymin"] or min(ys) > e["ymax"]:
                    continue
                out.append((n, pts, (max(xs) - min(xs)) * (max(ys) - min(ys))))
    return out


def _land_name(lat, lon, names):
    """Nearest named land within NAME_NM (nearest vertex; the smaller feature on a near tie)."""
    best = None
    for n, pts, size in names:
        d = min(distance_m(lat, lon, y, x) for x, y in pts[::max(1, len(pts) // 400)]) / M_PER_NM
        if d <= NAME_NM and (best is None or d < best[0] - 0.1 or (abs(d - best[0]) <= 0.1 and size < best[2])):
            best = (d, n, size)
    return best[1] if best else ""


def _water_name(lat, lon, waters):
    inside = [w for w in waters if point_in_rings(lat, lon, w["rings"]) and w["name"] != "Salish Sea"]
    if not inside:
        return ""
    def size(w):
        xs = [p[0] for r in w["rings"] for p in r]
        ys = [p[1] for r in w["rings"] for p in r]
        return (max(xs) - min(xs)) * (max(ys) - min(ys))
    return min(inside, key=size)["name"]


PASSES = CACHE_DIR / "passes.json"


LINE_GAP = 3                 # cells off a stored line that still count as following it


def open_lines(grid, dist) -> dict:
    """The stored lines through the passes (.cache/passes.json "line": waypoints checked when they were
    written) opened in the grid: every cell a line runs through becomes water for the search, so a
    pass narrower than a cell is not closed. {cell: (pass name, line points, position along the line)};
    no chart is read for it. A line opens only if the depth it keeps at MLLW (line_depth_ft) is at least
    the boat's draft + pass margin, or the pass has a least depth (least_depth_ft), whose tide route.py
    checks at passing."""
    try:
        passes = json.loads(PASSES.read_text(encoding="utf-8"))["passes"]
    except (OSError, ValueError, KeyError):
        return {}
    need = boat_mod.current().pass_depth_ft
    on = {}
    for p in passes:
        pts = p.get("line") or []
        if pts and "least_depth_ft" not in p and p.get("line_depth_ft", 0) < need:
            continue                               # kept too little water for this boat's draft
        for k, (a, b) in enumerate(zip(pts, pts[1:])):
            ca, cb = grid.cell(*a), grid.cell(*b)
            n = 2 * max(abs(cb[0] - ca[0]), abs(cb[1] - ca[1]), 1)
            for i in range(n + 1):
                c = (round(ca[0] + (cb[0] - ca[0]) * i / n), round(ca[1] + (cb[1] - ca[1]) * i / n))
                if grid.inside(*c):
                    on.setdefault(c, (p["name"], pts, k + i / n))
    for c in on:
        dist[c] = max(int(dist[c]), 1)
    return on


def _line_runs(path, on) -> list[tuple[int, int, str, list]]:
    """The stretches of the path along a stored line: (first, last path index, pass name, the line's
    points between them in the direction sailed, the ends at their place on the line)."""
    runs, i = [], 0
    while i < len(path):
        if path[i] not in on:
            i += 1
            continue
        name, pts, s0 = on[path[i]]
        j, k = i, i + 1
        while k < len(path) and k - j <= LINE_GAP + 1:   # a step or two beside the line still follows it
            if path[k] in on and on[path[k]][0] == name:
                j = k
            elif path[k] in on:
                break
            k += 1
        s1 = on[path[j]][2]
        if j - i >= 2 and abs(s1 - s0) >= 1:
            last = runs[-1] if runs else None
            if (last and last[2] == name and (s1 - s0) * (last[4] - last[3]) > 0
                    and (s0 - last[4]) * (s1 - s0) >= -1):  # the same line again, onward: one stretch with it
                runs[-1] = (last[0], j, name, last[3], s1, pts)
            else:
                runs.append((i, j, name, s0, s1, pts))
        i = j + 1
    out = []
    for i, j, name, s0, s1, pts in runs:
        at = lambda s: (pts[int(s)][0] + (pts[min(int(s) + 1, len(pts) - 1)][0] - pts[int(s)][0]) * (s - int(s)),
                        pts[int(s)][1] + (pts[min(int(s) + 1, len(pts) - 1)][1] - pts[int(s)][1]) * (s - int(s)))
        inner = (list(range(math.floor(s0) + 1, math.ceil(s1))) if s1 > s0 else
                 list(range(math.ceil(s0) - 1, math.floor(s1), -1)))
        out.append((i, j, name, [at(s0)] + [tuple(pts[k]) for k in inner] + [at(s1)]))
    return out


def _search(dist, band, cells):
    """A* through the cells in order, or None if a stretch has no path."""
    path = []
    for a, b in zip(cells, cells[1:]):
        seg = astar(dist, band, a, b)
        if seg is None:
            return None
        path += seg if not path else seg[1:]
    return path


def find_route(points: list[Point], cell_m: float = CELL_M, check: bool = True, log=print) -> Result:
    """Waypoints from the first point through the others to the last, in water at least the
    boat's minimum depth, each leg checked with depth.check_leg."""
    import numpy as np
    from .anchorages import named_waters
    from .depth import check_leg
    min_m = boat_mod.current().min_depth_ft / FT_PER_M
    lats, lons = [p.lat for p in points], [p.lon for p in points]
    span_nm = max((max(lats) - min(lats)) * 60, (max(lons) - min(lons)) * 60 * math.cos(math.radians(sum(lats) / len(lats))))
    margin = max(MARGIN_NM, MARGIN_FRAC * span_nm)
    for attempt in range(2):
        dlat = margin / 60
        dlon = dlat / math.cos(math.radians(sum(lats) / len(lats)))
        grid = Grid.around(min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon, cell_m)
        log(f"chart grid {grid.nrow} x {grid.ncol} cells of {cell_m:g} m, margin {margin:.1f} nm ...")
        cls, hazard = window(grid, min_m, log)
        blocked = (cls == NODATA) | (cls == SHOAL) | (cls == LAND) | hazard
        dist = clearance(blocked)
        band = cls == BAND
        on = open_lines(grid, dist)
        moved, cells = [], []
        for k, p in enumerate(points):
            r, c = grid.cell(p.lat, p.lon)
            w = nearest_water(dist, r, c, int(2 * M_PER_NM / cell_m))
            if w is None:
                raise LookupError(f"{p.name or p.lat}: no water of {min_m * FT_PER_M:.0f} ft within 2 nm on the charts")
            if w != (r, c):
                la, lo = grid.latlon(*w)
                moved.append(f"{p.name or f'point {k + 1}'} is in water shallower than {min_m * FT_PER_M:.0f} ft MLLW "
                             f"(or on land); the route starts/ends {distance_m(p.lat, p.lon, la, lo) / M_PER_NM:.2f} nm away in deep "
                             f"enough water. Use the marked channel for the rest.")
            cells.append(w)
        lab, _ = water_labels(dist)
        path = _search(dist, band, cells) if same_water(lab, cells) else None
        if path is None:
            moves = reconnect(dist, cells, [grid.cell(p.lat, p.lon) for p in points], int(2 * M_PER_NM / cell_m))
            if moves:
                for k, w in moves.items():
                    p = points[k]
                    la, lo = grid.latlon(*w)
                    moved = [x for x in moved if not x.startswith(f"{p.name or f'point {k + 1}'} is in water")]
                    moved.append(f"{p.name or f'point {k + 1}'} lies in water closed off from the rest of the route by "
                                 f"depths under {min_m * FT_PER_M:.0f} ft MLLW (a shallow entrance, bar or dredged "
                                 f"channel); the route starts/ends {distance_m(p.lat, p.lon, la, lo) / M_PER_NM:.2f} nm away, in the "
                                 f"nearest deep enough water connected to the rest. Use the marked channel for the rest, "
                                 f"at a tide that gives the depth needed.")
                    cells[k] = w
                path = _search(dist, band, cells) if same_water(lab, cells) else None
        if path is not None:
            break
        margin *= 2
        log("no path in that box; trying a larger one")
    if path is None:
        raise LookupError("no route by water found (outside the charts, or blocked by shallows)")

    via_idx = []
    pos = 0
    for c in cells:
        pos = path.index(c, pos)
        via_idx.append(pos)
    keep = []
    for a, b in zip(via_idx, via_idx[1:]):
        k = straighten(path[a:b + 1], dist, band)
        keep += [a + x for x in k][(1 if keep else 0):]
    # along a stored pass line: its own waypoints, not the cells'; those legs were checked when it was written
    lines = {}
    for i0, j0, name, pts in _line_runs(path, on):
        keep = sorted(set(x for x in keep if not i0 < x < j0) | {i0, j0})
        lines[i0] = (j0, name, pts)
        log(f"{name}: the stored line from passes.json, {len(pts)} waypoints")

    def ll(i):
        if i in lines:
            return lines[i][2][0]
        for j0, _, pts in lines.values():
            if i == j0:
                return pts[-1]
        return grid.latlon(*path[i])

    legs = {}
    if check:
        from . import depth as depth_mod
        e = grid.envelope()                     # chart for the leg checks: the same box, fetched once
        depth_mod.use_area(e["ymin"], e["xmin"], e["ymax"], e["xmax"])
        for rnd in range(SPLIT_ROUNDS + 1):
            todo = [(i, j) for i, j in zip(keep, keep[1:]) if (i, j) not in legs and lines.get(i, (None,))[0] != j]
            with ThreadPoolExecutor(max_workers=4) as ex:
                res = list(ex.map(lambda ij: check_leg(*ll(ij[0]), *ll(ij[1])), todo))
            legs.update(zip(todo, res))
            bad = [(i, j) for i, j in zip(keep, keep[1:]) if (i, j) in legs
                   and legs[(i, j)].status in ("FAIL", "UNDECIDED") and j - i > 1]
            log(f"check round {rnd + 1}: {len(keep) - 1} legs, {len(bad)} to split")
            if not bad or rnd == SPLIT_ROUNDS:
                break
            for i, j in bad:
                keep.append((i + j) // 2)
            keep = sorted(set(keep))

    waters = named_waters()
    lands = land_names(grid)
    wps, status = [], []                           # status: the check of the leg from each waypoint
    given = {p.name for p in points if p.name}
    for n, i in enumerate(keep):
        la, lo = ll(i)
        if i in via_idx:
            p = points[via_idx.index(i)]
            shifted = (grid.cell(p.lat, p.lon) != path[i])
            name = (f"Off {p.name}" if shifted and p.name else p.name) or f"WP{n + 1}"
            if not shifted:
                la, lo = p.lat, p.lon
        else:
            land = _land_name(la, lo, lands)
            if not land:                           # in Canadian waters: the Canadian chart's names
                from . import chs
                if chs.REGION[0] <= la < chs.REGION[2] and chs.REGION[1] <= lo < chs.REGION[3]:
                    try:
                        land = chs.land_name_near(la, lo, NAME_NM * M_PER_NM)
                    except Exception:
                        land = ""
            w = _water_name(la, lo, waters)
            name = f"Off {land}" if land else (f"In {w}" if w else f"WP{n + 1}")
        wps.append(Point(round(la, 5 if i in lines or any(i == x[0] for x in lines.values()) else 4),
                         round(lo, 5 if i in lines or any(i == x[0] for x in lines.values()) else 4), name))
        status.append(legs.get((i, keep[n + 1])) if n + 1 < len(keep) else None)
        if i in lines:                             # the stored line's own waypoints, in the direction sailed
            j0, pname, pts = lines[i]
            for la, lo in pts[1:-1]:
                wps.append(Point(la, lo, pname))
                status.append("stored line")
            status[-1 - (len(pts) - 2)] = "stored line"
    seen = {}
    for k, w in enumerate(wps):                    # "Off Humphrey Head", "Off Humphrey Head 2"
        if w.name in given:
            continue                               # the given points keep their names
        seen[w.name] = seen.get(w.name, 0) + 1
        if seen[w.name] > 1:
            w.name = f"{w.name} {seen[w.name]}"
    out = Result(wps, moved=moved)
    out.path_nm = sum(distance_m(a.lat, a.lon, b.lat, b.lon) for a, b in zip(wps, wps[1:])) / M_PER_NM
    for r, a, b in zip(status, wps, wps[1:]):
        if r == "stored line":
            out.legs.append({"from": a.name, "to": b.name, "nm": round(distance_m(a.lat, a.lon, b.lat, b.lon) / M_PER_NM, 2),
                             "status": "stored line", "reasons": ["the pass's line in .cache/passes.json"]})
            continue
        out.legs.append({"from": a.name, "to": b.name, "nm": round(distance_m(a.lat, a.lon, b.lat, b.lon) / M_PER_NM, 2),
                         "status": r.status if r else "not checked", "reasons": r.reasons if r else []})
        if r and r.status != "PASS":
            out.notes.append(f"{a.name} → {b.name}: depth check {r.status}: {'; '.join(r.reasons)}")
    return out


# ================================================================ CLI

def parse_points(args: list[str]) -> list[Point]:
    pts = []
    for s in args:
        if s.lower().endswith(".json"):
            data = json.load(open(s, encoding="utf-8"))
            pts += [Point(float(w["lat"]), float(w["lon"]), w.get("name", "")) for w in data["waypoints"]]
            continue
        parts = s.split(",")
        pts.append(Point(float(parts[0]), float(parts[1]), ",".join(parts[2:]).strip()))
    return pts


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("points", nargs="+", help='start, via points and end: "lat,lon,name" or a waypoints JSON file')
    ap.add_argument("-o", "--out", help='write the waypoints to this JSON file ({"waypoints": [...]}) for route.py')
    ap.add_argument("--cell", type=float, default=CELL_M, help=f"grid cell in m (default {CELL_M})")
    ap.add_argument("--no-check", action="store_true", help="skip the depth check of the legs")
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    utf8_console()
    boat_mod.select(a.boat)
    pts = parse_points(a.points)
    if len(pts) < 2:
        ap.error("give a start and an end")
    r = find_route(pts, a.cell, not a.no_check)
    b = boat_mod.current()
    print(f"\nRoute for {b.name}: keeps {b.min_depth_ft:g} ft at MLLW; {len(r.waypoints)} waypoints, {r.path_nm:.1f} nm")
    for i, w in enumerate(r.waypoints):
        print(f"{i + 1:2}. {w.lat:.4f},{w.lon:.4f}  {w.name}  {osm_link(w.lat, w.lon, w.name)}")
    print()
    for l in r.legs:
        print(f"  {l['from']} → {l['to']}: {l['nm']:.1f} nm, {l['status']}")
    for n in r.moved + r.notes:
        print(f"Note: {n}")
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"waypoints": [w.__dict__ for w in r.waypoints]}, f, indent=1)
        print(f"\nWaypoints: {a.out}")


if __name__ == "__main__":
    main()
