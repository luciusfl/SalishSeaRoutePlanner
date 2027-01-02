"""Path finder: waypoints from A to B that stay in water at least the boat's minimum depth.

route.py times and checks a route but does not find one. This script finds one:

1. Chart grid. One lattice of CELL_M (75 m) cells covers the US Salish Sea, in tiles of TILE
   cells, each painted from NOAA ENC (all US scales) and kept in .cache/pathgrid/ until a chart
   cell under it changes (tools/encupdates.py);
   the area around the start, the via points and the end is cut out of the tiles. Each cell
   takes its class from the most detailed chart scale that covers it (coarser scales
   generalize depths):
     open       depth area or dredged area at least the minimum depth (17 ft)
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
   that fails is split at the middle of its path, and the new legs are checked again. A stored
   pass line's waypoint (not a given point) is skipped where the straight leg past it passes the
   check, from a line to a line, also where two lines meet (_skip_line_points).

A start or end in shallow water (a marina) is moved to the nearest cell in deep enough water,
and the move is reported: reach it on the marked channel. If that water is a pocket closed off
from the rest of the route by shallower water (a bay behind a 9 ft entrance bar, a dredged
turning basin), the end moves on to the nearest deep enough water connected to the rest.

The result is a starting point for route.py, which adds the wind, the tidal current, the
tack/gybe boards and their depth checks. In Canadian waters (where no NOAA chart covers) the
Canadian charts (chs.py) take the place of the NOAA charts, to Desolation Sound.

CLI:  uv run -m tools.pathfinder "lat,lon,Name" ["lat,lon,Via" ...] "lat,lon,Name" [-o wps.json]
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
from . import common, safewater
from .common import (charted_m, CACHE_DIR, ENC_MAX_AGE_DAYS, distance_m, position_link, point_in_rings,
                     utf8_console, M_PER_DEG_LAT)
from .units import feet_from_metres, metres_from_feet, metres_from_nm, nm_from_metres
from .safewater import ALWAYS, BAND, NO_LIMIT, OPEN, SHOAL

CELL_M = 75                # grid cell
MARGIN_NM = 3.0            # area searched: the box around the points plus this...
MARGIN_FRAC = 0.25         # ...or this share of the box size, whichever is larger
HAZARD_M = 100             # blocked circle around a shallow sounding, rock, wreck or obstruction
CLEAR_CELLS = 4            # clearance (cells) beyond which no extra cost applies
NEAR_COST = {1: 1.5, 2: 0.6, 3: 0.25}   # extra cost per step by cells to the nearest blocked cell
BAND_COST = 2.0            # extra cost per step in a band that spans the minimum depth
SPLIT_ROUNDS = 6           # rounds of splitting failed legs
SCALES = ["enc_general", "enc_coastal", "enc_approach", "enc_harbour"]   # coarse to fine
NODATA, LAND = 0, 4         # a cell's class: these, or safewater.OPEN, BAND, SHOAL (1, 2, 3)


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
# square tiles of TILE cells. A tile is painted once (per cell size; it holds depths, so it serves every
# boat) and kept in GRID_CACHE until its charts change; a route takes the window it needs from the tiles.
LAT_REF = 48.7             # cells are cell_m east-west at this latitude (±5 % at 46.9 and 51.2 N)
TILE = 1024                # cells per tile side: 77 km at 75 m
# The lattice's north-west corner. It was at 50.5 N, 125.4 W (to Desolation Sound); widened by whole
# 75 m tiles (1 north, 3 west: to 51.19 N past Cape Caution, 128.54 W past Cape Scott) for the Discovery
# Islands, Johnstone and Queen Charlotte Straits and the west coast of Vancouver Island, so every cell
# kept its place and a tile painted before only took new numbers (row + 1, column + 3 at 75 m).
_N0, _W0, _GROW_N, _GROW_W = 50.5, -125.4, 1, 3
LAT_N = _N0 + _GROW_N * TILE * 75 / M_PER_DEG_LAT
LON_W = _W0 - _GROW_W * TILE * 75 / (M_PER_DEG_LAT * math.cos(math.radians(LAT_REF)))
LAT_S, LON_E = 46.9, -122.0
# The part painted ahead by --build and uv run -m tools.prime: the region planned and tested, to
# Desolation Sound (the tiles of the lattice before it was widened). Beyond it a tile is painted the
# first time a route needs it.
BUILT_N, BUILT_W = _N0, _W0
GRID_CACHE = CACHE_DIR / "pathgrid"     # painted tiles: local only (in .gitignore)
GRID_VERSION = 4           # bump when the painting changes, so old tiles are not used
GRID_MAX_AGE_DAYS = ENC_MAX_AGE_DAYS   # at most: repainted sooner when a chart cell under it changes (encupdates)
GRID_PAINT = 4             # raise when a tile painted before is still good enough for a plan: it falls due, and is used until painted again
GRID_CHS_DAYS = 30                     # a tile with Canadian chart cells: as long as the CHS answers (chs.OBJ_MAX_AGE_DAYS)


def lattice(cell_m: float = CELL_M) -> tuple[float, float, int, int]:
    """(dlat, dlon, rows, cols) of the region's lattice for this cell size."""
    dlat = cell_m / M_PER_DEG_LAT
    dlon = cell_m / (M_PER_DEG_LAT * math.cos(math.radians(LAT_REF)))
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


def _lines(feature) -> list[dict]:
    """ESRI paths as GeoJSON lines."""
    return [{"type": "LineString", "coordinates": p} for p in (feature.get("geometry") or {}).get("paths", []) if len(p) > 1]


def _paint(grid, shapes, all_touched):
    import numpy as np
    from rasterio.features import rasterize
    if not shapes:
        return np.zeros((grid.nrow, grid.ncol), dtype=bool)
    return rasterize(((s, 1) for s in shapes), out_shape=(grid.nrow, grid.ncol), transform=grid.transform(),
                     fill=0, dtype="uint8", all_touched=all_touched).astype(bool)


# A tile holds depths, not classes, so one painting serves every boat and minimum depth: per cell
# its base (NODATA, WATER, LAND), and in cm, the minimum depth from which it is shoal (SHOAL_CM),
# from which above it is a band (BAND_CM), and the least depth of a point hazard within HAZARD_M
# (HAZ_CM). NO_LIMIT: never; ALWAYS: at any minimum depth (a rock or obstruction of unknown depth).
WATER = OPEN


def _min_paint(grid, items, all_touched):
    """int16 cm raster: per cell the least value of the shapes touching it (NO_LIMIT where none).
    rasterize can only replace, so the shapes are drawn deepest first."""
    import numpy as np
    from rasterio.features import rasterize
    if not items:
        return np.full((grid.nrow, grid.ncol), NO_LIMIT, dtype=np.int16)
    items = sorted(items, key=lambda t: -t[1])
    return rasterize(items, out_shape=(grid.nrow, grid.ncol), transform=grid.transform(), fill=NO_LIMIT,
                     dtype="int16", all_touched=all_touched)


def noaa_polygons(grid: Grid) -> dict:
    """{(scale, layer): features} of the NOAA charts for the grid's window: coverage, depth, dredged
    and land areas of every scale (16 ENC Direct queries, 8 at a time, kept in .cache/enc/)."""
    from .anchorages import _enc_query
    env = grid.envelope()
    off = grid.dlat / 4

    def fetch(job):
        svc, suffix = job
        return job, _enc_query(svc, suffix, env, "esriGeometryEnvelope", off)

    jobs = [(s, x) for s in SCALES for x in ("Coverage_area", "Depth_Area", "Dredged_Area", "Land_Area")]
    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(fetch, jobs))


def tile_grid(ti: int, tj: int, cell_m: float = CELL_M) -> Grid:
    """The grid of tile (ti, tj) of the lattice."""
    _, _, nr, nc = lattice(cell_m)
    return Grid(ti * TILE, tj * TILE, min(TILE, nr - ti * TILE), min(TILE, nc - tj * TILE), cell_m)


def all_tiles(cell_m: float = CELL_M) -> list[tuple[int, int]]:
    """Every tile painted ahead (--build, prime): those of the lattice south and east of BUILT_N, BUILT_W."""
    dlat, dlon, nr, nc = lattice(cell_m)
    ti0 = round((LAT_N - BUILT_N) / dlat) // TILE
    tj0 = round((BUILT_W - LON_W) / dlon) // TILE
    return [(ti, tj) for ti in range(ti0, math.ceil(nr / TILE)) for tj in range(tj0, math.ceil(nc / TILE))]


def _hazard_box(grid: Grid, hm: float, box=None):
    """(south, west, north, east) of the grid, or of a box within it, widened by the blocked radius hm and two cells
    on every side: the box to ask the hazards for, as a rock just outside still blocks cells inside."""
    env = grid.envelope()
    s, w, n, e = box or (env["ymin"], env["xmin"], env["ymax"], env["xmax"])
    pad = (hm + 2 * grid.cell_m) / M_PER_DEG_LAT
    padx = pad / math.cos(math.radians(env["ymax"]))        # at the grid's north edge, where a degree is shortest
    return s - pad, w - padx, n + pad, e + padx


def _noaa_hazards(s: float, w: float, n: float, e: float):
    """(obstruction and wreck areas [(polygon, cm or ALWAYS)], point hazards [(x, y, cm or ALWAYS)]) of
    the region's hazard list (depth.hazard_layers, kept locally) in the box."""
    from . import depth as depth_mod
    area_haz = []                                 # obstruction and wreck areas of every scale: (polygon, cm or ALWAYS)
    for (svc, key), feats in depth_mod.hazards_in((s, w, n, e), ("obstruction_area", "wreck_area")).items():
        for f in feats:
            v = f["attributes"].get("VALSOU")
            area_haz += [(g, safewater.danger_cm(v)) for g in _polygons(f)]
    for feats in depth_mod.hazards_in((s, w, n, e), ("obstruction_line",)).values():          # booms, snags, dolphins in a row
        for f in feats:
            v = f["attributes"].get("VALSOU")
            area_haz += [(g, safewater.danger_cm(v)) for g in _lines(f)]
    coords = []                                   # (x, y, least depth in cm or ALWAYS)
    for (svc, key), feats in depth_mod.hazards_in((s, w, n, e),
                                                  ("sounding", "rock", "wreck_pt", "obstruction_pt")).items():
        for f in feats:
            a = f["attributes"]
            if key == "sounding":
                if a.get("Z") is None:
                    continue
                v = safewater.danger_cm(a["Z"])
            else:
                v = safewater.danger_cm(a.get("VALSOU"))
            g = f.get("geometry") or {}
            coords += [(g["x"], g["y"], v)] if "x" in g else [(q[0], q[1], v) for q in g.get("points", [])]

    return area_haz, coords


