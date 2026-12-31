"""Canadian chart land (CHS ENC): the land outline of the Canadian Salish Sea, for distances by
water, station choice and fetch where NOAA's ENC Direct has no land.

Source: the Canadian Hydrographic Service's ENC Maritime Chart Service (Fisheries and Oceans
Canada, Open Government Licence - Canada). Its `identify` call returns the S-57 objects of the
charts with their geometry: LNDARE (land area) from the layer "Natural and man-made features",
M_COVR (chart coverage) from "Additional chart information". Each object carries its chart cell
and the cell's compilation scale.

Stored in fixed tiles of TILE_LAT x TILE_LON over REGION, each a PNG of TILE_PX x TILE_PX cells
(about 25 m) in .cache/chs_land/ (in git, like the ENC named waters):
  0 water (charted, not land)   1 land   2 no Canadian chart
Each cell takes the class from the most detailed chart that covers it (cells painted coarse to
fine), so a coarse chart can't close a narrow pass that a detailed one keeps open (Dodd Narrows).
A tile is fetched when missing or older than MAX_AGE_DAYS (by its modification time); if that
fails, the old one is used. `uv run -m tools.chs --build` fetches the whole region.

The service answers a box that is too large for its display scale with no objects at all, and no
error; a tile whose land layer comes back empty is therefore asked again in quarters.
"""
from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path

from .common import charted_m, CACHE_DIR, atomic_file, http_json, is_fresh, merc, record_fetch, save_npz, unmerc, write_atomic, FT_PER_M, M_PER_DEG_LAT, M_PER_NM

MCS = ("https://egisp.dfo-mpo.gc.ca/arcgis/rest/services/chs/ENC_MaritimeChartService/MapServer"
       "/exts/MaritimeChartService/MapServer")
LAYER_FEATURES = 1          # "Natural and man-made features, port features": LNDARE
LAYER_INFO = 10             # "Additional chart information": M_COVR

# south, west, north, east: Juan de Fuca and the Strait of Georgia to Desolation Sound, the Discovery
# Islands, Johnstone and Queen Charlotte Straits and the west coast of Vancouver Island (tile column 0 is
# at 128.55 W: the region was widened west from 125.4 W by 21 whole tiles, and north from 50.5 N, so the
# tiles kept before only moved 21 columns)
REGION = (48.2, -128.55, 51.3, -122.7)
TILE_LAT, TILE_LON = 0.1, 0.15          # about 11 x 11 km
TILE_PX = 450                           # cells per tile side: about 25 m
DISPLAY_PX = 4000                       # the display size the service draws a tile at (about 1:10,000)
MAX_AGE_DAYS = 365                      # land and chart coverage hardly ever change
WATER, LAND, NO_CHART, UNKNOWN = 0, 1, 2, 3
TILE_DIR = CACHE_DIR / "chs_land"

_locks: dict[tuple[int, int], threading.Lock] = {}
_locks_lock = threading.Lock()
_mem: dict[tuple[int, int], object] = {}
_failed: set[tuple[int, int]] = set()      # tiles whose fetch failed in this run


def _tile_box(i: int, j: int) -> tuple[float, float, float, float]:
    s, w = REGION[0] + i * TILE_LAT, REGION[1] + j * TILE_LON
    return s, w, s + TILE_LAT, w + TILE_LON


def _n_tiles() -> tuple[int, int]:
    return (round((REGION[2] - REGION[0]) / TILE_LAT), round((REGION[3] - REGION[1]) / TILE_LON))


def tiles_for_box(south: float, west: float, north: float, east: float) -> list[tuple[int, int]]:
    """The tiles of REGION that a box overlaps."""
    ni, nj = _n_tiles()
    i0 = max(0, math.floor((south - REGION[0]) / TILE_LAT))
    i1 = min(ni - 1, math.floor((north - REGION[0]) / TILE_LAT))
    j0 = max(0, math.floor((west - REGION[1]) / TILE_LON))
    j1 = min(nj - 1, math.floor((east - REGION[1]) / TILE_LON))
    return [(i, j) for i in range(i0, i1 + 1) for j in range(j0, j1 + 1)]


def _identify(box, layer: int) -> list[dict]:
    s, w, n, e = box
    d = http_json(f"{MCS}/identify", {
        "geometry": json.dumps({"xmin": w, "ymin": s, "xmax": e, "ymax": n}),
        "geometryType": "esriGeometryEnvelope", "sr": 4326, "layers": f"all:{layer}", "tolerance": 0,
        "mapExtent": f"{w},{s},{e},{n}", "imageDisplay": f"{DISPLAY_PX},{DISPLAY_PX},96",
        "returnGeometry": "true", "f": "json"})
    if "error" in d:
        raise RuntimeError(f"CHS identify: {d['error']}")
    return d.get("results", [])


def _land_objects(box, depth: int = 0) -> list[dict]:
    """LNDARE of the box; asked again in quarters when the answer is empty (see module doc)."""
    res = _identify(box, LAYER_FEATURES)
    if not res and depth < 1:
        s, w, n, e = box
        ms, mw = (s + n) / 2, (w + e) / 2
        out = []
        for q in ((s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e)):
            out += _land_objects(q, depth + 1)
        return out
    return [x for x in res if x["attributes"].get("objectType") == "LNDARE"]


def _draw(draw, geom: dict, to_px) -> None:
    """Draw one Esri geometry: polygon rings (clockwise outer rings filled, counter-clockwise
    holes cleared), lines and points as single cells."""
    rings = geom.get("rings")
    if rings:
        for hole in (False, True):
            for ring in rings:
                if len(ring) < 3:
                    continue
                a = sum(x1 * y2 - x2 * y1 for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:]))
                if (a > 0) == hole:
                    draw.polygon([to_px(p[0], p[1]) for p in ring], fill=0 if hole else 1)
        return
    for path in geom.get("paths") or []:
        draw.line([to_px(p[0], p[1]) for p in path], fill=1)
    if "x" in geom:
        draw.point([to_px(geom["x"], geom["y"])], fill=1)


def _paint(box) -> "object":
    """Fetch and paint one tile: uint8 array TILE_PX x TILE_PX of WATER / LAND / NO_CHART."""
    import numpy as np
    from PIL import Image, ImageDraw
    s, w, n, e = box
    dx, dy = (e - w) / TILE_PX, (n - s) / TILE_PX
    def to_px(lon, lat):
        return (lon - w) / dx - 0.5, (n - lat) / dy - 0.5
    cover = [x for x in _identify(box, LAYER_INFO) if x["attributes"].get("objectType") == "M_COVR"
             and "coverage available" in str(x["attributes"].get("CATCOV", ""))]
    grid = np.full((TILE_PX, TILE_PX), NO_CHART, dtype=np.uint8)
    if not cover:
        return grid
    land = _land_objects(box)
    def scale(cell):
        try:
            return int(cell["compilationScale"])
        except (KeyError, TypeError, ValueError):
            return 10 ** 9
    cells: dict[str, int] = {}
    for x in cover + land:
        cells.setdefault(x["attributes"].get("cellName", ""), scale(x["attributes"]))
    for cell in sorted(cells, key=lambda c: -cells[c]):          # coarse to fine: finer overwrites
        cov_img, land_img = Image.new("L", (TILE_PX, TILE_PX), 0), Image.new("L", (TILE_PX, TILE_PX), 0)
        cd, ld = ImageDraw.Draw(cov_img), ImageDraw.Draw(land_img)
        for x in cover:
            if x["attributes"].get("cellName", "") == cell:
                _draw(cd, x["geometry"], to_px)
        for x in land:
            if x["attributes"].get("cellName", "") == cell:
                _draw(ld, x["geometry"], to_px)
        cov = np.array(cov_img, dtype=bool)
        grid[cov] = np.where(np.array(land_img, dtype=bool)[cov], LAND, WATER)
    return grid


