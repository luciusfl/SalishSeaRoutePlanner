"""Depth, hazard and clearance check for a route leg (US waters), per instructions/Sources.md.

Step 1  ENC Direct (NOAA chart data, m below MLLW), all chart scales:
        land crossed, depth areas crossed, soundings and hazards within BUFFER_M, bridges and
        overhead cables crossed. Leg result: FAIL / PASS / UNDECIDED.
Step 2  UNDECIDED (a crossed depth band spans the minimum depth): sample a depth grid every GRID_STEP_M along the
        leg (NCEI DEM, and BlueTopo if asked), convert NAVD88 -> MLLW, take the shallowest.

CLI:  uv run -m tools.depth LAT1 LON1 LAT2 LON2 [--grid ncei|bluetopo|both] [--buffer 100]
      uv run -m tools.depth --bridges    (every charted bridge and cable against the air draft)
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .common import (charted_m, write_atomic, is_fresh, record_fetch, CACHE_DIR, ENC_CACHE, ENC_MAX_AGE_DAYS, cached_json, distance_m, http_bytes,
                     http_json, every_page, position_link, point_in_rings, points_along, stored_json, utf8_console, M_PER_DEG_LAT, off_line_m)
from .units import feet_from_metres, metres_from_feet, nm_from_metres
from . import common, retry, safewater
from .services import NOAA_CHARTS
from .tides import datums

BUFFER_M = 100
# In the channel of a pass with a stored line (.cache/passes.json): the line and the water within
# PASS_CORRIDOR_M of it, the margin from rocks, wrecks, obstructions and shoal soundings is PASS_BUFFER_M
# and the minimum depth the boat's pass depth (draft + pass margin: 12 ft for the Tartan 4100), for the
# path finder's grid and for the leg check alike (the user, 2026-12-23: in the narrow passes a skipper
# goes closer on purpose, near slack, on the chart). The stored line's own legs were checked at
# 30 m (15 m on a shallow pass) when they were written.
PASS_BUFFER_M = 50
PASS_CORRIDOR_M = 300
_corridors = None


def pass_corridors() -> list[tuple[str, list, tuple]]:
    """[(pass name, line points, (south, west, north, east) of the channel)] of every stored line."""
    global _corridors
    if _corridors is None:
        from .common import records
        _corridors = []
        for p in records("passes"):         # (the pass line editor's trial copy too: common.records_from)
            pts = p.get("line") or []
            if len(pts) < 2:
                continue
            pad = PASS_CORRIDOR_M / M_PER_DEG_LAT
            padx = pad / math.cos(math.radians(pts[0][0]))
            _corridors.append((p["name"], pts, (min(a for a, _ in pts) - pad, min(b for _, b in pts) - padx,
                                                max(a for a, _ in pts) + pad, max(b for _, b in pts) + padx)))
    return _corridors


def in_pass_channel(lat1, lon1, lat2=None, lon2=None) -> str | None:
    """The pass whose channel holds the point, or the whole leg (every 50 m of it), else None."""
    pts = [(lat1, lon1)] if lat2 is None else points_along(lat1, lon1, lat2, lon2, 50)
    for name, line, (s, w, n, e) in pass_corridors():
        if all(s <= a <= n and w <= b <= e and off_line_m(a, b, line) <= PASS_CORRIDOR_M for a, b in pts):
            return name
    return None
GRID_STEP_M = 25

ENC = "https://gis.charttools.noaa.gov/arcgis/rest/services/encdirect"
SCALES = ["enc_harbour", "enc_approach", "enc_coastal", "enc_general"]
LAYERS = {  # our key -> layer-name suffix in each service
    "land": ".Land_Area", "depth": ".Depth_Area", "dredged": ".Dredged_Area", "sounding": ".Sounding_point",
    "obstruction_pt": ".Obstruction_point", "obstruction_area": ".Obstruction_area",
    "obstruction_line": ".Obstruction_line",
    "rock": ".Underwater_Awash_Rock_point", "wreck_pt": ".Wreck_point", "wreck_area": ".Wreck_area",
    "bridge_line": ".Bridge_line", "bridge_area": ".Bridge_area", "cable": ".Cable_Overhead_line",
    "coverage": ".Coverage_area",
}
COVERAGE_STEP_M = 100
PARALLEL = 8              # concurrent chart queries
HAZARDS = ("obstruction_pt", "obstruction_area", "obstruction_line", "rock", "wreck_pt", "wreck_area")
HAZARD_LAYERS = ("sounding",) + HAZARDS    # kept for the whole region (hazard_layers), not fetched per route
CLEARANCES = ("bridge_line", "bridge_area", "cable")

NCEI = "https://gis.ngdc.noaa.gov/arcgis/rest/services/DEM_mosaics/DEM_all/ImageServer"
NCEI_BATCH = 200
BLUETOPO_S3 = "https://noaa-ocs-nationalbathymetry-pds.s3.amazonaws.com"


@dataclass
class LegCheck:
    status: str = "PASS"                      # PASS / FAIL / UNDECIDED / NO CHART DATA
    reasons: list[str] = field(default_factory=list)
    shallowest_chart_m: float | None = None   # lowest DRVAL1 of depth areas crossed
    grid_min_ft_mllw: float | None = None
    grid_min_at: tuple[float, float] | None = None
    grid_source: str = ""
    clearances: list[dict] = field(default_factory=list)
    decision_chart: str = ""                  # chart scale used for land/depth-area decision
    land: bool = False
    shoal_area_m: float | None = None         # shallowest failing depth area (DRVAL1)
    shoal_sounding_m: float | None = None
    hazards: list[str] = field(default_factory=list)
    buffer_m: float = 100                     # the distance from hazards this leg was checked at (50 m in a pass's channel)
    need_ft: float | None = None              # the depth it was checked to keep (the pass depth in a pass's channel)

    def fail(self, why: str) -> None:
        self.status = "FAIL"
        if why not in self.reasons:
            self.reasons.append(why)

    def summary(self) -> str:
        """One short line: what makes the leg fail or undecided."""
        parts = []
        if self.land:
            parts.append("crosses land")
        if self.shoal_area_m is not None:
            parts.append(f"crosses charted depths from {_ft(self.shoal_area_m)}")
        if self.shoal_sounding_m is not None:
            parts.append(f"sounding {_ft(self.shoal_sounding_m)} within {self.buffer_m:.0f} m")
        if self.hazards:
            parts.append(f"{len(self.hazards)} hazard(s) within {self.buffer_m:.0f} m ({', '.join(sorted(set(self.hazards)))})")
        if self.grid_min_ft_mllw is not None and self.need_ft and self.grid_min_ft_mllw < self.need_ft:
            parts.append(f"grid minimum {self.grid_min_ft_mllw:.0f} ft MLLW")
        if not parts:
            parts = [x for x in self.reasons if not x.startswith("grid")][:2]
        return "; ".join(parts)


# ================================================================ ENC Direct

def _layer_ids(svc: str) -> dict[str, int]:
    meta = cached_json(f"enc_layers/{svc}.json", f"{ENC}/{svc}/MapServer", {"f": "json"}, max_age_days=30)
    ids = {}
    for key, suffix in LAYERS.items():
        for l in meta["layers"]:
            if l["name"].endswith(suffix) and not l.get("subLayerIds"):
                ids[key] = l["id"]
                break
    return ids


def _query(svc: str, layer: int, line: dict, buffer_m: float = 0, geometry: bool = False) -> list[dict]:
    p = {"geometry": json.dumps(line), "geometryType": "esriGeometryPolyline", "inSR": 4326,
         "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "f": "json",
         "returnGeometry": "true" if geometry else "false"}
    if geometry:
        p["outSR"] = 4326
    if buffer_m:
        p.update(distance=buffer_m, units="esriSRUnit_Meter")
    d = NOAA_CHARTS.query(f"{ENC}/{svc}/MapServer/{layer}/query", p)
    if "error" in d:
        raise RuntimeError(f"{svc}/{layer}: {d['error']}")
    if geometry:
        return d.get("features", [])
    return [f["attributes"] for f in d.get("features", [])]


def _ft(m) -> str:
    return f"{feet_from_metres(m):.0f} ft" if m is not None else "?"


def _query_all(line: dict, buffer_m: float, skip: tuple[str, ...] = ()) -> dict[tuple[str, str], list]:
    """Every layer query of every scale, run in parallel. Key: (service, layer key)."""
    jobs = {}
    for svc in SCALES:
        for key, lid in _layer_ids(svc).items():
            if key in skip:
                continue
            buf = buffer_m if key in HAZARDS or key == "sounding" else 30 if key in CLEARANCES else 0
            jobs[(svc, key)] = (svc, lid, line, buf, key == "coverage")
    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        futs = {k: ex.submit(_query, *args) for k, args in jobs.items()}
        return {k: f.result() for k, f in futs.items()}


# ---------------------------------------------------------------- local chart check

AREA_MARGIN_NM = 3.0       # chart area fetched around the route's waypoints
_area: "ChartArea | None" = None


def _np():
    import numpy as np
    return np


class ChartsDown(RuntimeError):
    """No chart for water the plan needs: its server gave none and none is kept. The plan stops with this
    text, as it must not go on without depths."""


def charts_down(ex: Exception) -> ChartsDown:
    return ChartsDown("No plan was made: NOAA's chart server did not give a usable answer, and the charts of this water are not kept "
                      f"on this computer yet, so the depths could not be checked. Try again later. ({str(ex)[:100]})")


AREA_TILE_DEG = 0.5         # the chart is fetched in fixed tiles of this size (lat and lon)


def area_tiles(south: float, west: float, north: float, east: float) -> list[tuple[float, float, float, float]]:
    """The fixed tiles (south, west, north, east) that cover the box."""
    T = AREA_TILE_DEG
    return [(i * T, j * T, (i + 1) * T, (j + 1) * T)
            for i in range(math.floor(south / T), math.floor(north / T) + 1)
            for j in range(math.floor(west / T), math.floor(east / T) + 1)]


class ChartArea:
    """The ENC land, depth, dredged and coverage areas of all scales, with full geometry, for the
    fixed tiles that cover a box (16 queries a tile, each kept in .cache/enc/ until its charts change, so any
    route in the same tiles needs no query); soundings and hazards from the region's list
    (hazard_layers), bridges and cables from clearance_features(). chart_check then answers its
    questions locally, with the same tests the server applies: polygons crossed by the leg,
    features within a buffer of it. A leg that reaches outside the tiles (with its buffer) is
    still checked on the server."""

    def __init__(self, south: float, west: float, north: float, east: float):
        try:
            self._read(south, west, north, east)
        except common.SERVER_DOWN as ex:
            raise charts_down(ex) from ex

    def _read(self, south: float, west: float, north: float, east: float) -> None:
        tiles = area_tiles(south, west, north, east)
        self.box = (min(t[0] for t in tiles), min(t[1] for t in tiles), max(t[2] for t in tiles), max(t[3] for t in tiles))
        jobs = [(svc, key, lid, t) for t in tiles for svc in SCALES for key, lid in _layer_ids(svc).items()
                if key not in CLEARANCES and key not in HAZARD_LAYERS]

        def fetch(j):
            svc, key, lid, (s, w, n, e) = j
            env = {"xmin": w, "ymin": s, "xmax": e, "ymax": n, "spatialReference": {"wkid": 4326}}
            return _prepared_envelope(svc, lid, env, geometry=key == "coverage")
        with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
            res = list(ex.map(fetch, jobs))
        merged: dict[tuple[str, str], dict] = {}
        for (svc, key, _, _), fs in zip(jobs, res):   # a feature across a tile edge comes in each tile
            m = merged.setdefault((svc, key), {})
            for f in fs:
                a = f["raw"].get("attributes") or {}
                m.setdefault(a.get("OBJECTID", json.dumps(a, sort_keys=True)), f)
        self.layers = {k: _Layer(m.values()) for k, m in merged.items()}
        self.layers.update(hazard_layers())
        self.n_features = sum(len(v) for v in self.layers.values())

    def contains(self, lat1, lon1, lat2, lon2, pad_m: float) -> bool:
        s, w, n, e = self.box
        dlat = pad_m / M_PER_DEG_LAT
        dlon = dlat / max(0.2, math.cos(math.radians((lat1 + lat2) / 2)))
        return (min(lat1, lat2) - dlat >= s and max(lat1, lat2) + dlat <= n
                and min(lon1, lon2) - dlon >= w and max(lon1, lon2) + dlon <= e)

    def query_all(self, lat1, lon1, lat2, lon2, buffer_m: float) -> dict[tuple[str, str], list]:
        """Same answer as _query_all: attributes per (service, layer key); coverage as features."""
        out = {}
        for (svc, key), feats in self.layers.items():
            buf = buffer_m if key in HAZARDS or key == "sounding" else 0
            out[(svc, key)] = _near(feats, lat1, lon1, lat2, lon2, buf, raw=key == "coverage")
        return out


def _page_params(geom: dict, start: int, gtype: str = "esriGeometryEnvelope") -> dict:
    """What to ask NOAA's chart server for one page of a layer's features, with full geometry, in a box or other shape."""
    return {"geometry": json.dumps(geom), "geometryType": gtype, "inSR": 4326, "outSR": 4326,
            "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "returnGeometry": "true",
            "resultOffset": start, "resultRecordCount": 1000, "f": "json"}


def _query_envelope(svc: str, lid: int, env: dict, starts: list | None = None) -> list[dict]:
    """Every feature of one layer in the box, with full geometry (paged). starts: filled with the
    offset of each page asked."""
    def page(start):
        if starts is not None:
            starts.append(start)
        return NOAA_CHARTS.query(f"{ENC}/{svc}/MapServer/{lid}/query", _page_params(env, start))
    return every_page(page, f"{svc}/{lid}")


PREPARED_VERSION = 1      # the ready-to-use form's layout (_pack): a new one makes every square again


def _prepared_envelope(svc: str, lid: int, env: dict, geometry: bool = False) -> list[dict]:
    """The features of _query_envelope as _prep() makes them, from the ready-to-use form kept in the
    answer store (prepared_get): their attributes and coordinate arrays, read about 30 times faster than
    the answers' JSON. Used only while every page it was made from is the kept answer and still fresh
    (the same rule as NOAA_CHARTS.query: its age, and no chart update in its box); else the pages are
    asked as before (from the store or the server) and the form made again. raw holds the attributes,
    and with geometry also the geometry (the coverage areas' rings, for _covers)."""
    from . import encupdates
    from .common import answer_fetched, answer_key, prepared_get, prepared_put
    url = f"{ENC}/{svc}/MapServer/{lid}/query"
    pkey = answer_key(f"prepared{PREPARED_VERSION}|{url}", env)
    box = encupdates.query_box(_page_params(env, 0))
    now = time.time()

    def kept(start):
        mt = answer_fetched(ENC_CACHE, ENC_MAX_AGE_DAYS, answer_key(url, _page_params(env, start)))
        return mt if mt is not None and now - mt < ENC_MAX_AGE_DAYS * 86400 and encupdates.fresh(mt, box) else None

    got = prepared_get(ENC_CACHE, ENC_MAX_AGE_DAYS, pkey)
    if got is not None:
        made, blob = got
        if [kept(st) for st in made["starts"]] == made["times"]:
            return _unpack(blob, geometry)
    starts = []
    feats = _query_envelope(svc, lid, env, starts)
    times = [kept(st) for st in starts]
    if None not in times:                     # every page kept (an answer not kept: made again next time)
        prepared_put(ENC_CACHE, ENC_MAX_AGE_DAYS, pkey, {"starts": starts, "times": times}, _pack(feats))
    out = [_prep(f) for f in feats]
    if not geometry:
        for f in out:
            f["raw"] = {"attributes": f["raw"].get("attributes")}
    return out


_KINDS = ("point", "line", "polygon", "none")


def _pack(feats: list[dict]) -> bytes:
    """Features as arrays (npz, not compressed: unpacking is the point): kind, parts per feature, points
    per part, the lon/lat of every point, and the attributes as JSON."""
    import io
    np = _np()
    kinds, nparts, npts, coords = [], [], [], []
    for f in feats:
        g = f.get("geometry") or {}
        if "x" in g:
            k, parts = 0, [[[g["x"], g["y"]]]]
        elif "points" in g:
            k, parts = 0, [g["points"]]
        elif "paths" in g:
            k, parts = 1, [x for x in g["paths"] if x]
        elif "rings" in g:
            k, parts = 2, [x for x in g["rings"] if x]
        else:
            k, parts = 3, []
        kinds.append(k)
        nparts.append(len(parts))
        for x in parts:
            npts.append(len(x))
            coords.extend(q[:2] for q in x)
    b = io.BytesIO()
    np.savez(b, kinds=np.array(kinds, dtype=np.uint8), nparts=np.array(nparts, dtype=np.int32),
             npts=np.array(npts, dtype=np.int32), coords=np.array(coords, dtype=float).reshape(-1, 2),
             attrs=np.frombuffer(json.dumps([f.get("attributes") for f in feats]).encode("utf-8"), dtype=np.uint8))
    return b.getvalue()


def _unpack(blob: bytes, geometry: bool = False) -> list[dict]:
    """_pack's bytes as _prep() features (the bounding boxes from the arrays at once)."""
    import io
    np = _np()
    z = np.load(io.BytesIO(blob))
    attrs = json.loads(z["attrs"].tobytes())
    coords, npts, nparts, kinds = z["coords"], z["npts"], z["nparts"], z["kinds"]
    parts = np.split(coords, np.cumsum(npts)[:-1]) if len(npts) else []
    pend = np.cumsum(nparts)
    have = np.flatnonzero(nparts > 0)
    bb = np.tile(np.array([1e9, 1e9, -1e9, -1e9]), (len(attrs), 1))
    if len(have):
        fpts = np.add.reduceat(npts, (pend - nparts)[have])          # points of each feature that has parts
        starts = np.concatenate(([0], np.cumsum(fpts)[:-1])).astype(np.int64)
        bb[have] = np.column_stack((np.minimum.reduceat(coords, starts), np.maximum.reduceat(coords, starts)))
    pe, npl, kl, bbl = pend.tolist(), nparts.tolist(), kinds.tolist(), bb.tolist()
    out = []
    for i, a in enumerate(attrs):
        ps = parts[pe[i] - npl[i]:pe[i]]
        raw = {"attributes": a}
        if geometry and ps:
            raw["geometry"] = ({"points": ps[0].tolist()} if kl[i] == 0 else
                               {("points", "paths", "rings", "none")[kl[i]]: [x.tolist() for x in ps]})
        out.append({"kind": _KINDS[kl[i]], "parts": ps, "bbox": tuple(bbl[i]), "raw": raw})
    return out


def _prep(f: dict) -> dict:
    """Feature with its parts as lon/lat arrays and its bounding box."""
    np = _np()
    g = f.get("geometry") or {}
    if "x" in g:
        kind, parts = "point", [np.array([[g["x"], g["y"]]], dtype=float)]
    elif "points" in g:
        kind, parts = "point", [np.array([p[:2] for p in g["points"]], dtype=float)]
    elif "paths" in g:
        kind, parts = "line", [np.array([p[:2] for p in path], dtype=float) for path in g["paths"] if path]
    elif "rings" in g:
        kind, parts = "polygon", [np.array([p[:2] for p in ring], dtype=float) for ring in g["rings"] if ring]
    else:
        kind, parts = "none", []
    if parts:
        allp = np.vstack(parts)
        bbox = (allp[:, 0].min(), allp[:, 1].min(), allp[:, 0].max(), allp[:, 1].max())
    else:
        bbox = (1e9, 1e9, -1e9, -1e9)
    return {"kind": kind, "parts": parts, "bbox": bbox, "raw": f}


def _seg_point_dist(a, b, p):
    """Distance from points p (n, 2) to segment a-b."""
    np = _np()
    ab = b - a
    L = float(ab @ ab)
    t = np.zeros(len(p)) if L == 0 else np.clip(((p - a) @ ab) / L, 0, 1)
    return np.hypot(*(p - (a + t[:, None] * ab)).T)


def _edges_dist(a, b, P, Q):
    """Distance from segment a-b to each edge P[i]-Q[i] (0 where they cross)."""
    np = _np()
    def cross(o, u, v):
        return (u[..., 0] - o[..., 0]) * (v[..., 1] - o[..., 1]) - (u[..., 1] - o[..., 1]) * (v[..., 0] - o[..., 0])
    d1, d2 = cross(P, Q, a[None, :]), cross(P, Q, b[None, :])
    d3, d4 = cross(a[None, :], b[None, :], P), cross(a[None, :], b[None, :], Q)
    crosses = (((d1 > 0) & (d2 < 0)) | ((d1 < 0) & (d2 > 0))) & (((d3 > 0) & (d4 < 0)) | ((d3 < 0) & (d4 > 0)))
    dist = np.minimum.reduce([_seg_point_dist(a, b, P), _seg_point_dist(a, b, Q),
                              _pt_edges_dist(a, P, Q), _pt_edges_dist(b, P, Q)])
    dist[crosses] = 0.0
    return dist


def _pt_edges_dist(p, P, Q):
    np = _np()
    E = Q - P
    L = (E * E).sum(axis=1)
    t = np.where(L > 0, ((p[None, :] - P) * E).sum(axis=1) / np.where(L > 0, L, 1), 0)
    t = np.clip(t, 0, 1)
    return np.hypot(*(p[None, :] - (P + t[:, None] * E)).T)


def prepare_area(points: list[tuple[float, float]], margin_nm: float = AREA_MARGIN_NM) -> ChartArea:
    """Fetch the chart for the box around points (plus margin) and use it for chart_check from now on."""
    global _area
    lats, lons = [p[0] for p in points], [p[1] for p in points]
    dlat = margin_nm / 60
    dlon = dlat / math.cos(math.radians(sum(lats) / len(lats)))
    box = (min(lats) - dlat, min(lons) - dlon, max(lats) + dlat, max(lons) + dlon)
    if _area is not None:                     # already fetched (e.g. by the path finder): reuse it
        s, w, n, e = _area.box
        if s <= box[0] and w <= box[1] and n >= box[2] and e >= box[3]:
            return _area
    _area = ChartArea(*box)
    return _area


def use_area(south: float, west: float, north: float, east: float) -> ChartArea:
    """Fetch the chart for this box and use it for chart_check from now on."""
    global _area
    _area = ChartArea(south, west, north, east)
    return _area


def clear_area() -> None:
    global _area
    _area = None


# ---------------------------------------------------------------- bridges and overhead cables

CLEARANCE_FILE = CACHE_DIR / "enc_clearances.json"   # kept in git: bridges and cables rarely change
CLEARANCE_MAX_AGE_DAYS = 90
SALISH_BOX = {"xmin": -125.0, "ymin": 46.9, "xmax": -122.0, "ymax": 49.1, "spatialReference": {"wkid": 4326}}
_clearances: dict[tuple[str, str], list[dict]] | None = None


def charted_clearance(key: str, a: dict) -> float | None:
    """The clearance (m) a chart gives a crossing (its layer key and attributes): under a cable the safe
    one, which keeps off its voltage, where charted."""
    return a.get("VERCLR") if key != "cable" else (a.get("VERCCL") or a.get("VERCLR"))


def build_clearances() -> dict:
    """Every bridge (line and area) and overhead cable on the US charts of the Salish Sea, all
    scales, with geometry; written to .cache/enc_clearances.json."""
    jobs = [(svc, key, lid) for svc in SCALES for key, lid in _layer_ids(svc).items() if key in CLEARANCES]
    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        res = list(ex.map(lambda j: _query_envelope(j[0], j[2], SALISH_BOX), jobs))
    data = {"built": time.strftime("%Y-%m-%d"), "box": SALISH_BOX,
            "features": [{"scale": svc, "layer": key, "attributes": f.get("attributes", {}), "geometry": f.get("geometry")}
                         for (svc, key, _), fs in zip(jobs, res) for f in fs]}
    CLEARANCE_FILE.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")
    record_fetch(CLEARANCE_FILE, CLEARANCE_MAX_AGE_DAYS)
    return data


def clearance_features() -> dict[tuple[str, str], list[dict]]:
    """The cached bridges and cables per (scale, layer key), rebuilt when older than
    CLEARANCE_MAX_AGE_DAYS (the old file is kept if the rebuild fails, e.g. offline)."""
    global _clearances
    if _clearances is None:
        data = None
        old = CLEARANCE_FILE.exists() and not is_fresh(CLEARANCE_FILE, CLEARANCE_MAX_AGE_DAYS)   # age from fetch_cycle.json
        if not CLEARANCE_FILE.exists() or old:
            try:
                data = build_clearances()
            except Exception:
                if not CLEARANCE_FILE.exists():
                    raise
                from .common import fetched_at, stale_used
                stale_used("the charted bridges and overhead cables (US charts)", fetched_at(CLEARANCE_FILE),
                           "NOAA chart server")
        if data is None:
            data = json.loads(CLEARANCE_FILE.read_text(encoding="utf-8"))
        out = {(svc, key): _Layer() for svc in SCALES + ["chs"] for key in CLEARANCES}
        from . import chs                          # the Canadian charts' (chs.build_clearances), scale "chs"
        for f in data["features"] + chs.clearance_list():
            out.setdefault((f["scale"], f["layer"]), _Layer()).append(_prep({"attributes": f["attributes"], "geometry": f["geometry"]}))
        _clearances = out
    return _clearances


def _in_salish_box(lat1, lon1, lat2, lon2) -> bool:
    b = SALISH_BOX
    return all(b["ymin"] <= la <= b["ymax"] and b["xmin"] <= lo <= b["xmax"] for la, lo in ((lat1, lon1), (lat2, lon2)))


# ---------------------------------------------------------------- how well the water was surveyed

SURVEY_FILE = CACHE_DIR / "enc_surveys.json"         # in git: the poorly surveyed and the ungraded waters of the US harbour charts
CHART_ERROR_FT = 4.0                                 # the chart's error in the boat's depth margin (design/Boat.md)
GRADES = {4: "C", 5: "D", 6: "U"}                    # CATZOC, the ENC's zone of confidence (1 A1, 2 A2, 3 B: within CHART_ERROR_FT)
UNGRADED = {"grade": 0, "from": "", "to": ""}        # US water without a grade on the harbour charts
UNGRADED_CELL = (0.00075, 0.0005)                    # lon, lat: about 55 m
_surveys: list[dict] | None = None
_ungraded: tuple | None = None                       # (cells, west edge, north edge, cell size)


def survey_error_ft(catzoc: int, depth_ft: float) -> float:
    """How far a charted depth may be off (S-57's zones of confidence, 95 %): C 2 m + 5 % of the depth. D is
    "worse than C" and U not assessed, without a figure: taken as twice C, as is water without a grade (0)."""
    e = feet_from_metres(2) + 0.05 * depth_ft
    return e if catzoc == 4 else 2 * e


def build_surveys() -> dict:
    """The waters graded C, D or U on the US harbour charts of the Salish Sea (Quality_of_Data_area: grade,
    survey dates, outline thinned to about 20 m), and the cells no graded area touches, written to SURVEY_FILE."""
    layers = cached_json("enc_layers/enc_harbour.json", f"{ENC}/enc_harbour/MapServer", {"f": "json"}, max_age_days=30)["layers"]
    lid = next(l["id"] for l in layers if l["name"].endswith("Quality_of_Data_area"))
    feats = _region_features("enc_harbour", lid, "OBJECTID,CATZOC,SURSTA,SUREND", SALISH_BOX,
                             maxAllowableOffset=0.0002, geometryPrecision=5)
    if not feats:
        raise RuntimeError("no survey grades in the answer")
    feats = [f for f in feats if f["attributes"].get("CATZOC") in range(1, 7)]
    data = {"built": time.strftime("%Y-%m-%d"), "box": SALISH_BOX, "ungraded": _ungraded_cells(feats), "areas": [
        {"grade": f["attributes"]["CATZOC"], "from": (f["attributes"].get("SURSTA") or "")[:4],
         "to": (f["attributes"].get("SUREND") or "")[:4], "rings": f["geometry"]["rings"]}
        for f in feats if f["attributes"]["CATZOC"] in GRADES and (f.get("geometry") or {}).get("rings")]}
    write_atomic(SURVEY_FILE, json.dumps(data, separators=(",", ":")))
    record_fetch(SURVEY_FILE, 365)
    return data


def _ungraded_cells(feats: list[dict]) -> dict:
    """The cells of SALISH_BOX that no graded area touches (land and Canadian water among them): one bit
    a cell, compressed, as text."""
    import base64
    import zlib
    from rasterio.features import rasterize
    from rasterio.transform import from_origin
    np, (dx, dy), b = _np(), UNGRADED_CELL, SALISH_BOX
    rows, cols = round((b["ymax"] - b["ymin"]) / dy), round((b["xmax"] - b["xmin"]) / dx)
    # ring by ring, even-odd: Esri's rings hold several outlines and their holes in no order
    graded = np.zeros((rows, cols), bool)
    at = from_origin(b["xmin"], b["ymax"], dx, dy)
    for f in feats:
        rings = [r for r in (f.get("geometry") or {}).get("rings") or [] if len(r) >= 4]
        if not rings:
            continue
        xy = np.array([p for r in rings for p in r], dtype=float)
        c0, c1 = (int(np.clip((x - b["xmin"]) / dx + k, 0, cols)) for x, k in ((xy[:, 0].min(), -1), (xy[:, 0].max(), 2)))
        r0, r1 = (int(np.clip((b["ymax"] - y) / dy + k, 0, rows)) for y, k in ((xy[:, 1].max(), -1), (xy[:, 1].min(), 2)))
        if r1 <= r0 or c1 <= c0:
            continue
        shape, here = (r1 - r0, c1 - c0), at * at.translation(c0, r0)
        inside = np.zeros(shape, bool)
        for r in rings:
            inside ^= rasterize([{"type": "Polygon", "coordinates": [r]}], out_shape=shape, transform=here).astype(bool)
        edge = rasterize([{"type": "MultiLineString", "coordinates": rings}], out_shape=shape, transform=here, all_touched=True)
        graded[r0:r1, c0:c1] |= inside | edge.astype(bool)
    return {"cell": [dx, dy], "rows": rows, "cols": cols,
            "bits": base64.b64encode(zlib.compress(np.packbits(~graded).tobytes(), 9)).decode()}


def _load_ungraded(data: dict) -> tuple | None:
    import base64
    import zlib
    u, np = data.get("ungraded"), _np()
    if not u:                                        # a file of before
        return None
    bits = np.frombuffer(zlib.decompress(base64.b64decode(u["bits"])), np.uint8)
    cells = np.unpackbits(bits, count=u["rows"] * u["cols"]).reshape(u["rows"], u["cols"]).astype(bool)
    return cells, data["box"]["xmin"], data["box"]["ymax"], u["cell"]


def poor_surveys(points: list[tuple[float, float]]) -> list[dict | None]:
    """For each point the area of SURVEY_FILE it lies in (the worst grade where charts overlap), UNGRADED on
    the US side where no graded area reaches, else None. Land is not told apart: points on water are asked.
    The file is fetched again by the background download when due; here only when it is not there."""
    global _surveys, _ungraded
    np = _np()
    if _surveys is None:
        data = json.loads(SURVEY_FILE.read_text(encoding="utf-8")) if SURVEY_FILE.exists() else build_surveys()
        _surveys, _ungraded = data["areas"], _load_ungraded(data)
        for a in _surveys:
            xy = np.array([p for ring in a["rings"] for p in ring], dtype=float)
            a["bbox"] = (*xy.min(axis=0), *xy.max(axis=0))
    from .common import points_in_rings
    la, lo = np.array([p[0] for p in points], dtype=float), np.array([p[1] for p in points], dtype=float)
    out: list[dict | None] = [None] * len(points)
    for a in _surveys:
        x0, y0, x1, y1 = a["bbox"]
        near = np.flatnonzero((lo >= x0) & (lo <= x1) & (la >= y0) & (la <= y1))
        if len(near):
            for i in near[points_in_rings(la[near], lo[near], a["rings"])]:
                if out[i] is None or a["grade"] > out[i]["grade"]:
                    out[i] = a
    if _ungraded and len(points):
        from .ecmarine import canadian
        cells, west, north, (dx, dy) = _ungraded
        r, c = np.floor((north - la) / dy).astype(int), np.floor((lo - west) / dx).astype(int)
        ok = (r >= 0) & (r < cells.shape[0]) & (c >= 0) & (c < cells.shape[1])
        for i in np.flatnonzero(ok)[cells[r[ok], c[ok]]]:
            if out[i] is None and not canadian(la[i], lo[i]):
                out[i] = UNGRADED
    return out


# ---------------------------------------------------------------- hazards of the whole region

HAZARD_FILE = ENC_CACHE / "salish_hazards.json.gz"   # local only, like the rest of .cache/enc/
HAZARD_FIELDS = {"sounding": "OBJECTID,Z"}           # others: HAZARD_ATTRS
HAZARD_ATTRS = "OBJECTID,OBJNAM,VALSOU,WATLEV,CATOBS,CATWRK"
PAGE = 1000                                          # ENC Direct's maxRecordCount
_hazards: dict | None = None
_hazards_whole = False       # the list in use has the obstruction lines (hazards_whole)


def _region_features(svc: str, lid: int, fields: str, box: dict, **more) -> list[dict]:
    """Every feature of one layer in the box: counted first, then fetched in pages of PAGE in
    parallel (ordered by OBJECTID, so the pages neither overlap nor leave gaps). more: other query
    parameters (a where clause, thinner outlines)."""
    url = f"{ENC}/{svc}/MapServer/{lid}/query"
    base = {"geometry": json.dumps(box), "geometryType": "esriGeometryEnvelope", "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects", "f": "json", **more}
    n = NOAA_CHARTS.answer(url, {**base, "returnCountOnly": "true"})["count"]

    def page(start):
        d = NOAA_CHARTS.answer(url, {**base, "outSR": 4326, "outFields": fields, "returnGeometry": "true",
                              "orderByFields": "OBJECTID", "resultOffset": start, "resultRecordCount": PAGE})
        return d.get("features", [])
    with ThreadPoolExecutor(max_workers=PARALLEL) as ex:
        out = [f for fs in ex.map(page, range(0, n, PAGE)) for f in fs]
    ids = {f["attributes"].get("OBJECTID") for f in out}
    if len(ids) < n:
        raise RuntimeError(f"{svc}/{lid}: {len(ids)} of {n} features fetched")
    return out


def build_hazards() -> dict:
    """Every sounding, rock, wreck and obstruction (points and areas) on the US charts of the
    Salish Sea box, all scales, written to HAZARD_FILE: about 92,000 features, 2-3 MB."""
    import gzip
    from . import encupdates
    jobs = [(svc, key, lid) for svc in SCALES for key, lid in _layer_ids(svc).items() if key in HAZARD_LAYERS]
    layers = {}
    for svc, key, lid in jobs:               # pages of one layer in parallel; layers one after the other
        have = {f["name"] for f in stored_json(f"{ENC}/{svc}/MapServer/{lid}", {"f": "json"}, ENC_CACHE,
                                               ENC_MAX_AGE_DAYS, due_since=encupdates.due_since).get("fields", [])}
        fields = ",".join(x for x in HAZARD_FIELDS.get(key, HAZARD_ATTRS).split(",") if x in have)
        feats = _region_features(svc, lid, fields, SALISH_BOX)
        layers[f"{svc}|{key}"] = [{"attributes": {k: v for k, v in f["attributes"].items() if v is not None},
                                   "geometry": f.get("geometry")} for f in feats]
    data = {"built": time.strftime("%Y-%m-%d %H:%M"), "box": SALISH_BOX, "layers": layers}
    from .common import atomic_file
    with atomic_file(HAZARD_FILE) as tmp, gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"))
    return data


def _has_lines(layers) -> bool:
    return any(name.endswith("|obstruction_line") for name in layers)


def hazards_whole() -> bool:
    """Whether the hazard list in use has the obstruction lines (one fetched before they were read has not)."""
    hazard_layers()
    return _hazards_whole


def hazard_layers() -> dict[tuple[str, str], "_Layer"]:
    """The region's soundings and hazards per (scale, layer key), as _Layer for _near. Built from
    HAZARD_FILE, which is fetched again when a chart cell of the region changes (tools/encupdates.py);
    if that fails (offline, server down) the old file is used. A leg or a path-finder tile then
    needs no hazard query of its own. In a plan a list due is used as kept (the background download
    fetches it again)."""
    global _hazards, _hazards_whole
    if _hazards is None:
        import gzip
        from . import encupdates
        data = kept = None
        if HAZARD_FILE.exists():
            with gzip.open(HAZARD_FILE, "rt", encoding="utf-8") as f:
                kept = json.load(f)
        b = SALISH_BOX
        since = HAZARD_FILE.exists() and encupdates.due_since(HAZARD_FILE.stat().st_mtime,
                                                              (b["ymin"], b["xmin"], b["ymax"], b["xmax"]))
        if kept and not since and not _has_lines(kept["layers"]):    # of before the lines were read: due now
            since = time.time()
        stale = bool(since)
        from . import common
        if stale and common.PLAN:               # a plan uses it as kept: the background download fetches it
            common.want_refresh("hazards", "us")
            common.used_due("the charted soundings, rocks, wrecks and obstructions (US charts)",
                            HAZARD_FILE.stat().st_mtime, since, encupdates.MAX_DAYS)
            stale = False
        if not HAZARD_FILE.exists() or stale:
            import sys
            print("Fetching the charted soundings and hazards of the Salish Sea (after a chart update, about a minute) ...",
                  file=sys.stderr)
            try:
                data = build_hazards()
            except Exception:
                if not HAZARD_FILE.exists():
                    raise
                from .common import stale_used
                stale_used("the charted soundings, rocks, wrecks and obstructions (US charts)",
                           HAZARD_FILE.stat().st_mtime, "NOAA chart server")
        if data is None:
            data = kept
        _hazards_whole = _has_lines(data["layers"])
        out = {(svc, key): _Layer() for svc in SCALES for key in HAZARD_LAYERS}
        for name, feats in data["layers"].items():
            svc, key = name.split("|")
            if feats and all("x" in (f.get("geometry") or {}) for f in feats):
                out[(svc, key)] = _Layer.of_points(feats)
            else:
                out[(svc, key)] = _Layer(_prep(f) for f in feats)
        _hazards = out
    return _hazards


def hazards_in(box: tuple[float, float, float, float], keys=HAZARD_LAYERS) -> dict[tuple[str, str], list[dict]]:
    """The raw features (attributes, geometry) of the hazard layers whose box meets
    (south, west, north, east)."""
    np = _np()
    s, w, n, e = box
    out = {}
    for (svc, key), lay in hazard_layers().items():
        if key not in keys or not lay:
            continue
        bb = lay.arrays()["bbox"]
        m = ~((bb[:, 0] > e) | (bb[:, 2] < w) | (bb[:, 1] > n) | (bb[:, 3] < s))
        out[(svc, key)] = [lay[i]["raw"] for i in np.flatnonzero(m)]
    return out


class _Layer(list):
    """The prepared features of one layer (a list of _prep() dicts, as before) with their geometry
    packed into flat arrays at the first lookup: bounding boxes, points (of point features, and of
    lines or polygons that have only single-vertex parts), and edges with the feature each belongs
    to. _near then tests a leg against all of them at once."""
    _arr = None

    @classmethod
    def of_points(cls, features: list[dict]) -> "_Layer":
        """A layer of single points (soundings, rocks), its arrays built at once without _prep."""
        np = _np()
        n = len(features)
        xy = np.array([[f["geometry"]["x"], f["geometry"]["y"]] for f in features], dtype=float).reshape(n, 2)
        lay = cls({"kind": "point", "raw": f, "bbox": (x, y, x, y), "parts": None} for f, (x, y) in zip(features, xy.tolist()))
        idx = np.arange(n, dtype=np.int64)
        lay._arr = {"bbox": np.column_stack((xy, xy)), "pts": xy, "pown": idx, "p0": idx, "p1": idx + 1,
                    "P": np.zeros((0, 2)), "Q": np.zeros((0, 2)), "eown": np.zeros(0, dtype=np.int64),
                    "poly": np.zeros(n, dtype=bool), "band": np.zeros(0, dtype=np.int64),
                    "band_edge": np.zeros(0, dtype=np.int64)}
        return lay

    def arrays(self) -> dict:
        """The arrays, packed once: the leg checks run 4 at a time, and without the lock each of
        them would pack a large layer on its own (1.6 s for the 14,159 harbour depth areas)."""
        if self._arr is None:
            with _PACK_LOCK:
                if self._arr is None:
                    self._arr = self._pack()
        return self._arr

    def _pack(self) -> dict:
        """Packs the geometry into the arrays (see the class)."""
        np = _np()
        n = len(self)
        pts, pown, P, Q, eown = [], [], [], [], []
        poly = np.zeros(n, dtype=bool)
        for i, f in enumerate(self):
            parts = f["parts"]
            if not parts:
                continue
            if f["kind"] != "point" and any(len(x) > 1 for x in parts):
                for x in parts:
                    if len(x) > 1:
                        P.append(x[:-1])
                        Q.append(x[1:])
                        eown.append(np.full(len(x) - 1, i))
                poly[i] = f["kind"] == "polygon"
            else:
                allp = np.vstack(parts)
                pts.append(allp)
                pown.append(np.full(len(allp), i))
        cat = lambda xs, shape: np.concatenate(xs) if xs else np.zeros(shape)
        pown, eown = cat(pown, (0,)).astype(np.int64), cat(eown, (0,)).astype(np.int64)
        feat = np.arange(n)                # each feature's points are one slice (in order)
        P, Q = cat(P, (0, 2)), cat(Q, (0, 2))
        # edges by latitude band: each edge is listed in every band its latitude span touches
        ylo = np.floor(np.minimum(P[:, 1], Q[:, 1]) / EDGE_BAND_DEG).astype(np.int64)
        yhi = np.floor(np.maximum(P[:, 1], Q[:, 1]) / EDGE_BAND_DEG).astype(np.int64)
        reps = yhi - ylo + 1
        band = _ranges(ylo, yhi + 1)
        edge = np.repeat(np.arange(len(P)), reps)
        order = np.argsort(band, kind="stable")
        return {"bbox": np.array([f["bbox"] for f in self], dtype=float).reshape(n, 4),
                "pts": cat(pts, (0, 2)), "pown": pown, "p0": np.searchsorted(pown, feat), "p1": np.searchsorted(pown, feat, "right"),
                "P": P, "Q": Q, "eown": eown, "poly": poly,
                "band": band[order], "band_edge": edge[order]}

    def edges_in(self, lat_lo: float, lat_hi: float):
        """Indexes of the edges whose latitude band lies within lat_lo..lat_hi (a superset of
        the edges whose latitude span meets that range). An edge that spans several of these bands
        is listed once for each (once when lat_lo..lat_hi lies in one band, as for the
        inside-a-polygon test, which counts crossings): removing the repeats cost 60 % of a leg
        check (sorting the edges of the 1.86 million of the harbour depth areas near the leg), and
        a repeat in the distance test only marks its feature twice."""
        np = _np()
        A = self.arrays()
        b0, b1 = math.floor(lat_lo / EDGE_BAND_DEG), math.floor(lat_hi / EDGE_BAND_DEG)
        s, e = np.searchsorted(A["band"], b0), np.searchsorted(A["band"], b1, "right")
        return A["band_edge"][s:e]


EDGE_BAND_DEG = 0.005      # latitude band of the edge index, about 560 m
_PACK_LOCK = threading.Lock()   # a layer's arrays are packed by one thread (_Layer.arrays)


def _ranges(start, end):
    """The indexes start[i]..end[i]-1 of all i, as one array."""
    np = _np()
    lens = end - start
    total = int(lens.sum())
    if total == 0:
        return np.zeros(0, dtype=np.int64)
    offs = np.repeat(start - np.concatenate(([0], np.cumsum(lens)[:-1])), lens)
    return offs + np.arange(total)


def _near(feats, lat1, lon1, lat2, lon2, buf, raw=False) -> list:
    """Features of feats within buf metres of the leg (crossing it when buf is 0); a polygon also
    when an end of the leg lies inside it (even-odd over all its rings, so holes count as outside).
    Distances in metres on a flat projection centred on the leg's start."""
    np = _np()
    if not isinstance(feats, _Layer):
        feats = _Layer(feats)
    if not feats:
        return []
    A = feats.arrays()
    kx, ky = M_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) / 2)), M_PER_DEG_LAT
    a, b = np.array([0.0, 0.0]), np.array([(lon2 - lon1) * kx, (lat2 - lat1) * ky])
    lo_lat, hi_lat = min(lat1, lat2) - (buf + 1) / ky, max(lat1, lat2) + (buf + 1) / ky
    lo_lon, hi_lon = min(lon1, lon2) - (buf + 1) / kx, max(lon1, lon2) + (buf + 1) / kx
    bb = A["bbox"]
    cand = ~((bb[:, 0] > hi_lon) | (bb[:, 2] < lo_lon) | (bb[:, 1] > hi_lat) | (bb[:, 3] < lo_lat))
    if not cand.any():
        return []
    local = lambda X: np.column_stack(((X[:, 0] - lon1) * kx, (X[:, 1] - lat1) * ky))
    ci = np.flatnonzero(cand)
    hit = np.zeros(len(feats), dtype=bool)
    k = _ranges(A["p0"][ci], A["p1"][ci])      # points of the candidate features
    if len(k):
        own = A["pown"][k]
        hit[own[_seg_point_dist(a, b, local(A["pts"][k])) <= buf]] = True
    if len(A["eown"]):
        # edges in the leg's latitude range (widened by buf), of candidate features: only an edge
        # whose box meets the leg's box widened by buf can come within buf of it
        k = feats.edges_in(lo_lat, hi_lat)
        k = k[cand[A["eown"][k]]]
        P0, Q0 = A["P"][k], A["Q"][k]
        near = ~((np.minimum(P0[:, 0], Q0[:, 0]) > hi_lon) | (np.maximum(P0[:, 0], Q0[:, 0]) < lo_lon)
                 | (np.minimum(P0[:, 1], Q0[:, 1]) > hi_lat) | (np.maximum(P0[:, 1], Q0[:, 1]) < lo_lat))
        if near.any():
            own = A["eown"][k[near]]
            hit[own[_edges_dist(a, b, local(P0[near]), local(Q0[near])) <= buf]] = True
        if A["poly"][ci].any():                # an end of the leg inside a polygon: a ray toward east
            for la in (lat1, lat2):            # crosses only edges whose latitude span holds the end
                k = feats.edges_in(la, la)
                own = A["eown"][k]
                k, own = k[A["poly"][own] & cand[own] & ~hit[own]], own[A["poly"][own] & cand[own] & ~hit[own]]
                if not len(k):
                    continue
                Pp, Qp = local(A["P"][k]), local(A["Q"][k])
                x, y = (a if la == lat1 else b)
                cond = (Pp[:, 1] > y) != (Qp[:, 1] > y)
                with np.errstate(divide="ignore", invalid="ignore"):
                    xs = (Qp[:, 0] - Pp[:, 0]) * (y - Pp[:, 1]) / (Qp[:, 1] - Pp[:, 1]) + Pp[:, 0]
                crossings = np.bincount(own[cond & (x < xs)], minlength=len(feats))
                hit |= crossings % 2 == 1
    return [feats[i]["raw"] if raw else feats[i]["raw"]["attributes"] for i in np.flatnonzero(hit & cand)]


