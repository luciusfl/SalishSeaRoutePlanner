"""Environment Canada marine forecasts and warnings for the Canadian Salish Sea.

The marine areas of the Pacific South Coast (weather.gc.ca/marine, mapID=02) that cover the
Salish Sea, each with approximate limits (boxes and a few dividing lines, worked out from the
area names and the coast: Environment Canada publishes the forecasts, not their outlines in a
form fetched here). A route is matched to the areas its track points fall in; for each, the
forecast page is read for the warnings in effect (gale, storm, strong wind) and the time it was
issued. The page is kept 30 minutes like the other forecasts (common.forecast_bytes).

CLI:  python -m tools.ecmarine [SITE_ID ...]     the warnings of those areas (default: all)
"""
from __future__ import annotations

import argparse
import re

from .common import LOCAL_TZ, html_text, utf8_console

PAGE = "https://weather.gc.ca/marine/forecast_e.html?mapID=02&siteID={site}"

# The international boundary, roughly (within about 1 km): along the middle of Juan de Fuca Strait,
# north through Haro Strait and Boundary Pass, across to Tsawwassen, then 49 N. (lon, lat) west to east.
_JDF = [(-124.75, 48.49), (-124.0, 48.30), (-123.55, 48.22), (-123.25, 48.28)]
_HARO = [(48.28, -123.25), (48.42, -123.13), (48.62, -123.22), (48.70, -123.17), (48.74, -123.02), (48.78, -122.98)]


def _interp(pts, x):
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return pts[0][1] if x < pts[0][0] else pts[-1][1]


def canadian(la: float, lo: float) -> bool:
    """Whether a point in the Salish Sea lies on the Canadian side of the boundary (approximate)."""
    if la >= 49.0:
        return True
    if lo < -123.25:
        return la > _interp(_JDF, lo)
    if la < 48.28:
        return False
    if la <= 48.78:
        return lo < _interp(_HARO, la)
    return lo < -122.98 - 0.34 * (la - 48.78) / 0.22      # Boundary Pass to Tsawwassen


# (site id, name, test(lat, lon)), Canadian side only, in the order a route north from the US usually meets them
AREAS = [
    ("07007", "Juan de Fuca Strait - west entrance", lambda la, lo: la < 48.65 and lo < -124.25),
    ("07010", "Juan de Fuca Strait - central strait", lambda la, lo: la < 48.45 and -124.25 <= lo < -123.55),
    ("07003", "Juan de Fuca Strait - east entrance", lambda la, lo: la < 48.40 and -123.55 <= lo < -122.75),
    ("06100", "Haro Strait", lambda la, lo: 48.40 <= la < 48.78 and -123.45 <= lo < -122.95),
    ("14305", "Strait of Georgia - south of Nanaimo",
     lambda la, lo: 48.78 <= la < 49.20 + 0.25 * (lo + 123.95) and -124.0 <= lo < -122.7
     or 48.60 <= la < 48.78 and -123.65 <= lo < -123.45),
    ("06400", "Howe Sound", lambda la, lo: la >= 49.36 and -123.55 <= lo < -123.10),
    ("14301", "Strait of Georgia - north of Nanaimo",
     lambda la, lo: la >= 49.20 + 0.25 * (lo + 123.95) and la < 50.25 and -125.25 <= lo < -123.10
     and not (la >= 49.36 and lo >= -123.55)),
]
WARN_RE = re.compile(r"\b(storm|gale|strong wind|hurricane force wind|squall|freezing spray)\s+warning\b[^.\n]*", re.I)


def areas_on(points: list[tuple[float, float]]) -> list[tuple[str, str]]:
    """The areas the points fall in, in the order first met: [(site id, name)]."""
    out = {}
    for la, lo in points:
        if not canadian(la, lo):
            continue
        for site, name, test in AREAS:
            if site not in out and test(la, lo):
                out[site] = name
    return list(out.items())


def _text(page: str) -> str:
    """The page's text, every element on a line of its own (common.html_text, the HTML parser)."""
    return re.sub(r"\n\s*\n+", "\n", html_text(page, skip=("script", "style")))


def area_forecast(site: str) -> dict:
    """{"site", "name", "url", "warnings": ["Gale warning in effect", ...], "issued", "wind"} of one
    area, from its forecast page. Raises on a failed fetch."""
    from .common import forecast_bytes
    url = PAGE.format(site=site)
    t = _text(forecast_bytes(url).decode("utf-8", "replace"))
    name = dict((s, n) for s, n, _ in AREAS).get(site, site)
    out = {"site": site, "name": name, "url": url, "warnings": [], "issued": "", "wind": ""}
    i, j = t.find("\nWarnings\n"), t.find("\nForecast\n")
    if i >= 0 and j > i:
        for line in t[i + 10:j].splitlines():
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
        end = min([x for x in (body.find("\nWeather & Visibility"), body.find("\nExtended Forecast")) if x >= 0] or [len(body)])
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
    for site in a.site or [s for s, _, _ in AREAS]:
        f = area_forecast(site)
        print(f"{f['site']} {f['name']}: {'; '.join(f['warnings']) or 'no warning in effect'}"
              f" (issued {f['issued'] or '?'})")


if __name__ == "__main__":
    main()
