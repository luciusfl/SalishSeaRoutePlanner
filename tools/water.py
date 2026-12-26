"""Distances by water, for choosing tide and current stations.

A station is chosen by the distance a boat would go to it, around the land, not by the straight
line: a station across a peninsula or an island (Hood Canal against Puget Sound, the two sides of
Whidbey Island or Bainbridge Island) has a different tide and current.

How:
- Land: the ENC land areas, rasterized (anchorages.land_raster): 50 m cells from the harbour,
  approach and coastal charts for searches up to 20 km, 200 m cells from the coastal chart for the
  long datum search (up to 80 km). In Canadian waters the Canadian chart land (chs.py) is added,
  and a cell no chart covers, US or Canadian, counts as land. A raster is kept for the run and
  reused by every lookup it covers; route.py prepares one for the whole route (prepare()).
- Ends: a station on a pier or a point in a marina may fall in a land cell: each end moves to the
  nearest water cell within SNAP_M, 400 m: station positions are rounded, Point Partridge and
  Sunset Beach sit 200-220 m inland (3 cells, 600 m, on the coarse raster, where small bays such
  as Echo Bay close up). A station farther inland (a river gauge) can't be reached.
- Distance: if the straight line between the two ends crosses no land cell, it is the straight
  distance. Otherwise A* on the raster (8 neighbours) finds the way around, up to the search limit.
- Nearest station: candidates in order of straight distance; each one is measured by water until
  the next candidate's straight distance exceeds the best distance by water found so far (water
  distance is never shorter than the straight line, so no later candidate can win).
"""
from __future__ import annotations

import heapq
import math
import threading

from .common import SERVER_DOWN, data_missing, distance_m, M_PER_DEG_LAT

FINE_M = 50.0              # raster cell up to COARSE_FROM_M of search
COARSE_M = 200.0           # raster cell for longer searches (datums)
COARSE_FROM_M = 20_000
SNAP_M = 400.0             # an end in a land cell moves to the nearest water cell this close
                           # (station positions are rounded: Point Partridge sits 220 m inland)
RASTER_MARGIN_M = 5_000    # a raster built for one lookup covers this much more, for its neighbours
MAX_CANDIDATES = 40


SNAP_DEG = 0.05     # raster boxes are widened to this grid, so the same water asks the same chart queries
                   # each run (the answers are kept, and used though out of date when the server is down)


def _snap(box) -> tuple:
    return (math.floor(box[0] / SNAP_DEG) * SNAP_DEG, math.floor(box[1] / SNAP_DEG) * SNAP_DEG,
            math.ceil(box[2] / SNAP_DEG) * SNAP_DEG, math.ceil(box[3] / SNAP_DEG) * SNAP_DEG)


