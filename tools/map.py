"""Route map: one self-contained HTML page (works offline and as an artifact page).

Base: NOAA ENC chart image (Maritime Chart Service) for the route area, embedded as PNG.
On top: the track along the rhumb line, drawn as a small zig-zag with a "tacking" or "gybing" label where the
boat tacks or gybes (the boards themselves are not drawn: no skipper sails them as planned), waypoints with passing times,
hourly time marks, tidal current arrows along the route and wind arrows at
nearby points, each at the time the boat passes (not departure time). Leaflet is inlined from its
npm package (cached in .cache/).
The page also holds a static picture of the same map (Pillow), shown where scripts don't run
(email previews) and when printing.
tools/pdf.py makes the PDF from the page: the plan to keep and email. The page itself is only for the
artifact page (the interactive map); with --pdf alone it is not written.

CLI:  uv run -m tools.map route.json [-o route.html] [--pdf plan.pdf] [--title "Shilshole to Port Ludlow"]
      (route.json from: uv run -m tools.route ... --json route.json)
      or directly: uv run -m tools.route ... --pdf plan.pdf [--map route.html]
"""
from __future__ import annotations

import argparse
import base64
import html
import io
import functools
import json
import math
import os
import re
import tarfile
import threading
import time
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import wind as wind_mod
from .common import (CACHE_DIR, bearing_deg, merc, unmerc, clock, set_trip, LOCAL_TZ, destination, distance_m, http_bytes, local_str, now_utc, position_link,
                     utf8_console, SERVER_DOWN)
from .units import metres_from_nm
from .services import NOAA_CHARTS, blank_image

LEAFLET_VERSION = "1.9.4"
LEAFLET_TGZ = f"https://registry.npmjs.org/leaflet/-/leaflet-{LEAFLET_VERSION}.tgz"
# the Archivo web font (SIL Open Font License), its Latin and Latin-extended files as Google Fonts
# serves them (variable: weight 500-800, width 100-125 %), embedded in the page: it
# shows its type offline too. The PDF and the map pictures have the same type from tools/fonts/
ARCHIVO_VERSION = "v25"
ARCHIVO_FILES = {   # file -> unicode-range, from fonts.googleapis.com/css2?family=Archivo:wdth,wght@100..125,500..800
    "k3kQo8UDI-1M0wlSfdfoLnnA.woff2": "U+0100-02BA, U+02BD-02C5, U+02C7-02CC, U+02CE-02D7, U+02DD-02FF, U+0304, U+0308, "
                                      "U+0329, U+1D00-1DBF, U+1E00-1E9F, U+1EF2-1EFF, U+2020, U+20A0-20AB, U+20AD-20C4, "
                                      "U+2113, U+2C60-2C7F, U+A720-A7FF",
    "k3kQo8UDI-1M0wlSfdnoLg.woff2": "U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, "
                                    "U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD",
}
ARCHIVO_URL = f"https://fonts.gstatic.com/s/archivo/{ARCHIVO_VERSION}/"
MCS_EXPORT = ("https://gis.charttools.noaa.gov/arcgis/rest/services/MCS/NOAAChartDisplay/MapServer/"
              "exts/MaritimeChartService/MapServer/export")

CURRENT_SPACING_NM = 0.5     # current arrow every ... along the route
WIND_SPACING_NM = 2.0        # wind arrows every ... along the route
WIND_OFFSET_NM = 1.2         # ... at this distance either side of the route
MARGIN_NM = 1.5              # chart margin around everything drawn
MAX_PIXELS = 12_000_000      # total chart pixels; coarser resolution for long routes
TILE_PX = 2000               # MCS export image limit is larger; keeps each request quick
STATIC_W = 1200             # static picture: width in px (the page width when printed; fonts 15-17 px ≈ 7 pt)
STATIC_MAX_H = 4 * STATIC_W  # ...and at most this high (a long north-south route)
STATIC_SLICE_H = 1450        # printed in slices of this height: one letter page each at full width (+ caption)
STATIC_PAD_NM = 0.8          # static picture: margin around the track and arrows
DETAIL_M_PER_PX = 25         # atlas map pages: at most this many ground m per px (a page about 16 x 19 nm)
ATLAS_PAGES = 4              # a shorter route's atlas: zoomed in as far as covers its track in this many map pages
MIN_M_PER_PX = 5             # ...but no closer than this (a page about 3.2 x 3.9 nm)
ONE_PICTURE_NM = 10          # start to end closer than this in a straight line: one picture, no atlas
ATLAS_FROM = 1.25            # ...while the route fits at up to this times DETAIL_M_PER_PX
LABEL_GAP_MIN = 60         # waypoint labels on the map at least this far apart in passing time (the user's rule)
LEADER_PX = 55             # a waypoint label sits this far from its point, toward land, with a line to it
TRACK = "#1f5fd6"            # sailed track and waypoints: the ETA blue (charts draw many lines in magenta)
ACCENT = "#1f5fd6"           # ETA and the PDF button: readable on white (5.7:1) and on the dark theme (3.3:1, large text)
RATING_COLOR = {"great": "#0b5d2a", "good": "#2e9e4f", "acceptable": "#c77700", "not advised": "#c4001a", "unknown": "#5b6670"}   # shelter anchorages
ZZ_AMP_PX = 4                # tacking/gybing stretches: a zig-zag this far either side of the line, on screen
ZZ_HALF_PX = 6               # ...turning every this many px along it
ZZ_LABEL_GAP_NM = 2.0        # ...and labelled "tacking"/"gybing" once within this distance
PASS_BOX = "#a3330b"         # the box at a pass that can be taken only part of the day: dark orange red, apart from the track
SEA = "#e06c00"              # a stretch of wind against current with steep seas: orange, apart from the red hour marks
SEA_TEXT = "Wind/current"    # its label: the cause; no time, the hour marks show it (the user, 2026-12-26)
SEA_LABEL_GAP_NM = 2.0       # stretches this close together share one label
CUR = "#00695c"              # tidal current arrows: dark teal, apart from the blue track (6.6:1 on white)


# ================================================================ assets

def leaflet_assets() -> tuple[str, str]:
    """(leaflet.js, leaflet.css) text, read from the npm tarball without extracting it."""
    js, css = CACHE_DIR / "leaflet" / f"leaflet-{LEAFLET_VERSION}.js", CACHE_DIR / "leaflet" / f"leaflet-{LEAFLET_VERSION}.css"
    if not (js.exists() and css.exists()):
        tgz = http_bytes(LEAFLET_TGZ)
        with tarfile.open(fileobj=io.BytesIO(tgz), mode="r:gz") as t:
            js.parent.mkdir(parents=True, exist_ok=True)
            js.write_bytes(t.extractfile("package/dist/leaflet.js").read())
            css.write_bytes(t.extractfile("package/dist/leaflet.css").read())
        from .common import record_fetch
        for f in (js, css):
            record_fetch(f, refresh=f"never: fixed version {LEAFLET_VERSION}")
    return js.read_text(encoding="utf-8"), css.read_text(encoding="utf-8")


def font_css() -> str:
    """The @font-face rules of Archivo with the font files inside (base64), kept in .cache/fonts/."""
    import base64
    from .common import record_fetch
    out = []
    for name, rng in ARCHIVO_FILES.items():
        f = CACHE_DIR / "fonts" / f"archivo-{ARCHIVO_VERSION}-{name}"
        if not f.exists():
            data = http_bytes(ARCHIVO_URL + name)
            if data[:4] != b"wOF2":
                raise RuntimeError(f"Google Fonts sent no WOFF2 file for {name}")
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(data)
            record_fetch(f, refresh=f"never: fixed version {ARCHIVO_VERSION}")
        b64 = base64.b64encode(f.read_bytes()).decode()
        out.append("@font-face{font-family:'Archivo';font-style:normal;font-weight:500 800;font-stretch:100% 125%;"
                   f"font-display:swap;src:url(data:font/woff2;base64,{b64}) format('woff2');unicode-range:{rng}}}")
    return "\n".join(out)


CANADA_CELL_PX = 6           # the Canadian-chart mask is worked out every ... px, then scaled up
CHS_USED = {"any": False, "feet": False, "metres": False}
FEET_PARAMS = json.dumps({"ECDISParameters": {"version": "10.9.1", "DynamicParameters": {
    "Parameter": [{"name": "DisplayDepthUnits", "value": 2}]}}})    # set when a Canadian chart image went into the map (for the credits)


def _canada_mask(bbox_merc: tuple[float, float, float, float], w: int, h: int):
    """Where the Canadian chart should show in a w x h image of the box: a Canadian chart covers the
    spot (chs.py) and no NOAA harbour, approach or coastal chart does (the US charts draw the Canadian
    islands only roughly outside their coverage). Bool array (h, w), or None when it is nowhere."""
    import numpy as np
    from . import chs
    a, b, c, d = bbox_merc
    s, w_ = unmerc(a, b)
    n, e = unmerc(c, d)
    rs, re_, ws, es = chs.REGION[0], chs.REGION[2], chs.REGION[1], chs.REGION[3]
    if n < rs or s > re_ or e < ws or w_ > es:
        return None
    gw, gh = max(2, math.ceil(w / CANADA_CELL_PX)), max(2, math.ceil(h / CANADA_CELL_PX))
    xs = a + (np.arange(gw) + 0.5) * (c - a) / gw
    ys = d - (np.arange(gh) + 0.5) * (d - b) / gh
    lats, lons = unmerc(xs, ys)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")
    cls = chs.classes(LA.ravel(), LO.ravel())
    if cls is None:
        return None
    canada = ((cls == chs.WATER) | (cls == chs.LAND)).reshape(gh, gw)
    if not canada.any():
        return None
    from .anchorages import noaa_coverage
    nr, nc = 2 * gh, 2 * gw                      # on equal steps of latitude: finer than the mask needs
    cov = noaa_coverage(s, w_, n, e, nr, nc)
    r = np.clip(((n - LA) / ((n - s) / nr)).astype(int), 0, nr - 1)
    k = np.clip(((LO - w_) / ((e - w_) / nc)).astype(int), 0, nc - 1)
    m = canada & ~cov[r, k]
    if not m.any():
        return None
    m = np.repeat(np.repeat(m, CANADA_CELL_PX, axis=0), CANADA_CELL_PX, axis=1)[:h, :w]
    return m


def _with_canada(png: bytes, bbox_merc, w: int, h: int) -> bytes:
    """The NOAA chart image with the Canadian chart (CHS ENC Maritime Chart Service) put in where
    _canada_mask says; the NOAA image unchanged where the CHS image can't be had."""
    try:
        m = _canada_mask(bbox_merc, w, h)
    except Exception:                            # the Canadian chart service down: keep NOAA's
        m = None
    if m is None:
        return png
    from PIL import Image
    import numpy as np
    from .chs import MCS
    a, b, c, d = bbox_merc
    try:
        q = {"bbox": f"{a},{b},{c},{d}", "bboxSR": 3857, "imageSR": 3857, "size": f"{w},{h}",
             "format": "png", "transparent": "false", "f": "image"}
        # depths in feet, as on the NOAA image (Esri Maritime Chart Service: 1 m, 2 ft, 3 fathoms);
        # if the service refuses the setting, its own (metres) image, and the caption says so
        ca = http_bytes(f"{MCS}/export", {**q, "display_params": FEET_PARAMS})
        if ca.startswith(b"\x89PNG"):
            CHS_USED["feet"] = True
        else:
            ca = http_bytes(f"{MCS}/export", q)
            CHS_USED["metres"] = True
        if not ca.startswith(b"\x89PNG") or blank_image(ca):
            return png
        us = np.array(Image.open(io.BytesIO(png)).convert("RGB"))
        cn = np.array(Image.open(io.BytesIO(ca)).convert("RGB").resize((us.shape[1], us.shape[0])))
    except Exception:
        return png
    mm = m[:us.shape[0], :us.shape[1]]
    us[mm] = cn[mm]
    out = io.BytesIO()
    Image.fromarray(us).save(out, format="PNG")         # made into lossless WebP by kept_chart
    CHS_USED["any"] = True
    return out.getvalue()


def chart_tiles(lat0: float, lon0: float, lat1: float, lon1: float) -> list[dict]:
    """NOAA chart images covering the box, as [{"url": data-URI, "bounds": [[s, w], [n, e]]}]."""
    x0, y0 = merc(lat0, lon0)
    x1, y1 = merc(lat1, lon1)
    w_m, h_m = x1 - x0, y1 - y0
    # fixed squares (the user, 2026-12-23): a resolution of MIN_M_PER_PX x √2^k and squares of TILE_PX
    # aligned on whole multiples of their size, so a later route through the same water reuses them
    # (kept_chart); the squares cover the box, a little beyond it
    res = max(MIN_M_PER_PX, math.sqrt(w_m * h_m / MAX_PIXELS))
    res = MIN_M_PER_PX * 2 ** (math.ceil(2 * math.log2(res / MIN_M_PER_PX) - 1e-9) / 2)   # steps of √2
    side = TILE_PX * res
    jobs = []
    for i in range(math.floor(x0 / side), math.ceil(x1 / side)):
        for j in range(math.floor(y0 / side), math.ceil(y1 / side)):
            jobs.append(((i * side, j * side, (i + 1) * side, (j + 1) * side), f"{TILE_PX},{TILE_PX}"))

    def fetch(job):
        (a, b, c, d), size = job
        img = kept_chart((a, b, c, d), *map(int, size.split(",")))
        if img is None:
            return None
        s, w = unmerc(a, b)
        n, e = unmerc(c, d)
        return {"url": f"data:{_mime(img)};base64," + base64.b64encode(img).decode(), "bounds": [[s, w], [n, e]]}

    with ThreadPoolExecutor(max_workers=4) as ex:
        return [t for t in ex.map(fetch, jobs) if t]


# ================================================================ map data