def _frac_along(raw: dict, lat1, lon1, lat2, lon2) -> float | None:
    """Where along the leg (0 = start, 1 = end) a line or area feature is crossed: the crossing point of a
    bridge or cable, for the tide at the time it is passed. A line: where the leg cuts it (the first cut); an
    area: the middle between the cuts of its outline. One the leg does not cut (it ends just short of it):
    the point of the leg nearest it."""
    np = _np()
    geom = raw.get("geometry") or {}
    parts = [[p[:2] for p in part] for part in geom.get("paths", []) + geom.get("rings", [])]
    if not any(parts):
        return None
    kx, ky = M_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) / 2)), M_PER_DEG_LAT
    b = np.array([(lon2 - lon1) * kx, (lat2 - lat1) * ky])
    L2 = float(b @ b)
    if L2 == 0:
        return 0.0
    xy = [np.array([[(x - lon1) * kx, (y - lat1) * ky] for x, y in part]) for part in parts if part]
    cuts = []
    for A in xy:
        for p, q in zip(A[:-1], A[1:]):            # leg t·b meets the edge p + u·(q − p)
            s = q - p
            den = float(b[0] * s[1] - b[1] * s[0])
            if abs(den) < 1e-9:
                continue
            t = float(p[0] * s[1] - p[1] * s[0]) / den
            u = float(p[0] * b[1] - p[1] * b[0]) / den
            if 0 <= t <= 1 and 0 <= u <= 1:
                cuts.append(t)
    if cuts:
        return round((min(cuts) + max(cuts)) / 2 if geom.get("rings") else min(cuts), 4)
    ends = [np.zeros((1, 2)), b[None, :]]          # not cut: the nearest of its points, or of the leg's ends to its edges
    best = None
    for A in xy:
        for k, E in enumerate(ends):
            for p, q in zip(A[:-1], A[1:]):
                s = q - p
                u = min(1.0, max(0.0, float((E[0] - p) @ s) / (float(s @ s) or 1.0)))
                d = float(np.hypot(*(p + u * s - E[0])))
                if best is None or d < best[0]:
                    best = (d, float(k))
    P = np.concatenate(xy)
    t = np.clip(P @ b / L2, 0, 1)
    d = np.hypot(P[:, 0] - t * b[0], P[:, 1] - t * b[1])
    if best is not None and best[0] < float(d.min()):
        return best[1]
    return round(float(t[int(d.argmin())]), 4)