class _Raster:
    def __init__(self, box, cell_m):
        from .anchorages import land_raster
        box = tuple(round(x, 4) for x in _snap(box))
        self.box, self.cell_m = box, cell_m
        scales = ("enc_harbour", "enc_approach", "enc_coastal") if cell_m <= FINE_M else ("enc_coastal",)
        self.mask, self.to_cell, self.nr, self.nc = land_raster(*box, scales=scales, cell_m=cell_m)

    def covers(self, need) -> bool:
        b = self.box
        return b[0] <= need[0] and b[1] <= need[1] and b[2] >= need[2] and b[3] >= need[3]

    def inside(self, r, c) -> bool:
        return 0 <= r < self.nr and 0 <= c < self.nc

    def snap(self, lat, lon):
        """Cell of the point, or the nearest water cell within SNAP_M; None if all land."""
        r0, c0 = self.to_cell(lat, lon)
        if not self.inside(r0, c0):
            return None
        if not self.mask[r0, c0]:
            return r0, c0
        k = max(3, math.ceil(SNAP_M / self.cell_m))     # 3 cells on the coarse raster: small bays close up
        cand = [(dr * dr + dc * dc, r0 + dr, c0 + dc) for dr in range(-k, k + 1) for dc in range(-k, k + 1)
                if dr * dr + dc * dc <= k * k and self.inside(r0 + dr, c0 + dc) and not self.mask[r0 + dr, c0 + dc]]
        return min(cand)[1:] if cand else None

    def clear(self, a, b) -> bool:
        """No land cell on the straight line between cells a and b."""
        n = max(abs(b[0] - a[0]), abs(b[1] - a[1])) * 2 + 1
        for i in range(n + 1):
            f = i / n
            if self.mask[round(a[0] + (b[0] - a[0]) * f), round(a[1] + (b[1] - a[1]) * f)]:
                return False
        return True

    def search(self, start, targets: dict, limit_cells: float, goal=None):
        """Shortest 8-neighbour path over water from start to any target cell: (cells, target value)
        or None within limit_cells. goal: the single target cell, for the A* estimate."""
        def est(r, c):
            if goal is None:
                return 0.0
            dr, dc = abs(r - goal[0]), abs(c - goal[1])
            return max(dr, dc) + 0.4142 * min(dr, dc)
        moves = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
                 (-1, -1, 1.4142), (-1, 1, 1.4142), (1, -1, 1.4142), (1, 1, 1.4142)]
        mask, nr, nc = self.mask, self.nr, self.nc
        dist = {start: 0.0}
        heap = [(est(*start), 0.0, start)]
        while heap:
            _, d, rc = heapq.heappop(heap)
            if d > dist.get(rc, 1e18):
                continue
            if rc in targets:
                return d, targets[rc]
            r, c = rc
            for dr, dc, w in moves:
                rr, cc = r + dr, c + dc
                if not (0 <= rr < nr and 0 <= cc < nc) or (mask[rr, cc] and (rr, cc) not in targets):
                    continue
                nd = d + w
                if nd < dist.get((rr, cc), 1e18):
                    e = nd + est(rr, cc)
                    if e <= limit_cells:
                        dist[(rr, cc)] = nd
                        heapq.heappush(heap, (e, nd, (rr, cc)))
        return None


_rasters: list[_Raster] = []
_memo: dict[tuple, object] = {}
_no_land: list[str] = []      # why the land outlines could not be had in this run (nearest: none asked again)


def _box(lat, lon, r_m):
    dlat = r_m / M_PER_DEG_LAT
    dlon = dlat / math.cos(math.radians(lat))
    return lat - dlat, lon - dlon, lat + dlat, lon + dlon


_planned: list[tuple] = []     # boxes from prepare(), rasterized at the first lookup inside


def _covers(b, need) -> bool:
    return b[0] <= need[0] and b[1] <= need[1] and b[2] >= need[2] and b[3] >= need[3]


_lock = threading.RLock()       # rasters are built by one thread at a time (route.py runs steps in parallel)


def _raster(lat, lon, max_m) -> _Raster:
    with _lock:
        return _raster_locked(lat, lon, max_m)


def _raster_locked(lat, lon, max_m) -> _Raster:
    cell = FINE_M if max_m <= COARSE_FROM_M else COARSE_M
    need = _box(lat, lon, max_m)
    for r in _rasters:
        if r.cell_m == cell and r.covers(need):
            return r
    if cell == FINE_M:
        for b in _planned:
            if _covers(b, need):
                _planned.remove(b)
                r = _Raster(b, cell)
                _rasters.append(r)
                return r
    r = _Raster(_box(lat, lon, max_m + RASTER_MARGIN_M), cell)
    _rasters.append(r)
    return r


def prepare(points: list[tuple[float, float]], margin_m: float = 12_000) -> None:
    """Plan one fine raster for the box around the points plus margin_m, so that the lookups
    along a route share it (current station searches reach 10 km). Built at the first lookup
    inside it, so a route that needs none costs nothing."""
    lat0 = sum(p[0] for p in points) / len(points)
    dlat = margin_m / M_PER_DEG_LAT
    dlon = dlat / math.cos(math.radians(lat0))
    box = (min(p[0] for p in points) - dlat, min(p[1] for p in points) - dlon,
           max(p[0] for p in points) + dlat, max(p[1] for p in points) + dlon)
    if not any(r.cell_m == FINE_M and r.covers(box) for r in _rasters) and box not in _planned:
        _planned.append(box)


