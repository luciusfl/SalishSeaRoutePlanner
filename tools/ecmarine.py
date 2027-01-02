"""Environment Canada marine forecasts and warnings for the Canadian Salish Sea.

The marine areas of the Pacific South Coast (weather.gc.ca/marine, mapID=02) are matched to a route by
their official outlines (zone_outlines). Two of them have forecasts of their own for parts of the area, whose
dividing lines are not published: those are approximate, and near one both parts count. For each area the
forecast page is read for the warnings in effect (gale, storm, strong wind) and the time it was
issued. The page is kept 30 minutes like the other forecasts (common.forecast_bytes).

CLI:  uv run -m tools.ecmarine [SITE_ID ...]     the warnings of those areas (default: all)
"""
from __future__ import annotations

import argparse
import functools
import json
import re

from . import common
from .common import LOCAL_TZ, html_text, utf8_console
from .units import metres_from_nm

PAGE = "https://weather.gc.ca/marine/forecast_e.html?mapID=02&siteID={site}"
ZONES_API = "https://api.weather.gc.ca/collections/marine-standard-forecast-zones/items"
ZONES_BOX = "-125.8,48.1,-122.5,50.6"
ZONES_FILE = "ec_marine_zones.json"      # in .cache/, in git: fetched again yearly

# The international boundary: its turning points in the NWS marine zone outlines, which end at it, (lat, lon).
_JDF = [(-124.7457, 48.496), (-124.72725, 48.49344), (-124.21743, 48.35317), (-124.01206, 48.29667), (-123.67906, 48.24),
        (-123.54122, 48.22456), (-123.24844, 48.28403)]                                    # Juan de Fuca: lon, lat, west to east
_HARO = [(48.28403, -123.24844), (48.42283, -123.11514), (48.4535, -123.15986), (48.54872, -123.21894), (48.694, -123.26789),
         (48.76711, -123.0085), (48.83122, -123.0085), (49.00208, -123.32225)]   # Haro Strait, Boundary Pass, to 49 N: lat, lon


def _interp(pts, x):
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[0][1] if x < pts[0][0] else pts[-1][1]


def canadian(la: float, lo: float) -> bool:
    """Whether a point in the Salish Sea lies on the Canadian side of the boundary."""
    if la >= 49.0:
        return True
    if lo >= _HARO[0][1] and la < _HARO[0][0]:
        return False
    return (lo >= _JDF[-1][0] or la > _interp(_JDF, lo)) and (la < _HARO[0][0] or lo < _interp(_HARO, la))


NEAR_DEG = 0.05        # this near a dividing line (3 nm of latitude, 2 of longitude) both parts count
NEARLY_M = metres_from_nm(1)    # water in no outline: an area this little farther than the nearest counts too


def _fuca(la, lo):
    return [s for s, w, e in (("07007", -180.0, -124.25), ("07010", -124.25, -123.55), ("07003", -123.55, 0.0))
            if w - NEAR_DEG <= lo < e + NEAR_DEG]


def _georgia(la, lo):
    line = 49.20 + 0.25 * (lo + 123.95)            # from Nanaimo across to the mainland
    return [s for s, here in (("14305", la < line + NEAR_DEG), ("14301", la >= line - NEAR_DEG)) if here]


# the official area -> the site id of its forecast page, or the ids for a point (lat, lon) where its parts have their own
SITES = {"Juan de Fuca Strait": _fuca, "Haro Strait": "06100", "Strait of Georgia": _georgia, "Howe Sound": "06400",
         "Johnstone Strait": "06800", "West Coast Vancouver Island South": "16200"}
NAMES = {"07007": "Juan de Fuca Strait - west entrance", "07010": "Juan de Fuca Strait - central strait",
         "07003": "Juan de Fuca Strait - east entrance", "06100": "Haro Strait", "14305": "Strait of Georgia - south of Nanaimo",
         "06400": "Howe Sound", "14301": "Strait of Georgia - north of Nanaimo", "06800": "Johnstone Strait",
         "16200": "West Coast Vancouver Island South"}
WARN_RE = re.compile(r"\b(storm|gale|strong wind|hurricane force wind|squall|freezing spray)\s+warning\b[^.\n]*", re.I)


def zone_outlines() -> dict[str, list]:
    """{area: [ring, ...]} (rings of [lon, lat]) of SITES from Environment Canada, kept in .cache/ for a year; the copy
    kept is used when the server does not answer or leaves one out."""
    path = common.CACHE_DIR / ZONES_FILE
    if path.exists() and common.is_fresh(path, 365):
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        out = {}
        for f in common.http_json(ZONES_API, {"f": "json", "limit": 100, "bbox": ZONES_BOX})["features"]:
            name, g = f["properties"]["NAME"], f["geometry"]
            if name in SITES:
                polys = g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
                out.setdefault(name, []).extend([[round(p[0], 5), round(p[1], 5)] for p in r] for poly in polys for r in poly)
        if missing := SITES.keys() - out.keys():
            raise LookupError(f"no outline of {', '.join(sorted(missing))}")
    except Exception:
        if not path.exists():
            raise
        common.stale_used("Environment Canada's marine area outlines", common.fetched_at(path), "api.weather.gc.ca")
        return json.loads(path.read_text(encoding="utf-8"))
    common.write_atomic(path, json.dumps(out, separators=(",", ":"), sort_keys=True))
    common.record_fetch(path, 365)
    return out