def _covers(features: list, pts: list[tuple[float, float]]) -> bool:
    """True if every sample point of the leg lies in the coverage of some chart of the scale. Each
    chart's polygon is tested on its own: the even-odd test over the rings of two overlapping charts
    (US5SEAHI and US5WA12M at Agate Passage) counts a point inside both as outside."""
    polys = [r for r in ((f.get("geometry") or {}).get("rings", []) for f in features) if r]
    return bool(polys) and all(any(point_in_rings(la, lo, rings) for rings in polys) for la, lo in pts)


def chart_check(lat1, lon1, lat2, lon2, min_m: float, buffer_m: float = BUFFER_M) -> LegCheck:
    """Land and depth areas from the most detailed chart scale that covers the whole leg
    (coarser scales generalize depths, e.g. a 0-60 ft band in deep water). Soundings, hazards and
    clearances from all scales."""
    MIN_DEPTH_M = charted_m(min_m)
    line = {"paths": [[[lon1, lat1], [lon2, lat2]]], "spatialReference": {"wkid": 4326}}
    pts = points_along(lat1, lon1, lat2, lon2, COVERAGE_STEP_M)
    cached_clr = _in_salish_box(lat1, lon1, lat2, lon2)
    if _area is not None and _area.contains(lat1, lon1, lat2, lon2, buffer_m + 100):
        q = _area.query_all(lat1, lon1, lat2, lon2, buffer_m)
    else:
        q = _query_all(line, buffer_m, skip=CLEARANCES + HAZARD_LAYERS if cached_clr else ())
        if cached_clr:                         # soundings and hazards from the region's list
            for k, feats in hazard_layers().items():
                q[k] = _near(feats, lat1, lon1, lat2, lon2, buffer_m)
    from . import chs
    in_ca = not (max(lat1, lat2) < chs.REGION[0] or min(lat1, lat2) > chs.REGION[2]
                 or max(lon1, lon2) < chs.REGION[1] or min(lon1, lon2) > chs.REGION[3])
    if cached_clr or in_ca:                    # bridges and cables from the cached lists (in git), US and Canadian
        for k, feats in clearance_features().items():
            if not cached_clr and k[0] != "chs":
                continue                       # outside the US list's box: ENC Direct answered above
            q[k] = [{**f["attributes"], "_frac": _frac_along(f, lat1, lon1, lat2, lon2)}
                    for f in _near(feats, lat1, lon1, lat2, lon2, 30, raw=True)]
    r = LegCheck(buffer_m=buffer_m, need_ft=round(feet_from_metres(min_m), 1))
    undecided, any_depth = [], False
    decision = next((s for s in SCALES if _covers(q.get((s, "coverage"), []), pts)), None)
    r.decision_chart = (decision or "none").removeprefix("enc_")
    for svc in SCALES:
        scale = svc.removeprefix("enc_")
        if svc == decision:
            if q.get((svc, "land")):
                r.land = True
                r.fail(f"crosses land ({scale} chart)")
            for a in q.get((svc, "depth"), []) + q.get((svc, "dredged"), []):   # dredged: maintained depth
                any_depth = True
                d1, d2 = a.get("DRVAL1"), a.get("DRVAL2")
                cls = safewater.depth_class(d1, d2, MIN_DEPTH_M)
                least = d1 if d1 is not None else min(0.0, d2 or 0.0)      # none given: it may be dry
                r.shallowest_chart_m = least if r.shallowest_chart_m is None else min(r.shallowest_chart_m, least)
                if cls == safewater.SHOAL:
                    r.shoal_area_m = least if r.shoal_area_m is None else min(r.shoal_area_m, least)
                    r.fail(f"crosses depth area {_ft(d1)}–{_ft(d2)} ({scale} chart)")
                elif cls == safewater.BAND:
                    undecided.append(f"{_ft(d1)}–{_ft(d2)} ({scale})")
        shoal = [a["Z"] for a in q.get((svc, "sounding"), []) if a.get("Z") is not None and safewater.danger_blocks(a["Z"], MIN_DEPTH_M)]
        if shoal:
            r.shoal_sounding_m = min(shoal) if r.shoal_sounding_m is None else min(r.shoal_sounding_m, min(shoal))
            r.fail(f"sounding {_ft(min(shoal))} within {buffer_m:.0f} m ({scale} chart)")
        for key in HAZARDS:
            for a in q.get((svc, key), []):
                v = a.get("VALSOU")
                if safewater.danger_blocks(v, MIN_DEPTH_M):
                    what = key.split("_")[0]
                    name = f" '{a['OBJNAM']}'" if a.get("OBJNAM") else ""
                    r.hazards.append(what)
                    r.fail(f"{what}{name} within {buffer_m:.0f} m, depth {_ft(v) if v is not None else 'unknown'} ({scale} chart)")
        for key in CLEARANCES:
            for a in q.get((svc, key), []):
                clr = charted_clearance(key, a)
                r.clearances.append({"type": "cable" if key == "cable" else "bridge", "name": a.get("OBJNAM"),
                                     "category": a.get("CATBRG"), "clearance_ft": round(feet_from_metres(clr), 1) if clr else None,
                                     "datum_code": a.get("VERDAT"), "chart": scale, "frac": a.get("_frac")})
    for key in CLEARANCES:                     # the Canadian charts' (above HHWLT)
        for a in q.get(("chs", key), []):
            clr = charted_clearance(key, a)
            r.clearances.append({"type": "cable" if key == "cable" else "bridge", "name": a.get("OBJNAM"),
                                 "category": a.get("CATBRG"), "clearance_ft": round(feet_from_metres(clr), 1) if clr else None,
                                 "clearance_m": clr, "datum_code": a.get("VERDAT"), "chart": "CHS", "frac": a.get("_frac")})
    if not any_depth and r.status != "FAIL":
        r.status = "NO CHART DATA"
        r.reasons.append("no NOAA depth areas (outside US charts? use CHS charts)")
    elif undecided and r.status != "FAIL":
        r.status = "UNDECIDED"
        r.reasons.append(f"depth band spans {feet_from_metres(min_m):.0f} ft: " + ", ".join(sorted(set(undecided))))
    return r