def distance(lat1: float, lon1: float, lat2: float, lon2: float, max_m: float) -> float | None:
    """Distance by water (m) between two points, or None if longer than max_m or no way by water."""
    straight = distance_m(lat1, lon1, lat2, lon2)
    if straight > max_m:
        return None
    key = ("d", round(lat1, 4), round(lon1, 4), round(lat2, 4), round(lon2, 4), max_m)
    if key in _memo:
        return _memo[key]
    ras = _raster(lat1, lon1, max_m)
    a, b = ras.snap(lat1, lon1), ras.snap(lat2, lon2)
    out = None
    if a is not None and b is not None:
        if ras.clear(a, b):
            out = straight
        else:
            res = ras.search(a, {b: 0}, max_m / ras.cell_m, goal=b)
            if res is not None:
                out = max(straight, res[0] * ras.cell_m)
    _memo[key] = out
    return out


def nearest(items: list[dict], lat: float, lon: float, max_m: float, ok=None,
            key_lat: str = "lat", key_lon: str = "lng", kind: str | None = None) -> tuple[float, dict, float] | None:
    """(distance by water m, item, straight distance m) of the item nearest by water within max_m,
    or None. ok(item) -> bool: skip items it rejects (e.g. stations without the datums needed);
    it is asked only of the candidates that get measured. kind: the station map to read first
    (tools/stationmap.py: "tide", "current", "noaa:MHW+MLLW" ...); without an answer there, the search below."""
    key = ("n", round(lat, 4), round(lon, 4), id(items), max_m, ok)
    if key in _memo:
        return _memo[key]
    if kind is not None:
        from . import stationmap
        got = stationmap.lookup(kind, items, lat, lon, max_m, ok, key_lat, key_lon)
        if got is not stationmap.MISS:
            _memo[key] = got
            return got
    if _no_land:                                  # the land outlines could not be had in this run
        return None
    cands = sorted((distance_m(lat, lon, it[key_lat], it[key_lon]), i) for i, it in enumerate(items))
    best = None
    tried = 0
    try:
        for d, i in cands:
            if d > max_m or (best is not None and d >= best[0]) or tried >= MAX_CANDIDATES:
                break
            it = items[i]
            if ok is not None and not ok(it):
                continue
            tried += 1
            w = distance(lat, lon, it[key_lat], it[key_lon], best[0] if best else max_m)
            if w is not None and (best is None or w < best[0]):
                best = (w, it, d)
    except SERVER_DOWN as ex:
        # the chart server gave no usable land outlines (timed out, refused, a garbled answer): no way
        # by water is known, so callers take the nearest station in a straight line, so labelled; the
        # rest of the run asks no more (each try would wait as long again)
        _no_land.append(str(ex)[:80])
        data_missing("the NOAA land outlines (tide and current stations were taken in a straight line, not by water)",
                     "https://gis.charttools.noaa.gov/")
        return None
    _memo[key] = best
    return best


def is_land(lat: float, lon: float, near_m: float = 3000) -> bool | None:
    """Whether a point lies on charted land (50 m raster), None outside the raster. near_m: the
    raster built around the point when none covers it yet."""
    ras = _raster(lat, lon, near_m)
    r, c = ras.to_cell(lat, lon)
    return bool(ras.mask[r, c]) if ras.inside(r, c) else None


def to_track(lat: float, lon: float, pts: list[tuple[float, float]], max_m: float) -> tuple[float, int] | None:
    """Distance by water (m) from a point to the nearest of pts, and that point's index; None if
    none is within max_m by water."""
    near = sorted((distance_m(lat, lon, p[0], p[1]), i) for i, p in enumerate(pts))
    near = [x for x in near if x[0] <= max_m]
    if not near:
        return None
    ras = _raster(lat, lon, max_m)
    a = ras.snap(lat, lon)
    if a is None:
        return None
    d0, i0 = near[0]
    b0 = ras.snap(*pts[i0])
    if b0 is not None and ras.clear(a, b0):
        return d0, i0
    targets = {}
    for d, i in near:
        b = ras.snap(*pts[i])
        if b is not None:
            targets.setdefault(b, i)
    res = ras.search(a, targets, max_m / ras.cell_m)
    if res is None:
        return None
    return max(res[0] * ras.cell_m, distance_m(lat, lon, *pts[res[1]])), res[1]