def _path(i: int, j: int) -> Path:
    return TILE_DIR / f"{i:02d}_{j:02d}.png"


PALETTE = [170, 211, 223, 245, 233, 198, 200, 200, 200]   # water blue, land tan, no chart grey


def _tile_image(grid):
    """A tile as a palette PNG: the pixel values stay the classes (0, 1, 2), and the palette makes
    the file readable as a small chart when opened."""
    from PIL import Image
    im = Image.fromarray(grid, mode="P")
    im.putpalette(PALETTE)
    return im


def water_points(step: int):
    """The water of every land tile kept (none fetched): for each tile with water, (i, j, lats, lons)
    of its water cells' centres, every step-th cell each way (numpy arrays). For choosing what to fetch
    over Canadian chart water (prime.py)."""
    import numpy as np
    ni, nj = _n_tiles()
    for i in range(ni):
        for j in range(nj):
            t = tile(i, j, fetch=False)
            if t is None:
                continue
            a = np.asarray(t)[::step, ::step]
            rows, cols = np.nonzero(a == WATER)
            if not len(rows):
                continue
            s, w, n, e = _tile_box(i, j)
            yield i, j, n - (rows + 0.5) * (n - s) / a.shape[0], w + (cols + 0.5) * (e - w) / a.shape[1]


def tile(i: int, j: int, fetch: bool = True, force: bool = False):
    """The tile's class array, fetched when missing (or, with force, again: build() when the family
    of tiles is due); None if it can't be had (offline and never fetched). A tile whose fetch failed
    is in _failed."""
    import numpy as np
    from PIL import Image
    key = (i, j)
    if key in _mem:
        return _mem[key]
    with _locks_lock:
        lock = _locks.setdefault(key, threading.Lock())
    with lock:
        if key in _mem:
            return _mem[key]
        p = _path(i, j)
        # age from .cache/fetch_cycle.json (tiles are in git), for all tiles together: when they are due a
        # plan keeps using them with a note, and --build fetches them all again
        fresh = not force and is_fresh(p, MAX_AGE_DAYS)
        grid = None
        if fetch and not fresh:
            try:
                grid = _paint(_tile_box(i, j))
                with atomic_file(p) as tmp:
                    _tile_image(grid).save(tmp, format="PNG", optimize=True)
                record_fetch(p)
            except Exception:
                grid = None
                _failed.add(key)
        if grid is None and p.exists():
            grid = np.array(Image.open(p), dtype=np.uint8)
        _mem[key] = grid
        return grid


def prepare(south: float, west: float, north: float, east: float, workers: int = 3) -> None:
    """Load (fetch where needed) every tile a box overlaps, a few at a time."""
    from concurrent.futures import ThreadPoolExecutor
    keys = [k for k in tiles_for_box(south, west, north, east) if k not in _mem]
    if keys:
        with ThreadPoolExecutor(workers) as ex:
            list(ex.map(lambda k: tile(*k), keys))


def classes(lats, lons):
    """Class (WATER, LAND, NO_CHART, UNKNOWN) of each point: lats and lons are numpy arrays of the
    same shape. UNKNOWN outside REGION or where a tile can't be had."""
    import numpy as np
    out = np.full(lats.shape, UNKNOWN, dtype=np.uint8)
    inside = (lats >= REGION[0]) & (lats < REGION[2]) & (lons >= REGION[1]) & (lons < REGION[3])
    if not inside.any():
        return out
    ti = np.floor((lats - REGION[0]) / TILE_LAT).astype(int)
    tj = np.floor((lons - REGION[1]) / TILE_LON).astype(int)
    sel_lat, sel_lon = lats[inside], lons[inside]
    prepare(float(sel_lat.min()), float(sel_lon.min()), float(sel_lat.max()), float(sel_lon.max()))
    # the points grouped by tile once (sorted by tile number), not the whole array scanned per tile
    flat_out = out.reshape(-1)
    flat_lat, flat_lon = np.asarray(lats).reshape(-1), np.asarray(lons).reshape(-1)
    idx = np.flatnonzero(inside.reshape(-1))
    key = ti.reshape(-1)[idx] * 1000 + tj.reshape(-1)[idx]
    order = np.argsort(key, kind="stable")
    idx, key = idx[order], key[order]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    for a, b in zip(starts, np.r_[starts[1:], len(key)]):
        i, j = divmod(int(key[a]), 1000)
        grid = tile(i, j)
        if grid is None:
            continue
        m = idx[a:b]
        s, w, n, _ = _tile_box(i, j)
        r = np.clip(((n - flat_lat[m]) / (TILE_LAT / TILE_PX)).astype(int), 0, TILE_PX - 1)
        c = np.clip(((flat_lon[m] - w) / (TILE_LON / TILE_PX)).astype(int), 0, TILE_PX - 1)
        flat_out[m] = grid[r, c]
    return out


def grid_classes(south: float, west: float, north: float, east: float, nr: int, nc: int,
                 dlat: float, dlon: float):
    """Classes at the cell centres of a raster whose top-left corner is (north, west), nr x nc
    cells of dlat x dlon (as anchorages.land_raster lays it out)."""
    import numpy as np
    lat = north - (np.arange(nr) + 0.5) * dlat
    lon = west + (np.arange(nc) + 0.5) * dlon
    if lat.min() >= REGION[2] or lat.max() < REGION[0] or lon.min() >= REGION[3] or lon.max() < REGION[1]:
        return None
    return classes(*np.meshgrid(lat, lon, indexing="ij"))


# ---------------------------------------------------------------- chart objects (names, depths)

LAYER_NAMES = 0             # "Meta and named features": SEAARE (named waters), LNDRGN (named land)
LAYER_DEPTHS = 2            # "Depths and currents": DEPARE, DRGARE, SOUNDG
OBJ_CACHE = CACHE_DIR / "enc" / "chs"   # local only, like the NOAA ENC answers
OBJ_MAX_AGE_DAYS = 30                   # a month (the user's choice, 2026-12-20; CHS publishes chart updates weekly, in the Notices to Mariners)


def tile_objects(i: int, j: int, layer: int) -> list[dict]:
    """The S-57 objects of one layer in tile (i, j), kept in .cache/enc/chs/ for OBJ_MAX_AGE_DAYS (30 days)."""
    return _objects_box(_tile_box(i, j), layer, DISPLAY_PX)