# ================================================================ gridded depth (NAVD88, m)

_ncei_datum: dict[int, str] = {}

SAMPLE_DB = CACHE_DIR / "depthgrid" / "samples.sqlite"   # grid samples already fetched: local only (.gitignore)
SAMPLE_MAX_AGE_DAYS = 30        # the grids are compiled surveys, revised now and then, not weekly
_db = None
_db_lock = None


def _samples_db():
    """The sample store: (grid, point) -> m NAVD88 or NULL (no data, or not on NAVD88). Rows older
    than SAMPLE_MAX_AGE_DAYS are sampled again by the background download (refresh_samples); rows older
    than common.STORED_KEEP times that are deleted when a run other than a plan opens it."""
    global _db, _db_lock
    if _db is None:
        import threading
        SAMPLE_DB.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(SAMPLE_DB, check_same_thread=False, timeout=30)
        con.execute("create table if not exists samples (grid text, pt text, v real, ts real, primary key (grid, pt))")
        from . import common
        if not common.PLAN:
            con.execute("delete from samples where ts < ?", (time.time() - common.STORED_KEEP * SAMPLE_MAX_AGE_DAYS * 86400,))
            con.commit()
        _db_lock = threading.Lock()
        _db = con
    return _db


def _pt_key(lat: float, lon: float) -> str:
    return f"{lat:.6f},{lon:.6f}"           # 0.1 m