def _t(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _dur_min(minutes: float) -> str:
    h, m = divmod(round(minutes), 60)
    return f"{h} h {m:02d} min" if h else f"{m} min"


def _track(route: dict) -> list[dict]:
    """All steps in order with cumulative distance, course and leg index."""
    out, cum = [], 0.0
    for i, leg in enumerate(route["legs"]):
        for s in leg["steps"]:
            out.append({**s, "cum": cum + s["dist_nm"] / 2, "course": leg["course"], "leg": i})
            cum += s["dist_nm"]
    return out


def _every(track: list[dict], spacing: float) -> list[dict]:
    picks, nxt = [], spacing / 2
    for s in track:
        if s["cum"] >= nxt:
            picks.append(s)
            nxt += spacing
    return picks


def map_winds(route: dict) -> list[dict]:
    """The wind arrows 1.2 nm either side of the track, at the time the boat passes. Kept in the
    route (route["map_winds"], so in the saved track): a rebuild from the track asks no wind again,
    and its arrows are those of the plan's forecast, not a newer one."""
    if "map_winds" in route:
        return route["map_winds"]
    track = _track(route)
    winds, pts = [], []
    for row, s in enumerate(_every(track, WIND_SPACING_NM)):
        for side in (-90, 90):
            pts.append((destination(s["lat"], s["lon"], (s["course"] + side) % 360, metres_from_nm(WIND_OFFSET_NM)), s, row))
    wind_mod.fetch([wind_mod.grid(la, lo) for (la, lo), _, _ in pts])
    for (la, lo), s, row in pts:
        w = wind_mod.wind_at(*wind_mod.grid(la, lo), _t(s["t"]))
        if w:
            winds.append({"lat": la, "lon": lo, "kn": round(w.speed_kn), "from": round(w.dir_from),
                          "gust": round(w.gust_kn) if w.gust_kn is not None else None,
                          "model": w.model, "time": clock(_t(s["t"])), "row": row})
    route["map_winds"] = winds
    return winds


def sea_stretches(route: dict, track: list[dict]) -> tuple[list[dict], list[dict]]:
    """(stretches, labels) of the wind against current warnings (route.py's steep_seas): each stretch's points
    along the track, with the bends in it, and its warning; one label for stretches within SEA_LABEL_GAP_NM of
    each other, at the middle of the longest."""
    out, groups = [], []
    for w in route.get("steep_seas") or []:
        t0, t1 = _t(w["from"]), _t(w["to"])
        part = [s for s in track if t0 <= _t(s["t"]) <= t1]
        if not part:
            continue
        pts, last = [], part[0]["leg"]
        for s in part:
            if s["leg"] != last:               # the bend between two legs
                a = route["legs"][s["leg"]]["from"]
                pts.append([a["lat"], a["lon"]])
                last = s["leg"]
            pts.append([s["lat"], s["lon"]])
        out.append({"pts": pts, "tip": w["text"].partition(" Choppy against")[0]})
        s = {"start": part[0]["cum"], "end": part[-1]["cum"], "mid": part[len(part) // 2], "tip": out[-1]["tip"]}
        if groups and s["start"] - groups[-1][-1]["end"] < SEA_LABEL_GAP_NM:
            groups[-1].append(s)
        else:
            groups.append([s])
    labels = []
    for g in groups:
        mid = max(g, key=lambda s: s["end"] - s["start"])["mid"]
        labels.append({"lat": mid["lat"], "lon": mid["lon"], "text": SEA_TEXT, "tip": " ".join(s["tip"] for s in g)})
    return out, labels


def map_data(route: dict) -> dict:
    track = _track(route)
    legs = route["legs"]
    wps = [legs[0]["from"]] + [l["to"] for l in legs]
    times = [legs[0]["start"]] + [l["end"] for l in legs]

    currents = [{"lat": s["lat"], "lon": s["lon"], "kn": round(s["cur_speed"], 1), "dir": round(s["cur_set"]),
                 "time": clock(_t(s["t"])), "src": s["cur_source"]}
                for s in _every(track, CURRENT_SPACING_NM) if s.get("cur_speed") is not None]

    winds = map_winds(route)

    # hourly time marks along the track (local clock hours)
    ticks = []
    times_ = [_t(x["t"]) for x in track]
    h = times_[0].astimezone(LOCAL_TZ).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    i = 0
    while h < times_[-1]:
        while i + 1 < len(track) and times_[i + 1] <= h:
            i += 1
        if i + 1 >= len(track):
            break
        a, b = track[i], track[i + 1]
        f = (h - times_[i]) / (times_[i + 1] - times_[i])
        ticks.append({"lat": a["lat"] + (b["lat"] - a["lat"]) * f, "lon": a["lon"] + (b["lon"] - a["lon"]) * f,
                      "label": h.strftime("%H:%M")})
        h += timedelta(hours=1)
    # the track: the rhumb line; each tack/gybe stretch (route.py's pieces of boards, joined) becomes a
    # segment drawn as a zig-zag on screen, labelled once. A piece with no room for boards (motored) is straight.
    track_pts, zz, zz_labels = [], [], []
    for l in legs:
        a, b = l["from"], l["to"]
        crs, dist = bearing_deg(a["lat"], a["lon"], b["lat"], b["lon"]), l.get("dist_nm") or 0.0
        at = lambda nm: ([b["lat"], b["lon"]] if nm >= dist - 1e-6 else list(destination(a["lat"], a["lon"], crs, metres_from_nm(nm))))
        runs = []
        for z in l.get("zigzag", []):
            if z.get("clear") is False:
                continue
            s, e = z["run_nm"]
            what = "tacking" if "tack" in z.get("label", "") else "gybing"
            if runs and abs(runs[-1][1] - s) < 1e-3 and runs[-1][2] == what:
                runs[-1][1] = e
            else:
                runs.append([s, e, what])
        track_pts.append([a["lat"], a["lon"]])
        for s, e, what in runs:
            if s > 1e-6:
                track_pts.append(at(s))
            zz.append({"i": len(track_pts) - 1, "what": what})
            track_pts.append(at(e))
            mid = at((s + e) / 2)
            # one label for stretches of the same kind close together (short reaches between gybes)
            near = [z for z in zz_labels if z["text"] == what and distance_m(z["lat"], z["lon"], *mid) < metres_from_nm(ZZ_LABEL_GAP_NM)]
            if not near:
                zz_labels.append({"lat": mid[0], "lon": mid[1], "text": what})
        if track_pts[-1] != [b["lat"], b["lon"]]:
            track_pts.append([b["lat"], b["lon"]])


    anchors = [{"n": x["n"], "lat": x["lat"], "lon": x["lon"], "name": x["name"], "rating": x["rating"],
                "tip": f"{x['n']}. {x['name']}: {x['rating']}. {x['cells']['wind']}. {x['reason']}"}
               for x in (route.get("anchorages") or {}).get("offered", [])]
    lats = ([w["lat"] for w in wps] + [w["lat"] for w in winds] + [p[0] for p in track_pts] + [a["lat"] for a in anchors])
    lons = ([w["lon"] for w in wps] + [w["lon"] for w in winds] + [p[1] for p in track_pts] + [a["lon"] for a in anchors])
    m = MARGIN_NM / 60
    box = (min(lats) - m, min(lons) - m / math.cos(math.radians(min(lats))),
           max(lats) + m, max(lons) + m / math.cos(math.radians(max(lats))))

    # labelled: the start, the end, and the waypoints a warning or note names (exactly: "Off X" is not "Off X 2"),
    # so the reader finds them on the map; the others are only bends in the track
    said = " ".join(route.get("warnings", []) + route.get("extra_notes", [])
                    + [l["summary"]["leg"] for l in route.get("legs", []) if l.get("notes")])
    named = lambda n: bool(n) and re.search(re.escape(n) + r"(?![\w ]*\d)(?!\w)", said) is not None
    # a name shared by several waypoints (the points of a stored pass line, "Swinomish Channel") is one place:
    # labelled once, at its first point, where the boat enters the pass
    seen: set[str] = set()

    def first_named(n):
        if not named(n) or n in seen:
            return False
        seen.add(n)
        return True

    # a pass with a box on the map or a row in the Tidal Gates gives its passing time there: no label at its
    # points ("Deception Pass", "Deception Pass 2"); and the labels stand at least LABEL_GAP_MIN apart in time
    # (the start and the end always), so a stretch of passes close together is not crowded with them
    timed = {b["name"] for b in route.get("pass_boxes") or []} | {g["name"] for g in route.get("gates") or []}
    base = lambda n: re.sub(r" \d+$", "", n or "")
    shown = [i in (0, len(times) - 1) or (first_named(w.get("name")) and base(w.get("name")) not in timed)
             for i, w in enumerate(wps)]
    last = _t(times[0])
    for i in range(1, len(wps) - 1):
        if shown[i]:
            t = _t(times[i])
            if (t - last).total_seconds() < LABEL_GAP_MIN * 60 or (_t(times[-1]) - t).total_seconds() < LABEL_GAP_MIN * 60:
                shown[i] = False
            else:
                last = t
    from .marinas import label_bearings          # the directions toward land, most land first
    seas, sea_labels = sea_stretches(route, track)
    return {
        "waypoints": [{"lat": w["lat"], "lon": w["lon"], "name": w.get("name") or f"WP{i + 1}", "time": clock(_t(t)),
                       "label": shown[i], **({"bearings": label_bearings(w["lat"], w["lon"])} if shown[i] else {})}
                      for i, (w, t) in enumerate(zip(wps, times))],
        "route": [[w["lat"], w["lon"]] for w in wps],
        "track": track_pts, "zz": zz, "currents": currents, "winds": winds,
        "zz_labels": [{**z, "bearings": label_bearings(z["lat"], z["lon"])} for z in zz_labels],
        "seas": seas, "sea_labels": [{**z, "bearings": label_bearings(z["lat"], z["lon"])} for z in sea_labels],
        "ticks": ticks, "box": box, "anchors": anchors,
        # the destination marina's VHF channel, in a small white box placed toward the land
        "vhf_label": _vhf_label(route, len(wps)),
        # at each pass that can be taken only part of the day: when, in a box with a line to the pass
        "pass_boxes": [{**b, "bearings": label_bearings(b["lat"], b["lon"])} for b in route.get("pass_boxes") or []],
        "min_depth_ft": (route.get("boat") or {}).get("min_depth_ft", 17),
    }


def _vhf_label(route: dict, n_wps: int) -> dict | None:
    """The destination marina's VHF label, its directions toward land without those on the side
    where the last waypoint's label goes (right for an odd index, left for an even one)."""
    v = (route.get("marinas") or {}).get("label")
    if not v:
        return None
    right = (n_wps - 1) % 2 == 1
    bs = v.get("bearings") or [v["bearing"]]
    clear = [b for b in bs if not (right and math.sin(math.radians(b)) > 0.3)
             and not (not right and math.sin(math.radians(b)) < -0.3)]
    return {**v, "bearings": clear or bs, "bearing": (clear or bs)[0]}


# ================================================================ static picture

@functools.lru_cache(maxsize=None)
def _font(size: int, bold: bool = True):
    """The labels' font (Arial, or Archivo from tools/fonts/ where a computer has none), loaded once per
    size (finding and reading the file each time cost seconds a plan)."""
    from PIL import ImageFont
    own = Path(__file__).resolve().parent / "fonts" / f"Archivo-{'Bold' if bold else 'Regular'}.ttf"
    for name in (("arialbd.ttf", "Arial Bold.ttf") if bold else ("arial.ttf", "Arial.ttf")) + (str(own),):   # Windows, Mac, any
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


def _thin(items: list, xy, min_px: float) -> list:
    """Keep items at least min_px apart on the picture (greedy, in route order)."""
    kept = []
    for it in items:
        x, y = xy(it)
        if all((x - a) ** 2 + (y - b) ** 2 >= min_px ** 2 for a, b in (xy(k) for k in kept)):
            kept.append(it)
    return kept


CHART_IMG_DIR = CACHE_DIR / "chartimg"   # chart pictures (NOAA, with the CHS chart put in): local only


def kept_chart(bbox_merc: tuple[float, float, float, float], w: int, h: int) -> bytes | None:
    """The chart picture of a Web Mercator box at w x h px (PNG: NOAA's, the CHS chart put in where
    _canada_mask says), kept in CHART_IMG_DIR for services.CHART_ANY_AGE_DAYS whatever NOAA's chart
    updates (the user, 2026-12-23: the latest charts are not needed for the pictures). Which CHS depths
    it shows (CHS_USED) is kept with it. None when the server gives none."""
    import hashlib
    a, b, c, d = bbox_merc
    key = hashlib.sha1(f"{a:.2f},{b:.2f},{c:.2f},{d:.2f},{w},{h}".encode()).hexdigest()
    with _chart_lock:
        lock = _chart_locks.setdefault(key, threading.Lock())
    with lock:                                  # two pages wanting one square: fetched once
        return _kept_chart(bbox_merc, w, h, key)


_chart_lock = threading.Lock()
_chart_locks: dict[str, threading.Lock] = {}


WEBP_METHOD = 4      # lossless WebP's effort (0-6): 4 makes a 2000 px square in about 0.6 s here, a third of the PNG


def _mime(img: bytes) -> str:
    return "image/webp" if img[:4] == b"RIFF" and img[8:12] == b"WEBP" else "image/png"


def to_webp(img: bytes) -> bytes:
    """A chart picture as lossless WebP: the same pixels as the PNG the server sends, about a third of its size."""
    from PIL import Image
    out = io.BytesIO()
    im = Image.open(io.BytesIO(img))
    im = im.convert("RGB") if im.mode not in ("RGB", "RGBA") else im
    im.save(out, format="WEBP", lossless=True, method=WEBP_METHOD)
    return out.getvalue()


def _store(f: Path, data: bytes, mtime: float | None = None) -> None:
    from .common import write_atomic
    write_atomic(f, data)
    if mtime is not None:                       # a converted picture keeps its download's age
        os.utime(f, (mtime, mtime))


def convert_kept_png(f: Path) -> Path | None:
    """One kept PNG picture made into lossless WebP beside it, its age kept, the PNG deleted. None if it fails."""
    w = f.with_suffix(".webp")
    try:
        mtime = f.stat().st_mtime
        _store(w, to_webp(f.read_bytes()), mtime)
        f.unlink()
        return w
    except (OSError, ValueError):
        return None


def _kept_chart(bbox_merc, w: int, h: int, key: str) -> bytes | None:
    from .services import CHART_ANY_AGE_DAYS
    a, b, c, d = bbox_merc
    f = CHART_IMG_DIR / f"{key}.webp"
    old_png = f.with_suffix(".png")              # kept before the store was WebP: made into WebP when met
    meta = f.with_suffix(".json")
    try:
        if not f.exists() and old_png.exists():
            convert_kept_png(old_png)
        if f.exists() and time.time() - f.stat().st_mtime < CHART_ANY_AGE_DAYS * 86400:
            used = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
            for k, v in used.items():
                CHS_USED[k] = CHS_USED.get(k) or v
            return f.read_bytes()
    except (OSError, ValueError):
        pass
    try:
        img = NOAA_CHARTS.image(MCS_EXPORT, {"bbox": f"{a},{b},{c},{d}", "bboxSR": 3857, "imageSR": 3857,
                                             "size": f"{w},{h}", "format": "png8", "transparent": "false", "f": "image"})
    except SERVER_DOWN as ex:                  # timed out or refused: the page is drawn without the chart
        print(f"chart picture not had ({str(ex)[:80]}): drawn without it", file=sys.stderr)
        img = None
    if img is None:
        return None
    before = dict(CHS_USED)
    for k in CHS_USED:
        CHS_USED[k] = False
    pic = to_webp(_with_canada(img, bbox_merc, w, h))
    used = dict(CHS_USED)
    for k in CHS_USED:
        CHS_USED[k] = before[k] or used[k]
    try:
        _store(f, pic)
        meta.write_text(json.dumps(used), encoding="utf-8")
        old_png.unlink(missing_ok=True)
    except OSError:
        pass
    return pic


def square_level(m_per_px: float) -> int:
    """The level k of the fixed chart squares (MIN_M_PER_PX x √2^k Mercator m per px) nearest m_per_px."""
    return max(0, round(2 * math.log2(max(m_per_px, 1e-9) / MIN_M_PER_PX)))


def square_box(k: int, i: int, j: int) -> tuple[float, float, float, float]:
    """The Web Mercator box of square (i, j) at level k: the boxes chart_tiles and the overnight
    download ask, so the kept pictures are shared."""
    side = TILE_PX * MIN_M_PER_PX * 2 ** (k / 2)
    return (i * side, j * side, (i + 1) * side, (j + 1) * side)


def _chart_stitched(bbox_merc: tuple[float, float, float, float], w: int, h: int):
    """The chart picture of a Web Mercator box at w x h px cut from the fixed squares (kept_chart),
    at the square level nearest its scale, joined and scaled to w x h: the printed atlas pages
    share the pictures of the map page and the background download, and a missing square fetched
    here serves the next plan too. A square the server gives none of stays the background colour;
    None when it gives none at all."""
    from PIL import Image
    a, b, c, d = bbox_merc
    k = square_level((c - a) / w)
    res = MIN_M_PER_PX * 2 ** (k / 2)
    side = TILE_PX * res
    W, H = max(1, round((c - a) / res)), max(1, round((d - b) / res))
    out = Image.new("RGB", (W, H), "#e8eef2")
    jobs = [(i, j) for i in range(math.floor(a / side), math.ceil(c / side))
            for j in range(math.floor(b / side), math.ceil(d / side))]
    got = 0
    for i, j in jobs:
        sx0, sy0, sx1, sy1 = square_box(k, i, j)
        png = kept_chart((sx0, sy0, sx1, sy1), TILE_PX, TILE_PX)
        if png is None:
            continue
        got += 1
        im = Image.open(io.BytesIO(png))
        # the part of the square inside the box, in the square's px (y down from its top)
        l, r = max(a, sx0), min(c, sx1)
        t, btm = min(d, sy1), max(b, sy0)
        crop = (round((l - sx0) / res), round((sy1 - t) / res), round((r - sx0) / res), round((sy1 - btm) / res))
        if crop[2] > crop[0] and crop[3] > crop[1]:
            out.paste(im.crop(crop).convert("RGB"), (round((l - a) / res), round((d - t) / res)))
    if not got:
        return None
    return out if (W, H) == (w, h) else out.resize((w, h), Image.LANCZOS)


def _chart_image(bbox_merc: tuple[float, float, float, float], w: int, h: int):
    """One chart image of a Web Mercator box at w x h px (PIL image, kept_chart), or None."""
    from PIL import Image
    png = kept_chart(bbox_merc, w, h)
    return Image.open(io.BytesIO(png)).convert("RGB") if png else None


SIGN_ROOM = " " * 5          # the room for the warning sign before its label's text


def _draw(img, xy, data: dict, full: bool = True, page_no: str | None = None) -> None:
    """Draw the plan onto a chart picture: xy(lat, lon) -> (x, y) in px. full=False (the overview)
    draws only the track and the start and end. Items outside the picture are left out, so a
    detail page doesn't pull the labels of the next page's waypoints onto its edge."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)
    W, H = img.size

    def inside(x, y, m=0):
        return -m <= x <= W + m and -m <= y <= H + m

    sizes = {}

    def textbox(x, y, text, font, anchor):
        """d.textbbox, measured once per text, font and anchor: the box only moves with (x, y), and
        a label's place is chosen from up to 80 tries."""
        key = (text, id(font), anchor)
        if key not in sizes:
            sizes[key] = d.textbbox((0, 0), text, font=font, anchor=anchor)
        l, t, r, b = sizes[key]
        return l + x, t + y, r + x, b + y

    def label(x, y, text, font, color, border=None, anchor="lm"):
        l, t, r, b = textbox(x, y, text, font, anchor)
        dx = max(0, 6 - l) - max(0, r - (W - 6))       # keep the label inside the picture
        dy = max(0, 5 - t) - max(0, b - (H - 5))
        x, y, l, t, r, b = x + dx, y + dy, l + dx, t + dy, r + dx, b + dy
        d.rectangle((l - 4, t - 3, r + 4, b + 3), fill="white", outline=border, width=2 if border else 0)
        d.text((x, y), text, font=font, fill=color, anchor=anchor)
        return (l - 4, t - 3, r + 4, b + 3)

    def arrow(x, y, deg, length, color, text, font, at_tail=False):
        """An arrow centred on (x, y) toward deg, its label beside it; at_tail: the label beyond the tail,
        centred on the arrow's line, so it never covers the arrow (the wind's: on its upwind side)."""
        vx, vy = math.sin(math.radians(deg)), -math.cos(math.radians(deg))
        tail, tip = (x - vx * length / 2, y - vy * length / 2), (x + vx * length / 2, y + vy * length / 2)
        h = min(10, length * 0.45)
        heads = [(tip[0] - h * math.sin(math.radians(deg + a)), tip[1] + h * math.cos(math.radians(deg + a)))
                 for a in (-28, 28)]
        for col, wd in (("white", 7), (color, 3)):
            d.line([tail, tip], fill=col, width=wd)
            d.line([heads[0], tip, heads[1]], fill=col, width=wd, joint="curve")
        if not at_tail:
            label(x + 8, y + 6, text, font, color)
            return
        l, t, r, b = textbox(0, 0, text, font, "mm")
        ext = abs(vx) * ((r - l) / 2 + 4) + abs(vy) * ((b - t) / 2 + 3)   # the label box's half-size along the arrow
        gap = 3 + ext
        label(tail[0] - vx * gap, tail[1] - vy * gap, text, font, color, anchor="mm")

    small, wp_font = _font(15), _font(15, bold=False)
    track = _zz_track([xy(*p) for p in data["track"]], {z["i"] for z in data.get("zz", [])})
    d.line(track, fill="white", width=9, joint="curve")
    # steep seas: an orange edge either side, over the halo (a zig-zag's halo would cut notches into it)
    for color, wide in ((SEA, 17), ("white", 11)):
        for z in data.get("seas", []):
            d.line([xy(*p) for p in z["pts"]], fill=color, width=wide, joint="curve")
    d.line(track, fill=TRACK, width=4, joint="curve")
    wps = data["waypoints"]
    if not full:
        for i in (0, len(wps) - 1):
            x, y = xy(wps[i]["lat"], wps[i]["lon"])     # no circle: the track shows the turn
            label(x + 16, y, f"{wps[i]['name']} · {wps[i]['time']}", wp_font, "#101418", TRACK)
        return
    on = lambda it: inside(*xy(it["lat"], it["lon"]))
    for w in _thin([w for w in data["winds"] if on(w)], lambda w: xy(w["lat"], w["lon"]), 110):
        x, y = xy(w["lat"], w["lon"])
        arrow(x, y, (w["from"] + 180) % 360, max(16, min(46, 12 + 1.6 * w["kn"])), "#111111", f"{w['kn']} kn", small,
              at_tail=True)
    for c in _thin([c for c in data["currents"] if on(c)], lambda c: xy(c["lat"], c["lon"]), 60):
        x, y = xy(c["lat"], c["lon"])
        arrow(x, y, c["dir"], max(14, min(52, 12 + 14 * c["kn"])), CUR, f"{c['kn']:.1f}", small)
    for t in data["ticks"]:
        x, y = xy(t["lat"], t["lon"])
        if inside(x, y):
            d.ellipse((x - 4, y - 4, x + 4, y + 4), fill="white", outline="#b52a0b", width=2)
            label(x - 10, y, t["label"], small, "#b52a0b", anchor="rm")
    for a in data["anchors"]:
        x, y = xy(a["lat"], a["lon"])
        if inside(x, y):
            col = RATING_COLOR.get(a["rating"], "#5b6670")
            d.ellipse((x - 12, y - 12, x + 12, y + 12), fill=col, outline="white", width=3)
            d.text((x, y), str(a["n"]), font=small, fill="white", anchor="mm")
    boxes, k = [], 0
    # the pass boxes first (the largest, they need the most room), then the waypoint labels, then one
    # "tacking" / "gybing" per stretch, placed the same way; the boxes may go farther out to reach land
    items = [(b, "\n".join(b["lines"]), PASS_BOX, (1.2, 1.8, 2.6, 3.6, 5)) for b in data.get("pass_boxes", [])] + \
            [(z, SIGN_ROOM + z["text"], SEA, (1, 1.6, 2.4)) for z in data.get("sea_labels", [])] + \
            [(w, f"{w['name']} · {w['time']}", TRACK, (1, 1.6, 2.4)) for w in wps if w.get("label", True)] + \
            [(z, z["text"], TRACK, (1, 1.6, 2.4)) for z in data.get("zz_labels", [])]
    for w, text, edge, ks in items:
        x, y = xy(w["lat"], w["lon"])
        if inside(x, y):                           # no circle: it would hide the chart; the track shows the turn

            def place(deg, k, ki, x=x, y=y, text=text):   # the box's corner nearest the point, k × LEADER_PX toward deg
                b = math.radians(deg)
                cx, cy = x + k * LEADER_PX * math.sin(b), y - k * LEADER_PX * math.cos(b)
                multi = "\n" in text                  # several lines: PIL anchors them by ascender / descender
                anchor = ("l" if cx >= x else "r") + (("a" if multi else "t") if cy >= y else ("d" if multi else "s"))
                l, t, r, bt = textbox(cx, cy, text, wp_font, anchor)
                box = (l - 4, t - 3, r + 4, bt + 3)
                ok = (box[0] >= 6 and box[1] >= 5 and box[2] <= W - 6 and box[3] <= H - 5
                      and not any(box[0] < q[2] + 6 and q[0] - 6 < box[2] and box[1] < q[3] + 6 and q[1] - 6 < box[3] for q in boxes))
                return cx, cy, anchor, ok, (_cover(img, box) if ok else -9) - 0.06 * ki
            order = (w.get("bearings") or []) + [b * 22.5 for b in range(16)]
            tries = [place(b, k, ki) for ki, k in enumerate(ks) for b in dict.fromkeys(order)]
            cx, cy, anchor, _, _ = max(tries, key=lambda p: p[4])   # the most land, the least track; ties: land first
            d.line([(x, y), (cx, cy)], fill=edge, width=2)
            boxes.append(label(cx, cy, text, wp_font, "#101418", edge, anchor=anchor))
            if edge == SEA:                        # the warning sign, drawn: Arial has none
                l, t, _, b = boxes[-1]
                mid = (t + b) / 2
                d.polygon([(l + 5, mid + 6), (l + 12, mid - 7), (l + 19, mid + 6)], fill=SEA)
                d.line([(l + 12, mid - 3), (l + 12, mid + 1)], fill="white", width=2)
                d.line([(l + 12, mid + 3), (l + 12, mid + 4)], fill="white", width=2)
    if (v := data.get("vhf_label")):
        x, y = xy(v["lat"], v["lon"])
        if inside(x, y):
            # the first direction toward land where the box fits the picture and misses the waypoint labels
            def spot(cand):
                deg, k = cand
                b = math.radians(deg)
                cx, cy = x + 38 * k * math.sin(b), y - 30 * k * math.cos(b)
                l, t, r, bt = textbox(cx, cy, v["text"], small, "mm")
                box = (l - 4, t - 3, r + 4, bt + 3)
                fits = box[0] >= 6 and box[1] >= 5 and box[2] <= W - 6 and box[3] <= H - 5
                free = not any(box[0] < q[2] + 12 and q[0] - 12 < box[2] and box[1] < q[3] + 12 and q[1] - 12 < box[3] for q in boxes)
                return cx, cy, fits and free
            bs = v.get("bearings") or [v["bearing"]]
            rest = [float(b) for b in range(0, 360, 45) if float(b) not in bs]
            cands = [(b, 1) for b in bs] + [(b, 1.8) for b in bs] + [(b, k) for k in (1, 1.8) for b in rest]
            cx, cy = next(((cx, cy) for cx, cy, ok in map(spot, cands) if ok), spot(cands[0])[:2])
            d.ellipse((x - 3, y - 3, x + 3, y + 3), fill="#101418")
            label(cx, cy, v["text"], small, "#101418", "#101418", anchor="mm")
    if page_no:
        label(12, 18, page_no, _font(17), "#101418", "#101418")


def _zz_track(px: list, zz: set) -> list:
    """The track's points in px, with the segments that start at an index in zz drawn as a zig-zag:
    ZZ_AMP_PX either side of the line, turning every ZZ_HALF_PX, starting and ending on the line."""
    out = [px[0]] if px else []
    for i in range(len(px) - 1):
        (x0, y0), (x1, y1) = px[i], px[i + 1]
        if i in zz:
            L = math.hypot(x1 - x0, y1 - y0)
            n = max(2, round(L / ZZ_HALF_PX))
            nx, ny = (-(y1 - y0) / L, (x1 - x0) / L) if L else (0, 0)
            for k in range(1, n):
                f, s = k / n, ZZ_AMP_PX * (1 if k % 2 else -1)
                out.append((x0 + (x1 - x0) * f + nx * s, y0 + (y1 - y0) * f + ny * s))
        out.append((x1, y1))
    return out


def _cover(img, box) -> float:
    """How well a label box sits on the picture: its share of chart land (tan: red well above blue) less its
    share of sailed track (the track blue), from a grid of pixels."""
    l, t, r, b = (int(v) for v in box)
    land = track = n = 0
    for x in range(l, r + 1, max(1, (r - l) // 12)):
        for y in range(t, b + 1, max(1, (b - t) // 4)):
            pr, pg, pb = img.getpixel((min(max(x, 0), img.width - 1), min(max(y, 0), img.height - 1)))[:3]
            n += 1
            land += pr > 200 and pr - pb > 30
            track += pb > 150 and pr < 90
    return (land - 2 * track) / max(n, 1)


def nonna_html(route: dict) -> str:
    """The notice the licence of the CHS depth grid (NONNA) asks for, last in the header, on a plan that
    uses it (route.uses_nonna, kept in the track as "nonna"); else ""."""
    from .chs import NONNA_NOTICE
    return f'<section class="notes"><p class="src" style="font-size:13px">{_e(NONNA_NOTICE)}</p></section>' if route.get("nonna") else ""


def chs_tides_html(route: dict) -> str:
    """The notice the licence of the CHS tide and current service asks for, after the other (nonna_html), on a
    plan that read its predictions (credits.of_plan); else ""."""
    from .credits import CHS_TIDES_NOTICE
    return f'<section class="notes"><p class="src" style="font-size:13px">{_e(CHS_TIDES_NOTICE)}</p></section>' if route.get("chs_tides") else ""


def sources_html(route: dict) -> str:
    """The sources line that ends a plan (credits.line), "" on one kept from before."""
    return f'<section class="band sources"><p class="src">{_md(route["sources"])}</p></section>' if route.get("sources") else ""


def chart_label() -> str:
    """The charts' source, units and caution, as the interactive map and every chart picture show it
    in the bottom right corner (the user, 2026-12-24: no "Chart:" before it)."""
    return (f"{'NOAA ENC, CHS ENC' if CHS_USED['any'] else 'NOAA ENC'} · "
            f"{'depths in ft, CHS chart in m' if CHS_USED['metres'] else 'depths in ft'} · not for navigation")


def _stamp(img):
    """chart_label() in the bottom right corner of a chart picture, on white, as on the interactive map."""
    from PIL import ImageDraw
    d, f = ImageDraw.Draw(img), _font(13, bold=False)
    W, H = img.size
    l, t, r, b = d.textbbox((W - 6, H - 5), chart_label(), font=f, anchor="rb")
    d.rectangle((l - 5, t - 3, W, H), fill="white")
    d.text((W - 6, H - 5), chart_label(), font=f, fill="#333333", anchor="rb")
    return img


def _jpeg(img) -> tuple[str, int, int]:
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=82, optimize=True)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), img.width, img.height


def _atlas_scale(data: dict) -> float:
    """Ground m per px of the atlas map pages: the closest zoom (down to MIN_M_PER_PX) at which the
    track takes no more than ATLAS_PAGES pages; a longer route keeps DETAIL_M_PER_PX, with more pages."""
    if len(_atlas_pages(data, DETAIL_M_PER_PX)) > ATLAS_PAGES:
        return DETAIL_M_PER_PX
    lo, hi = MIN_M_PER_PX, DETAIL_M_PER_PX           # pages(hi) <= ATLAS_PAGES; find the smallest such scale
    if len(_atlas_pages(data, lo)) <= ATLAS_PAGES:
        return lo
    for _ in range(12):
        mid = (lo + hi) / 2
        lo, hi = (lo, mid) if len(_atlas_pages(data, mid)) <= ATLAS_PAGES else (mid, hi)
    return hi


def _atlas_pages(data: dict, m_per_px: float = DETAIL_M_PER_PX) -> list[tuple[float, float, float, float]]:
    """Map pages along the sailed track, in passage order: Web Mercator boxes of STATIC_W x
    STATIC_SLICE_H px at m_per_px ground m per px. Each takes as much of the track as fits inside its
    margin, centred on that stretch; the next starts where it ends, so the pages overlap there."""
    pts = []
    tr = data["track"]
    for (la0, lo0), (la1, lo1) in zip(tr, tr[1:]):          # every ~0.5 nm, so a long leg can span pages
        n = max(1, math.ceil(distance_m(la0, lo0, la1, lo1) / (metres_from_nm(0.5))))
        pts += [(la0 + (la1 - la0) * i / n, lo0 + (lo1 - lo0) * i / n) for i in range(n)]
    pts.append(tuple(tr[-1]))
    xy = [merc(*p) for p in pts]
    pad = metres_from_nm(STATIC_PAD_NM)
    pages, i = [], 0
    while True:
        k = 1 / math.cos(math.radians(pts[i][0]))           # ground m -> Mercator m at this latitude
        pw, ph = STATIC_W * m_per_px * k, STATIC_SLICE_H * m_per_px * k
        uw, uh = pw - 2 * pad * k, ph - 2 * pad * k
        x0 = x1 = xy[i][0]
        y0 = y1 = xy[i][1]
        j = i
        while j + 1 < len(xy):
            nx0, nx1 = min(x0, xy[j + 1][0]), max(x1, xy[j + 1][0])
            ny0, ny1 = min(y0, xy[j + 1][1]), max(y1, xy[j + 1][1])
            if nx1 - nx0 > uw or ny1 - ny0 > uh:
                break
            x0, x1, y0, y1, j = nx0, nx1, ny0, ny1, j + 1
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        pages.append((cx - pw / 2, cy - ph / 2, cx + pw / 2, cy + ph / 2))
        if j >= len(xy) - 1:
            return pages
        i = j


def static_image(data: dict, tiles: list[dict]) -> list[tuple[str, int, int]] | None:
    """The map as JPEG pictures [(data URI, width, height)], one printed page each: chart, sailed
    track, waypoints with times, hourly marks, current and wind arrows (thinned to stay readable).
    A route whose start and end are less than ONE_PICTURE_NM apart and that fits at about
    DETAIL_M_PER_PX gets one picture STATIC_W wide (cut into STATIC_SLICE_H slices when tall).
    Any other gets an atlas: an overview page with the outline and number of every map page, then
    the map pages along the track in passage order, each with its own chart image, at the closest
    zoom that covers the track in ATLAS_PAGES pages (_atlas_scale; a long route at DETAIL_M_PER_PX,
    in more pages). None without Pillow."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    if not tiles:
        return None
    parts = []
    for t in tiles:
        im = Image.open(io.BytesIO(base64.b64decode(t["url"].split(",", 1)[1]))).convert("RGB")
        (s_, w_), (n_, e_) = t["bounds"]
        (x0, y0), (x1, y1) = merc(s_, w_), merc(n_, e_)
        parts.append((im, x0, y0, x1, y1))
    res = (parts[0][3] - parts[0][1]) / parts[0][0].width          # m per px
    X0, Y1 = min(p[1] for p in parts), max(p[4] for p in parts)
    W = round((max(p[3] for p in parts) - X0) / res)
    H = round((Y1 - min(p[2] for p in parts)) / res)
    chart = Image.new("RGB", (W, H), "#e8eef2")
    for im, x0, y0, x1, y1 in parts:
        chart.paste(im, (round((x0 - X0) / res), round((Y1 - y1) / res)))

    # crop to what is drawn plus a margin
    pts = data["track"] + [[w["lat"], w["lon"]] for w in data["winds"]] + [[a["lat"], a["lon"]] for a in data["anchors"]]
    m = STATIC_PAD_NM / 60
    lat0, lat1 = min(p[0] for p in pts) - m, max(p[0] for p in pts) + m
    mlon = m / math.cos(math.radians(lat1))
    lon0, lon1 = min(p[1] for p in pts) - mlon, max(p[1] for p in pts) + mlon
    (cx0, cy0), (cx1, cy1) = merc(lat0, lon0), merc(lat1, lon1)
    box = (max(0, round((cx0 - X0) / res)), max(0, round((Y1 - cy1) / res)),
           min(W, round((cx1 - X0) / res)), min(H, round((Y1 - cy0) / res)))
    cos = math.cos(math.radians((lat0 + lat1) / 2))
    ground_px = max((cx1 - cx0) / STATIC_W, (cy1 - cy0) / STATIC_MAX_H) * cos   # ground m per px, one picture
    (sa, so), (ea, eo) = data["track"][0], data["track"][-1]
    atlas = ground_px > DETAIL_M_PER_PX * ATLAS_FROM or distance_m(sa, so, ea, eo) >= metres_from_nm(ONE_PICTURE_NM)
    static_image.atlas = atlas

    img = chart.crop(box)
    fit_h = STATIC_SLICE_H if atlas else STATIC_MAX_H
    f = min(STATIC_W / img.width, fit_h / img.height)
    img = img.resize((round(img.width * f), round(img.height * f)), Image.LANCZOS)

    def xy(lat, lon):
        x, y = merc(lat, lon)
        return ((x - X0) / res - box[0]) * f, ((Y1 - y) / res - box[1]) * f

    if not atlas:
        _draw(img, xy, data)
        n = max(1, math.ceil(img.height / STATIC_SLICE_H - 0.15))     # a sliver under 15 % joins the last slice
        return [_jpeg(_stamp(img.crop((0, round(img.height * i / n), img.width, round(img.height * (i + 1) / n)))))
                for i in range(n)]

    # overview: the route's box widened to the page's shape, so it fills one printed page
    pages = _atlas_pages(data, _atlas_scale(data))
    ox0, oy0 = min([cx0] + [p[0] for p in pages]), min([cy0] + [p[1] for p in pages])
    ox1, oy1 = max([cx1] + [p[2] for p in pages]), max([cy1] + [p[3] for p in pages])
    pad = 0.02 * max(ox1 - ox0, oy1 - oy0)
    ox0, oy0, ox1, oy1 = ox0 - pad, oy0 - pad, ox1 + pad, oy1 + pad
    mx, my = (ox0 + ox1) / 2, (oy0 + oy1) / 2
    half_w = max(ox1 - ox0, (oy1 - oy0) * STATIC_W / STATIC_SLICE_H) / 2
    half_h = half_w * STATIC_SLICE_H / STATIC_W
    ov = (mx - half_w, my - half_h, mx + half_w, my + half_h)
    ov_img = _chart_stitched(ov, STATIC_W, STATIC_SLICE_H)
    if ov_img is not None:
        img = ov_img
        r_ov = (ov[2] - ov[0]) / STATIC_W
        def xy(lat, lon):
            x, y = merc(lat, lon)
            return (x - ov[0]) / r_ov, (ov[3] - y) / r_ov
    _draw(img, xy, data, full=False)            # the track and the numbered outline of each page
    d = ImageDraw.Draw(img)
    for i, (a, b, c, e) in enumerate(pages):
        (la_s, lo_w), (la_n, lo_e) = unmerc(a, b), unmerc(c, e)
        (px0, py1), (px1, py0) = xy(la_s, lo_w), xy(la_n, lo_e)
        d.rectangle((px0, py0, px1, py1), outline="#1d3557", width=3)
        tx, ty = max(px0, 0) + 6, max(py0, 0) + 4
        l, t, r, bb = d.textbbox((tx, ty), str(i + 1), font=_font(20))
        d.rectangle((l - 4, t - 3, r + 4, bb + 3), fill="#1d3557")
        d.text((tx, ty), str(i + 1), font=_font(20), fill="white")
    out = [_jpeg(_stamp(img))]

    def page(i_box):
        i, (a, b, c, e) = i_box
        chart_p = _chart_stitched((a, b, c, e), STATIC_W, STATIC_SLICE_H) or Image.new("RGB", (STATIC_W, STATIC_SLICE_H), "#e8eef2")
        r = (c - a) / STATIC_W
        def pxy(lat, lon):
            x, y = merc(lat, lon)
            return (x - a) / r, (e - y) / r
        _draw(chart_p, pxy, data, page_no=f"Map {i + 1} of {len(pages)}")
        return _jpeg(_stamp(chart_p))

    with ThreadPoolExecutor(max_workers=4) as ex:
        out += list(ex.map(page, enumerate(pages)))
    return out


# ================================================================ page

def _e(x) -> str:
    return html.escape(str(x), quote=True)


def _md(text: str) -> str:
    """Escape text and turn [label](https://...) links into <a> elements."""
    return re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>',
                  _e(text))


PRINT_PAGE = "@page{size:letter;margin:7mm 5.4mm}"   # a page printed by its reader, as the PDF (tools/pdf.py)
DEEPZOOM = "https://deepzoom.com"
DEEPZOOM_ROUTE_ID = "route-planner"     # one id: opening a newer plan replaces the route sent before


def deepzoom_route(route: dict, title: str, ident: str = DEEPZOOM_ROUTE_ID) -> dict:
    """The planned route as DeepZoom's routeCreate arguments (its Embed API): every waypoint in order,
    exact points (manual: no autorouting of DeepZoom's own), the departure, and each leg's speed made good
    as a speed change, so DeepZoom's passing times follow the plan's. Also the map view to fly to."""
    legs = route["legs"]
    wps = [legs[0]["from"]] + [l["to"] for l in legs]
    speeds = []
    for l in legs:
        h = (_t(l["end"]) - _t(l["start"])).total_seconds() / 3600
        speeds.append(round(l["dist_nm"] / h, 2) if h > 0 else 0.0)
    args = {"id": ident, "name": title, "manual": True,
            "coords": [[round(w["lon"], 5), round(w["lat"], 5)] for w in wps],
            "depart": _t(legs[0]["start"]).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "speed": speeds[0] or 5.0}
    changes = [{"point": i, "speed": s} for i, s in enumerate(speeds) if i and s and s != speeds[i - 1]]
    if changes:
        args["speedChanges"] = changes
    lats, lons = [w["lat"] for w in wps], [w["lon"] for w in wps]
    return {"routes": [args], "box": [min(lats), min(lons), max(lats), max(lons)]}


def deepzoom_trip(parts: list[dict]) -> dict:
    """Several deepzoom_route() results as one: every route sent, the view fitting them all."""
    bs = [p["box"] for p in parts]
    return {"routes": [a for p in parts for a in p["routes"]],
            "box": [min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs)]}


# "Route in DeepZoom": DeepZoom's Embed API in window mode (no registration, no sign-in): open
# DeepZoom, wait for its dz/ready, then send routeCreate for each route and fly the map to them.
# deepzoom.com/ (not /state?...) keeps the reader's working trip; a route's fixed id replaces an older one.
DEEPZOOM_JS = """{
  const Z = JSON.parse(document.getElementById('dzdata').textContent), O = '%s';
  const btn = document.getElementById('dzbtn'), msg = document.getElementById('dzmsg');
  let win = null, nextId = 1, timer = null;
  const pending = new Map();
  const call = (name, args) => new Promise(res => {
    const id = nextId++; pending.set(id, res);
    win.postMessage({jsonrpc: '2.0', id, method: 'tools/call', params: {name, arguments: args}}, O);
  });
  const view = () => {
    const [s, w, n, e] = Z.box, y = la => Math.log(Math.tan(Math.PI / 4 + la * Math.PI / 360));
    const dx = Math.max(e - w, 0.01) / 360, dy = Math.max(y(n) - y(s), 0.0002) / (2 * Math.PI);
    const zoom = Math.max(3, Math.min(14, Math.log2(Math.min(1000 / 512 / dx, 650 / 512 / dy))));
    return {center: [(w + e) / 2, (s + n) / 2], zoom: Math.round(zoom * 10) / 10};
  };
  addEventListener('message', async ev => {
    if (!win || ev.source !== win || !ev.data || ev.data.jsonrpc !== '2.0') return;
    const m = ev.data;
    if (m.method === 'dz/ready') {
      clearTimeout(timer);
      let r = null, bad = false;
      for (const a of Z.routes) {
        r = await call('routeCreate', a);
        bad = !r.result || r.result.isError;
        if (bad) break;
      }
      msg.textContent = bad ? 'DeepZoom did not take the route: ' + ((r.error && r.error.message) ||
        (r.result && r.result.content && r.result.content[0] && r.result.content[0].text) || 'no reason given')
        : '';
      if (!bad) call('mapFlyTo', view());
    } else if (m.id != null && pending.has(m.id)) { pending.get(m.id)(m); pending.delete(m.id); }
  });
  btn.addEventListener('click', ev => {
    ev.preventDefault();
    win = window.open(O + '/', 'deepzoom');
    if (!win) { msg.textContent = 'The browser did not open DeepZoom (pop-ups blocked?).'; return; }
    msg.textContent = '';
    clearTimeout(timer);
    timer = setTimeout(() => { msg.textContent = 'DeepZoom opened but did not answer: this page may not be allowed to send it the route.'; }, 30000);
  });
}
"""


def deepzoom_block(dz: dict) -> str:
    """The data and the script behind the page's link id='dzbtn' (status in id='dzmsg')."""
    return ('<script type="application/json" id="dzdata">' + json.dumps(dz).replace("</", "<\\/") + "</script>\n"
            "<script>\n" + DEEPZOOM_JS % DEEPZOOM + "</script>")


def windy_points(route: dict) -> list[tuple[float, float, str]]:
    """Points along the route for Windy links, at the time the boat passes them (the user, 2026-12-23):
    one in the middle under 30 nm; 2 (three equal parts) to 50 nm; 3 (four parts) to 70 nm; 5 (six parts)
    beyond. Distance along the course lines; position and time of the step at each split."""
    track = _track(route)
    if not track:
        return []
    total = sum(st["dist_nm"] for st in track)
    n = 1 if total < 30 else 2 if total < 50 else 3 if total <= 70 else 5
    out = []
    for k in range(1, n + 1):
        at = total * k / (n + 1)
        st = min(track, key=lambda x: abs(x["cum"] - at))
        out.append((st["lat"], st["lon"], st.get("t")))
    return out


def windy_link(lat: float, lon: float, arrive: str | None) -> str:
    """Windy's forecast for a point, no sign-in: the map at the boat's arrival (the hour, UTC) with the
    point's forecast panel open, which runs on from there and covers the 12 hours of the stay. Windy's
    links carry no end time. Format (Windy's community guide): /lat/lon?overlay,YYYY-MM-DD-HH,lat,lon,zoom."""
    when = ""
    try:
        when = datetime.fromisoformat(arrive).astimezone(timezone.utc).strftime("%Y-%m-%d-%H,") if arrive else ""
    except (TypeError, ValueError):
        pass
    return f"https://www.windy.com/{lat:.3f}/{lon:.3f}?wind,{when}{lat:.3f},{lon:.3f},11"


def build_map(route: dict, title: str | None = None, legs_opt: bool | None = None,
              assum_opt: bool | None = None) -> str:
    """The page: the interactive map for the artifact page, and with its print style the PDF."""
    legs = route["legs"]
    wps = [legs[0]["from"]] + [l["to"] for l in legs]
    name = lambda w, i: w.get("name") or f"WP{i + 1}"
    title = title or f"{name(wps[0], 0)} to {name(wps[-1], len(wps) - 1)}"
    if route.get("day"):                        # a day of a trip of several days (route.py --day)
        title += f" (Day {route['day']})"
    depart, arrive = _t(legs[0]["start"]), _t(legs[-1]["end"])
    set_trip(depart, arrive)
    mins = round((arrive - depart).total_seconds() / 60)
    straight = sum(l["dist_nm"] for l in legs)
    sailed = sum(l["summary"]["sailed_nm"] for l in legs)
    data = map_data(route)
    bt = route.get("boat") or {}
    boat_name = bt.get("name", "")
    boat_line = bt.get("header") or " · ".join(x for x in (
        boat_name, f"draft {bt['draft_ft']:g} ft" if "draft_ft" in bt else "",
        f"air draft {bt['air_draft_ft']:g} ft" if "air_draft_ft" in bt else "") if x)
    dark = lambda n: f' <small>({_e(n)})</small>' if n else ""
    eta_src = dark(route.get("dark"))   # an arrival in the dark: sunrise or sunset shown here, not as a warning
    tiles = chart_tiles(*data["box"])
    still = static_image(data, tiles)
    alt = "Static chart of the route with its track, waypoints and passing times, current and wind arrows"
    atlas = bool(still) and getattr(static_image, "atlas", False)
    alts = ([("Overview of the route with the numbered outline of each map page" if i == 0 else
              f"{alt}, map {i} of {len(still) - 1}") for i in range(len(still))] if atlas else
            [alt + (", part %d of %d" % (i + 1, len(still)) if len(still) > 1 else "") for i in range(len(still or []))])
    still_html = (PRINT_MAPS_START + '<figure class="static">'
                  + "".join(f'<img src="{u}" width="{w}" height="{h}" alt="{a}">'
                            for (u, w, h), a in zip(still, alts))
                  + '</figure>' + PRINT_MAPS_END) if still else ""
    js, css = leaflet_assets()
    # the legend: each symbol drawn as on the map (inline SVG, also in the PDF), its meaning beside it
    def sym(body, w=30):
        return (f'<svg class="sym" width="{w}" height="14" viewBox="0 0 {w} 14" aria-hidden="true">'
                f'<g fill="none" stroke-linecap="round" stroke-linejoin="round">{body}</g></svg>')
    haloed = lambda shape, col, wd: (shape.format(c="#fff", w=wd + 3) + shape.format(c=col, w=wd))
    zz_svg = sym(haloed('<polyline points="2,7 6,3 12,11 18,3 24,11 28,7" stroke="{c}" stroke-width="{w}"/>', TRACK, 2.6))
    arrow_svg = lambda col: sym(haloed('<path d="M3 7H26M20 3L26 7L20 11" stroke="{c}" stroke-width="{w}"/>', col, 2.2))
    tick_svg = sym('<circle cx="7" cy="7" r="4" fill="#fff" stroke="#b52a0b" stroke-width="2"/>', 14)
    power = bt.get("type") == "powerboat"
    legend = (("" if power else f"<span>{zz_svg} tacking or gybing</span> ") + f"<span>Arrows (kn, at passing time):</span> "
              f"<span>{arrow_svg(CUR)} tidal current</span> <span>{arrow_svg('#111111')} wind</span> "
              f"<span>{tick_svg} full hours ({_e(depart.astimezone(LOCAL_TZ).strftime('%Z'))})</span>")
    if data["seas"]:
        sea_svg = sym('<polyline points="2,7 28,7" stroke="%s" stroke-width="11"/><polyline points="2,7 28,7" stroke="#fff" '
                      'stroke-width="6"/><polyline points="2,7 28,7" stroke="%s" stroke-width="2.6"/>' % (SEA, TRACK))
        legend += f" <span>{sea_svg} wind against current: steep, short seas</span>"
    models = sorted({m for l in legs for m in l["summary"]["wind_model"].split("/") if m},
                    key=lambda m: ["HRRR", "RRFS", "GFS"].index(m) if m in ("HRRR", "RRFS", "GFS") else 9)

    def wp_link(i):
        w = wps[i]
        return (f"<a href='{_e(position_link(w['lat'], w['lon'], name(w, i)))}' target='_blank' rel='noopener' "
                f"title='{w['lat']:.4f}, {w['lon']:.4f} (DeepZoom)'>{_e(name(w, i))}</a>")

    rows = "".join(
        f"<tr><td>{wp_link(k)} → {wp_link(k + 1)}</td><td>{_e(l['summary']['time'])}</td>"
        f"<td>{l['summary']['straight_nm']:.1f}</td><td>{_e(l['summary'].get('heading', ''))}</td>"
        f"<td>{_e(l['summary']['wind'])}</td><td>{_e(l['summary']['twa'])}</td>"
        f"<td>{l['summary']['boat_kn']:.1f}</td>" + ("" if power else f"<td>{l['summary']['vmg']:.1f}</td>") +
        f"<td>{(round(l['summary']['cur_along'], 1) or 0.0):+.1f}</td>"
        f"<td>{l['summary']['sog']:.1f}</td></tr>" for k, l in enumerate(legs))   # wind model, current source: footer
    # the Leg Details table only when asked (route.py --legs, map.py --legs): too much detail for the usual plan
    show = route.get("show_legs", False) if legs_opt is None else legs_opt
    legs_html = ("<section class=\"band legs\">\n<h2>Leg Details</h2>\n<div class=\"scroll\"><table class=\"stack\"><thead><tr>"
                 f"<th>Leg</th><th>Time</th><th>{'Distance' if power else 'Straight'} nm</th><th>Heading</th><th>Wind</th>"
                 f"<th>{'Wind angle' if power else 'TWA'}</th><th>Boat kn</th>"
                 + ("" if power else "<th>VMG</th>") + "<th>Current along</th><th>SOG</th></tr></thead>\n"
                 f"<tbody>{rows}</tbody></table></div>\n</section>") if show else ""
    # the Assumptions section, at the very end, only when asked (route.py --assumptions, map.py --assumptions):
    # kept in the track by route.py (none in a track saved before)
    show_a = route.get("show_assumptions", False) if assum_opt is None else assum_opt
    assum = (route.get("assumptions") or []) if show_a else []
    assum_html = ("<section class=\"band assum\">\n<h2>Assumptions</h2><ul>"
                  + "".join(f"<li>{_e(x)}</li>" for x in assum) + "</ul>\n</section>") if assum else ""
    # the ways through a shallow pass first (route.pass_options), then the legs' notes
    notes = "".join(f"<li>{_md(n)}</li>" for n in route.get("lead_notes", []))
    notes += "".join(f"<li>{_e(l['summary']['leg'])}: {_md(n)}</li>" for l in legs for n in l["notes"])
    ntm = route.get("notices") or {}             # Notices to Mariners on the track: only when there is one
    ntm_items = (ntm.get("lines") or []) + (ntm.get("failed") or [])
    ntm_html = ("<section class='notes'><h2>Notices to Mariners</h2><ul>"
                + "".join(f"<li>{_md(x)}</li>" for x in ntm_items) + "</ul></section>") if ntm_items else ""
    notes += "".join(f"<li>{_md(n)}</li>" for n in route.get("extra_notes", []))
    warns = route.get("warnings", [])
    warn_html = ("<section class='warn' role='alert'><h2>Warnings</h2><ul>"
                 + "".join(f"<li>{_md(w)}</li>" for w in warns) + "</ul></section>") if warns else ""
    marine = route.get("marine_weather") or []
    # Windy at the destination from the arrival hour, and along the route at the passing time, Windy 1, 2, ...:
    # on the page and in the PDF, where a link can be clicked too (the user, 2026-12-24)
    # two rows, the same gap between every item (the user, 2026-12-24): the NOAA zone forecasts, then
    # Windy 1, Windy 2 … and Destination Forecast, no separator characters
    wx = [f"<li><a href='{_e(windy_link(la, lo, t))}' target='_blank' rel='noopener'>Windy {k}</a></li>"
          for k, (la, lo, t) in enumerate(windy_points(route), 1)]
    wx.append(f"<li><a href='{_e(windy_link(wps[-1]['lat'], wps[-1]['lon'], legs[-1]['end']))}' "
              "target='_blank' rel='noopener'>Destination Forecast</a></li>")
    zones = "".join(f"<li><a href='{_e(m['url'])}' target='_blank' rel='noopener'>{_e(m['zone'])}"
                    f"{' ' + _e(m['name']) if m.get('name') else ''}</a></li>" for m in marine)
    marine_html = ("<section class='marine'><h2>Marine Weather</h2>"
                   + (f"<ul>{zones}</ul>" if zones else "") + f"<ul>{''.join(wx)}</ul></section>")
    br = route.get("bridges")
    if br:                                     # only the crossings worth a look, also on a rebuild of an older track
        from .route import higher_water_note, shown_bridges
        br = shown_bridges(br)
    br_html = ""
    if br:                                     # no section when the route crosses no bridge or cable
        ft = lambda v, sign=False: (f"{v:+.1f} ft" if sign else f"{v:.1f} ft") if v is not None else "–"
        def gap(r):
            if r.get("remark") and (r.get("gap_ft") is None or r["gap_ft"] <= 0):
                return "<b>opens</b>"                # a span that opens: its closed clearance is no gap
            if r.get("gap_ft") is None:
                return f"<b class='r-bad'>{_e(r['status'].lower())}</b>"
            return f"<b class='{'r-good' if r['gap_ft'] > 0 else 'r-bad'}'>{r['gap_ft']:+.1f} ft</b>"
        ca = any(r.get("ref") == "HHWLT" for r in br)
        refc = lambda r: (_e(r["ref"]) if r.get("ref") in ("lake level", "floating")
                          else ft(r.get("ref_ft")) + (" HHWLT" if ca and r.get("ref") == "HHWLT" else ""))
        marg = lambda r: f"−{r['margin_ft']:.0f} ft" if r.get("margin_ft") else "–"
        brow = "".join(
            f"<tr><td><a href='{_e(position_link(r['lat'], r['lon'], r['label']))}' target='_blank' rel='noopener'>{_e(r['label'])}</a></td>"
            f"<td>{_e(clock(_t(r['time'])))}</td><td>{ft(r['charted_ft'])}{(' (' + _e(r['charted_src']) + ')') if r.get('charted_src') else ''}</td><td>{refc(r)}</td>"
            f"<td>{ft(r.get('tide_ft'), True)}</td><td>{marg(r)}</td><td>{ft(r.get('clearance_ft'))}</td><td>{r['air_ft']:.0f} ft</td><td>{gap(r)}</td></tr>"
            for r in br)
        margin = max((r.get("margin_ft") or 0 for r in br), default=6) or 6
        refs = {r.get("ref") for r in br}
        br_html = ("<h2 style='margin-top:20px'>Bridge Height</h2><p class='small'>Clearance at passage time = charted "
                   "clearance (the lower of the chart's and the pilot's) + MHW − predicted tide − margin (MHW assumed as the "
                   "chart's reference where the pilot states none, which errs on the "
                   f"safe side; the margin of {margin:.0f} ft: 3 ft for the largest recorded difference between the observed water "
                   "level and the prediction in the Salish Sea, 3 ft for swell and chart error). Gap = clearance − air draft. Tide and MHW from the nearest "
                   "NOAA station by water"
                   + ("; in Canadian waters HHWLT, the Canadian charts' reference, and the tide from the nearest CHS "
                      "station by water" if ca else "") + "."
                   + (" Above the Ballard Locks clearances are above the lakes' mean level (21 ft above MLLW): no tide, the margin kept."
                      if "lake level" in refs else "")
                   + (" A floating bridge has the same clearance at every tide: only the 3 ft for swell and chart error is taken off." if "floating" in refs else "") + "</p>"
                   + (f"<div class='scroll'><table class='stack'><thead><tr><th>Bridge or cable</th><th>Passing</th>"
                      f"<th>Charted</th><th>{'MHW/HHWLT' if ca else 'MHW'}</th><th>Tide</th><th>Margin</th><th>Clearance</th><th>Air draft</th><th>Gap</th></tr></thead>"
                      f"<tbody>{brow}</tbody></table></div>" if brow else "<p>No bridges or overhead cables on the route.</p>")
                   + (f"<p class='small'>{_e(x)}</p>" if (x := higher_water_note(br)) else "")
                   + "".join(f"<p class='small'>{_md(r['remark'])}</p>" for r in br if r.get("remark")))
    win_html = ""
    win = route.get("window")
    if win and win.get("none_pass"):
        win_html = f"<h2 style='margin-top:20px'>Best departure window</h2><p>{_e(win['none_pass'])}</p>"
    if win and win.get("rows"):
        names = list(dict.fromkeys(n for r in win["rows"] for n in (r.get("passes") or {})))
        dark = win.get("dark")
        straight = sum(l["dist_nm"] for l in legs)
        def wsog(r):                           # average speed over ground; worked out here for an older track
            kn = r.get("sog") or (straight / (r["minutes"] / 60) if r.get("minutes") else None)
            return "–" if kn is None else f"{kn:.1f} kn"
        def wrow(r):
            tag = ", ".join(x for x, on in (("planned", r["planned"]), ("recommended", r.get("recommended")),
                                             ("fastest", r["fastest"])) if on)
            cls = " class='win-best'" if r.get("recommended") else ""   # the recommended row in bold
            g = f"{r['gust']:.0f} kn" if r.get("gust") is not None else "–"
            return (f"<tr{cls}><td>{_e(clock(_t(r['depart']), zone=True))}{f' <small>({tag})</small>' if tag else ''}</td>"
                    f"<td>{_e(clock(_t(r['arrive']), zone=True))}</td><td>{_e(_dur_min(r['minutes']))}</td><td>{_e(wsog(r))}</td>"
                    + (f"<td>{_e(_dur_min(r.get('after_sunset') or 0))}</td>" if dark else "")
                    + f"<td>{_e(r['wind'])}</td><td>{g}</td>"
                    + "".join(f"<td>{_e((r.get('passes') or {}).get(n, '–'))}</td>" for n in names) + "</tr>")
        wbody = ("<div class='scroll'><table class='stack'><thead><tr><th>Depart</th><th>ETA</th><th>Underway</th><th>Avg SOG</th>"
                 + ("<th>After sunset</th>" if dark else "") + "<th>Wind</th><th>Gusts</th>"
                 + "".join(f"<th>{_e(n)}</th>" for n in names) + "</tr></thead><tbody>"
                 + "".join(wrow(r) for r in win["rows"]) + "</tbody></table></div>")
        # no explanation under the heading (the user, 2026-12-20); only the fact that none beats sunset
        win_html = ("<h2 style='margin-top:20px'>Best departure window</h2>"
                    + ("<p class='small'>The passage is longer than the daylight: none arrives before sunset.</p>"
                       if dark else "") + wbody
                    # what led to the recommended departure (the user's rule, 2026-12-20)
                    + ("<ul class='why'>" + "".join(f"<li>{_e(x)}</li>" for x in win.get("summary") or []) + "</ul>"
                       if win.get("summary") else ""))
    gt_html = ""
    if gts := route.get("gates"):              # only when the route passes through a tidal gate
        from .gates import hm as g_hm, current_text, max_text
        def g_cur(g):
            c = g.get("current")
            cls = "" if c is None or c["kn"] < 0.3 else ("r-good" if c["fair"] else "r-bad")
            return f"<span class='{cls}'>{_e(current_text(g))}</span>" if cls else _e(current_text(g))
        grow = "".join(
            f"<tr><td><a href='{_e(position_link(g['lat'], g['lon'], g['name']))}' target='_blank' rel='noopener'>{_e(g['name'])}</a></td>"
            f"<td>{_e(g_hm(g['slack_before']))}</td><td>{_e(g_hm(g['t']))}</td><td>{g_cur(g)}</td>"
            f"<td>{_e(max_text(g))}</td><td>{_e(g_hm(g['slack_after']))}</td></tr>"
            for g in gts)
        gt_html = ("<h2 style='margin-top:20px'>Tidal Gates</h2>"
                   "<div class='scroll'><table class='stack'><thead><tr><th>Gate</th><th>Slack</th><th>Passing at</th>"
                   "<th>Current then</th><th>Max</th><th>Next Slack</th></tr></thead>"
                   f"<tbody>{grow}</tbody></table></div>")
    anc = route.get("anchorages")

    def windy(x):                              # on the page and in the PDF (the user, 2026-12-24)
        u = windy_link(x["lat"], x["lon"], x.get("arrive"))
        return f"<a href='{_e(u)}' target='_blank' rel='noopener'>Windy</a>" if u else ""
    from .route import MINUS_TIDE_FT          # red only when more than 1.0 ft below the chart datum
    anc_html = ""
    if anc is not None:
        arow = "".join(
            f"<tr><td><span class='an' style='background:{RATING_COLOR.get(x['rating'], '#5b6670')}'>{x['n']}</span></td>"
            f"<td><a href='{_e(c['link'])}' target='_blank' rel='noopener'>{_e(c['name'])}</a></td>"
            f"<td><b class='r-{_e(x['rating'].replace(' ', '-'))}'>{_e(x['rating'])}</b></td><td>{_e(c['wind'])}</td>"
            f"<td>{_e(c['why'])}</td><td{" class='minus'" if (x.get('minus_tide') or {}).get('ft', 0) < MINUS_TIDE_FT else ''}>{_e(c.get('minus', '–'))}</td>"
            f"<td class='wx'>{windy(x)}</td><td>{_md(c['notes'])}</td></tr>"
            for x in anc["offered"] for c in [x["cells"]])
        skipped = "; ".join(f"{x['name']} ({x['rating']}: {x['reason']})" for x in anc["not_offered"])
        anc_html = (f"<h2 style='margin-top:24px'>Anchorages along route</h2>"
                    + (f"<div class='scroll'><table class='stack'><thead><tr><th>#</th><th>Anchorage</th>"
                       f"<th>Rating</th><th>Wind over the stay</th><th>Why</th><th>Minus tide</th><th class='wx'>Weather</th><th>Notes</th>"
                       f"</tr></thead><tbody>{arow}</tbody></table></div>" if arow else "<p>None suitable.</p>")
                    + (f"<p class='small'>Not offered: {_e(skipped)}</p>" if skipped else ""))
    mr = route.get("marinas")
    mr_html = ""
    if mr is not None:
        def site(c):
            return (f"<a href='{_e(c['website'])}' target='_blank' rel='noopener'>{_e(c['site_label'])}</a>"
                    if c["website"] else "")
        mrow = "".join(
            f"<tr><td><a href='{_e(c['link'])}' target='_blank' rel='noopener'>{_e(c['name'])}</a></td><td>{_e(c['where'])}</td>"
            f"<td class='nw'>{_e(c['vhf'])}</td><td class='nw'>{_e(c['phone'])}</td><td>{_e(c['fuel'])}</td><td>{_e(c['pumpout'])}</td>"
            f"<td>{site(c)}</td></tr>"
            for x in mr["rows"] for c in [x["cells"]])
        shallow = "; ".join(f"{x['name']} ({x['why']})" for x in mr.get("skipped", []))
        mr_html = ("<h2 style='margin-top:24px'>Marinas</h2>"
                   + (f"<div class='scroll'><table class='stack'><thead><tr><th>Marina</th><th>Where</th>"
                      f"<th>VHF</th><th>Phone</th><th>Fuel</th><th>Pump-out</th><th>Web site</th></tr></thead>"
                      f"<tbody>{mrow}</tbody></table></div>" if mrow else "<p>None.</p>")
                   + (f"<p class='small'>Too shallow for the boat: {_e(shallow)}</p>" if shallow else ""))
    payload = json.dumps({**data, "tiles": tiles}).replace("</", "<\\/")
    dz = deepzoom_route(route, title)
    search = (f"A {'powerboat' if power else 'sailing'} route map on a NOAA nautical chart, with the planned track, waypoints and passing times. "
              "Arrows show tidal current along the route and true wind nearby at the time the boat passes. "
              "Below the chart is a leg-by-leg table of distance, wind, boat speed, current and speed over ground.")

    return f"""<!DOCTYPE html>
<html lang="en" class="nojs"><head><meta charset="utf-8">
<script>document.documentElement.classList.remove('nojs')</script>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_e(title + (" · " + boat_name if boat_name else ""))}</title>
<meta name="claude:search" content="{_e(search)}">
<style>{font_css()}</style>
<style>{css}</style>
<style>
:root{{color-scheme:light dark;--bg:light-dark(#fff,#0e1113);--ink:light-dark(#101418,#e9eef0);--soft:light-dark(#5b6670,#9aa7af);
--rule:light-dark(#d9dee2,#2a3136);--route:{TRACK};--accent:{ACCENT};--cur:{CUR};--wind:#111}}
:root[data-theme=light]{{color-scheme:light}}:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Archivo,system-ui,sans-serif;overflow-x:clip}}
.band{{padding:clamp(16px,3vw,28px) max(4vw,16px)}}
h1{{font-size:clamp(30px,5vw,48px);line-height:1.05;margin:0 0 6px;font-stretch:112%;font-weight:800}}
.boat{{margin:0 0 10px;font-size:18px;font-weight:600;color:var(--soft)}}
.eta{{font-size:clamp(20px,3vw,28px);font-weight:700;margin:0}}.eta b{{color:var(--accent)}}
.eta small{{font-size:.6em;font-weight:600;color:var(--soft)}}.eta .gap{{display:inline-block;width:1.6em}}
.figs{{display:flex;flex-wrap:wrap;gap:8px 28px;margin:14px 0 0;padding:0;list-style:none;color:var(--soft)}}
.figs b{{display:block;color:var(--ink);font-size:22px;font-weight:700}}
.src{{color:var(--soft);margin:8px 0 0}}.dz{{margin:10px 0 0}}.dz a{{color:light-dark(#0b57a8,#7cb4f0);font-weight:600}}.nojs .dz{{display:none}}.prompt{{margin:-4px 0 10px;font-style:italic;color:var(--soft)}}
.warn{{margin:18px 0 0;padding:14px 18px;border:2px solid #c21a00;border-radius:6px;background:light-dark(#fff1ec,#2a1410)}}
.warn h2{{color:light-dark(#a31600,#ff8a6e);margin:0 0 6px;font-size:20px}}.warn li::marker{{content:"⚠  "}}
.marine{{margin:18px 0 0}}.marine ul{{display:flex;flex-wrap:wrap;gap:2px 18px;list-style:none;padding:0;margin:0 0 2px}}
.notes{{margin:18px 0 0}}.notes ul{{margin:6px 0 0;padding-left:20px}}
.marine h2{{margin:0 0 2px;font-size:20px}}.marine .small{{margin:0 0 6px}}.marine a{{color:light-dark(#0b57a8,#7cb4f0)}}
#map{{height:max(440px,72vh);width:95%;margin:12px auto;background:#e8eef2;border:1px solid var(--rule)}}
.legend{{margin:6px 0 0;padding:0 max(4vw,16px)}}#map{{position:relative}}.wheelhint{{position:absolute;inset:0;z-index:1000;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,.35);color:#fff;font-size:20px;font-weight:600;opacity:0;pointer-events:none;transition:opacity .25s}}.wheelhint.on{{opacity:1}}.legend>span{{white-space:nowrap;margin-right:10px}}
.legend .sym{{vertical-align:-2px;margin-right:2px}}
.vec{{position:relative;pointer-events:auto}}
.vec svg{{position:absolute;left:calc(var(--l)*-1);top:calc(var(--l)*-1);transform:rotate(var(--r));overflow:visible}}
.vec span{{position:absolute;left:7px;top:3px;font:700 12px/1 Archivo,system-ui,sans-serif;white-space:nowrap;
  background:rgba(255,255,255,.88);padding:2px 3px;border-radius:3px}}
.vec.cur span{{color:var(--cur)}}.vec.wind span{{color:#111;left:9px;top:-8px}}
.tip{{width:260px;white-space:normal}}
.leaflet-tooltip.tick{{background:#fff;border:0;box-shadow:none;padding:0 3px;font:700 12px Archivo,system-ui,sans-serif;color:#b52a0b}}
.wpl{{position:absolute;left:0;top:0;white-space:nowrap;background:#fff;color:#101418;border:2px solid var(--route);border-radius:3px;padding:1px 5px;font:400 12px Archivo,system-ui,sans-serif}}
.lead{{position:absolute;left:0;top:0;overflow:visible}}.lead line{{stroke:var(--route);stroke-width:1.5}}
.pbox{{position:absolute;left:0;top:0;white-space:nowrap;background:#fff;color:#101418;border:2px solid {PASS_BOX};border-radius:3px;padding:2px 6px;font:400 12px/1.35 Archivo,system-ui,sans-serif}}.pbox b{{font-weight:700}}
.lead.p line{{stroke:{PASS_BOX}}}
.wpl.sea{{border-color:{SEA}}}.wpl.sea svg{{vertical-align:-1px;margin-right:4px}}.lead.s line{{stroke:{SEA}}}

.static{{margin:0;padding:12px 0}}.static figcaption{{padding:0 max(4vw,16px)}}.static img{{display:block;width:95%;height:auto;margin:0 auto}}
.static figcaption{{color:var(--soft);font-size:13px;margin-top:6px}}
html:not(.nojs) .static{{display:none}}.nojs #map{{display:none}}
.scroll{{overflow-x:auto}}
table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{text-align:left;padding:8px 10px;border-bottom:1px solid var(--rule);vertical-align:top}}
th{{color:var(--soft);font-weight:600}}td:nth-child(n+3):not(:nth-child(4)):not(:nth-child(5)){{font-variant-numeric:tabular-nums}}
h2{{font-size:22px;margin:0 0 10px}}ul{{padding-left:20px;margin:0}}li{{margin:4px 0}}
.small{{color:var(--soft);font-size:13px}}
.nw{{white-space:nowrap}}.minus{{color:light-dark(#b3261e,#ff8a80);font-weight:600}}.vhf{{position:absolute;white-space:nowrap;background:#fff;color:#101418;border:1.5px solid #101418;border-radius:2px;padding:0 4px;font:700 12px Archivo,system-ui,sans-serif}}
.an{{display:inline-grid;place-items:center;width:24px;height:24px;border-radius:50%;color:#fff;font-weight:700;font-size:13px;border:2px solid #fff;box-shadow:0 0 0 1px #0004}}
.win-best td{{font-weight:600}}ul.why{{margin:6px 0 0;padding-left:20px;font-size:13px}}ul.why li{{margin:2px 0}}.r-good{{color:light-dark(#1b7f3b,#5fd08a)}}.r-bad{{color:light-dark(#b3261e,#ff8a80)}}.r-not-advised{{color:light-dark(#b3261e,#ff8a80)}}.r-great{{color:light-dark(#0b5d2a,#7fe0a2)}}.r-acceptable{{color:light-dark(#a35f00,#f0a640)}}
a{{color:inherit}}
@media(max-width:600px){{table{{font-size:13px}}.stack thead{{display:none}}.stack tr{{display:grid;padding-block:10px}}.stack td{{display:flow-root;border:0;padding:3px 0;padding-inline-start:8em;text-align:start}}.stack td::before{{content:attr(data-l);float:inline-start;width:7.5em;margin-inline-start:-8em;white-space:normal;color:var(--soft)}}.stack td:empty{{display:none}}}}
/* print: last, so it overrides the rules above; tools/pdf.py lays out the PDF after it */
@media print{{:root{{color-scheme:light}}#map{{display:none!important}}.static{{display:block!important}}
  {PRINT_PAGE}body{{font-size:11px}}.band{{padding:6px 0}}h1{{font-size:26px}}.boat{{font-size:13px;margin-bottom:6px}}.eta{{font-size:17px}}
  .figs{{margin-top:6px}}.figs b{{font-size:15px}}.warn{{padding:8px 12px;margin-top:10px}}.warn h2{{font-size:15px}}
  .marine{{margin-top:8px;break-inside:avoid}}.marine h2{{font-size:15px}}
  .marine li{{margin:1px 0}}
  .static{{padding:0}}.printnote{{break-before:auto!important;font-style:italic;margin:8px 0}}.static figcaption{{padding:0}}.static img{{width:100%;max-width:none;height:auto;margin:0;break-inside:avoid}}.static img+img{{break-before:page}}
  h2{{font-size:15px;break-after:avoid}}table{{font-size:9.5px}}th,td{{padding:3px 5px}}tr{{break-inside:avoid}}
  .scroll{{overflow:visible}}a{{color:#0b57a8;text-decoration:underline}}
  .src{{margin-top:4px}}.dz{{display:none}}
  /* page 1: ETA, warnings, NWS links, notes; then the map on its own page; then anchorages, bridge heights, leg details */
  body{{display:flex;flex-direction:column}}header{{order:0}}.static{{order:2;break-before:page}}.legend{{order:2;padding:0}}.rest{{order:3}}.legs{{order:4}}.assum{{order:5}}.sources{{order:6}}}}
</style>
<script>new MutationObserver(()=>{{for(const c of document.querySelectorAll('.stack td:not([data-l])')){{let i=0,p=c;while(p=p.previousElementSibling)i+=p.colSpan;c.dataset.l=c.closest('table').rows[0].cells[i]?.textContent||''}}}}).observe(document,{{childList:true,subtree:true}})</script>
</head><body>
<header class="band">
<h1>{_e(title)}</h1>
{f'<p class="boat">{_e(boat_line)}</p>' if boat_line else ""}
{f'<p class="prompt">Prompt: “{_e(route["prompt"])}”</p>' if route.get("prompt") else ""}
<p class="eta">Depart: <b>{_e(depart.astimezone(LOCAL_TZ).strftime('%a %d %b, %H:%M %Z'))}</b><span class="gap"></span>ETA: <b>{_e(arrive.astimezone(LOCAL_TZ).strftime('%a %d %b, %H:%M %Z'))}</b>{eta_src}</p>
<ul class="figs">
<li>Time underway<b>{mins // 60} h {mins % 60:02d} min</b></li>
<li>Distance<b>{straight:.1f} nm</b></li>
{"" if power else f"<li>Sailed<b>{sailed:.1f} nm</b></li>"}
</ul>
<p class="src">Created at {_e(local_str(now_utc()))}. Forecast retrieved {_e(local_str(_t(route['retrieved']) if route.get('retrieved') else now_utc()))}. Wind: {_e(', '.join(models))}.</p>
<p class="dz"><a href="{DEEPZOOM}/" id="dzbtn">Route in DeepZoom</a> <span id="dzmsg" class="small" role="status"></span></p>
{warn_html}
{marine_html}
{"<section class='notes'><h2>Notes</h2><ul>" + notes + "</ul></section>" if notes else ""}
{ntm_html}
{nonna_html(route)}
{chs_tides_html(route)}
</header>
<div id="map" role="img" aria-label="Route on a nautical chart with current and wind arrows"></div>
{still_html}
<p class="small legend">{legend}</p>
<section class="band rest">
{win_html}
{gt_html}
{anc_html}
{mr_html}
{br_html}
</section>
{legs_html}
{assum_html}
{sources_html(route)}
<script>{js}</script>
<script type="application/json" id="data">{payload}</script>
{deepzoom_block(dz)}
<script>
{{
const D = JSON.parse(document.getElementById('data').textContent);
const esc = s => String(s).replace(/[&<>"']/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c]);
const b = D.box;
const fit = D.route.length > 1 ? L.latLngBounds(D.track.length ? D.track : D.route).pad(0.06) : L.latLngBounds([[b[0], b[1]], [b[2], b[3]]]);
// The map is as wide as the page and as high as the route needs at that width (a north-south route
// runs over more than one screen), at least 440 px and at most four widths.
const mapEl = document.getElementById('map');
function sizeMap() {{
  const p = L.Projection.SphericalMercator, sw = p.project(fit.getSouthWest()), ne = p.project(fit.getNorthEast());
  const w = mapEl.clientWidth, h = Math.round(w * Math.abs(ne.y - sw.y) / Math.abs(ne.x - sw.x));
  mapEl.style.height = Math.max(440, Math.min(4 * w, h)) + 'px';
  return mapEl.clientHeight > innerHeight;
}}
const tall = sizeMap();
// the wheel scrolls the page, also over the map (the user, 2026-12-24): Ctrl + wheel zooms it (a touchpad pinch
// comes as Ctrl + wheel too), a wheel without Ctrl shows a hint; and a double-click, Shift + double-click,
// pinch or the + and - keys zoom. A map taller than the screen keeps one-finger drag off on phones, so the
// page scrolls there. No +/- buttons.
const map = L.map('map', {{zoomSnap: 0.25, zoomControl: false, scrollWheelZoom: false, dragging: !(tall && L.Browser.mobile)}});
{{
  const hint = L.DomUtil.create('div', 'wheelhint', mapEl);
  hint.textContent = (/Mac|iPhone|iPad/.test(navigator.platform) ? 'Hold \u2318 and scroll to zoom' : 'Hold Ctrl and scroll to zoom');
  let hideT = 0;
  mapEl.addEventListener('wheel', e => {{
    if (e.ctrlKey || e.metaKey) {{
      e.preventDefault();
      const step = Math.max(-1, Math.min(1, -e.deltaY / (e.deltaMode ? 3 : 100)));
      map.setZoomAround(map.mouseEventToContainerPoint(e), map.getZoom() + step * 0.5);
      hint.classList.remove('on');
    }} else {{
      hint.classList.add('on'); clearTimeout(hideT); hideT = setTimeout(() => hint.classList.remove('on'), 1200);
    }}
  }}, {{passive: false}});
}}
map.fitBounds(fit);
let moved = false;
map.on('dragstart dblclick keydown', () => {{ moved = true; }});
addEventListener('resize', () => {{ sizeMap(); map.invalidateSize(); if (!moved) map.fitBounds(fit); }});
map.setMaxBounds(L.latLngBounds([[b[0], b[1]], [b[2], b[3]]]).pad(0.2));
for (const t of D.tiles) L.imageOverlay(t.url, t.bounds, {{interactive: false}}).addTo(map);
map.attributionControl.setPrefix('').addAttribution('{_e(chart_label())}');

const halo = (pts, o) => [L.polyline(pts, {{color: '#fff', weight: o.weight + 4, opacity: 0.9, dashArray: o.dashArray, interactive: false}}),
                         L.polyline(pts, o)];
// the track along the rhumb line; where the boat tacks or gybes a small zig-zag, the same size on screen
// at every zoom (drawn again after each zoom)
const zzAt = new Set((D.zz || []).map(z => z.i));
function trackPts() {{
  const out = [D.track[0]];
  for (let i = 0; i + 1 < D.track.length; i++) {{
    if (zzAt.has(i)) {{
      const p = map.latLngToLayerPoint(D.track[i]), q = map.latLngToLayerPoint(D.track[i + 1]);
      const L_ = p.distanceTo(q), n = Math.max(2, Math.round(L_ / {ZZ_HALF_PX}));
      const nx = L_ ? -(q.y - p.y) / L_ : 0, ny = L_ ? (q.x - p.x) / L_ : 0;
      for (let k = 1; k < n; k++) {{
        const f = k / n, s = {ZZ_AMP_PX} * (k % 2 ? 1 : -1);
        out.push(map.layerPointToLatLng([p.x + (q.x - p.x) * f + nx * s, p.y + (q.y - p.y) * f + ny * s]));
      }}
    }}
    out.push(D.track[i + 1]);
  }}
  return out;
}}
const trackLines = halo(D.track, {{color: '{TRACK}', weight: 3, interactive: false}});
trackLines[0].addTo(map);
// wind against current with steep seas: an orange edge either side of the track, over its halo (a zig-zag's
// halo would cut notches into it); its warning on a tap
for (const [color, weight] of [['{SEA}', 16], ['#fff', 10]])
  (D.seas || []).forEach(z => L.polyline(z.pts, {{color, weight, lineCap: 'butt', opacity: 1}}).bindTooltip(`<div class="tip">${{esc(z.tip)}}</div>`, {{sticky: true}}).addTo(map));
trackLines[1].addTo(map);
const redraw = () => {{ const pts = trackPts(); trackLines.forEach(l => l.setLatLngs(pts)); }};
map.on('zoomend', redraw); redraw();

function arrow(lat, lon, deg, len, cls, color, label, tip) {{
  const h = Math.min(9, len * 0.45);
  const svg = `<svg width="${{2*len}}" height="${{2*len}}" viewBox="${{-len}} ${{-len}} ${{2*len}} ${{2*len}}">
    <g stroke-linecap="round" stroke-linejoin="round">
    <path d="M0 ${{len*0.85}} L0 ${{-len*0.85}} M${{-h*0.6}} ${{-len*0.85+h}} L0 ${{-len*0.85}} L${{h*0.6}} ${{-len*0.85+h}}" stroke="#fff" stroke-width="6" fill="none"/>
    <path d="M0 ${{len*0.85}} L0 ${{-len*0.85}} M${{-h*0.6}} ${{-len*0.85+h}} L0 ${{-len*0.85}} L${{h*0.6}} ${{-len*0.85+h}}" stroke="${{color}}" stroke-width="2.5" fill="none"/></g></svg>`;
  // the wind's label beyond the arrow's tail, on its line (upwind), so it never covers the arrow
  let pos = '';
  if (cls === 'wind') {{
    const r = deg * Math.PI / 180, vx = Math.sin(r), vy = -Math.cos(r);
    const ext = Math.abs(vx) * (label.length * 3.6 + 4) + Math.abs(vy) * 8;   // half the label box along the arrow
    const g = len * 0.85 + 3 + ext;
    pos = ` style="left:${{(-vx * g).toFixed(1)}}px;top:${{(-vy * g).toFixed(1)}}px;transform:translate(-50%,-50%)"`;
  }}
  const icon = L.divIcon({{className: '', iconSize: [0, 0],
    html: `<div class="vec ${{cls}}" style="--r:${{deg}}deg;--l:${{len}}px">${{svg}}<span${{pos}}>${{esc(label)}}</span></div>`}});
  return L.marker([lat, lon], {{icon, keyboard: false}}).bindTooltip(tip);
}}
const curAll = D.currents.map(c => arrow(c.lat, c.lon, c.dir, Math.max(10, Math.min(60, 10 + 16 * c.kn)), 'cur', '{CUR}',
  c.kn.toFixed(1), `Current ${{c.kn.toFixed(1)}} kn toward ${{c.dir}}° at ${{esc(c.time)}}<br>${{esc(c.src)}}`));
const windAll = D.winds.map(w => arrow(w.lat, w.lon, (w.from + 180) % 360, Math.max(12, Math.min(46, 8 + 1.8 * w.kn)), 'wind', '#111',
  w.kn + ' kn', `Wind ${{w.kn}} kn from ${{w.from}}°` + (w.gust != null ? `, gusts ${{w.gust}}` : '') + ` at ${{esc(w.time)}} (${{esc(w.model)}})`));
const curLayer = L.layerGroup().addTo(map), windLayer = L.layerGroup().addTo(map);
// Show fewer arrows when zoomed out: keep about CUR_PX / WIND_PX screen pixels between them.
const CUR_PX = 44, WIND_PX = 90;
function thin() {{
  const c = map.getCenter(), a = map.latLngToContainerPoint(c), b = map.latLngToContainerPoint([c.lat + 1 / 60, c.lng]);
  const pxPerNm = Math.abs(a.y - b.y) || 1;
  const kc = Math.max(1, Math.ceil(CUR_PX / (pxPerNm * {CURRENT_SPACING_NM})));
  const kw = Math.max(1, Math.ceil(WIND_PX / (pxPerNm * {WIND_SPACING_NM})));
  curLayer.clearLayers(); windLayer.clearLayers();
  curAll.forEach((m, i) => {{ if (i % kc === 0) curLayer.addLayer(m); }});
  windAll.forEach((m, i) => {{ if (D.winds[i].row % kw === 0) windLayer.addLayer(m); }});
}}
map.on('zoomend', thin); thin();
for (const t of D.ticks) L.circleMarker([t.lat, t.lon], {{radius: 3, color: '#b52a0b', weight: 2, fillColor: '#fff', fillOpacity: 1}})
  .bindTooltip(esc(t.label), {{permanent: true, direction: 'left', className: 'tick', offset: [-4, 0]}}).addTo(map);
const anch = L.layerGroup(D.anchors.map(a => L.marker([a.lat, a.lon], {{keyboard: false, icon: L.divIcon({{className: '', iconSize: [24, 24],
  html: `<span class="an" style="background:${{({json.dumps(RATING_COLOR)})[a.rating] || '#5b6670'}}">${{a.n}}</span>`}})}})
  .bindTooltip(esc(a.tip)))).addTo(map);
if (D.vhf_label) {{
  const v = D.vhf_label, r = v.bearing * Math.PI / 180, dx = Math.round(38 * Math.sin(r)), dy = Math.round(-30 * Math.cos(r));
  L.circleMarker([v.lat, v.lon], {{radius: 3, color: '#101418', weight: 1, fillColor: '#101418', fillOpacity: 1}}).addTo(map);
  L.marker([v.lat, v.lon], {{keyboard: false, interactive: false, icon: L.divIcon({{className: '', iconSize: [0, 0],
    html: `<span class="vhf" style="transform:translate(calc(-50% + ${{dx}}px), calc(-50% + ${{dy}}px))">${{esc(v.text)}}</span>`}})}}).addTo(map);
}}
// Labels: the boxes at the passes that can be taken only part of the day (placed first: they are the
// largest), the waypoints the warnings and notes name (the start, the end; not at a pass with a box or a
// Tidal Gates row, and an hour apart; no circles, they hide the chart) and one per tacking / gybing stretch.
// Each sits beside its point, its nearest corner joined to it by a line, and is placed again after every
// zoom where it covers the least of the chart: of 16 directions and a few distances, the spot with the most
// chart land under it (the chart's own tan pixels, read from the chart images), clear of the track, the
// arrows, the anchorage circles, the hour marks and the labels placed before it, inside the map.
const labels = [];
function addLabel(lat, lon, inner, cls, lead, ks, bearings, tip) {{
  const m = L.marker([lat, lon], {{keyboard: false, interactive: !!tip, icon: L.divIcon({{className: '', iconSize: [0, 0],
    html: `<svg class="lead${{lead}}" width="1" height="1"><line x1="0" y1="0" x2="0" y2="0"/></svg><span class="${{cls}}">${{inner}}</span>`}})}}).addTo(map);
  if (tip) m.bindTooltip(`<div class="tip">${{esc(tip)}}</div>`);
  labels.push({{lat, lon, m, ks, pref: ((bearings || [45])[0])}});
}}
(D.pass_boxes || []).forEach(b => addLabel(b.lat, b.lon, `<b>${{esc(b.lines[0])}}</b><br>${{b.lines.slice(1).map(esc).join('<br>')}}`,
  'pbox', ' p', [1.2, 1.8, 2.6, 3.6, 5], b.bearings));
(D.sea_labels || []).forEach(z => addLabel(z.lat, z.lon,
  `<svg width="13" height="12" viewBox="0 0 13 12"><path d="M0 12L6.5 0L13 12Z" fill="{SEA}"/><path d="M6.5 4V8M6.5 9.5V11" stroke="#fff" stroke-width="1.6"/></svg>${{esc(z.text)}}`,
  'wpl sea', ' s', [1, 1.6, 2.4], z.bearings, z.tip));
D.waypoints.forEach(w => {{ if (w.label !== false) addLabel(w.lat, w.lon, `${{esc(w.name)}} · ${{esc(w.time)}}`, 'wpl', '', [1, 1.6, 2.4, 3.4], w.bearings); }});
(D.zz_labels || []).forEach(z => addLabel(z.lat, z.lon, esc(z.text), 'wpl', '', [1, 1.6, 2.4], z.bearings));

// the chart's pixels, for telling land (tan) from water: the chart images drawn once into one canvas
let chart = null;
(async () => {{
  try {{
    const P = L.Projection.SphericalMercator, lo = P.project(L.latLng(b[0], b[1])), hi = P.project(L.latLng(b[2], b[3]));
    const W = Math.min(2400, Math.max(400, Math.round((hi.x - lo.x) / 40))), H = Math.max(1, Math.round(W * (hi.y - lo.y) / (hi.x - lo.x)));
    const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
    const g = cv.getContext('2d', {{willReadFrequently: true}});
    const px = ll => {{ const p = P.project(ll); return [(p.x - lo.x) / (hi.x - lo.x) * W, (hi.y - p.y) / (hi.y - lo.y) * H]; }};
    for (const t of D.tiles) {{
      const im = new Image(); im.src = t.url; await im.decode();
      const [x0, y0] = px(L.latLng(t.bounds[1][0], t.bounds[0][1])), [x1, y1] = px(L.latLng(t.bounds[0][0], t.bounds[1][1]));
      g.drawImage(im, x0, y0, x1 - x0, y1 - y0);
    }}
    chart = {{W, H, px, d: g.getImageData(0, 0, W, H).data}};
  }} catch (e) {{ chart = null; }}
  layout();
}})();
function isLand(pt) {{
  const [x, y] = chart.px(map.containerPointToLatLng(pt)), i = Math.floor(x), j = Math.floor(y);
  if (i < 0 || j < 0 || i >= chart.W || j >= chart.H) return false;
  const k = (j * chart.W + i) * 4, r = chart.d[k], bl = chart.d[k + 2];
  return r > 200 && r - bl > 30;
}}
function layout() {{
  const size = map.getSize(), mr = mapEl.getBoundingClientRect();
  // what a label should not cover: points along the track and the arrows' shafts, and the boxes of the
  // arrows' figures, the anchorage circles, the hour marks and the VHF label
  const pts = [], rects = [];
  const tp = trackPts().map(p => map.latLngToContainerPoint(p));
  for (let i = 0; i + 1 < tp.length; i++) {{
    const n = Math.max(1, Math.ceil(tp[i].distanceTo(tp[i + 1]) / 6));
    for (let k = 0; k < n; k++) pts.push([tp[i].x + (tp[i + 1].x - tp[i].x) * k / n, tp[i].y + (tp[i + 1].y - tp[i].y) * k / n]);
  }}
  const shaft = (lay, all, data, dirOf, lenOf) => all.forEach((m, i) => {{ if (!lay.hasLayer(m)) return;
    const p = map.latLngToContainerPoint(m.getLatLng()), r = dirOf(data[i]) * Math.PI / 180, l = lenOf(data[i]) * 0.85;
    for (let k = -2; k <= 2; k++) pts.push([p.x + Math.sin(r) * l * k / 2, p.y - Math.cos(r) * l * k / 2]); }});
  shaft(curLayer, curAll, D.currents, c => c.dir, c => Math.max(10, Math.min(60, 10 + 16 * c.kn)));
  shaft(windLayer, windAll, D.winds, w => (w.from + 180) % 360, w => Math.max(12, Math.min(46, 8 + 1.8 * w.kn)));
  for (const el of mapEl.querySelectorAll('.vec span, .an, .vhf, .leaflet-tooltip.tick')) {{
    const q = el.getBoundingClientRect();
    if (q.width) rects.push([q.left - mr.left, q.top - mr.top, q.right - mr.left, q.bottom - mr.top]);
  }}
  const placed = [];
  const ov = (a, c, pad) => Math.max(0, Math.min(a[2], c[2]) + pad - Math.max(a[0], c[0])) * Math.max(0, Math.min(a[3], c[3]) + pad - Math.max(a[1], c[1]));
  for (const lb of labels) {{
    const el = lb.m.getElement(); if (!el) continue;
    const span = el.querySelector('span'), line = el.querySelector('line');
    const w = span.offsetWidth, h = span.offsetHeight, o = map.latLngToContainerPoint([lb.lat, lb.lon]);
    let best = null;
    lb.ks.forEach((k, ki) => {{ for (let a = 0; a < 360; a += 22.5) {{
      const r = a * Math.PI / 180, dx = Math.round(k * {LEADER_PX} * Math.sin(r)), dy = Math.round(-k * {LEADER_PX} * Math.cos(r));
      const x0 = o.x + (dx >= 0 ? dx : dx - w), y0 = o.y + (dy >= 0 ? dy : dy - h), R = [x0, y0, x0 + w, y0 + h];
      let land = 0, n = 0;
      if (chart) for (let i = 0; i <= 8; i++) for (let j = 0; j <= 3; j++) {{ n++; land += isLand([x0 + w * i / 8, y0 + h * j / 3]); }}
      let score = chart ? land / n : (Math.abs(((a - lb.pref + 540) % 360) - 180) < 30 ? 0.3 : 0);
      let hit = 0;
      for (const p of pts) if (p[0] > R[0] - 3 && p[0] < R[2] + 3 && p[1] > R[1] - 3 && p[1] < R[3] + 3) hit++;
      score -= 0.15 * Math.min(hit, 10);
      for (const q of rects) score -= 2 * ov(R, q, 2) / (w * h);
      for (const q of placed) if (ov(R, q, 6) > 0) score -= 4;
      if (R[0] < 4 || R[1] < 4 || R[2] > size.x - 4 || R[3] > size.y - 4) score -= 3;
      score -= 0.06 * ki;
      if (!best || score > best.score) best = {{score, dx, dy, x: R[0] - o.x, y: R[1] - o.y, R}};
    }} }});
    placed.push(best.R);
    span.style.transform = `translate(${{best.x}}px, ${{best.y}}px)`;
    line.setAttribute('x2', best.dx); line.setAttribute('y2', best.dy);
  }}
}}
map.on('zoomend', layout); layout();
}}
</script>
</body></html>"""


# ================================================================ PDF

def prompt_of(pdf: str | Path) -> str | None:
    """The request a plan PDF was made for: the "Prompt: “…”" line of its header (route.py --prompt), the
    lines the PDF wrapped joined again; None for a plan made without one."""
    import re
    from pypdf import PdfReader
    text = PdfReader(str(pdf)).pages[0].extract_text() or ""
    m = re.search(r"Prompt:\s*“(.*?)”", text, re.S)
    return " ".join(m.group(1).split()) if m else None


PRINT_MAPS_START, PRINT_MAPS_END = "<!--print-maps-->", "<!--/print-maps-->"
PRINT_NOTE = '<p class="static printnote">For printed maps, use the PDF.</p>'


def page_without_print_maps(page: str) -> str:
    """The page as kept and shown (the HTML file, the artifact): without the printed map pages, which
    only the PDF needs (the user, 2026-12-24: a third or more of the page); printing it says where they are."""
    i, j = page.find(PRINT_MAPS_START), page.find(PRINT_MAPS_END)
    return page if i < 0 or j < 0 else page[:i] + PRINT_NOTE + page[j + len(PRINT_MAPS_END):]


def write_outputs(page: str, pdf_file: str | Path | None = None, html_file: str | Path | None = None) -> dict:
    """The plan's files: the PDF, made from the whole page (tools/pdf.py), and, if asked, the page itself without the printed map pages (for the artifact page and the HTML file)."""
    out = {}
    if html_file:
        Path(html_file).parent.mkdir(parents=True, exist_ok=True)
        Path(html_file).write_text(page_without_print_maps(page), encoding="utf-8")
        out["html"] = Path(html_file).resolve()
    if pdf_file:
        from .pdf import write_pdf             # ReportLab takes 0.7 s to load: only for a PDF
        out["pdf"] = write_pdf(page, pdf_file)
    return out


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("route_json")
    ap.add_argument("-o", "--out", help="write the interactive map page (for the artifact page) to this file")
    ap.add_argument("--pdf", help="print the plan to this PDF file (the plan to keep and email)")
    ap.add_argument("--title")
    ap.add_argument("--legs", action="store_true", default=None,
                    help="add the Leg Details table at the end (else as the plan was made: route.py --legs)")
    ap.add_argument("--assumptions", action="store_true", default=None,
                    help="add the Assumptions section at the end (else as the plan was made: route.py --assumptions)")
    a = ap.parse_args()
    if not a.out and not a.pdf:
        ap.error("give --pdf and/or -o")
    route = json.loads(Path(a.route_json).read_text(encoding="utf-8"))
    for f in write_outputs(build_map(route, a.title, a.legs, a.assumptions), a.pdf, a.out).values():
        print(f)


if __name__ == "__main__":
    main()