def _chs_hazard_areas(areas: list[dict]) -> list[tuple]:
    """The obstruction and wreck areas and lines among chs.depth_objects' areas, as _noaa_hazards' areas."""
    out = []
    for a in areas:
        if a.get("hazard_area"):
            v = safewater.danger_cm(a["depth"])
            out += [(g, v) for g in _polygons(a) + _lines(a)]
    return out


def _paint_hazards(grid: Grid, coords: list, area_haz: list, hm: float):
    """The least depth (cm) of the hazards within hm of each cell (NO_LIMIT where none)."""
    import numpy as np
    shape = (grid.nrow, grid.ncol)
    env = grid.envelope()
    s, n = env["ymin"], env["ymax"]
    # Each hazard blocks the cells whose centre lies within HAZARD_M plus half a cell of its cell's
    # centre, with the true cell size at its latitude (the lattice's cells narrow toward the north);
    # a cell keeps the least depth of the hazards reaching it.
    haz = np.full(shape, NO_LIMIT, dtype=np.int16)
    xy = np.array(coords, dtype=float).reshape(-1, 3)
    n_haz = len(xy)
    if n_haz:
        rows = np.floor((grid.north - xy[:, 1]) / grid.dlat).astype(np.int64)
        cols = np.floor((xy[:, 0] - grid.west) / grid.dlon).astype(np.int64)
        val = xy[:, 2].astype(np.int16)
        dy = grid.dlat * M_PER_DEG_LAT
        dxs = grid.dlon * M_PER_DEG_LAT * np.cos(np.radians(xy[:, 1]))
        rad = int(math.ceil((hm + max(dy, float(dxs.max()))) / min(dy, float(dxs.min()))))
        for dr in range(-rad, rad + 1):
            for dc in range(-rad, rad + 1):
                m = (dr * dy) ** 2 + (dc * dxs) ** 2 <= (hm + np.maximum(dy, dxs) / 2) ** 2
                r, c = rows[m] + dr, cols[m] + dc
                ok = (r >= 0) & (r < grid.nrow) & (c >= 0) & (c < grid.ncol)
                np.minimum.at(haz, (r[ok], c[ok]), val[m][ok])
    # obstruction and wreck areas of every scale, like the point hazards and as depth.check_leg reads them
    # (a foul area on the coastal chart under the harbour chart's depth areas still counts): each blocks
    # the cells within HAZARD_M of it; painted on the window widened by that radius, so an area just
    # outside still reaches in
    if area_haz:
        dy = grid.dlat * M_PER_DEG_LAT
        dx = grid.dlon * M_PER_DEG_LAT * math.cos(math.radians((n + s) / 2))
        k = int(math.ceil(hm / min(dy, dx))) + 1
        big = Grid(grid.r0 - k, grid.c0 - k, grid.nrow + 2 * k, grid.ncol + 2 * k, grid.cell_m)
        painted = _min_paint(big, area_haz, True)
        for dr in range(-k, k + 1):
            for dc in range(-k, k + 1):
                if (max(abs(dr) - 0.5, 0) * dy) ** 2 + (max(abs(dc) - 0.5, 0) * dx) ** 2 > hm ** 2:
                    continue
                part = painted[k + dr:k + dr + grid.nrow, k + dc:k + dc + grid.ncol]
                np.minimum(haz, part, out=haz)
    return haz


def _whole(grid, shapes):
    """The cells these polygons hold whole (seen at 10 x 10 points of each, 7.5 m apart)."""
    import numpy as np
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    out = np.zeros((grid.nrow, grid.ncol), dtype=bool)
    if not shapes:
        return out
    k, step = 10, 128                            # some rows at a time: a whole tile at once takes much memory
    for r0 in range(0, grid.nrow, step):
        nr = min(step, grid.nrow - r0)
        fine = rasterize(((g, 1) for g in shapes), out_shape=(nr * k, grid.ncol * k), fill=0, dtype="uint8",
                         transform=from_origin(grid.west, grid.north - r0 * grid.dlat, grid.dlon / k, grid.dlat / k))
        out[r0:r0 + nr] = fine.reshape(nr, k, grid.ncol, k).all(axis=(1, 3))
    return out


def _lay_scale(grid, d: dict, areas, charts, dangers=(), land=None, cover=None):
    """One chart scale laid over the coarser ones already in d ("base", "shoal", "band"), US and Canadian alike.
    areas: [(polygon, least, most depth)]; dangers: [(polygon or line, depth or None)] that count among them;
    charts: the polygons this scale charts; land, cover: the cells land touches and those whose centre the scale's
    charts cover (None: no land, everywhere). Within the scale the shallowest area touching the cell decides. The
    scale replaces the coarser ones where it charts the whole cell and an area holds the cell's centre; where a chart
    ends within the cell, or its areas only touch it, the stricter of this scale and the coarser counts (the rest of
    the cell may be a shoal only the coarser one shows). Returns the cells whose centre the scale charts."""
    import numpy as np
    base, shoal, band = d["base"], d["shoal"], d["band"]
    nowhere = np.zeros(base.shape, dtype=bool)
    land, cover = nowhere if land is None else land, ~nowhere if cover is None else cover
    lim = [(g, *(safewater.cm(v) for v in safewater.limits(least, most))) for g, least, most in areas]
    sc_band = _min_paint(grid, [(g, b) for g, b, _ in lim], True)
    sc_shoal = _min_paint(grid, [(g, m) for g, _, m in lim] + [(g, safewater.cm(safewater.danger_limit(v))) for g, v in dangers], True)
    full = cover & (land | _paint(grid, [g for g, _, _ in areas], False))
    part = full & ~land & (base == WATER)
    part &= ~_whole(grid, charts) if part.any() else False
    base[full] = np.where(land[full], LAND, WATER)
    over = full & ~part
    shoal[over], band[over] = sc_shoal[over], sc_band[over]
    # only touched (its centre in none of the areas, a gap between them); land stays land
    touch = ~full & (cover | (base == WATER)) & (base != LAND) & ((sc_shoal != NO_LIMIT) | (sc_band != NO_LIMIT))
    new = touch & (base == NODATA)
    base[new] = WATER
    shoal[new], band[new] = sc_shoal[new], sc_band[new]
    both = (touch & ~new) | part
    shoal[both] = np.minimum(shoal[both], sc_shoal[both])
    band[both] = np.minimum(band[both], sc_band[both])
    return full


def _no_depths(grid) -> dict:
    """A grid no chart has been laid on."""
    import numpy as np
    shape = (grid.nrow, grid.ncol)
    return {"base": np.zeros(shape, dtype=np.uint8), "shoal": np.full(shape, NO_LIMIT, dtype=np.int16),
            "band": np.full(shape, NO_LIMIT, dtype=np.int16)}


def _chs_depths(grid, areas: list[dict]) -> dict:
    """The Canadian charts' depth areas (chs.depth_objects) laid coarse to fine; an obstruction or wreck
    area counts whatever the scale of its chart."""
    import numpy as np
    d = _no_depths(grid)
    plain = [a for a in areas if not a.get("hazard_area")]
    for sc in sorted({a["scale"] for a in plain}, reverse=True):          # coarse (large number) first
        layer = [(g, a["d1"], a["d2"]) for a in plain if a["scale"] == sc for g in _polygons(a)]
        _lay_scale(grid, d, layer, [g for g, _, _ in layer])              # no coverage given: what its areas hold
    risks = [(g, safewater.cm(safewater.danger_limit(a["depth"]))) for a in areas if a.get("hazard_area")
             for g in _polygons(a) + _lines(a)]
    np.minimum(d["shoal"], _min_paint(grid, risks, True), out=d["shoal"])
    return d