def areas_on(points: list[tuple[float, float]]) -> list[tuple[str, str]]:
    """The areas the Canadian ones of the points fall in, in the order first met: [(site id, name)]. Water outside
    every outline (an inlet, the head of a bay) goes by the area nearest to it, and by any other nearly as near (NEARLY_M):
    which one's wind reaches it is not published, and a warning too many is the safer mistake."""
    return list(_areas_on(tuple(points)))


@functools.lru_cache(maxsize=64)                         # every departure weighed sails the same track
def _areas_on(points: tuple) -> tuple:
    import numpy as np
    pts = [p for p in points if canadian(*p)]
    if not pts:
        return ()
    la, lo = np.array([p[0] for p in pts]), np.array([p[1] for p in pts])
    zones = zone_outlines()
    within = {n: common.points_in_rings(la, lo, rings) for n, rings in zones.items()}
    out = {}
    for i, (a, o) in enumerate(pts):
        names = [n for n, inside in within.items() if inside[i]]
        if not names:
            off = {n: common.off_rings_m(a, o, rings) for n, rings in zones.items()}
            names = [n for n in sorted(off, key=off.get) if off[n] <= min(off.values()) + NEARLY_M]
        for site in (SITES[n] for n in names):
            for s in [site] if isinstance(site, str) else site(a, o):
                out[s] = NAMES[s]
    return tuple(out.items())


def _text(page: str) -> str:
    """The page's text, every element on a line of its own (common.html_text, the HTML parser)."""
    return re.sub(r"\n\s*\n+", "\n", html_text(page, skip=("script", "style")))


def area_forecast(site: str) -> dict:
    """{"site", "name", "url", "warnings": ["Gale warning in effect", ...], "issued", "wind"} of one
    area, from its forecast page. Raises on a failed fetch, and on a page without the warnings' place: no warning
    found there would not mean that none is in effect."""
    from .common import forecast_bytes
    url = PAGE.format(site=site)
    t = _text(forecast_bytes(url).decode("utf-8", "replace"))
    name = NAMES.get(site, site)
    out = {"site": site, "name": name, "url": url, "warnings": [], "issued": "", "wind": ""}
    i, j = t.find("\nWarnings\n"), t.find("\nForecast\n")
    if not 0 <= i < j:
        raise LookupError("the page has no place for warnings")
    for line in t[i + 9:j].splitlines():
        line = line.strip()
        low = line.lower()
        if (line and "no watches or warnings" not in low and WARN_RE.search(line)
                and not re.search(r"\b(ended|ending|lifted|cancelled)\b", low)):   # "Gale warning ended": none in effect
            out["warnings"].append(line)
    k = t.find("\nWinds\n")
    if k >= 0:
        block = t[k + 7:k + 1500]
        m = re.search(r"Issued\s*(.+)", block)
        out["issued"] = m.group(1).strip() if m else ""
        body = block[m.end():] if m else block
        end = min([x for x in (body.find("\nWaves\n"), body.find("\nWeather & Visibility"), body.find("\nExtended Forecast")) if x >= 0] or [len(body)])
        wind = " ".join(body[:end].split())
        # the warning is given on its own; the end-of-season sentence says nothing about the passage
        wind = re.sub(r"\s*(Gale|Storm|Strong wind) warning in effect\.|\s*Strong wind warning program has (ended|begun)[^.]*\.", "", wind, flags=re.I)
        out["wind"] = wind.strip()
    return out


def forecast_end(issued: str):
    """The last day an area forecast covers: the day after its issue ("04:00 PM PCT 25 December 2026":
    tonight and Saturday, 26 December); None when the date can't be read."""
    from datetime import datetime, timedelta
    m = re.search(r"(\d{1,2}) ([A-Z][a-z]+) (\d{4})", issued or "")
    try:
        return (datetime.strptime(" ".join(m.groups()), "%d %B %Y") + timedelta(days=1)).date() if m else None
    except ValueError:
        return None


def route_warnings(points: list[tuple[float, float]], depart=None) -> tuple[list[str], list[dict], list[str]]:
    """(warnings, marine links, notes) for the areas a track crosses: one warning per area with a
    warning in effect, as issued; a link per area (for the Marine Weather section); a note per area
    that could not be read. depart (a datetime): a passage that starts after the last day the forecast
    covers (forecast_end) gets its warnings marked as in effect now, not forecast for the passage."""
    warns, links, notes = [], [], []
    for site, name in areas_on(points):
        links.append({"zone": "Environment Canada", "name": name, "url": PAGE.format(site=site)})
        try:
            f = area_forecast(site)
        except Exception as ex:
            notes.append(f"Environment Canada marine forecast for {name} could not be read ({str(ex)[:60]}): "
                         f"check it before leaving.")
            continue
        end = forecast_end(f["issued"])
        later = depart is not None and end is not None and depart.astimezone(LOCAL_TZ).date() > end
        for w in f["warnings"]:
            issued = f" (issued {f['issued']})" if f["issued"] else ""
            wind = f": {f['wind']}" if f["wind"] else ""
            if later:      # the forecast ends before the passage: what is in effect now, not then
                warns.append(f"Environment Canada, {name}: {w} now{issued}; the forecast ends {end:%a %d %b}, "
                             f"before this passage: check it again before leaving.")
            else:
                warns.append(f"Environment Canada, {name}: {w}{issued}{wind}")
    return warns, links, notes


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("site", nargs="*")
    a = ap.parse_args()
    for site in a.site or NAMES:
        f = area_forecast(site)
        print(f"{f['site']} {f['name']}: {'; '.join(f['warnings']) or 'no warning in effect'}"
              f" (issued {f['issued'] or '?'})")


if __name__ == "__main__":
    main()