def cached_samples(grid: str, pts: list[tuple[float, float]], fetch) -> list[float | None]:
    """Grid values per point: from the store where sampled before, the rest from fetch(points)
    (then stored). The depth grids change rarely, so a point is not sampled twice within
    SAMPLE_MAX_AGE_DAYS: a re-run of a plan, or a leg the path finder checked, costs no request."""
    con = _samples_db()
    keys = [_pt_key(*p) for p in pts]
    have: dict[str, float | None] = {}
    with _db_lock:
        for i in range(0, len(keys), 500):
            part = keys[i:i + 500]
            q = f"select pt, v from samples where grid = ? and pt in ({','.join('?' * len(part))})"
            have.update(con.execute(q, [grid, *part]).fetchall())
    miss = [i for i, k in enumerate(keys) if k not in have]
    from . import common
    if common.PLAN and len(miss) < len(keys):    # samples past their age are used in a plan: warn when overdue
        with _db_lock:
            row = con.execute(f"select min(ts) from samples where grid = ? and pt in ({','.join('?' * min(len(keys), 500))})",
                              [grid, *keys[:500]]).fetchone()
        if row and row[0]:
            common.used_due(f"the depth grid samples ({'NCEI DEM' if grid == 'ncei' else 'BlueTopo'})", row[0],
                            row[0] + SAMPLE_MAX_AGE_DAYS * 86400, SAMPLE_MAX_AGE_DAYS)
    if miss:
        vals = fetch([pts[i] for i in miss])
        now = time.time()
        with _db_lock:
            con.executemany("insert or replace into samples values (?, ?, ?, ?)",
                            [(grid, keys[i], v, now) for i, v in zip(miss, vals)])
            con.commit()
        for i, v in zip(miss, vals):
            have[keys[i]] = v
    return [have[k] for k in keys]