def chart_depths(grid: Grid, hazard_m: float | None = None) -> dict:
    """The depths that decide each cell's class (see WATER, SHOAL_CM ...), for any minimum depth:
    {"base", "shoal", "band", "haz"} and the number of point hazards ("n"). Each cell takes them
    from the finest scale covering it that charts something there; within a scale the shallowest
    depth area, obstruction or wreck area touching the cell decides, and land touching it wins.
    Polygons from ENC Direct for the window (kept in .cache/enc/), point hazards from the region's
    list (depth.hazard_layers), blocking the cells within HAZARD_M; the Canadian charts where no NOAA
    chart covers. hazard_m: the blocked radius instead of HAZARD_M (depth.PASS_BUFFER_M in a pass's channel)."""
    hm = hazard_m or HAZARD_M
    import numpy as np
    from . import depth as depth_mod
    env = grid.envelope()
    polys = noaa_polygons(grid)
    s, w, n, e = env["ymin"], env["xmin"], env["ymax"], env["xmax"]
    # point hazards, and obstruction and wreck areas, within the blocked radius of the window too: they reach into it
    reach = _hazard_box(grid, hm)
    area_haz, coords = _noaa_hazards(*reach)
    for (svc, key), feats in depth_mod.hazards_in(reach, ("obstruction_area", "wreck_area")).items():
        polys[(svc, "Obstruction_area" if key == "obstruction_area" else "Wreck_area")] = feats
    shape = (grid.nrow, grid.ncol)
    d = _no_depths(grid)
    base, shoal, band = d["base"], d["shoal"], d["band"]
    noaa_full = np.zeros(shape, dtype=bool)       # cells whose centre a NOAA chart's area or land holds
    for svc in SCALES:
        charts = [g for f in polys[(svc, "Coverage_area")]
                  if "no coverage" not in str(f["attributes"].get("CATCOV", "")) for g in _polygons(f)]
        cov = _paint(grid, charts, False)
        if not cov.any():
            continue
        areas = [(g, f["attributes"].get("DRVAL1"), f["attributes"].get("DRVAL2"))
                 for f in polys[(svc, "Depth_Area")] + polys[(svc, "Dredged_Area")] for g in _polygons(f)]
        dangers = [(g, f["attributes"].get("VALSOU")) for x in ("Obstruction_area", "Wreck_area")
                   for f in polys.get((svc, x), []) for g in _polygons(f)]
        land = _paint(grid, [g for f in polys[(svc, "Land_Area")] for g in _polygons(f)], True)
        noaa_full |= _lay_scale(grid, d, areas, charts, dangers, land, cov)

    # Where no NOAA chart covers (base still NODATA), the Canadian charts (chs.py): their depth areas
    # coarse to fine, their land, and their soundings, rocks, wrecks and obstructions as hazards.
    from . import chs
    if n > chs.REGION[0] and s < chs.REGION[2] and e > chs.REGION[1] and w < chs.REGION[3]:
        ccl = chs.grid_classes(s, w, n, e, grid.nrow, grid.ncol, grid.dlat, grid.dlon)
        if ccl is not None:
            ca = (base == NODATA) & ((ccl == chs.WATER) | (ccl == chs.LAND))
            if ca.any():
                grid.canadian = True             # tile kept GRID_CHS_DAYS: the catalogue lists NOAA cells only
                rr, cc = ca.any(axis=1).nonzero()[0], ca.any(axis=0).nonzero()[0]
                r0, r1, c0, c1 = int(rr.min()), int(rr.max()) + 1, int(cc.min()), int(cc.max()) + 1
                north_c, west_c = grid.north - r0 * grid.dlat, grid.west + c0 * grid.dlon
                nr_, nc_ = r1 - r0, c1 - c0
                try:
                    south_c, east_c = north_c - nr_ * grid.dlat, west_c + nc_ * grid.dlon
                    objs = chs.depth_objects(*_hazard_box(grid, hm, (south_c, west_c, north_c, east_c)))
                    ca_d = _chs_depths(Grid(grid.r0 + r0, grid.c0 + c0, nr_, nc_, grid.cell_m), objs[0])
                except Exception as ex:          # CHS service down: Canadian water stays blocked
                    grid.partial = f"Canadian charts not available ({str(ex)[:80]})"
                    ca_d, objs = None, ([], [])
                m = ca[r0:r1, c0:c1]
                if ca_d is None:
                    base[r0:r1, c0:c1][m] = LAND
                else:                            # water no depth area covers is closed, as land is
                    ca_d["base"][(ca_d["base"] != WATER) | (ccl[r0:r1, c0:c1] == chs.LAND)] = LAND
                    for k, whole in (("base", base), ("shoal", shoal), ("band", band)):
                        whole[r0:r1, c0:c1][m] = ca_d[k][m]

                def ours(x, y):  # where no NOAA chart holds the cell (gaps between its areas too): there NOAA rules
                    r, c = grid.cell(y, x)
                    return not grid.inside(r, c) or not noaa_full[r, c]
                coords += [(h["x"], h["y"], safewater.danger_cm(h["depth"])) for h in objs[1] if ours(h["x"], h["y"])]
                area_haz += [(g, v) for g, v in _chs_hazard_areas(objs[0])
                             if any(ours(p[0], p[1]) for p in (g["coordinates"][0] if g["type"] == "Polygon" else g["coordinates"]))]

    haz = _paint_hazards(grid, coords, area_haz, hm)
    n_haz = len(coords)
    return {"base": base, "shoal": shoal, "band": band, "haz": haz, "n": n_haz}


def classify(d: dict, min_m: float):
    """(cls, hazard) for a minimum depth from a tile's or window's depths (chart_depths): land,
    no data, shoal where the minimum is at least the cell's shoal depth, band where it is over its
    band depth, else open; hazard where a point hazard within HAZARD_M is shallower than it."""
    import numpy as np
    m, base = charted_m(min_m), d["base"]
    cls = np.where(base == WATER, safewater.classes(d["band"], d["shoal"], m), base).astype(np.uint8)
    return cls, safewater.dangers_block(d["haz"], m)


def chart_grid(grid: Grid, min_m: float):
    """(cls, hazard, n) of a grid for one minimum depth (chart_depths, then classify)."""
    d = chart_depths(grid)
    cls, hazard = classify(d, min_m)
    return cls, hazard, d["n"]


def _tile_file(ti: int, tj: int, cell_m: float):
    return GRID_CACHE / f"v{GRID_VERSION}_{cell_m:g}m_{HAZARD_M:g}h_{ti}_{tj}.npz"


_tile_pruned = False
DEPTH_KEYS = ("base", "shoal", "band", "haz")


def tile_due(ti: int, tj: int, cell_m: float = CELL_M) -> bool:
    """True if the tile is not painted, or painted before a change of its charts (encupdates.fresh,
    one day later than the answers it was painted from; a tile with Canadian chart cells after
    GRID_CHS_DAYS, or of an older GRID_PAINT)."""
    return tile_due_since(ti, tj, cell_m) is not None


def tile_due_since(ti: int, tj: int, cell_m: float = CELL_M) -> tuple[float, float, float] | None:
    """(painted, fell due, refresh interval in days), all epoch s but the last, of a tile due; None
    while current; (now, now, GRID_MAX_AGE_DAYS) for one not painted."""
    import time
    import numpy as np
    from . import encupdates
    path = _tile_file(ti, tj, cell_m)
    try:
        mt = path.stat().st_mtime
        with np.load(path) as z:
            canadian = "canadian" in z.files and bool(z["canadian"])
            paint = int(z["paint"]) if "paint" in z.files else 1
    except (OSError, ValueError):
        return time.time(), time.time(), GRID_MAX_AGE_DAYS
    _, _, nr, nc = lattice(cell_m)
    e = Grid(ti * TILE, tj * TILE, min(TILE, nr - ti * TILE), min(TILE, nc - tj * TILE), cell_m).envelope()
    since = encupdates.due_since(mt, (e["ymin"], e["xmin"], e["ymax"], e["xmax"]), settle_days=1)
    if since is not None:
        return mt, since, encupdates.MAX_DAYS
    if canadian and time.time() - mt >= GRID_CHS_DAYS * 86400:
        return mt, mt + GRID_CHS_DAYS * 86400, GRID_CHS_DAYS
    if paint < GRID_PAINT:
        return mt, time.time(), GRID_CHS_DAYS
    return None


def tile(ti: int, tj: int, cell_m: float, log=print) -> dict:
    """The depths of one tile (chart_depths): from GRID_CACHE unless due (tile_due), else painted now
    (chart polygons for the tile, hazards from the region's list) and kept; in a plan a due tile kept
    is used and left to the background download (common.want_refresh). The same tile serves every
    boat: the classes for its minimum depth come from classify."""
    import time
    import numpy as np
    from . import depth as depth_mod
    global _tile_pruned
    GRID_CACHE.mkdir(parents=True, exist_ok=True)
    if not _tile_pruned and not common.PLAN:   # old tiles (and tiles of an older painting) go; not in a plan
        _tile_pruned = True
        for f in GRID_CACHE.glob("*.npz"):
            try:
                if (time.time() - f.stat().st_mtime > common.STORED_KEEP * GRID_MAX_AGE_DAYS * 86400   # kept to fall back on
                        or not f.name.startswith(f"v{GRID_VERSION}_")):
                    f.unlink()
            except OSError:
                pass
    path = _tile_file(ti, tj, cell_m)
    due = tile_due_since(ti, tj, cell_m)
    if due is None or (common.PLAN and path.exists()):   # a plan uses a due tile as kept: the background paints it
        try:
            with np.load(path) as z:
                out = {k: z[k] for k in DEPTH_KEYS}
            if due is not None:
                common.want_refresh("tile", f"{ti},{tj},{cell_m:g}")
                common.used_due("the path finder's chart tiles", *due)
            return out
        except (OSError, ValueError, KeyError):
            pass
    _, _, nr, nc = lattice(cell_m)
    g = Grid(ti * TILE, tj * TILE, min(TILE, nr - ti * TILE), min(TILE, nc - tj * TILE), cell_m)
    log(f"painting chart tile {ti},{tj} ({g.nrow} x {g.ncol} cells of {cell_m:g} m; kept until its charts change) ...")
    stale_before = common.STALE_USED
    try:
        d = chart_depths(g)
    except Exception as ex:                      # the chart server down: the tile painted before, though due
        try:
            with np.load(path) as z:
                old = {k: z[k] for k in DEPTH_KEYS}
        except (OSError, ValueError, KeyError):
            raise (depth_mod.charts_down(ex) if isinstance(ex, common.SERVER_DOWN) else ex) from ex
        common.stale_used("the path finder's chart tiles", path.stat().st_mtime, "NOAA chart server")
        log(f"chart tile {ti},{tj}: could not be painted again ({str(ex)[:80]}); the tile painted before is used")
        return old
    if getattr(g, "partial", None):              # not kept: painted again once the CHS service answers
        log(f"chart tile {ti},{tj}: {g.partial}; Canadian water counts as land, tile not kept")
        return {k: d[k] for k in DEPTH_KEYS}
    if common.STALE_USED > stale_before:         # painted from answers out of date: painted again next time
        log(f"chart tile {ti},{tj}: painted from chart answers kept past their refresh; tile not kept")
        return {k: d[k] for k in DEPTH_KEYS}
    common.save_npz(path, **{k: d[k] for k in DEPTH_KEYS}, canadian=np.array(bool(getattr(g, "canadian", False))),
                    paint=np.array(GRID_PAINT if depth_mod.hazards_whole() else GRID_PAINT - 1))
    return {k: d[k] for k in DEPTH_KEYS}


def build_tiles(cell_m: float = CELL_M, log=print) -> tuple[int, int, list]:
    """Paints every tile of the region painted ahead (BUILT_N, BUILT_W) that is due (tile_due), so no
    plan there waits for painting.
    Returns (painted, current, partial tiles as "ti,tj")."""
    import time
    painted, current, partial = 0, 0, []
    for ti, tj in all_tiles(cell_m):           # tiles north and west of BUILT_N, BUILT_W: painted when a route needs them
        if not tile_due(ti, tj, cell_m):
            current += 1
            continue
        t0 = time.time()
        tile(ti, tj, cell_m, log)
        if tile_due(ti, tj, cell_m):              # not kept: its Canadian part could not be read
            partial.append(f"{ti},{tj}")
        else:
            painted += 1
        log(f"  tile {ti},{tj}: {time.time() - t0:.0f} s")
    return painted, current, partial