def _objects_box(box, layer: int, px: int, depth: int = 0) -> list[dict]:
    """identify for a box, kept like tile_objects. The service now and then drops the connection
    on a large answer (a hazard layer in the Gulf Islands): the box is then asked in quarters, at
    the same display scale."""
    from . import common
    from .services import CHS_CHART
    s, w, n, e = box
    url, params = f"{MCS}/identify", _identify_params(box, layer, px)
    if CHS_CHART.down:                           # the server failed in this run: only what is kept, not asked again
        mt = common.answer_fetched(OBJ_CACHE, OBJ_MAX_AGE_DAYS, common.answer_key(url, params))
        if mt is None or not (common.PLAN or time.time() - mt < OBJ_MAX_AGE_DAYS * 86400):
            CHS_CHART.check()
    try:
        d = common.stored_json(url, params, OBJ_CACHE, OBJ_MAX_AGE_DAYS)
    except RuntimeError as ex:
        if depth >= 2:
            # even a box a sixteenth the size fails: the service is down (or refuses this computer),
            # so ask it nothing more in this run (answers already kept in .cache/enc/chs/ still serve)
            CHS_CHART.give_up(str(ex))
            raise
        ms, mw = (s + n) / 2, (w + e) / 2
        out = []
        for q in ((s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e)):
            out += _objects_box(q, layer, px // 2, depth + 1)
        return out
    if isinstance(d, dict) and "error" in d:
        raise RuntimeError(f"CHS identify: {d['error']}")
    return d.get("results", [])


def _identify_params(box, layer: int, px: int) -> dict:
    s, w, n, e = box
    return {"geometry": json.dumps({"xmin": w, "ymin": s, "xmax": e, "ymax": n}),
            "geometryType": "esriGeometryEnvelope", "sr": 4326, "layers": f"all:{layer}", "tolerance": 0,
            "mapExtent": f"{w},{s},{e},{n}", "imageDisplay": f"{px},{px},96",
            "returnGeometry": "true", "f": "json"}


def objects_near(lat: float, lon: float, layer: int, radius_m: float = 0) -> list[dict]:
    """Objects of a layer in the tiles within radius_m of a point (merged, each object once)."""
    dlat = radius_m / M_PER_DEG_LAT
    dlon = dlat / math.cos(math.radians(lat))
    seen, out = set(), []
    for i, j in tiles_for_box(lat - dlat, lon - dlon, lat + dlat, lon + dlon):
        for x in tile_objects(i, j, layer):
            a = x["attributes"]
            key = (a.get("objectType"), a.get("cellName") or a.get("dsnm"), a.get("OBJECTID") or a.get("LNAM"),
                   _sig(x["geometry"]))
            if key not in seen:
                seen.add(key)
                out.append(x)
    return out


def _scale(x: dict) -> int:
    try:
        return int(x["attributes"]["compilationScale"])
    except (KeyError, TypeError, ValueError):
        return 10 ** 9


def _num(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def named_waters_at(lat: float, lon: float) -> list[str]:
    """Names of the charted sea areas (bays, coves, channels) a point lies in."""
    from .common import point_in_rings
    return sorted({x["attributes"]["OBJNAM"] for x in objects_near(lat, lon, LAYER_NAMES)
                   if x["attributes"].get("objectType") == "SEAARE" and x["attributes"].get("OBJNAM")
                   and x["geometry"].get("rings") and point_in_rings(lat, lon, x["geometry"]["rings"])})


def sea_area(name: str, lat: float, lon: float, radius_m: float = 6000) -> dict | None:
    """The charted sea area of that name nearest the point (Esri geometry, rings), or None."""
    from .common import distance_m
    best = None
    for x in objects_near(lat, lon, LAYER_NAMES, radius_m):
        a = x["attributes"]
        if a.get("objectType") != "SEAARE" or (a.get("OBJNAM") or "").lower() != name.lower():
            continue
        g = x["geometry"]
        pts = [p for r in g.get("rings", []) for p in r] or ([[g["x"], g["y"]]] if "x" in g else [])
        if not pts:
            continue
        d = min(distance_m(lat, lon, p[1], p[0]) for p in pts)
        if best is None or d < best[0]:
            best = (d, x)
    return best[1] if best else None


def chart_depth_m(lat: float, lon: float, radius_m: float = 50) -> dict:
    """The charted depth at a point, in m above chart datum (LLWLT): "area" = the shallow limit
    (DRVAL1) of the depth or dredged area of the most detailed chart there (negative: dries),
    "sounding" = the least sounding within radius_m, "land" = True on charted land."""
    from .common import distance_m, point_in_rings
    out = {"area": None, "sounding": None, "land": False}
    best_scale = None
    for x in objects_near(lat, lon, LAYER_DEPTHS, radius_m):
        a, g = x["attributes"], x["geometry"]
        t = a.get("objectType")
        if t in ("DEPARE", "DRGARE") and g.get("rings") and point_in_rings(lat, lon, g["rings"]):
            sc = _scale(x)
            if best_scale is None or sc < best_scale:
                best_scale, out["area"] = sc, _num(a.get("DRVAL1"))
        elif t == "SOUNDG":
            pts = g.get("points") or ([[g["x"], g["y"], g.get("z")]] if "x" in g else [])
            for p in pts:
                z = p[2] if len(p) > 2 else _num(a.get("Depth") or a.get("VALSOU"))
                if z is not None and distance_m(lat, lon, p[1], p[0]) <= radius_m:
                    out["sounding"] = z if out["sounding"] is None else min(out["sounding"], z)
    import numpy as np
    cls = classes(np.array([lat]), np.array([lon]))
    out["land"] = bool(cls is not None and int(cls[0]) == LAND)
    return out


# ---------------------------------------------------------------- depths for routes (path finder, leg check)

LAYER_HAZARDS = 3           # "Dangers": UWTROC, WRECKS, OBSTRN
D_NONE, D_OPEN, D_BAND, D_SHOAL = 0, 1, 2, 3   # no depth area / at least the minimum / spans it / under it


_tile_depth: dict = {}             # (i, j) -> [(key, kind, object)], for the run: each tile read and parsed once
_tile_depth_lock = threading.Lock()
_tile_depth_locks: dict[tuple[int, int], threading.Lock] = {}


def _sig(g: dict, n: int = 12) -> tuple:
    """A short fingerprint of an Esri geometry, to tell the copy of an object a neighbouring tile
    holds too: a point's x, y; else the kind, the number of rings, paths or points, and the first n
    points of the first one. Made without writing out the vertices of a large depth area."""
    if "x" in g:
        return (g["x"], g.get("y"))
    for kind in ("rings", "paths", "points"):
        v = g.get(kind)
        if v:
            first = v[0] if v[0] and isinstance(v[0][0], list) else v    # rings and paths: lists of points
            return (kind, len(v), tuple(tuple(p[:2]) for p in first[:n]))
    return ()


def _tile_depth_objects(k: tuple[int, int]) -> list[tuple]:
    """The depth areas and hazards of one tile (both layers), each with its key for removing the
    copies a neighbouring tile holds too; read from tile_objects once per run (a lock per tile: the
    leg checks run 4 at a time, and the others wait for the one reading it)."""
    with _tile_depth_lock:
        got = _tile_depth.get(k)
        if got is not None:
            return got
        lock = _tile_depth_locks.setdefault(k, threading.Lock())
    with lock:
        with _tile_depth_lock:
            got = _tile_depth.get(k)
        if got is not None:
            return got
        return _read_tile_depth(k)


TILE_PREPARED_VERSION = 2      # raise when _parse_tile_depth's output changes: the kept forms are made again


def _tile_answer_times(k: tuple[int, int]) -> list[float] | None:
    """The fetch times of the kept answers of both layers of tile k, or None when either is not kept
    whole (a tile asked in quarters) or is past OBJ_MAX_AGE_DAYS (tile_objects would ask it again)."""
    from .common import answer_fetched, answer_key
    now, out = time.time(), []
    for L in (LAYER_DEPTHS, LAYER_HAZARDS):
        mt = answer_fetched(OBJ_CACHE, OBJ_MAX_AGE_DAYS,
                            answer_key(f"{MCS}/identify", _identify_params(_tile_box(*k), L, DISPLAY_PX)))
        if mt is None or now - mt >= OBJ_MAX_AGE_DAYS * 86400:
            return None
        out.append(mt)
    return out


def _read_tile_depth(k: tuple[int, int]) -> list[tuple]:
    """_parse_tile_depth, from the ready-to-use form kept in the answer store (prepared_get: marshal,
    zlib level 1) while both answers it was made from are the kept ones (_tile_answer_times): three
    times faster than the answers' JSON (the 12 tiles around Gabriola Island: 2.4 s -> 0.8 s), about
    1.3 MB a tile. The form is Python's own (marshal), so the key holds the Python version."""
    import marshal
    import sys
    import zlib
    from .common import answer_key, prepared_get, prepared_put
    pkey = answer_key(f"chs-tile-depth{TILE_PREPARED_VERSION}|py{sys.version_info[0]}.{sys.version_info[1]}",
                      {"tile": list(k)})
    times = _tile_answer_times(k)
    out = None
    if times is not None and (got := prepared_get(OBJ_CACHE, OBJ_MAX_AGE_DAYS, pkey)) is not None and got[0]["times"] == times:
        try:
            out = marshal.loads(zlib.decompress(got[1]))
        except (ValueError, EOFError, TypeError, zlib.error):
            out = None
    if out is None:
        out = _parse_tile_depth(k)
        times = _tile_answer_times(k)
        if times is not None:
            prepared_put(OBJ_CACHE, OBJ_MAX_AGE_DAYS, pkey, {"times": times}, zlib.compress(marshal.dumps(out), 1))
    with _tile_depth_lock:
        _tile_depth[k] = out
    return out


def _parse_tile_depth(k: tuple[int, int]) -> list[tuple]:
    """The depth areas and hazards of tile k from its kept answers (tile_objects), each with its key."""
    out = []
    for L in (LAYER_DEPTHS, LAYER_HAZARDS):
        for x in tile_objects(k[0], k[1], L):
            a, g = x["attributes"], x["geometry"]
            t = a.get("objectType")
            key = (t, a.get("cellName") or a.get("dsnm"), a.get("OBJECTID") or a.get("LNAM"),
                   _sig(g))
            if t in ("DEPARE", "DRGARE") and g.get("rings"):
                d1 = _num(a.get("DRVAL1"))
                d1 = (-2.0 if t == "DEPARE" else 0.0) if d1 is None else d1
                d2 = _num(a.get("DRVAL2"))
                out.append((key, "area", {"d1": d1, "d2": d1 if d2 is None else d2, "scale": _scale(x), "geometry": g}))
            elif t in ("OBSTRN", "WRECKS") and (g.get("rings") or g.get("paths")):      # a foul area; a boom or snag as a line
                v = _num(a.get("VALSOU"))
                out.append((key, "area", {"d1": -2.0 if v is None else v, "d2": -2.0 if v is None else v, "scale": 0,
                                          "geometry": g, "hazard_area": True, "depth": v, "name": a.get("OBJNAM") or a.get("INFORM") or "",
                                          "kind": "wreck" if t == "WRECKS" else "obstruction"}))
            elif t == "SOUNDG":
                pts = g.get("points") or ([[g["x"], g["y"], g.get("z")]] if "x" in g else [])
                hz = []
                for q in pts:
                    z = q[2] if len(q) > 2 and q[2] is not None else _num(a.get("Depth") or a.get("VALSOU"))
                    if z is not None:
                        hz.append({"x": q[0], "y": q[1], "kind": "sounding", "depth": z})
                out.append((key, "hz", hz))
            elif t in ("UWTROC", "WRECKS", "OBSTRN") and "x" in g:
                out.append((key, "hz", [{"x": g["x"], "y": g["y"], "kind": {"UWTROC": "rock", "WRECKS": "wreck"}.get(t, "obstruction"),
                                         "depth": _num(a.get("VALSOU")), "name": a.get("OBJNAM") or ""}]))
    return out


def depth_objects(south: float, west: float, north: float, east: float) -> tuple[list[dict], list[dict]]:
    """(depth and dredged areas, hazards) of the tiles covering the box, each object once: depth
    areas with "d1", "d2" (m above chart datum; a depth area without DRVAL1 dries, -2 m), "scale"
    and the Esri geometry; hazards as {"x", "y", "kind", "depth"} (depth None when unknown), from
    soundings, rocks, wrecks and obstructions (points). Obstruction and wreck areas and lines (a boom)
    are among the areas, with "hazard_area", their "kind", "name" and "depth" (None when unknown). Each tile is read once per run (_tile_depth_objects)."""
    from concurrent.futures import ThreadPoolExecutor
    keys = tiles_for_box(south, west, north, east)
    with ThreadPoolExecutor(max_workers=3) as ex:
        got = list(ex.map(_tile_depth_objects, keys))
    seen, areas, hz = set(), [], []
    for res in got:
        for key, kind, obj in res:
            if key in seen:
                continue
            seen.add(key)
            if kind == "area":
                areas.append(obj)
            else:
                hz.extend(obj)
    return areas, hz


def paint_depth_limits(north: float, west: float, dlat: float, dlon: float, nrow: int, ncol: int,
                       objects=None):
    """The depths that decide each cell's class, for any minimum depth, from the Canadian charts:
    (charted, shoal_m, band_m, hazards). charted: a depth area covers the cell; the cell is shoal
    for a minimum depth of shoal_m or more, a band for one over band_m (else open), taking the most
    detailed chart's depth areas there (coarse to fine; within one chart the shallowest area touching
    the cell decides); an obstruction or wreck area without a known depth makes it shoal at any
    minimum depth, one with a depth d from d on. Inf where no limit applies. hazards: those of
    depth_objects."""
    import numpy as np
    from PIL import Image, ImageDraw
    south, east = north - nrow * dlat, west + ncol * dlon
    areas, hz = objects if objects is not None else depth_objects(south, west, north, east)
    to_px = lambda lo, la: ((lo - west) / dlon, (north - la) / dlat)
    charted = np.zeros((nrow, ncol), dtype=bool)
    shoal = np.full((nrow, ncol), np.inf)
    band = np.full((nrow, ncol), np.inf)

    def mask(geoms):
        im = Image.new("1", (ncol, nrow), 0)
        d = ImageDraw.Draw(im)
        for g in geoms:
            _draw(d, g, to_px)
        return np.array(im, dtype=bool)

    plain = [a for a in areas if not a.get("hazard_area")]
    for sc in sorted({a["scale"] for a in plain}, reverse=True):          # coarse (large number) first
        layer = [a for a in plain if a["scale"] == sc]
        sc_any = np.zeros((nrow, ncol), dtype=bool)
        sc_shoal = np.full((nrow, ncol), np.inf)
        sc_band = np.full((nrow, ncol), np.inf)
        for a in layer:
            m = mask([a["geometry"]])
            sc_any |= m
            sc_shoal[m] = np.minimum(sc_shoal[m], a["d2"])
            sc_band[m] = np.minimum(sc_band[m], a["d1"])
        charted |= sc_any
        shoal[sc_any], band[sc_any] = sc_shoal[sc_any], sc_band[sc_any]
    for a in areas:
        if a.get("hazard_area"):
            m = mask([a["geometry"]]) & charted
            shoal[m] = np.minimum(shoal[m], a["d1"] + 1e-3)   # shoal under a minimum deeper than its depth
    return charted, shoal, band, hz


def paint_depths(north: float, west: float, dlat: float, dlon: float, nrow: int, ncol: int, min_m: float,
                 objects=None):
    """Depth class (D_NONE, D_OPEN, D_BAND, D_SHOAL) of each cell of a raster with its top-left
    corner at (north, west), from the Canadian charts, for the minimum depth min_m (see
    paint_depth_limits). Returns (classes, hazards) with the hazards of depth_objects."""
    import numpy as np
    charted, shoal, band, hz = paint_depth_limits(north, west, dlat, dlon, nrow, ncol, objects)
    out = np.zeros((nrow, ncol), dtype=np.uint8)
    out[charted] = D_OPEN
    out[charted & (band < min_m - 1e-6)] = D_BAND
    out[charted & (shoal <= min_m + 1e-6)] = D_SHOAL
    return out, hz


def _area_edges(a: dict):
    """(box (s, w, n, e), x1, y1, x2, y2 arrays of every ring edge) of a depth area, made once."""
    e = a.get("_edges")
    if e is None:
        import numpy as np
        x1, y1, x2, y2 = [], [], [], []
        for ring in a["geometry"]["rings"]:
            r = np.asarray(ring, dtype=float)[:, :2]
            if len(r) < 2:
                continue
            x1.append(r[:-1, 0]); y1.append(r[:-1, 1]); x2.append(r[1:, 0]); y2.append(r[1:, 1])
        if x1:
            x1, y1, x2, y2 = (np.concatenate(v) for v in (x1, y1, x2, y2))
            box = (float(min(y1.min(), y2.min())), float(min(x1.min(), x2.min())),
                   float(max(y1.max(), y2.max())), float(max(x1.max(), x2.max())))
        else:
            box = None
        e = a["_edges"] = (box, x1, y1, x2, y2)
    return e


def _in_area(lat, lon, edges) -> "object":
    """Even-odd test of many points against one area's edges, as common.point_in_rings."""
    import numpy as np
    _, x1, y1, x2, y2 = edges
    # only an edge whose latitude span reaches the points' can cross a ray from them
    keep = (np.minimum(y1, y2) <= lat.max()) & (np.maximum(y1, y2) > lat.min())
    x1, y1, x2, y2 = x1[keep], y1[keep], x2[keep], y2[keep]
    inside = np.zeros(len(lat), dtype=bool)
    if not len(x1):
        return inside
    step = max(1, 2_000_000 // max(1, len(x1)))          # points per chunk, to bound memory
    for i in range(0, len(lat), step):
        py, px = lat[i:i + step, None], lon[i:i + step, None]
        crosses = (y1 > py) != (y2 > py)
        with np.errstate(divide="ignore", invalid="ignore"):
            xi = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
        inside[i:i + step] = (np.count_nonzero(crosses & (px < xi), axis=1) % 2) == 1
    return inside


def hazards_near(objects, lat1: float, lon1: float, lat2: float, lon2: float, min_m: float, buffer_m: float) -> list[dict]:
    """The hazards of depth_objects' answer under min_m, or of unknown depth, within buffer_m of a leg:
    points, and the obstruction and wreck areas and lines it crosses, lies in or comes near."""
    from .common import off_line_m
    from .depth import _near, _prep
    areas, points = objects
    shallow = lambda h: h["depth"] is None or h["depth"] < min_m
    out = [h for h in points if shallow(h) and off_line_m(h["y"], h["x"], [(lat1, lon1), (lat2, lon2)]) <= buffer_m]
    shapes = [_prep({"attributes": a, "geometry": a["geometry"]}) for a in areas if a.get("hazard_area") and shallow(a)]
    return out + _near(shapes, lat1, lon1, lat2, lon2, buffer_m)


def depth_classes_along(pts: list[tuple[float, float]], min_m: float, objects=None) -> list[tuple[int, float, float]]:
    """(class, d1, d2) of the most detailed Canadian depth area at each point (class D_NONE where
    none: no Canadian depth area, or land). In numpy: the areas in order of scale (a stable sort,
    so of two at one scale the first listed wins, as before), each tested only on the points in
    its box still without an area."""
    import numpy as np
    if not pts:
        return []
    la, lo = [p[0] for p in pts], [p[1] for p in pts]
    areas, _ = objects if objects is not None else depth_objects(min(la), min(lo), max(la), max(lo))
    lat, lon = np.array(la, dtype=float), np.array(lo, dtype=float)
    best = [None] * len(pts)
    free = np.ones(len(pts), dtype=bool)
    for a in sorted((a for a in areas if not a.get("hazard_area")), key=lambda a: a["scale"]):
        if not free.any():
            break
        e = _area_edges(a)
        if e[0] is None:
            continue
        s, w, n, east = e[0]
        idx = np.nonzero(free & (lat >= s) & (lat <= n) & (lon >= w) & (lon <= east))[0]
        if not len(idx):
            continue
        hit = idx[_in_area(lat[idx], lon[idx], e)]
        for i in hit:
            best[i] = a
        free[hit] = False
    out = []
    for b in best:
        if b is None:
            out.append((D_NONE, float("nan"), float("nan")))
        else:
            k = D_OPEN if b["d1"] >= min_m - 1e-6 else D_SHOAL if b["d2"] <= min_m + 1e-6 else D_BAND
            out.append((k, b["d1"], b["d2"]))
    return out


def land_name_near(lat: float, lon: float, radius_m: float = M_PER_NM) -> str:
    """The nearest named land on the Canadian chart (LNDRGN: points, heads, islands) within
    radius_m, by nearest vertex or label point; "" when none."""
    from .common import distance_m
    best = None
    for x in objects_near(lat, lon, LAYER_NAMES, radius_m):
        a, g = x["attributes"], x["geometry"]
        if a.get("objectType") != "LNDRGN" or not a.get("OBJNAM"):
            continue
        pts = [p for r in g.get("rings", []) for p in r] or ([[g["x"], g["y"]]] if "x" in g else [])
        if not pts:
            continue
        d = min(distance_m(lat, lon, p[1], p[0]) for p in pts[::max(1, len(pts) // 200)])
        if d <= radius_m and (best is None or d < best[0]):
            best = (d, a["OBJNAM"])
    return best[1] if best else ""


# NONNA: the CHS non-navigational bathymetry (10 m and 100 m grids), elevations in m above chart
# datum (negative = depth), Open Government Licence - Canada. Used where a chart depth band spans
# the minimum depth, as NCEI and BlueTopo are in US waters.
NONNA_WCS = "https://nonna-geoserver.data.chs-shc.ca/geoserver/wcs"
NONNA_COVERAGE = "nonna__NONNA 10 Coverage"


NONNA_SQUARE_M = 4096.0          # fixed squares of Web Mercator m (about 2.7 km on the ground at 49 N, 214 cells a side)
NONNA_DIR = CACHE_DIR / "enc" / "nonna"   # local only, like the chart answers
NONNA_MAX_AGE_DAYS = 180         # surveys are added a few times a year
NONNA_EMPTY_DAYS = 7             # a square the service answered without a grid: asked again after a week
_nonna_mem: dict[tuple[int, int], tuple | None] = {}
NONNA_READ = {"any": False}      # whether this run read a NONNA depth (nonna_depths): the plan then carries NONNA_NOTICE
# The notice clause 7 of the CHS NONNA licence asks for on a product made from the data, word for word;
# only the maker's name is ours: the planner's, never the user's.
NONNA_NOTICE = (
    "This product was made by the Salish Sea Route Planner and contains intellectual property of the Canadian "
    "Hydrographic Service (CHS) of the Department of Fisheries and Oceans. This product does not meet the requirements "
    "of the Navigation Safety Regulations, 2020 under the Canada Shipping Act, 2001. Charts and publications issued by "
    "or on the authority of CHS must be used to meet the requirements of those regulations. The copyright in the data "
    "are and remain the property of His Majesty the King in Right of Canada and shall not be sold, licensed, leased, "
    "assigned or given to a third party. The incorporation of CHS data in this product does not constitute an "
    "endorsement or an approval of this product by the Canadian Hydrographic Service, the Department of Fisheries and "
    "Oceans or His Majesty the King in Right of Canada.")
_nonna_locks: dict[tuple[int, int], threading.Lock] = {}
_nonna_lock = threading.Lock()


def _nonna_square(i: int, j: int):
    """One fixed NONNA square (i, j) of NONNA_SQUARE_M: (elevation float32 with NaN, inverse transform,
    m per cell in Mercator) or None where NONNA has no grid; kept in .cache/enc/nonna/ (an npz per
    square), so each square is fetched once and every later leg and plan reads it from disk. In a plan
    (common.PLAN) a kept square past its age is used as kept and put on the background download's list
    (_want); elsewhere it is fetched again, and kept if the service does not answer. A square not had
    is None for this run, noted in _nonna_failed (the leg's warning says so) and data_missing."""
    import io
    import numpy as np
    key = (i, j)
    with _nonna_lock:
        if key in _nonna_mem:
            return _nonna_mem[key]
        lock = _nonna_locks.setdefault(key, threading.Lock())
    with lock:
        if key in _nonna_mem:
            return _nonna_mem[key]
        path = NONNA_DIR / f"{i}_{j}.npz"
        kept = None
        if path.exists():
            with np.load(path) as z:
                kept = (z["elev"], tuple(z["transform"])) if z["elev"].size else (None, None)
            age = (time.time() - path.stat().st_mtime) / 86400
            current = age < (NONNA_MAX_AGE_DAYS if kept[0] is not None else NONNA_EMPTY_DAYS)
            from . import common
            if current or common.PLAN:
                if not current:
                    _want(key)                  # the background download fetches it again
                    days = NONNA_MAX_AGE_DAYS if kept[0] is not None else NONNA_EMPTY_DAYS
                    mt = path.stat().st_mtime
                    common.used_due("the CHS depth grid (NONNA)", mt, mt + days * 86400, days)
                return _nonna_set(key, *kept)
        from .common import data_missing, http_bytes
        x0, y0 = i * NONNA_SQUARE_M, j * NONNA_SQUARE_M
        params = [("service", "WCS"), ("request", "GetCoverage"), ("version", "2.0.1"), ("CoverageId", NONNA_COVERAGE),
                  ("format", "image/tiff"), ("subset", f"X({x0},{x0 + NONNA_SQUARE_M})"),
                  ("subset", f"Y({y0},{y0 + NONNA_SQUARE_M})")]
        try:
            data = http_bytes(NONNA_WCS, params)
        except Exception:
            _want(key)                      # the background download fetches it first
            if kept is not None:
                return _nonna_set(key, *kept)
            with _nonna_lock:
                _nonna_mem[key] = None      # not asked again in this run
                _nonna_failed.add(key)
            data_missing("the CHS depth grid (NONNA) for some Canadian legs", NONNA_WCS)
            return None
        elev, tr = None, None
        if data.startswith((b"II*", b"MM\x00*")):
            from rasterio.io import MemoryFile
            with MemoryFile(data) as mf, mf.open() as ds:
                elev = ds.read(1).astype(np.float32)
                elev[(elev > 1e30) | (elev < -1e5)] = np.nan
                t = ds.transform
                tr = (t.a, t.b, t.c, t.d, t.e, t.f)
            if not np.isfinite(elev).any():
                elev, tr = None, None
        save_npz(path, elev=elev if elev is not None else np.zeros(0, np.float32),
                 transform=np.array(tr if tr else (0,) * 6, float))
        return _nonna_set(key, elev, tr)


NONNA_WANTED = NONNA_DIR / "wanted.json"   # squares a plan asked for and could not get, or used past their age
_nonna_failed: set[tuple[int, int]] = set()   # squares not had in this run (the service did not answer)


def nonna_failed_near(pts: list[tuple[float, float]], radius_m: float = 0) -> bool:
    """Whether a square these points read (nonna_depths) could not be had in this run."""
    return any(k in _nonna_failed for lat, lon in pts for k in nonna_squares_near(lat, lon, radius_m))
_want_lock = threading.Lock()


def _want(key) -> None:
    with _want_lock:
        have = nonna_wanted()
        if key not in have:
            try:
                write_atomic(NONNA_WANTED, json.dumps([list(k) for k in have + [key]]))
            except OSError:
                pass


def nonna_wanted() -> list[tuple[int, int]]:
    """The squares plans asked for and could not get, not kept since (the background download's first)."""
    try:
        keys = [tuple(k) for k in json.loads(NONNA_WANTED.read_text(encoding="utf-8"))]
    except (OSError, ValueError):
        return []
    return [k for k in keys if not nonna_kept(*k)]


def nonna_kept(i: int, j: int) -> bool:
    """Whether square (i, j) is kept and current (a grid within NONNA_MAX_AGE_DAYS, an empty answer
    within NONNA_EMPTY_DAYS)."""
    path = NONNA_DIR / f"{i}_{j}.npz"
    try:
        age = (time.time() - path.stat().st_mtime) / 86400
        if age >= NONNA_MAX_AGE_DAYS:
            return False
        if age < NONNA_EMPTY_DAYS:
            return True
        import numpy as np
        with np.load(path) as z:
            return bool(z["elev"].size)
    except (OSError, ValueError, KeyError):
        return False


def nonna_square_fetch(i: int, j: int) -> None:
    """Fetch square (i, j) if it is not kept and current (the background download)."""
    if not nonna_kept(i, j):
        with _nonna_lock:
            _nonna_mem.pop((i, j), None)
        _nonna_square(i, j)


def nonna_square_of(lat: float, lon: float) -> tuple[int, int]:
    x, y = merc(lat, lon)
    return int(math.floor(x / NONNA_SQUARE_M)), int(math.floor(y / NONNA_SQUARE_M))


def nonna_square_centre(i: int, j: int) -> tuple[float, float]:
    return unmerc((i + 0.5) * NONNA_SQUARE_M, (j + 0.5) * NONNA_SQUARE_M)


def nonna_squares_near(lat: float, lon: float, radius_m: float) -> list[tuple[int, int]]:
    """The squares a circle of radius_m (ground m) around the point touches."""
    x, y = merc(lat, lon)
    r = radius_m / math.cos(math.radians(lat))
    return [(i, j) for i in range(int(math.floor((x - r) / NONNA_SQUARE_M)), int(math.floor((x + r) / NONNA_SQUARE_M)) + 1)
            for j in range(int(math.floor((y - r) / NONNA_SQUARE_M)), int(math.floor((y + r) / NONNA_SQUARE_M)) + 1)]


def _nonna_set(key, elev, tr):
    from affine import Affine
    val = None if elev is None else (elev, ~Affine(*tr), abs(tr[0]))
    with _nonna_lock:
        _nonna_mem[key] = val
    return val


def nonna_depths(pts: list[tuple[float, float]], radius_m: float = 0) -> list[float | None]:
    """NONNA depth (m below chart datum, positive) at each point, the shallowest cell within
    radius_m; None where NONNA has no data. Read from the fixed squares (_nonna_square), every
    square the point's circle touches, so a point by a square's edge sees both sides."""
    import numpy as np
    try:
        import rasterio  # noqa: F401
    except ImportError:
        return [None] * len(pts)
    out: list[float | None] = [None] * len(pts)
    for k, (lat, lon) in enumerate(pts):
        x, y = merc(lat, lon)
        r_merc = radius_m / math.cos(math.radians(lat))          # ground m to Mercator m
        best = None
        for i, j in nonna_squares_near(lat, lon, radius_m):
            sq = _nonna_square(i, j)
            if sq is None:
                continue
            elev, inv, cell = sq
            rc = int(math.ceil(r_merc / cell)) if r_merc else 0
            c, r = inv * (x, y)
            r, c = int(math.floor(r)), int(math.floor(c))
            r0, c0 = max(0, r - rc), max(0, c - rc)
            win = elev[r0:max(r0, r + rc + 1), c0:max(c0, c + rc + 1)]
            if win.size and np.isfinite(win).any():
                v = float(np.nanmax(win))                  # the shallowest: highest elevation
                best = v if best is None else max(best, v)
        if best is not None:
            out[k] = -best
            NONNA_READ["any"] = True
    return out


def leg_check(lat1: float, lon1: float, lat2: float, lon2: float, min_m: float, buffer_m: float = 100) -> dict:
    """Depth check of a leg on the Canadian charts, as depth.chart_check does on the NOAA charts:
    every 25 m along the leg the most detailed chart's depth area (FAIL in one under min_m or on
    land, UNDECIDED in a band that spans it), and soundings, rocks, wrecks and obstructions
    under min_m (or of unknown depth) within buffer_m (FAIL). A leg that runs off the Canadian charts
    is UNDECIDED: the rest of it was not checked. An UNDECIDED leg is decided with
    NONNA: its shallowest value within 25 m of the undecided stretches, else it stays UNDECIDED.
    Returns {"status", "reasons", "min_m", "nonna_min_m", "covered"}; covered False when no
    Canadian chart covers the leg."""
    import numpy as np
    from .common import distance_m
    D = distance_m(lat1, lon1, lat2, lon2)
    n = max(2, int(D / 25) + 1)
    f = np.linspace(0, 1, n)
    pts = [(lat1 + (lat2 - lat1) * t, lon1 + (lon2 - lon1) * t) for t in f]
    cl = classes(np.array([p[0] for p in pts]), np.array([p[1] for p in pts]))
    res = {"status": "PASS", "reasons": [], "min_m": None, "nonna_min_m": None, "covered": True}
    if cl is None or not ((cl == WATER) | (cl == LAND)).any():
        res.update(status="NO CHART DATA", covered=False, reasons=["no Canadian chart"])
        return res
    pad = (buffer_m + 50) / M_PER_DEG_LAT
    padx = pad / math.cos(math.radians(max(lat1, lat2)))
    objs = depth_objects(min(lat1, lat2) - pad, min(lon1, lon2) - padx, max(lat1, lat2) + pad, max(lon1, lon2) + padx)
    chart_m = charted_m(min_m)                   # NONNA below against the exact depth
    dc = depth_classes_along(pts, chart_m, objs)
    ft = lambda m: f"{m * FT_PER_M:.0f} ft"
    if (cl == LAND).any():
        res["status"] = "FAIL"
        res["reasons"].append("crosses land (Canadian chart)")
    shoal = [d for (k, d, d2), c in zip(dc, cl) if k == D_SHOAL]
    nodep = sum(1 for (k, _, _), c in zip(dc, cl) if k == D_NONE and c == WATER)
    nochart = sum(1 for (k, _, _), c in zip(dc, cl) if k == D_NONE and c not in (WATER, LAND))
    band = [i for i, (k, _, _) in enumerate(dc) if k == D_BAND]
    d1s = [d for k, d, _ in dc if k != D_NONE]
    res["min_m"] = min(d1s) if d1s else None
    if shoal:
        res["status"] = "FAIL"
        res["reasons"].append(f"crosses charted depths from {ft(min(shoal))} for {len(shoal) * D / (n - 1):.0f} m (Canadian chart)")
    if nodep > 2:
        res["status"] = "FAIL"
        res["reasons"].append(f"no charted depth area for {nodep * D / (n - 1):.0f} m (Canadian chart: land or drying)")
    # hazards within buffer_m of the leg
    for h in hazards_near(objs, lat1, lon1, lat2, lon2, chart_m, buffer_m):
        res["status"] = "FAIL"
        dep = ft(h["depth"]) if h["depth"] is not None else "unknown depth"
        r = f"{h['kind']}{(' ' + repr(h['name'])) if h.get('name') else ''} {dep} within {buffer_m:.0f} m (Canadian chart)"
        if r not in res["reasons"]:
            res["reasons"].append(r)
    if res["status"] == "PASS" and band:
        sel = [pts[i] for i in band]
        nd = nonna_depths(sel, radius_m=25)
        have = [v for v in nd if v is not None]
        if have and len(have) == len(nd):
            res["nonna_min_m"] = min(have)
            if min(have) < min_m:
                res["status"] = "FAIL"
                res["reasons"].append(f"NONNA depth grid {ft(min(have))} within 25 m, where the Canadian chart has a band")
            else:
                res["reasons"].append(f"Canadian chart band {ft(min(dc[i][1] for i in band))}–{ft(max(dc[i][2] for i in band))} "
                                      f"settled by NONNA: least {ft(min(have))} within 25 m")
        else:
            res["status"] = "UNDECIDED"
            res["reasons"].append(f"Canadian chart depth band spans {ft(min_m)} for {len(band) * D / (n - 1):.0f} m"
                                  + ("; the NONNA depth grid could not be fetched for it (its server did not answer)"
                                     if nonna_failed_near(sel, 25) else "; NONNA has no data for all of it" if nd else ""))
    if res["status"] == "PASS" and nochart > 2:
        res["status"] = "UNDECIDED"
        res["reasons"].append(f"no Canadian chart for {nochart * D / (n - 1):.0f} m of it: not checked there")
    return res


# ---------------------------------------------------------------- bridges and overhead cables

CLEARANCE_FILE = CACHE_DIR / "chs_clearances.json"   # in git, like enc_clearances.json: they rarely change
CLEARANCE_MAX_AGE_DAYS = 90
CLEARANCE_TYPES = {"BRIDGE": "bridge", "CBLOHD": "cable", "PIPOHD": "cable"}   # S-57 object: kind


def _clearance_feature(x: dict) -> dict | None:
    """A BRIDGE, CBLOHD or PIPOHD object of the identify answer in the form of the NOAA list
    (depth.build_clearances): layer bridge_area, bridge_line or cable, VERCLR and VERCCL in m as
    numbers (the service gives them as text), Esri geometry in lon/lat."""
    a, g = x["attributes"], x.get("geometry") or {}
    kind = CLEARANCE_TYPES.get(a.get("objectType"))
    if not kind or not (g.get("paths") or g.get("rings") or "x" in g or g.get("points")):
        return None
    layer = "cable" if kind == "cable" else ("bridge_area" if g.get("rings") else "bridge_line")
    keep = {k: a.get(k) for k in ("OBJNAM", "CATBRG", "CATCBL", "VERDAT", "LNAM", "cellName", "compilationScale")
            if a.get(k) not in (None, "", "Null")}
    for k in ("VERCLR", "VERCCL", "VERCOP", "HORCLR"):
        v = _num(a.get(k))
        if v is not None:
            keep[k] = v
    keep["objectType"] = a.get("objectType")
    return {"scale": "chs", "layer": layer, "attributes": keep,
            "geometry": {k: v for k, v in g.items() if k in ("paths", "rings", "x", "y", "points")}}


def build_clearances(log=print) -> dict:
    """Every bridge and overhead cable (and overhead pipe) of the Canadian charts in REGION: the
    identify answer of layer 1 for each land tile that holds water, one tile at a time (the service
    refuses a computer that asks too fast), only these objects kept, each once. Saved after every
    20 tiles, with the tiles done, so a run the service stops is carried on by the next; the family
    is recorded as fetched only when every tile came."""
    import numpy as np
    from .common import record_fetch
    ni, nj = _n_tiles()
    keys = []
    for i in range(ni):
        for j in range(nj):
            t = tile(i, j, fetch=False)
            if t is not None and (np.asarray(t) == WATER).any():
                keys.append((i, j))
    try:
        data = json.loads(CLEARANCE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("complete"):
        data = {}                                  # due again: start over
    done = {tuple(k) for k in data.get("tiles_done", [])}
    feats = data.get("features", [])
    seen = {(f["attributes"].get("LNAM"), f["attributes"].get("cellName"), json.dumps(f["geometry"])[:120]) for f in feats}
    t0, failed = time.time(), []
    todo = [k for k in keys if k not in done]

    def save(complete=False):
        out = {"built": time.strftime("%Y-%m-%d"), "region": REGION, "complete": complete,
               "tiles_done": sorted(done), "features": feats}
        CLEARANCE_FILE.write_text(json.dumps(out, separators=(",", ":"), ensure_ascii=False), encoding="utf-8")
        return out
    for n, k in enumerate(todo, 1):
        try:
            res = _identify(_tile_box(*k), LAYER_FEATURES)
        except Exception as ex:
            failed.append(k)
            log(f"tile {k}: {str(ex)[:100]}")
            if len(failed) >= 3 and len(failed) == n:
                break                              # refused from the start: stop asking
            continue
        for x in res:
            f = _clearance_feature(x)
            if f:
                key = (f["attributes"].get("LNAM"), f["attributes"].get("cellName"), json.dumps(f["geometry"])[:120])
                if key not in seen:
                    seen.add(key)
                    feats.append(f)
        done.add(k)
        if n % 20 == 0:
            save()
            log(f"{n}/{len(todo)} tiles, {len(feats)} bridges and cables, {time.time() - t0:.0f} s")
    complete = all(k in done for k in keys)
    out = save(complete)
    if complete:
        record_fetch(CLEARANCE_FILE, CLEARANCE_MAX_AGE_DAYS)
    log(f"{len(done)}/{len(keys)} tiles, {len(feats)} bridges and cables" +
        ("" if complete else f"; {len(keys) - len(done)} tiles missing: run --clearances again"))
    return out


def clearance_list() -> list[dict]:
    """The Canadian bridges and cables (build_clearances), [] if not built yet. Not fetched here:
    a plan must not wait 15 minutes; a note asks for --clearances when the list is missing or due."""
    try:
        return json.loads(CLEARANCE_FILE.read_text(encoding="utf-8")).get("features", [])
    except (OSError, ValueError):
        return []


def build(workers: int = 3, force: bool | None = None) -> None:
    """Fetch every tile of REGION that is missing, or all of them when the tiles are due (older than
    MAX_AGE_DAYS by .cache/fetch_cycle.json) or force is set, reporting progress. The family is
    recorded as fetched again only when every tile came."""
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from .common import family_due, record_family, _now_iso
    if force is None:
        force = family_due("chs_land/")
    ni, nj = _n_tiles()
    keys = [(i, j) for i in range(ni) for j in range(nj)]
    started = _now_iso()
    t0, done, failed = time.time(), 0, []
    _failed.clear()
    with ThreadPoolExecutor(workers) as ex:
        futs = {ex.submit(tile, *k, True, force): k for k in keys}
        for f in as_completed(futs):
            done += 1
            if f.result() is None or futs[f] in _failed:
                failed.append(futs[f])
            if done % 20 == 0 or done == len(keys):
                print(f"{done}/{len(keys)} tiles, {time.time() - t0:.0f} s", flush=True)
    if failed:
        print(f"{len(failed)} tiles could not be fetched: {sorted(failed)}; run --build again")
    elif force:
        record_family("chs_land/", started)


def main() -> None:
    from .common import utf8_console
    utf8_console()
    import argparse
    import numpy as np
    ap = argparse.ArgumentParser(description="Canadian chart land (CHS ENC) for distances by water")
    ap.add_argument("--build", action="store_true", help="fetch every tile that is missing or older than a year")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--at", nargs=2, type=float, metavar=("LAT", "LON"), help="class of a point")
    ap.add_argument("--clearances", action="store_true",
                    help="fetch every bridge and overhead cable of the Canadian charts (about 11 min; carries on where a stopped run ended)")
    a = ap.parse_args()
    if a.clearances:
        build_clearances()
        return
    if a.build:
        build(a.workers)
    if a.at:
        k = classes(np.array([a.at[0]]), np.array([a.at[1]]))[0]
        print({WATER: "water", LAND: "land", NO_CHART: "no Canadian chart", UNKNOWN: "outside the region / no tile"}[int(k)])
    if not a.build and not a.at:
        ni, nj = _n_tiles()
        have = sorted(TILE_DIR.glob("*.png")) if TILE_DIR.exists() else []
        print(f"{len(have)} of {ni * nj} tiles in {TILE_DIR}")


if __name__ == "__main__":
    main()