def refresh_samples(log=print, stopped=lambda: False, batch: int = 500) -> int:
    """Sample again the points kept longer than SAMPLE_MAX_AGE_DAYS (for the background download),
    batch points at a time per grid; returns how many."""
    con = _samples_db()
    old = time.time() - SAMPLE_MAX_AGE_DAYS * 86400
    done = 0
    for grid, fetch in (("ncei", _ncei_fetch), ("bluetopo", _bluetopo_fetch)):
        while not stopped():
            with _db_lock:
                keys = [r[0] for r in con.execute("select pt from samples where grid = ? and ts < ? limit ?",
                                                  (grid, old, batch))]
            if not keys:
                break
            pts = [tuple(map(float, k.split(","))) for k in keys]
            vals = fetch(pts)
            now = time.time()
            with _db_lock:
                con.executemany("insert or replace into samples values (?, ?, ?, ?)",
                                [(grid, k, v, now) for k, v in zip(keys, vals)])
                con.commit()
            done += len(keys)
            log(f"depth samples ({grid}) sampled again: {done}")
    return done


def ncei_elevations(pts: list[tuple[float, float]]) -> list[float | None]:
    """NCEI DEM elevation (m NAVD88) per point; None where no data or not on NAVD88."""
    return cached_samples("ncei", pts, _ncei_fetch)