def window_depths(grid: Grid, log=print) -> dict:
    """The depths (chart_depths) of the grid's window, put together from the tiles it overlaps."""
    import numpy as np
    shape = (grid.nrow, grid.ncol)
    out = {"base": np.zeros(shape, dtype=np.uint8)}
    for k in ("shoal", "band", "haz"):
        out[k] = np.full(shape, NO_LIMIT, dtype=np.int16)
    r1, c1 = grid.r0 + grid.nrow, grid.c0 + grid.ncol
    for ti in range(grid.r0 // TILE, (r1 - 1) // TILE + 1):
        for tj in range(grid.c0 // TILE, (c1 - 1) // TILE + 1):
            t = tile(ti, tj, grid.cell_m, log)
            a0, a1 = max(grid.r0, ti * TILE), min(r1, ti * TILE + t["base"].shape[0])
            b0, b1 = max(grid.c0, tj * TILE), min(c1, tj * TILE + t["base"].shape[1])
            if a1 <= a0 or b1 <= b0:
                continue
            for k in DEPTH_KEYS:
                out[k][a0 - grid.r0:a1 - grid.r0, b0 - grid.c0:b1 - grid.c0] = \
                    t[k][a0 - ti * TILE:a1 - ti * TILE, b0 - tj * TILE:b1 - tj * TILE]
    _channel_hazards(grid, out, log)
    return out


def charted_depths_ft(points: list[tuple[float, float]]) -> list[float | None]:
    """The charted depth (feet: the shallow edge of the depth area) of the chart tiles' cells at the points;
    0 where an area without a least depth may be dry; None on land, without a chart or outside the region."""
    whole, out = Grid(0, 0, *lattice(CELL_M)[2:], CELL_M), []
    tiles: dict = {}
    for lat, lon in points:
        r, c = whole.cell(lat, lon)
        if not whole.inside(r, c):
            out.append(None)
            continue
        k = (r // TILE, c // TILE)
        if k not in tiles:
            tiles[k] = tile(*k, CELL_M, log=lambda m: None)
        t, i, j = tiles[k], r - k[0] * TILE, c - k[1] * TILE
        cm = int(t["band"][i, j])
        out.append(None if t["base"][i, j] != WATER or cm == NO_LIMIT else 0.0 if cm == ALWAYS else feet_from_metres(cm / 100))
    return out


def channel_hazards(grid: Grid, hm: float):
    """The hazards painted at radius hm on a grid (as chart_depths does, from the local lists only: NOAA's
    hazard list, and the Canadian charts' soundings, rocks, wrecks and obstructions everywhere in the box,
    the stricter where both charts reach). -> (the painting, whether the Canadian hazards could be read)."""
    from . import chs
    whole = True
    env = grid.envelope()
    s, w, n, e = env["ymin"], env["xmin"], env["ymax"], env["xmax"]
    reach = _hazard_box(grid, hm)
    area_haz, coords = _noaa_hazards(*reach)
    if n > chs.REGION[0] and s < chs.REGION[2] and e > chs.REGION[1] and w < chs.REGION[3]:
        try:
            areas, hz = chs.depth_objects(*reach)
        except Exception:                        # the CHS server down: not to be kept as if there were none
            areas, hz, whole = [], [], False
        coords += [(h["x"], h["y"], safewater.danger_cm(h["depth"])) for h in hz]
        area_haz += _chs_hazard_areas(areas)
    return _paint_hazards(grid, coords, area_haz, hm), whole


def _channel_hazards(grid: Grid, out: dict, log=print) -> None:
    """In the channel of every stored line (depth.pass_corridors: within depth.PASS_CORRIDOR_M of it) the
    point hazards block only depth.PASS_BUFFER_M around them, not HAZARD_M: the channel's own "haz"
    painted again at that radius (channel_hazards of the channel's box, kept in GRID_CACHE next to the tiles
    and painted again when a tile under it is newer) replaces the tiles' there. One painted without its
    Canadian hazards (the CHS server down) is not kept: the older painting is used, or else the tiles' own
    values, at the wider HAZARD_M, stay in that channel."""
    import hashlib
    import os
    import numpy as np
    from . import depth as depth_mod
    hm = depth_mod.PASS_BUFFER_M
    r1, c1 = grid.r0 + grid.nrow, grid.c0 + grid.ncol
    for name, line, (s, w, n, e) in depth_mod.pass_corridors():
        try:
            sub = Grid.around(s, w, n, e, grid.cell_m)
        except LookupError:
            continue
        a0, a1 = max(grid.r0, sub.r0), min(r1, sub.r0 + sub.nrow)
        b0, b1 = max(grid.c0, sub.c0), min(c1, sub.c0 + sub.ncol)
        if a1 <= a0 or b1 <= b0:
            continue
        key = hashlib.sha1(json.dumps([name, line]).encode()).hexdigest()[:12]
        f = GRID_CACHE / f"v{GRID_VERSION}_{grid.cell_m:g}m_{hm:g}h_channel_{key}.npz"
        tiles = [_tile_file(ti, tj, grid.cell_m) for ti in range(sub.r0 // TILE, (sub.r0 + sub.nrow - 1) // TILE + 1)
                 for tj in range(sub.c0 // TILE, (sub.c0 + sub.ncol - 1) // TILE + 1)]
        newest = max((t.stat().st_mtime for t in tiles if t.exists()), default=0)
        patch = old = None
        if f.exists():
            try:
                with np.load(f) as z:
                    old = z["haz"]
            except (OSError, ValueError, KeyError):
                old = None
            if old is not None and old.shape != (sub.nrow, sub.ncol):
                old = None
            if f.stat().st_mtime >= newest:
                patch = old
        if patch is None:
            patch, whole = channel_hazards(sub, hm)
            if not whole:
                log(f"  {name}: the Canadian charts' rocks could not be read; "
                    + ("the channel as painted before is used" if old is not None else "its channel keeps the 100 m from hazards"))
                patch = old
        if patch is None:
            continue
        if patch is not old:
            rr, cc = np.mgrid[0:sub.nrow, 0:sub.ncol]
            lat = sub.north - (rr + 0.5) * sub.dlat
            lon = sub.west + (cc + 0.5) * sub.dlon
            k = math.cos(math.radians(line[0][0]))
            X, Y = (lon - line[0][1]) * M_PER_DEG_LAT * k, (lat - line[0][0]) * M_PER_DEG_LAT
            off = np.full(X.shape, np.inf)
            for (p1, q1), (p2, q2) in zip(line, line[1:]):
                x1, y1 = (q1 - line[0][1]) * M_PER_DEG_LAT * k, (p1 - line[0][0]) * M_PER_DEG_LAT
                x2, y2 = (q2 - line[0][1]) * M_PER_DEG_LAT * k, (p2 - line[0][0]) * M_PER_DEG_LAT
                L2 = (x2 - x1) ** 2 + (y2 - y1) ** 2 or 1.0
                t = np.clip(((X - x1) * (x2 - x1) + (Y - y1) * (y2 - y1)) / L2, 0, 1)
                off = np.minimum(off, np.hypot(X - x1 - t * (x2 - x1), Y - y1 - t * (y2 - y1)))
            patch = np.where(off <= depth_mod.PASS_CORRIDOR_M, patch, np.iinfo(np.int16).min).astype(np.int16)
            common.save_npz(f, haz=patch)
            log(f"  {name}: channel painted at {hm:g} m from hazards")
        part = patch[a0 - sub.r0:a1 - sub.r0, b0 - sub.c0:b1 - sub.c0]
        view = out["haz"][a0 - grid.r0:a1 - grid.r0, b0 - grid.c0:b1 - grid.c0]
        inside = part != np.iinfo(np.int16).min          # outside the channel: the tiles' value stays
        view[inside] = part[inside]
        out.setdefault("channel", np.zeros(out["haz"].shape, dtype=bool))
        out["channel"][a0 - grid.r0:a1 - grid.r0, b0 - grid.c0:b1 - grid.c0] |= inside


def window(grid: Grid, min_m: float, pass_m: float, log=print):
    """(cls, hazard) of the grid's window for a minimum depth (window_depths, then classify); in the
    passes' channels for the boat's pass depth (draft + pass margin) where that is less."""
    d = window_depths(grid, log)
    cls, hazard = classify(d, min_m)
    ch = d.get("channel")
    if ch is not None and ch.any() and pass_m < min_m:
        c2, h2 = classify(d, pass_m)
        cls[ch], hazard[ch] = c2[ch], h2[ch]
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


def astar(dist, band, start, goal, line=None):
    """Cheapest path of cells from start to goal, or None. Each cell is one number (row × width +
    column, in a grid with a border of blocked cells, so no edge checks), its step cost worked out
    once beforehand. On a grid of 8 moves many staircase paths cost the same (south, then southwest
    is as long as south-southwest all the way): among equally cheap paths the one nearest the straight
    line from start to goal is taken (the user's rule, 2026-12-19), so straighten() can make it one
    leg where the water allows, rather than a bend far from the obstacle. For that the estimate of
    the cost still to go is the octile distance (the cheapest on this grid, equal along every tied
    path, where the straight-line distance favours some of them), and the heap orders equal costs
    (to 1e-6) by the distance off that line, then the longer way made. line: per cell 0
    (not on a stored line), 1 (on a line, usable anyway) or 2 (opened only by the line); no step
    joins a 2 to a 0, so the cells a line opens are entered and left only along the line, at a
    cell the search could use without it (open_lines). A step onto a line's cell costs its length
    only, without the near-land and band costs: the line was checked when it was written, so the
    path follows it rather than a parallel way a cell or two off, which would join it beside the
    hazards the line keeps clear of (a join between neighbouring cells can't be split)."""
    import numpy as np
    n, m = dist.shape
    M = m + 2
    lf = only = None
    if line is not None and line.any():
        a = np.zeros((n + 2, M), dtype=np.uint8)
        a[1:-1, 1:-1] = line
        lf = a.tobytes()
        only = bool((line == 2).any())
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
    sr, sc = start[0] + 1, start[1] + 1
    ldr, ldc = gr - sr, gc - sc                             # the straight line start -> goal
    lnorm = math.hypot(ldr, ldc) or 1.0
    D2 = math.sqrt(2) - 2                                   # octile: max + (sqrt 2 - 1) min = a + b + D2 min

    def h(r, c):
        a, b = abs(r - gr), abs(c - gc)
        return a + b + D2 * (a if a < b else b)

    def off_line(r, c):
        return round(abs(ldr * (c - sc) - ldc * (r - sr)) / lnorm, 3)

    g = [1e18] * len(code)                                  # cost so far, per cell (a list: faster than a dict)
    g[s0] = 0.0
    came = {}
    push, pop = heapq.heappush, heapq.heappop
    heap = [(round(h(sr, sc), 6), 0.0, 0.0, s0)]
    while heap:
        f, _, ngs, cur = pop(heap)
        gs = -ngs
        if cur == gi:
            path = [cur]
            while cur in came:
                cur = came[cur]
                path.append(cur)
            return [(i // M - 1, i % M - 1) for i in reversed(path)]
        if gs > g[cur]:
            continue
        r, c = divmod(cur, M)
        here = lf[cur] if lf is not None else 0
        for off, dr, dc, w in moves:
            nx = cur + off
            k = code[nx]
            if not k:
                continue
            if only and (here == 2 and not lf[nx] or lf[nx] == 2 and not here):
                continue                                    # onto or off a line's own cells only along the line
            ng = gs + w * (1.0 if lf is not None and lf[nx] else step[k])
            if ng < g[nx] - 1e-9:
                g[nx] = ng
                came[nx] = cur
                push(heap, (round(ng + h(r + dr, c + dc), 6), off_line(r + dr, c + dc), -ng, nx))
    return None


def _line_cells(a, b):
    """(rows, columns) of every cell the straight line from the centre of cell a to that of b passes
    through, as arrays (a cell may come twice); a cell it only touches at a corner is not one. In whole
    numbers, so exact: along the longer side one step per cell, where the line, no steeper than 45°,
    is in one or two cells across."""
    import numpy as np
    dr, dc = b[0] - a[0], b[1] - a[1]
    along, across = max(abs(dr), abs(dc)), min(abs(dr), abs(dc))
    if along == 0:
        return np.array([a[0]]), np.array([a[1]])
    k = np.arange(along + 1)
    first = np.maximum((across * (2 * k - 1) + along) // (2 * along), 0)               # where it enters step k ...
    last = np.minimum((across * (2 * k + 1) + along - 1) // (2 * along), across)       # ... and where it leaves it
    k, off = np.concatenate((k, k)), np.concatenate((first, last))
    r, c = (k, off) if abs(dr) >= abs(dc) else (off, k)
    return a[0] + (r if dr >= 0 else -r), a[1] + (c if dc >= 0 else -c)


TURN_COST_CELLS = 2.0      # straighten: a waypoint costs this many cells (150 m) of distance
CANDIDATE_STEP = 4         # straighten: every 4th path cell (300 m) is a candidate waypoint, besides the greedy ones


def _greedy(path, dist, band, lookahead):
    """The farthest-reach waypoints: from each one, the farthest later path cell it sees (_sees)."""
    keep = [0]
    i = 0
    while i < len(path) - 1:
        best, need, has_band = i + 1, max(1, int(dist[path[i]])), bool(band[path[i]])
        for j in range(i + 1, len(path)):
            need = min(need, int(dist[path[j]]))
            has_band = has_band or bool(band[path[j]])
            if _sees(path[i], path[j], dist, band, need, has_band):
                best = j
            elif j - best > lookahead:
                break
        keep.append(best)
        i = best
    return keep


def _sees(a, b, dist, band, need, has_band) -> bool:
    """Whether every cell the straight line a-b passes through (_line_cells) has at least `need`
    clearance and, unless has_band, is no band cell."""
    rr, cc = _line_cells(a, b)
    if dist[rr, cc].min() < need:
        return False
    return has_band or not band[rr, cc].any()


def straighten(path, dist, band, lookahead=60):
    """Indexes into path of the waypoints: the legs, each a straight line between two path cells with
    no less clearance than the path has between them and no band cells unless the path crosses one
    too (_sees), with the least total length plus TURN_COST_CELLS per waypoint (the user, 2026-12-23:
    the farthest reach from each waypoint, _greedy, can overshoot a headland's turn and need a dog-leg
    back, as off Point Wells to Possession Point). Candidates: every CANDIDATE_STEP-th path cell and the
    greedy waypoints, so the result is never longer than the greedy one; a candidate looks ahead until
    `lookahead` cells pass with none seen."""
    import math
    greedy = _greedy(path, dist, band, lookahead)
    n = len(path)
    if n <= 2:
        return greedy
    cand = sorted(set(range(0, n, CANDIDATE_STEP)) | set(greedy) | {n - 1})
    pos = {c: k for k, c in enumerate(cand)}
    # running minimum clearance and band along the path, for any stretch i..j
    clr = [int(dist[p]) for p in path]
    bnd = [bool(band[p]) for p in path]
    cost = [math.inf] * len(cand)
    prev = [-1] * len(cand)
    cost[0] = 0.0
    nxt = {a: b for a, b in zip(greedy, greedy[1:])}
    for ki, i in enumerate(cand):
        if cost[ki] == math.inf:
            continue
        need, has_band, last = max(1, clr[i]), bnd[i], i
        j_prev = i
        for kj in range(ki + 1, len(cand)):
            j = cand[kj]
            for x in range(j_prev + 1, j + 1):
                need = min(need, clr[x])
                has_band = has_band or bnd[x]
            j_prev = j
            if j - last > lookahead and nxt.get(i) != j:
                if j > nxt.get(i, -1):
                    break
                continue
            if nxt.get(i) == j or _sees(path[i], path[j], dist, band, need, has_band):
                last = j
                c = cost[ki] + math.hypot(path[j][0] - path[i][0], path[j][1] - path[i][1]) + TURN_COST_CELLS
                if c < cost[kj]:
                    cost[kj], prev[kj] = c, ki
    if cost[-1] == math.inf:                       # cannot happen (the greedy chain is a candidate path)
        keep = greedy
    else:
        keep, k = [], len(cand) - 1
        while k >= 0:
            keep.append(cand[k])
            k = prev[k]
        keep.reverse()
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
            if _sees(path[a], path[b], dist, band, max(1, need - 1), has_band):
                del keep[k]
                changed = True
            else:
                k += 1
    return keep


# ================================================================ waypoints

NAME_NM = 1.0              # a waypoint is named after a charted land name this close


def land_names(grid) -> list[tuple[str, list, float]]:
    """Named land areas (points, bluffs, islands) in the box: (name, vertices, size). Fetched
    for the whole region (one query per scale, kept in .cache/enc/ until the charts change), not per route."""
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
        d = nm_from_metres(min(distance_m(lat, lon, y, x) for x, y in pts[::max(1, len(pts) // 400)]))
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




LINE_GAP = 3                 # cells off a stored line that still count as following it


def open_lines(grid, dist, need: float) -> dict:
    """The stored lines through the passes (.cache/passes.json "line": waypoints checked when they were
    written) opened in the grid: every cell a line runs through becomes water for the search, so a
    pass narrower than a cell is not closed. {cell: (pass name, line points, position along the line)};
    no chart is read for it. A line opens only if the depth it keeps at MLLW (line_depth_ft) is at least
    `need` (ft: the boat's draft + pass margin), or the pass has a least depth (least_depth_ft), whose tide route.py
    checks at passing."""
    passes = common.records("passes")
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


UNCHARTED_SHUT = ("fixed bridge", "footbridge")   # chart CATBRG of a bridge with no clearance taken as not passable


def low_crossings(grid, air: float, log=print):
    """Cells under a fixed bridge or overhead cable a boat of this air draft (ft) can't pass at any tide from MLLW up:
    its clearance (the chart's, or the pilot's in .cache/bridges.json where lower) + (MHW − 0 ft) − the
    6 ft bridge margin (tides.BRIDGE_MARGIN_FT), the clearance route.py works out at mean lower low water,
    under the air draft (above the locks the lakes' level: clearance − 6 ft; a floating bridge: left open).
    Left open: a span that opens, or any crossing with a chart entry or pilot record within 300 m that
    opens, and a cable with no clearance charted; route.py's Bridge Height table and warnings deal with those.
    A floating bridge (Hood Canal Bridge): its pontoons closed, as nothing passes under them; its opening span
    open, and its fixed spans where the clearance less 3 ft is enough. Closed whatever its clearance: a structure with no
    way under it at all (bridges.json no_passage, matched by its chart name: the SR 520 floating bridge and
    its west approach, a gangway), and a fixed bridge or footbridge with no clearance on any scale and no
    pilot figure or opening span within 300 m (UNCHARTED_SHUT: roads and paths over creeks and lagoon
    outlets, gangways). Returns (mask, [(name, why, GeoJSON geometry, lat, lon)])."""
    import numpy as np
    from . import depth, tides
    from .route import BRIDGE_MATCH_M, NO_PASSAGE_M, _opens, bridge_records
    env = grid.envelope()
    pad = BRIDGE_MATCH_M / 111_000
    feats = []
    for (scale, key), layer in depth.clearance_features().items():
        for f in layer:
            x0, y0, x1, y1 = f["bbox"]
            if x1 < env["xmin"] or x0 > env["xmax"] or y1 < env["ymin"] or y0 > env["ymax"]:
                continue
            a = f["raw"]["attributes"]
            clr = depth.charted_clearance(key, a)
            f["scale"] = scale                       # "chs": a Canadian chart's, above HHWLT
            feats.append((key, f, None if clr is None else feet_from_metres(clr), a.get("CATBRG") or ""))
    records = bridge_records()

    def near(f, la, lo):
        x0, y0, x1, y1 = f["bbox"]
        return x0 - pad * 1.5 <= lo <= x1 + pad * 1.5 and y0 - pad <= la <= y1 + pad

    floats = lambda r: r.get("reference") == "floating" or "pontoon" in (r.get("kind") or "")
    afloat = [f for key, f, clr, cat in feats if key != "cable" and "pontoon" in cat and clr is None and f["kind"] in ("line", "polygon")]
    fine = [f for f in afloat if f["scale"] == "enc_harbour"]
    items, gaps = [], []                           # (name, why closed, geometry); the spans open through pontoons
    for key, f, clr, cat in feats:
        cy, cx = (f["bbox"][1] + f["bbox"][3]) / 2, (f["bbox"][0] + f["bbox"][2]) / 2
        name = f["raw"]["attributes"].get("OBJNAM")
        shut = next((r for r in records if r.get("no_passage") and name and r.get("chart_name") == name and any(
            distance_m(la, lo, cy, cx) <= NO_PASSAGE_M for la, lo in r["at"])), None) if key != "cable" else None
        if shut and f["kind"] in ("line", "polygon"):     # no way under it at all (bridges.json no_passage)
            if not any(i[0] == shut["name"] for i in items):
                log(f"{shut['name']}: no way under it: closed")
            items.append((shut["name"], f"no way under it: {shut['no_passage']}", _geojson(f), cy, cx))
            continue
        recs = [r for r in records if not r.get("no_passage") and any(near(f, la, lo) for la, lo in r["at"])] if key != "cable" else []
        if any(g is f for g in afloat):            # pontoons, as the harbour chart draws them where it does
            if f["scale"] == "enc_harbour" or not any(g["bbox"][0] <= f["bbox"][2] and g["bbox"][2] >= f["bbox"][0]
                                                      and g["bbox"][1] <= f["bbox"][3] and g["bbox"][3] >= f["bbox"][1] for g in fine):
                items.append((f"{name or 'a floating bridge'}, pontoons", "floating pontoons, no way under them", _geojson(f), cy, cx))
            continue
        if key != "cable" and f["scale"] == "enc_harbour" and f["kind"] == "polygon" and any(floats(r) for r in recs):
            if _opens(cat):
                gaps.append(_geojson(f))
            elif clr is not None:                  # a fixed span of the floating bridge: the same at every tide
                best = min([clr] + [r["closed_ft"] for r in recs if r.get("closed_ft") is not None]) - tides.SWELL_CHART_FT
                if best > air:
                    gaps.append(_geojson(f))
                else:
                    items.append((recs[0]["name"], f"{best:.0f} ft at every tide, under the air draft of {air:g} ft", _geojson(f), cy, cx))
                continue
        if (clr is None and key != "cable" and f["kind"] in ("line", "polygon") and cat in UNCHARTED_SHUT
                and not any(r.get("closed_ft") is not None or _opens(r.get("kind")) or r.get("reference") == "floating"
                            or "pontoon" in (r.get("kind") or "") for r in recs)
                and not any(g is not f and (c2 is not None or _opens(c)) and near(f, (g["bbox"][1] + g["bbox"][3]) / 2,
                                                                                   (g["bbox"][0] + g["bbox"][2]) / 2)
                            for _, g, c2, c in feats)):
            # a fixed bridge or footbridge with no clearance on any scale, no pilot figure and no opening span
            # within 300 m: a road or path over a creek, a lagoon's outlet, a gangway; taken as not passable
            items.append((name or f"a fixed {'footbridge' if 'foot' in cat else 'bridge'} at {cy:.4f}, {cx:.4f}",
                          "fixed, with no clearance charted", _geojson(f), cy, cx))
            continue
        if clr is None or clr - tides.BRIDGE_MARGIN_FT >= air or f["kind"] not in ("line", "polygon"):
            continue
        if key != "cable" and (_opens(cat) or any(_opens(r.get("kind")) or r.get("reference") == "floating"
                                                   or "pontoon" in (r.get("kind") or "") for r in recs)):
            continue
        if key != "cable" and any(k != "cable" and g is not f and _opens(c) and near(f, (g["bbox"][1] + g["bbox"][3]) / 2,
                                                                                    (g["bbox"][0] + g["bbox"][2]) / 2)
                                  for k, g, _, c in feats):
            continue                                   # an opening span charted beside it (another scale)
        low = min([clr] + [r["closed_ft"] for r in recs if r.get("closed_ft") is not None])
        ref = recs[0].get("reference", "MHW") if recs else ("HHWLT" if f.get("scale") == "chs" else "MHW")
        if ref == "lake":
            best = low - tides.BRIDGE_MARGIN_FT
        elif ref == "HHWLT":                         # Canadian: above HHWLT, the tide from chart datum up
            try:
                best = low + tides.bridge_datum(cy, cx, "HHWLT")["HHWLT"] - tides.BRIDGE_MARGIN_FT
            except (LookupError, *common.SERVER_DOWN):
                continue
        else:
            try:
                best = low + tides.bridge_datum(cy, cx, "MHW")["MHW"] - tides.BRIDGE_MARGIN_FT
            except (LookupError, *common.SERVER_DOWN):
                continue                               # no datum found: route.py says to work it out by hand
        if best >= air:
            continue
        label = (recs[0].get("name") if recs else None) or f["raw"]["attributes"].get("OBJNAM") or f"{'a cable' if key == 'cable' else 'a bridge'} at {cy:.4f}, {cx:.4f}"
        why = f"{low:.0f} ft, at most {best:.0f} ft at {'chart datum' if ref == 'HHWLT' else 'MLLW'}, under the air draft of {air:g} ft"
        if not any(i[0] == label for i in items):
            log(f"{label}: {why}: closed")
        items.append((label, why, _geojson(f), cy, cx))
    mask = _paint(grid, [i[2] for i in items], all_touched=True)
    if gaps:                                       # the cells of an open span stay open though a pontoon touches them
        mask &= ~_paint(grid, gaps, all_touched=True)
    return mask, items


class NoRoute(LookupError):
    """No route is possible: a point lies behind a bridge the boat can't pass."""


def _bridge_cut(grid, cls, low, items, pairs):
    """The first pair of cells (given point, cell to reach) that water of any depth joins only through a
    crossing closed for the boat: (index into pairs, [(name, why)] of the crossings around the cut-off
    water), or None. Water of any depth, not only deep enough water, so a shallow lagoon behind a road
    bridge counts as behind the bridge, not as shallow."""
    import numpy as np
    water = (cls != LAND) & (cls != NODATA)
    shut, _ = water_labels((water & ~low).astype(np.uint8))
    both, _ = water_labels(water.astype(np.uint8))
    for k, (a, b) in enumerate(pairs):
        a = nearest_water(water.astype(np.uint8), *a, 4)
        b = nearest_water(water.astype(np.uint8), *b, 4)
        if a is None or b is None or shut[a] == shut[b] or both[a] != both[b] or not shut[a] or not shut[b]:
            continue
        side = shut == (shut[a] if (shut == shut[a]).sum() <= (shut == shut[b]).sum() else shut[b])
        edge = side.copy()                       # the cut-off water and one cell round it
        edge[1:] |= side[:-1]; edge[:-1] |= side[1:]; edge[:, 1:] |= edge[:, :-1].copy(); edge[:, :-1] |= edge[:, 1:].copy()
        found = []
        for name, why, geom, *at in items:
            if (name, why) not in [x[:2] for x in found] and (_paint(grid, [geom], all_touched=True) & edge).any():
                found.append((name, why, at))
        return k, found
    return None


FINE_CELL_M = 5            # the cut-off test around a moved point: small enough for a lagoon outlet under a road


def _behind_bridge_fine(p, target, items):
    """[(name, why)] of the closed crossings that cut the charted water at p off from the cell the route
    starts or ends in (target, lat/lon), on a FINE_CELL_M grid of the box around both: land of the most
    detailed chart covering each cell (a cell counts as land when its centre is; a lake, river or canal
    charted on the land counts as water, as a lagoon behind a road bridge is), the crossings painted
    on every cell they touch. [] when p is on land, or joined to the target with the crossings closed,
    or still cut off with them open (then it is the land or the box, not a bridge)."""
    import numpy as np
    from .anchorages import _enc_query
    if not items:
        return []
    pad = 300 / M_PER_DEG_LAT
    s, n = min(p.lat, target[0]) - pad, max(p.lat, target[0]) + pad
    padx = pad / math.cos(math.radians(n))
    w, e = min(p.lon, target[1]) - padx, max(p.lon, target[1]) + padx
    g = Grid.around(s, w, n, e, FINE_CELL_M)
    env = g.envelope()
    land = np.ones((g.nrow, g.ncol), dtype=bool)           # outside every chart: land
    for svc in SCALES:                                     # coarse to fine, like the chart grid
        cov = _paint(g, [x for f in _enc_query(svc, "Coverage_area", env, "esriGeometryEnvelope", g.dlat)
                         if "no coverage" not in str(f["attributes"].get("CATCOV", "")) for x in _polygons(f)], False)
        if cov.any():
            sl = _paint(g, [x for f in _enc_query(svc, "Land_Area", env, "esriGeometryEnvelope", g.dlat)
                            for x in _polygons(f)], False)
            inland = _paint(g, [x for k in ("Lake_area", "River_area", "Canal_area")   # charted on the land
                                for f in _enc_query(svc, k, env, "esriGeometryEnvelope", g.dlat) for x in _polygons(f)], False)
            sl &= ~inland
            land[cov] = sl[cov]
    a, b = g.cell(p.lat, p.lon), g.cell(*target)
    if not (g.inside(*a) and g.inside(*b)) or land[a]:
        return []
    shut = np.zeros_like(land)
    hits = []
    for name, why, geom, *at in items:
        m = _paint(g, [geom], all_touched=True)
        if m.any():
            shut |= m
            hits.append((name, why, m, at))
    if not hits:
        return []
    closed, _ = water_labels((~land & ~shut).astype(np.uint8))
    opened, _ = water_labels((~land).astype(np.uint8))
    b2 = nearest_water((~land & ~shut).astype(np.uint8), *b, 20)
    if b2 is None or closed[a] == closed[b2] or opened[a] != opened[b2] or not closed[a]:
        return []
    side = closed == closed[a]
    edge = side.copy()
    edge[1:] |= side[:-1]; edge[:-1] |= side[1:]
    edge[:, 1:] |= edge[:, :-1].copy(); edge[:, :-1] |= edge[:, 1:].copy()
    out = []
    for name, why, m, at in hits:
        if (m & edge).any() and (name, why) not in [o[:2] for o in out]:
            out.append((name, why, at))
    return out


def _geojson(f) -> dict:
    return ({"type": "MultiLineString", "coordinates": [p.tolist() for p in f["parts"]]} if f["kind"] == "line"
            else {"type": "Polygon", "coordinates": [p.tolist() for p in f["parts"]]})


def _turns(path, on, name, i, j) -> list[tuple[int, int]]:
    """A stretch i..j of the path along one stored line, split where it turns back along the line (a
    via point inside a pass reached from one end and left by the same end): [(i, t), (t, j)], else
    [(i, j)]. Without the split the stretch would run from one end to the same end: a leg of no length."""
    ss = [(k, on[path[k]][2]) for k in range(i, j + 1) if path[k] in on and on[path[k]][0] == name]
    s0, s1 = ss[0][1], ss[-1][1]
    for k, s in (min(ss, key=lambda x: x[1]), max(ss, key=lambda x: x[1])):
        if i < k < j and min(abs(s - s0), abs(s - s1)) >= 1:
            return _turns(path, on, name, i, k) + _turns(path, on, name, k, j)
    return [(i, j)]


def _line_runs(path, on, line=None) -> list[tuple[int, int, str, list]]:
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
        for i1, j1 in _turns(path, on, name, i, j):   # in along a line and back out: one stretch each way
            s0, s1 = on[path[i1]][2], on[path[j1]][2]
            own = line is not None and any(line[c] == 2 for c in path[i1:j1 + 1])   # through cells only the line opens
            if (j1 - i1 >= 2 and abs(s1 - s0) >= 1) or own:
                last = runs[-1] if runs else None
                if (last and last[2] == name and (s1 - s0) * (last[4] - last[3]) > 0
                        and (s0 - last[4]) * (s1 - s0) >= -1):  # the same line again, onward: one stretch with it
                    runs[-1] = (last[0], j1, name, last[3], s1, pts)
                else:
                    runs.append((i1, j1, name, s0, s1, pts))
        i = j + 1
    out = []
    for i, j, name, s0, s1, pts in runs:
        at = lambda s: (pts[int(s)][0] + (pts[min(int(s) + 1, len(pts) - 1)][0] - pts[int(s)][0]) * (s - int(s)),
                        pts[int(s)][1] + (pts[min(int(s) + 1, len(pts) - 1)][1] - pts[int(s)][1]) * (s - int(s)))
        inner = (list(range(math.floor(s0) + 1, math.ceil(s1))) if s1 > s0 else
                 list(range(math.ceil(s0) - 1, math.floor(s1), -1)))
        out.append((i, j, name, [at(s0)] + [tuple(pts[k]) for k in inner] + [at(s1)]))
    return out


def _search(dist, band, cells, line=None):
    """A* through the cells in order, or None if a stretch has no path."""
    path = []
    for a, b in zip(cells, cells[1:]):
        seg = astar(dist, band, a, b, line)
        if seg is None:
            return None
        path += seg if not path else seg[1:]
    return path


def _skip_line_points(wps, status, loose, check):
    """The route's waypoints without the stored lines' bends that a straight leg can skip: from each
    waypoint of a stored line (loose: their indices; the given points, the start and the end always
    stay), on to the farthest later one on a line, past line waypoints only, whose straight leg passes
    the depth check of open water (minimum depth, 100 m from hazards), stopping at the first that
    doesn't. So the route is not bent round a line's every turn, nor where two lines meet, when the
    water lets the boat go straight; the legs into and out of a line stay as the search straightened
    them, so a leg through a pass still lies on its line (route.py motors there). Returns (waypoints,
    status)."""
    out, st, a = [wps[0]], [], 0
    while a < len(wps) - 1:
        b, res = a + 1, status[a]
        j = a + 2
        while a in loose and j < len(wps) and j - 1 in loose and j in loose:   # from a line to a line
            r = check(wps[a].lat, wps[a].lon, wps[j].lat, wps[j].lon)
            if r.status != "PASS":
                break
            b, res = j, r
            j += 1
        out.append(wps[b])
        st.append(res)
        a = b
    return out, st + [None]


def _no_route(p: Point, crossings, other: Point | None = None):
    where = p.name or f"{p.lat:.4f}, {p.lon:.4f}"
    what = "; ".join(f"{n} ({w}; {position_link(*at, n)})" for n, w, at in crossings)
    side = f" from {other.name or 'the previous point'}" if other else ""
    raise NoRoute(f"{where} lies in water cut off{side} by a bridge the boat can't pass under: {what}.")


@dataclass
class _Water:
    """The grid of one search box: where the boat can go, and the crossings and stored lines in it."""
    grid: Grid
    cls: object                  # each cell's class (window)
    dist: object                 # cells to the nearest closed one (clearance); 0: closed
    band: object                 # the depth area spans the minimum depth
    low: object                  # under a crossing too low for the boat
    low_items: list              # those crossings (low_crossings)
    on: dict                     # the cells of the stored lines (open_lines)
    line: object                 # 0, 1: on a stored line, 2: opened only by it (astar's line rule)


@dataclass
class _Way:
    """The path found and the waypoints chosen on it."""
    grid: Grid
    path: list                   # cells
    via_idx: list[int]           # where on the path the given points are
    keep: list[int]              # the path's indices that are waypoints
    lines: dict                  # index a stored line starts at -> (index it ends at, pass name, its points, each leg's status)

    def at(self, i: int):
        """The position of the waypoint at index i of the path: on a stored line the line's own."""
        if i in self.lines:
            return self.lines[i][2][0]
        for j0, _, pts, _ in self.lines.values():
            if i == j0:
                return pts[-1]
        return self.grid.latlon(*self.path[i])

    def on_line(self, i: int) -> bool:
        return i in self.lines or any(i == x[0] for x in self.lines.values())

    def legs(self) -> list[tuple[int, int]]:
        return list(zip(self.keep, self.keep[1:]))


def _box_around(points: list[Point], margin_nm: float, cell_m: float) -> Grid:
    lats, lons = [p.lat for p in points], [p.lon for p in points]
    dlat = margin_nm / 60
    dlon = dlat / math.cos(math.radians(sum(lats) / len(lats)))
    return Grid.around(min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon, cell_m)


def _first_margin(points: list[Point]) -> float:
    """How far the first box reaches beyond the points (nm)."""
    lats, lons = [p.lat for p in points], [p.lon for p in points]
    span_nm = max((max(lats) - min(lats)) * 60, (max(lons) - min(lons)) * 60 * math.cos(math.radians(sum(lats) / len(lats))))
    return max(MARGIN_NM, MARGIN_FRAC * span_nm)


def _water_for(boat: boat_mod.Boat, grid: Grid, log) -> _Water:
    """Where in the box this boat can go: deep enough, away from hazards, under no crossing too low for
    her, and along the stored lines through the passes."""
    import numpy as np
    cls, hazard = window(grid, metres_from_feet(boat.min_depth_ft), metres_from_feet(boat.pass_depth_ft), log)
    low, low_items = low_crossings(grid, boat.air_draft_ft, log)
    blocked = (cls == NODATA) | (cls == SHOAL) | (cls == LAND) | hazard | low
    dist = clearance(blocked)
    shut = dist == 0
    on = open_lines(grid, dist, boat.pass_depth_ft)
    dist[low] = 0                              # a stored line does not open a bridge too low for the boat
    line = np.zeros(dist.shape, dtype=np.uint8)
    for c in on:
        line[c] = 2 if shut[c] else 1
    return _Water(grid, cls, dist, cls == BAND, low, low_items, on, line)


def _into_water(w: _Water, points: list[Point], min_ft: float) -> tuple[list, dict[int, str]]:
    """Each point's cell, or the nearest deep enough water within 2 nm: (cells, {point moved: the note on it})."""
    moved, cells = {}, []
    for k, p in enumerate(points):
        r, c = w.grid.cell(p.lat, p.lon)
        at = nearest_water(w.dist, r, c, int(metres_from_nm(2) / w.grid.cell_m))
        if at is None:
            raise LookupError(f"{p.name or p.lat}: no water of {min_ft:.0f} ft within 2 nm on the charts")
        if at != (r, c):
            la, lo = w.grid.latlon(*at)
            moved[k] = (f"{p.name or f'point {k + 1}'} is in water shallower than {min_ft:.0f} ft MLLW "
                        f"(or on land); the route starts/ends {nm_from_metres(distance_m(p.lat, p.lon, la, lo)):.2f} nm away in deep "
                        f"enough water. Use the marked channel for the rest.")
        cells.append(at)
    return cells, moved


def _moved_from_behind_a_bridge(w: _Water, points: list[Point], cells: list, log) -> None:
    """Raises NoRoute where a point was moved out of water that a closed bridge cuts off."""
    for k, p in enumerate(points):
        given = w.grid.cell(p.lat, p.lon)
        if not w.low_items or cells[k] == given or not w.grid.inside(*given):
            continue
        try:
            cut = _behind_bridge_fine(p, w.grid.latlon(*cells[k]), w.low_items)
        except Exception as ex:                  # the chart server down: the 75 m grid's answer stands
            log(f"{p.name}: whether a closed bridge cuts it off could not be checked "
                f"({str(ex)[:80]}); check on the chart")
            cut = None
        if cut:
            _no_route(p, cut)


def _joined_only_under_a_bridge(w: _Water, points: list[Point]) -> None:
    """Raises NoRoute where two points are joined only under a bridge closed for the boat."""
    given = [w.grid.cell(p.lat, p.lon) for p in points]
    pairs = [(a, b) for a, b in zip(given, given[1:]) if w.grid.inside(*a) and w.grid.inside(*b)]
    cut = _bridge_cut(w.grid, w.cls, w.low, w.low_items, pairs)
    if cut and cut[1]:
        k = given.index(pairs[cut[0]][0])
        _no_route(points[k + 1] if k + 1 < len(points) else points[k], cut[1], points[k])


def _out_of_pockets(w: _Water, points: list[Point], cells: list, moved: dict[int, str], min_ft: float) -> bool:
    """Moves the points that lie in water closed off from the rest to the nearest water joined to it
    (reconnect), in cells and moved. True if any was."""
    moves = reconnect(w.dist, cells, [w.grid.cell(p.lat, p.lon) for p in points], int(metres_from_nm(2) / w.grid.cell_m))
    for k, at in moves.items():
        p = points[k]
        la, lo = w.grid.latlon(*at)
        moved.pop(k, None)
        moved[k] = (f"{p.name or f'point {k + 1}'} lies in water closed off from the rest of the route by "
                    f"depths under {min_ft:.0f} ft MLLW (a shallow entrance, bar or dredged "
                    f"channel){' or a bridge too low for the boat' if w.low.any() else ''}; the route starts/ends {nm_from_metres(distance_m(p.lat, p.lon, la, lo)):.2f} nm away, in the "
                    f"nearest deep enough water connected to the rest. Use the marked channel for the rest, "
                    f"at a tide that gives the depth needed.")
        cells[k] = at
    return bool(moves)


def _find_path(boat: boat_mod.Boat, points: list[Point], cell_m: float, log) -> tuple[_Water, list, list, list[str]]:
    """The way by water through the points, in a box around them and then one twice as wide:
    (water, path, the points' cells, the notes on points moved). LookupError where there is none."""
    margin = _first_margin(points)
    min_ft = boat.min_depth_ft
    for last in (False, True):
        grid = _box_around(points, margin, cell_m)
        log(f"chart grid {grid.nrow} x {grid.ncol} cells of {cell_m:g} m, margin {margin:.1f} nm ...")
        w = _water_for(boat, grid, log)
        cells, moved = _into_water(w, points, min_ft)
        if not last:
            _moved_from_behind_a_bridge(w, points, cells, log)
        lab, _ = water_labels(w.dist)
        look = lambda: _search(w.dist, w.band, cells, w.line) if same_water(lab, cells) else None
        path = look()
        if path is None and last:                # only once the larger box has no way round either
            if w.low.any():
                _joined_only_under_a_bridge(w, points)
            if _out_of_pockets(w, points, cells, moved, min_ft):
                path = look()
        if path is not None:
            return w, path, cells, list(moved.values())
        margin *= 2
        log("no path in that box; trying a larger one")
    raise LookupError("no route by water found (outside the charts, or blocked by shallows)")


def _choose_waypoints(w: _Water, path: list, cells: list, log) -> _Way:
    """As few waypoints as the water allows between the given points (straighten); along a stored pass
    line its own, not the cells': those legs were checked when it was written."""
    via_idx, pos = [], 0
    for c in cells:
        pos = path.index(c, pos)
        via_idx.append(pos)
    keep = []
    for a, b in zip(via_idx, via_idx[1:]):
        k = straighten(path[a:b + 1], w.dist, w.band)
        keep += [a + x for x in k][(1 if keep else 0):]
    lines = {}
    for i0, j0, name, pts in _line_runs(path, w.on, w.line):
        keep = sorted(set(x for x in keep if not i0 < x < j0) | {i0, j0})
        lines[i0] = (j0, name, pts, ["stored line"] * (len(pts) - 1))
        log(f"{name}: the stored line from passes.json, {len(pts)} waypoints")
    return _Way(w.grid, path, via_idx, keep, lines)


def _check_and_split(way: _Way, check_leg, log) -> dict:
    """Checks every leg not on a stored line; one that fails or can't be decided is split at the middle of
    its stretch of the path (way.keep grows), at most SPLIT_ROUNDS times. {leg: its check}."""
    from . import depth as depth_mod
    e = way.grid.envelope()                     # chart for the leg checks: the same box, fetched once
    depth_mod.use_area(e["ymin"], e["xmin"], e["ymax"], e["xmax"])
    legs = {}
    for rnd in range(SPLIT_ROUNDS + 1):
        todo = [(i, j) for i, j in way.legs() if (i, j) not in legs and way.lines.get(i, (None,))[0] != j]
        with ThreadPoolExecutor(max_workers=4) as ex:
            res = list(ex.map(lambda ij: check_leg(*way.at(ij[0]), *way.at(ij[1])), todo))
        legs.update(zip(todo, res))
        bad = [(i, j) for i, j in way.legs() if (i, j) in legs
               and legs[(i, j)].status in ("FAIL", "UNDECIDED") and j - i > 1]
        log(f"check round {rnd + 1}: {len(way.keep) - 1} legs, {len(bad)} to split")
        if not bad or rnd == SPLIT_ROUNDS:
            break
        way.keep = sorted(set(way.keep) | {(i + j) // 2 for i, j in bad})
    return legs


def _place_name(la: float, lo: float, lands: list, waters: list) -> str:
    """A waypoint's name: "Off" the land near it, else "In" the water it lies in, else ""."""
    from . import chs
    land = _land_name(la, lo, lands)
    if not land and chs.REGION[0] <= la < chs.REGION[2] and chs.REGION[1] <= lo < chs.REGION[3]:
        try:                                       # in Canadian waters: the Canadian chart's names
            land = chs.land_name_near(la, lo, metres_from_nm(NAME_NM))
        except Exception:
            land = ""
    w = _water_name(la, lo, waters)
    return f"Off {land}" if land else (f"In {w}" if w else "")


def _named_waypoints(way: _Way, points: list[Point], legs: dict, lands: list, waters: list) -> tuple[list[Point], list, set]:
    """(the waypoints with their names, the check of the leg from each, the indices of those of a stored
    line that were not given: _skip_line_points may leave them out)."""
    wps, status, loose = [], [], set()
    for n, i in enumerate(way.keep):
        la, lo = way.at(i)
        if i in way.via_idx:
            p = points[way.via_idx.index(i)]
            shifted = (way.grid.cell(p.lat, p.lon) != way.path[i])
            name = f"Off {p.name}" if shifted and p.name else p.name
            if not shifted:
                la, lo = p.lat, p.lon
        else:
            name = _place_name(la, lo, lands, waters)
        on_line = way.on_line(i)
        if on_line and i not in way.via_idx:
            loose.add(len(wps))
        wps.append(Point(round(la, 5 if on_line else 4), round(lo, 5 if on_line else 4), name or f"WP{n + 1}"))
        status.append(legs.get((i, way.keep[n + 1])) if n + 1 < len(way.keep) else None)
        if i in way.lines:                         # the stored line's own waypoints, in the direction sailed
            _, pname, pts, segs = way.lines[i]
            status[-1] = segs[0]
            for (la, lo), r in zip(pts[1:-1], segs[1:]):
                loose.add(len(wps))
                wps.append(Point(la, lo, pname))
                status.append(r)
    return wps, status, loose


def _number_names(wps: list[Point], given: set[str]) -> None:
    """"Off Humphrey Head", "Off Humphrey Head 2"; the given points keep their names."""
    seen = {}
    for w in wps:
        if w.name in given:
            continue
        seen[w.name] = seen.get(w.name, 0) + 1
        if seen[w.name] > 1:
            w.name = f"{w.name} {seen[w.name]}"


def _result(wps: list[Point], status: list, moved: list[str]) -> Result:
    """The route handed over: its legs with their checks, and a note on each leg that does not pass."""
    out = Result(wps, moved=moved)
    out.path_nm = nm_from_metres(sum(distance_m(a.lat, a.lon, b.lat, b.lon) for a, b in zip(wps, wps[1:])))
    for r, a, b in zip(status, wps, wps[1:]):
        leg = {"from": a.name, "to": b.name, "nm": round(nm_from_metres(distance_m(a.lat, a.lon, b.lat, b.lon)), 2)}
        if r == "stored line":
            out.legs.append({**leg, "status": "stored line", "reasons": ["the pass's line in .cache/passes.json"]})
            continue
        out.legs.append({**leg, "status": r.status if r else "not checked", "reasons": r.reasons if r else []})
        if r and r.status != "PASS":
            out.notes.append(f"{a.name} → {b.name}: depth check {r.status}: {'; '.join(r.reasons)}")
    return out


def find_route(boat: boat_mod.Boat, points: list[Point], cell_m: float = CELL_M, check: bool = True, log=print) -> Result:
    """Waypoints from the first point through the others to the last, in water at least the
    boat's minimum depth, each leg checked with depth.check_leg."""
    from .anchorages import named_waters
    from .depth import check_leg as check_for
    check_leg = lambda *coords: check_for(*coords, boat)
    water, path, cells, moved = _find_path(boat, points, cell_m, log)
    way = _choose_waypoints(water, path, cells, log)
    legs = _check_and_split(way, check_leg, log) if check else {}
    wps, status, loose = _named_waypoints(way, points, legs, land_names(water.grid), named_waters())
    if check and loose:
        wps, status = _skip_line_points(wps, status, loose, check_leg)
    _number_names(wps, {p.name for p in points if p.name})
    return _result(wps, status, moved)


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
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("points", nargs="*", help='start, via points and end: "lat,lon,name" or a waypoints JSON file')
    ap.add_argument("-o", "--out", help='write the waypoints to this JSON file ({"waypoints": [...]}) for route.py')
    ap.add_argument("--cell", type=float, default=CELL_M, help=f"grid cell in m (default {CELL_M})")
    ap.add_argument("--no-check", action="store_true", help="skip the depth check of the legs")
    ap.add_argument("--build", action="store_true",
                    help="paint every chart tile of the region that is not painted or whose charts changed "
                         "(the tiles hold depths, so they serve every boat)")
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    b = boat_mod.chosen(a.boat)
    if a.build:
        painted, current, partial = build_tiles(a.cell)
        print(f"\nChart tiles: {painted} painted, {current} already current"
              + (f", {len(partial)} not kept ({', '.join(partial)}: the CHS service did not answer; "
                 "painted again on the next run)" if partial else ""))
        if not a.points:
            return
    pts = parse_points(a.points)
    if len(pts) < 2:
        ap.error("give a start and an end")
    try:
        r = find_route(b, pts, a.cell, not a.no_check)
    except LookupError as ex:                      # no route: say why, without a traceback
        raise SystemExit(f"Route not possible: {ex}")
    print(f"\nRoute for {b.name}: keeps {b.min_depth_ft:g} ft at MLLW; {len(r.waypoints)} waypoints, {r.path_nm:.1f} nm")
    for i, w in enumerate(r.waypoints):
        print(f"{i + 1:2}. {w.lat:.4f},{w.lon:.4f}  {w.name}  {position_link(w.lat, w.lon, w.name)}")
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