def _ncei_fetch(pts: list[tuple[float, float]]) -> list[float | None]:
    """NCEI getSamples in batches of NCEI_BATCH points, 4 batches at a time."""
    def batch(chunk):
        geom = {"points": [[lon, lat] for lat, lon in chunk], "spatialReference": {"wkid": 4326}}
        d = http_json(f"{NCEI}/getSamples", {"geometry": json.dumps(geom), "geometryType": "esriGeometryMultipoint",
                                             "returnFirstValueOnly": "true", "f": "json"}, post=True)
        if "error" in d:                       # never stored as "no data": the caller falls back to BlueTopo
            raise RuntimeError(f"NCEI getSamples: {d['error']}")
        vals: list[float | None] = [None] * len(chunk)
        for s in d.get("samples", []):
            rid, v = s.get("rasterId"), s.get("value")
            if v in (None, "", "NoData"):
                continue
            if rid not in _ncei_datum:
                q = http_json(f"{NCEI}/query", {"where": f"OBJECTID={rid}", "outFields": "VerticalDatum",
                                                "returnGeometry": "false", "f": "json"})
                f = q.get("features") or [{}]
                _ncei_datum[rid] = (f[0].get("attributes") or {}).get("VerticalDatum") or "?"
            if _ncei_datum[rid].replace(" ", "").upper().startswith("NAVD88"):
                vals[s["locationId"]] = float(v.split()[0]) if isinstance(v, str) else float(v)
        return vals
    chunks = [pts[i:i + NCEI_BATCH] for i in range(0, len(pts), NCEI_BATCH)]
    if len(chunks) == 1:
        return batch(chunks[0])
    with ThreadPoolExecutor(max_workers=4) as ex:
        return [v for vals in ex.map(batch, chunks) for v in vals]


def _bluetopo_scheme() -> sqlite3.Connection:
    path = CACHE_DIR / "bluetopo_scheme.gpkg"
    if not is_fresh(path, 7):                          # age from .cache/fetch_cycle.json (the file is in git)
        try:
            listing = http_bytes(f"{BLUETOPO_S3}/", {"list-type": "2", "prefix": "BlueTopo/_BlueTopo_Tile_Scheme/"}).decode()
            key = sorted(re.findall(r"<Key>([^<]+\.gpkg)</Key>", listing))[-1]
            body = http_bytes(f"{BLUETOPO_S3}/{key}")
        except Exception:
            if not path.exists():
                raise
            from .common import fetched_at, stale_used        # the scheme kept, though due
            stale_used("the BlueTopo tile scheme", fetched_at(path), "NOAA BlueTopo store")
            return sqlite3.connect(path)
        CACHE_DIR.mkdir(exist_ok=True)
        path.write_bytes(body)
        record_fetch(path, 7)
    return sqlite3.connect(path)


_bt_tiles: list[tuple[float, float, float, float, float, str]] | None = None
_bt_open: dict[str, object] = {}


def bluetopo_elevations(pts: list[tuple[float, float]]) -> list[float | None]:
    """BlueTopo elevation (m NAVD88) per point, finest tile; read over HTTP with rasterio."""
    return cached_samples("bluetopo", pts, _bluetopo_fetch)


def _bluetopo_fetch(pts: list[tuple[float, float]]) -> list[float | None]:
    import rasterio
    from rasterio.warp import transform
    global _bt_tiles
    if _bt_tiles is None:
        con = _bluetopo_scheme()
        table = con.execute("select table_name from gpkg_contents").fetchone()[0]
        _bt_tiles = []
        for geom, link, res in con.execute(f"select geom, GeoTIFF_Link, Resolution from '{table}' where GeoTIFF_Link is not null"):
            minx, maxx, miny, maxy = struct.unpack("<4d", geom[8:40])   # GeoPackage envelope
            _bt_tiles.append((minx, maxx, miny, maxy, float(str(res).rstrip("m")), link))
    out = []
    for lat, lon in pts:
        tiles = sorted((t for t in _bt_tiles if t[0] <= lon <= t[1] and t[2] <= lat <= t[3]), key=lambda t: t[4])
        val = None
        for *_, link in tiles:
            for attempt in retry.attempts(1.0):   # a block read over HTTP now and then arrives corrupt: once more
                ds = _bt_open.get(link) or _bt_open.setdefault(link, rasterio.open("/vsicurl/" + link))
                try:
                    x, y = transform("EPSG:4326", ds.crs, [lon], [lat])
                    v, unc = next(ds.sample([(x[0], y[0])], indexes=[1, 2]))[:2]
                    if v == 0 and unc == 0:
                        # a block that failed to decode comes back as zeros, without an error;
                        # a surveyed cell always has an uncertainty
                        raise rasterio.errors.RasterioIOError("block read as zeros")
                    break
                except rasterio.errors.RasterioIOError as ex:
                    _bt_open.pop(link, None)    # open it again: GDAL may keep the bad block
                    if attempt == 1:
                        raise RuntimeError(f"BlueTopo read failed ({link.rsplit('/', 1)[-1]}): {ex}") from ex
            if not math.isnan(v) and (ds.nodata is None or math.isnan(ds.nodata) or v != ds.nodata):
                val = float(v)
                break
        out.append(val)
    return out


_ncei_ok: bool | None = None  # None: not asked yet in this run; False: failed, BlueTopo for the rest of the run
_ncei_lock = threading.Lock()


def _ncei_guarded(pts):
    """ncei_elevations, but the first request of the run decides: legs checked at the same time wait
    for its answer instead of each retrying a service that is down."""
    global _ncei_ok
    if _ncei_ok is None:
        with _ncei_lock:
            if _ncei_ok is None:
                try:
                    vals = ncei_elevations(pts)
                except common.SERVER_DOWN:
                    _ncei_ok = False
                    raise
                _ncei_ok = True
                return vals
    if _ncei_ok is False:
        raise RuntimeError("NCEI DEM failed earlier in this run")
    try:
        return ncei_elevations(pts)
    except common.SERVER_DOWN:
        _ncei_ok = False
        raise


NAVD88_STRAIGHT_KM = 40    # behind a narrows the raster closes (Dyes Inlet): the NAVD88 offset from the nearest
                           # station in a straight line this near (central Puget Sound 2.3-2.4 ft above MLLW)


_bt_gaps_ok = True          # False once BlueTopo failed for NCEI's gaps in this run: not asked for them again


def grid_check(r: LegCheck, lat1, lon1, lat2, lon2, min_m: float, source: str = "ncei") -> None:
    """An UNDECIDED leg settled by the depth grid, every GRID_STEP_M: FAIL where a value is under the minimum
    depth, PASS only with a value at every point. Points NCEI has no value for are asked of BlueTopo; with
    some still unknown the leg stays UNDECIDED (the Canadian check, chs.leg_check, does the same)."""
    global _bt_gaps_ok
    pts = points_along(lat1, lon1, lat2, lon2, GRID_STEP_M)
    mid = pts[len(pts) // 2]
    try:
        off = datums(*mid, need=("NAVD88", "MLLW"), straight_km=NAVD88_STRAIGHT_KM)
    except LookupError:                        # no datum station reachable by water: keep the chart result
        r.reasons.append("depth grid not used: no tide station with NAVD88 reachable by water")
        return
    navd_above_mllw = off["NAVD88"]
    if "straight line" in off["station"]:      # behind a narrows: say whose offset it is
        r.reasons.append(f"grid to MLLW with the NAVD88 offset of {off['station']}, {off['distance_km']:g} km")
    series = []
    if source in ("ncei", "both"):
        try:
            series.append(("NCEI", _ncei_guarded(pts)))
        except common.SERVER_DOWN:             # NCEI service down or refusing: BlueTopo instead, and say so (not asked again)
            if source == "ncei":
                source = "bluetopo"
                r.reasons.append("NCEI DEM unavailable; BlueTopo grid used instead")
            else:
                raise
    if source in ("bluetopo", "both"):
        try:
            series.append(("BlueTopo", bluetopo_elevations(pts)))
        except (LookupError, *common.SERVER_DOWN) as ex:   # the leg keeps its chart result (UNDECIDED), with the reason
            r.reasons.append(f"depth grid not available ({str(ex)[:100]})")
            if not series:
                return
    gaps = [i for i in range(len(pts)) if all(v[i] is None for _, v in series)]
    if gaps and source == "ncei" and _bt_gaps_ok:
        try:
            more = bluetopo_elevations([pts[i] for i in gaps])
            if any(v is not None for v in more):
                filled = [None] * len(pts)
                for i, v in zip(gaps, more):
                    filled[i] = v
                series.append(("BlueTopo", filled))
                gaps = [i for i in gaps if filled[i] is None]
        except Exception as ex:                # the points stay unknown
            _bt_gaps_ok = False
            r.reasons.append(f"BlueTopo not available for the points NCEI lacks ({str(ex)[:80]})")
    best = None
    for name, elev in series:
        for p, e in zip(pts, elev):
            if e is None:
                continue
            depth_ft = feet_from_metres(-e) - navd_above_mllw
            if best is None or depth_ft < best[0]:
                best = (depth_ft, p, name)
    r.grid_source = " + ".join(n for n, _ in series) + f"; NAVD88→MLLW {navd_above_mllw} ft from {off['station']}"
    if best is None:
        r.reasons.append("no grid data along leg")
        return
    r.grid_min_ft_mllw, r.grid_min_at = round(best[0], 1), best[1]
    need = feet_from_metres(min_m)
    if r.status == "UNDECIDED":
        if best[0] < need:
            r.status = "FAIL"
        elif not gaps:
            r.status = "PASS"
        else:                                  # deep enough where known, but not known everywhere
            r.reasons.append(f"no depth on the grids for {len(gaps)} of {len(pts)} points along the leg")
    if best[0] < need:
        r.reasons.append(f"grid ({best[2]}) {best[0]:.1f} ft MLLW at {best[1][0]:.5f}, {best[1][1]:.5f}")


def check_leg(lat1, lon1, lat2, lon2, boat, grid: str = "ncei") -> LegCheck:
    """A course line for the boat: her minimum depth (draft + depth margin, e.g. 17 ft = 5.182 m), BUFFER_M from
    dangers; in a pass's channel the pass depth (draft + pass margin, 12 ft) where that is less, PASS_BUFFER_M."""
    min_m, buffer_m = metres_from_feet(boat.min_depth_ft), BUFFER_M
    if in_pass_channel(lat1, lon1, lat2, lon2):
        min_m, buffer_m = min(min_m, metres_from_feet(boat.pass_depth_ft)), PASS_BUFFER_M
    return check_at(lat1, lon1, lat2, lon2, min_m, buffer_m, grid)


def check_at(lat1, lon1, lat2, lon2, min_m: float, buffer_m: float, grid: str = "ncei") -> LegCheck:
    """A line checked to keep min_m of water at chart datum and buffer_m from dangers: the US charts, the depth
    grid where they leave it undecided, the Canadian charts."""
    r = chart_check(lat1, lon1, lat2, lon2, min_m, buffer_m)
    if r.status == "UNDECIDED":
        grid_check(r, lat1, lon1, lat2, lon2, min_m, grid)
        r = undecided_in_canada(r, lat1, lon1, lat2, lon2, min_m, buffer_m)
    elif r.status == "NO CHART DATA":
        canada_check(r, lat1, lon1, lat2, lon2, min_m, buffer_m)
    return r


def undecided_in_canada(r: LegCheck, lat1, lon1, lat2, lon2, min_m: float, buffer_m: float = BUFFER_M) -> LegCheck:
    """A leg a NOAA chart covers only at a coarse scale (the coastal chart's 0–60 ft band off
    Victoria) stays UNDECIDED where no depth grid reaches all of it (NCEI and BlueTopo stop at the
    border): decided then on the Canadian charts, if they cover it, else left as it is."""
    if r.status != "UNDECIDED":
        return r
    c = LegCheck(**{k: (list(v) if isinstance(v, list) else v) for k, v in vars(r).items()})
    c.status = "NO CHART DATA"
    canada_check(c, lat1, lon1, lat2, lon2, min_m, buffer_m)
    if c.decision_chart != "CHS" or c.status not in ("PASS", "FAIL"):
        return r
    c.reasons.insert(0, "the US chart's depth band spans the minimum depth and no depth grid covers the whole leg: "
                        "decided on the Canadian chart")
    return c


def canada_check(r: LegCheck, lat1, lon1, lat2, lon2, min_m: float, buffer_m: float = BUFFER_M) -> None:
    """A leg no NOAA chart covers whole: checked on the Canadian charts (chs.leg_check: depth areas
    of the most detailed chart, hazards within buffer_m, NONNA where a band spans the minimum
    depth). Depths there are above chart datum (LLWLT), which lies below MLLW."""
    from . import chs
    s, n = min(lat1, lat2), max(lat1, lat2)
    w, e = min(lon1, lon2), max(lon1, lon2)
    if n < chs.REGION[0] or s > chs.REGION[2] or e < chs.REGION[1] or w > chs.REGION[3]:
        return
    try:
        c = chs.leg_check(lat1, lon1, lat2, lon2, min_m, buffer_m)
    except Exception as ex:                       # the Canadian chart service down
        r.reasons.append(f"Canadian chart check failed ({str(ex)[:80]}): check the CHS chart by hand")
        return
    if not c["covered"]:
        return
    r.status = c["status"]
    r.reasons = c["reasons"]
    r.decision_chart = "CHS"
    r.shallowest_chart_m = c["min_m"]
    if c["nonna_min_m"] is not None:
        r.grid_source = "NONNA"
        r.grid_min_ft_mllw = round(feet_from_metres(c["nonna_min_m"]), 1)   # chart datum, below MLLW
    if c["status"] == "FAIL":
        r.land = any("land" in x for x in c["reasons"])


def bridges_overview() -> list[dict]:
    """Charted bridges and overhead cables of the Salish Sea (US charts), one entry per structure:
    named ones grouped by name, unnamed ones with a clearance by position (300 m). Unnamed ones
    without a clearance (piers, approaches) are left out."""
    groups: dict[str, dict] = {}
    for (svc, key), feats in clearance_features().items():
        for f in feats:
            a = f["raw"]["attributes"]
            clr = charted_clearance(key, a)
            name = a.get("OBJNAM")
            bb = f["bbox"]
            lat, lon = (bb[1] + bb[3]) / 2, (bb[0] + bb[2]) / 2
            if not name and not clr:
                continue
            kind = "cable" if key == "cable" else "bridge"
            gid = f"{kind}:{name}" if name else f"{kind}:{round(lat / 0.003)}:{round(lon / 0.003)}"
            g = groups.setdefault(gid, {"type": kind, "name": name or "", "lats": [], "lons": [], "clearances_ft": set(),
                                        "scales": set(), "category": a.get("CATBRG") or ""})
            g["lats"].append(lat)
            g["lons"].append(lon)
            g["scales"].add(svc.removeprefix("enc_"))
            if clr:
                g["clearances_ft"].add(round(feet_from_metres(clr), 1))
    out = []
    for g in groups.values():
        lat, lon = sum(g["lats"]) / len(g["lats"]), sum(g["lons"]) / len(g["lons"])
        c = sorted(g["clearances_ft"])
        out.append({"type": g["type"], "name": g["name"], "lat": round(lat, 4), "lon": round(lon, 4),
                    "min_ft": c[0] if c else None, "max_ft": c[-1] if c else None, "category": g["category"],
                    "scales": sorted(g["scales"])})
    return sorted(out, key=lambda x: (-x["lat"], x["lon"]))


def print_bridges(air_draft_ft: float) -> None:
    rows = bridges_overview()
    low = [r for r in rows if r["max_ft"] is not None and r["max_ft"] < air_draft_ft]
    none = [r for r in rows if r["max_ft"] is None]
    ok = [r for r in rows if r["max_ft"] is not None and r["max_ft"] >= air_draft_ft]
    print(f"Charted bridges and overhead cables, Salish Sea (US charts): {len(rows)}; air draft {air_draft_ft:g} ft.")
    print("Charted clearance is above the chart's high water: at lower tides there is more room. route.py works out")
    print("the clearance at passage time for every bridge on a route.\n")
    def line(r):
        c = ("-" if r["min_ft"] is None else f"{r['max_ft']:g} ft" if r["min_ft"] == r["max_ft"]
             else f"{r['min_ft']:g}–{r['max_ft']:g} ft")
        label = r["name"] or f"unnamed {r['type']}"
        return f"  {label[:42]:42} {r['type']:6} {c:>14}  {r['category'][:22]:22} {position_link(r['lat'], r['lon'], label)}"
    print(f"Lower than the air draft at charted high water ({len(low)}): pass only at a low enough tide, if at all")
    for r in low:
        print(line(r))
    print(f"\nNo vertical clearance charted ({len(none)}): opening, swing or pontoon span? Check the Coast Pilot")
    for r in none:
        print(line(r))
    print(f"\nHigher than the air draft ({len(ok)}): highest span; check that it is the channel span")
    for r in ok:
        print(line(r))


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("coords", nargs="*", type=float, metavar="LAT1 LON1 LAT2 LON2", help="the leg to check")
    ap.add_argument("--bridges", action="store_true",
                    help="list every charted bridge and overhead cable against the boat's air draft")
    ap.add_argument("--grid", choices=["ncei", "bluetopo", "both"], default="ncei")
    ap.add_argument("--buffer", type=float, default=BUFFER_M, help="hazard search distance, m")
    ap.add_argument("--always-grid", action="store_true", help="sample the grid even if the chart decides")
    from . import boat as boat_mod
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    boat = boat_mod.chosen(a.boat)
    min_m = metres_from_feet(boat.min_depth_ft)
    if a.bridges:
        print_bridges(boat.air_draft_ft)
        return
    if len(a.coords) != 4:
        ap.error("give LAT1 LON1 LAT2 LON2, or --bridges")
    a.lat1, a.lon1, a.lat2, a.lon2 = a.coords
    r = chart_check(a.lat1, a.lon1, a.lat2, a.lon2, min_m, a.buffer)
    if r.status == "UNDECIDED" or a.always_grid:
        grid_check(r, a.lat1, a.lon1, a.lat2, a.lon2, min_m, a.grid)
        r = undecided_in_canada(r, a.lat1, a.lon1, a.lat2, a.lon2, min_m, a.buffer)
    elif r.status == "NO CHART DATA":
        canada_check(r, a.lat1, a.lon1, a.lat2, a.lon2, min_m, a.buffer)
    nm = nm_from_metres(distance_m(a.lat1, a.lon1, a.lat2, a.lon2))
    print(f"Leg {nm:.2f} nm: {r.status}  (depth decision from {r.decision_chart} chart)")
    for why in r.reasons:
        print(f"  - {why}")
    if r.shallowest_chart_m is not None:
        print(f"  shallowest chart depth band crossed starts at {_ft(r.shallowest_chart_m)}")
    if r.grid_min_ft_mllw is not None:
        where = f": {position_link(*r.grid_min_at, 'Shallowest')}" if r.grid_min_at else ""   # none from NONNA
        print(f"  grid minimum {r.grid_min_ft_mllw} ft{' MLLW' if r.grid_min_at else ''}{where}")
        if r.grid_source:
            print(f"  ({r.grid_source})")
    for c in r.clearances:
        what = " ".join(x for x in (c["type"], c["name"], c["category"]) if x)
        if c["clearance_ft"] is not None:
            print(f"  {what}: charted clearance {c['clearance_ft']} ft ({c['chart']} chart)")
        else:
            print(f"  {what}: no vertical clearance charted; opening or pontoon span? check Coast Pilot ({c['chart']} chart)")


if __name__ == "__main__":
    main()
