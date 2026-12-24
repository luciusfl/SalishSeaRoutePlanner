"""Notices to Mariners along a track: the ones that matter for this passage, one line each.

Sources (datasources.md): the US Coast Guard's Local Notice to Mariners data, as the GeoJSON files of
the Navigation Center's MSI page (navcen.uscg.gov/msi: aids out of order, temporary changes, hazards,
bridges, marine construction, events, naval activity, safety zones, ...), and the Canadian Coast
Guard's navigational warnings (NAVWARNs), from its e-Navigation WFS service, asked for the track's box.
Each is read once and kept KEEP_H hours in .cache/notices/ (local only).

The filter (the user's rule, 2026-12-19: only what matters, or the skipper skips the section):
  1. its point, line or area within NEAR_NM of the track;
  2. in force when the boat passes (begin and end dates, a NAVWARN's valid_until);
  3. a kind that changes how the passage is sailed: not permanent or proposed changes, corrections
     (an aid back in order), advance notices, scientific equipment, regattas, swim events, notices for large ships
     (Quiet Sound's voluntary slowdown), space operations;
  4. a light's fault only when the boat passes it in the dark;
  5. one line per notice.
along_route() returns (lines, failures): the plan's "Notices to Mariners" section, shown only when a
line is left, and a note per source that could not be read (the plan never stops for it)."""
from __future__ import annotations

import html
import json
import math
import re
import time
from datetime import datetime

from .common import CACHE_DIR, UTC, clock, http_bytes, position_link, sun_times, LOCAL_TZ

NEAR_NM = 0.5
KEEP_H = 3.0
DIR = CACHE_DIR / "notices"
US_MSI = "https://www.navcen.uscg.gov/msi"
US_FILE = "https://www.navcen.uscg.gov/sites/default/files/msi/{}.geojson"
CA_WFS = "https://e-nav.ccg-gcc.gc.ca/geoserver/nis/nw_en/ows"
US_SKIP = {"lightList", "buoys", "change", "changeProp", "changeAdvNot", "discFedAidCor", "discPriAidCor",
           "tmpChangeCor", "spaceOps", "tessAdv"}
SKIP_TEXT = re.compile(r"Regatta|\(Race\)|\bSwim(s|mers?|ming)?\b|Voluntary Slowdown|Quiet Sound|scientific|subsurface (mooring|instrument)", re.I)
RESTORED = re.compile(r"operating properly|restored|re-established|returned to (its )?(advertised|charted) position|"
                      r"has been fitted|new name|renamed|relit|repaired", re.I)
CHANGED = re.compile(r"\bLight changed (from|to)\b", re.I)      # a lasting change of the light or its structure
OUT = re.compile(r"unlit|extinguished|inoperative|out of service|not operating|off station|missing", re.I)   # ... unless it is out
CA_SKIP_CAT = re.compile(r"Scientific", re.I)
LIGHT_FAULT = re.compile(r"EXT|UNLIT|TRLB|\bOUT\b|DIM|Light Unlit|unlit|extinguished", re.I)
LINE_MAX = 600                # visible characters an item: 4 printed lines of the PDF (about 150 each; the user, 2026-12-23)
NOT_LIGHT_ONLY = re.compile(r"MISSING|OFF STA|DMGD|STRUCT|off position|missing|damaged", re.I)


def _kept(name: str, url: str, params: dict | None = None) -> bytes:
    """The answer, from .cache/notices/ when younger than KEEP_H, else fetched (and kept)."""
    import hashlib
    DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()[:16]
    path = DIR / f"{name}-{key}.bin"
    if path.exists() and time.time() - path.stat().st_mtime < KEEP_H * 3600:
        return path.read_bytes()
    body = http_bytes(url, params, timeout=90)
    path.write_bytes(body)
    return body


def _us_files() -> list[str]:
    """The notice files the MSI page lists now (their number per kind changes with the notices)."""
    page = _kept("msi", US_MSI).decode("utf-8", "replace")
    names = sorted(set(re.findall(r"/sites/default/files/msi/([A-Za-z]+_\d+)\.geojson", page)))
    return [n for n in names if re.sub(r"(Line|Poly)?_\d+$", "", n) not in US_SKIP]


def _ms(v):
    return None if v in (None, "") else datetime.fromtimestamp(v / 1000, UTC)


def _us_items() -> list[dict]:
    out = []
    for n in _us_files():
        try:
            feats = json.loads(_kept("us-" + n, US_FILE.format(n)))["features"]
        except ValueError:                    # not GeoJSON: an error page
            continue
        except Exception as ex:               # a file the page lists but the server lacks (404): skipped
            if getattr(ex, "code", None) == 404 or "404" in str(ex):
                continue
            raise
        kind = re.sub(r"(Line|Poly)?_\d+$", "", n)
        for x in feats:
            p = x.get("properties") or {}
            if not x.get("geometry") or p.get("ATU") not in (None, 13):    # District 13 only (Pacific Northwest)
                continue
            out.append({"src": "US", "kind": kind, "id": f"US-{p.get('MSI_UID') or p.get('LNM_UID') or x.get('id')}",
                        "geom": x["geometry"], "title": (p.get("TITLE") or p.get("NAME") or "").strip(),
                        "what": (p.get("DISCREP_STATUS") or p.get("TC_STATUS") or "").strip(),
                        "desc": p.get("DESCRIPTION") or "", "begin": _ms(p.get("BEGIN_DATE")),
                        "end": _ms(p.get("END_DATE")), "link": US_MSI})
    return out


def _ca_items(box: tuple[float, float, float, float]) -> list[dict]:
    s, w, n, e = box
    d = json.loads(_kept("ca", CA_WFS, {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeName": "nw_en",
                                        "outputFormat": "application/json",
                                        "bbox": f"{s:.2f},{w:.2f},{n:.2f},{e:.2f},urn:ogc:def:crs:EPSG::4326"}))
    out = []
    for x in d.get("features", []):
        p = x.get("properties") or {}
        if not x.get("geometry"):
            continue
        desc = html.unescape(re.sub(r"<[^>]+>", " ", p.get("desc") or "")).strip()
        end = p.get("valid_until")
        out.append({"src": "CA", "kind": p.get("subject") or "", "cat": p.get("categories") or "",
                    "id": p.get("nis_id"), "geom": x["geometry"],
                    "title": (p.get("published_aid") or p.get("areas") or p.get("title") or "").strip(), "what": desc, "desc": desc,
                    "begin": None, "end": datetime.fromisoformat(end.replace("Z", "+00:00")) if end else None,
                    "link": p.get("web_link") or "https://nis.ccg-gcc.gc.ca/public/rest/messages/en/search"})
    return out


def _coords(c):
    if isinstance(c[0], (int, float)):
        yield c
    else:
        for z in c:
            yield from _coords(z)


def _nearest(geom, P, kx):
    """(least nm from the track, the track point then) for a point, line or area."""
    g = [(c[0] * kx, c[1] * 60) for c in _coords(geom["coordinates"])]
    segs = list(zip(g, g[1:])) if len(g) > 1 else [(g[0], g[0])]
    area = geom["type"] in ("Polygon", "MultiPolygon")
    best = (1e9, None)
    for x, y, pt in P:
        d = 1e9
        for (ax, ay), (bx, by) in segs:
            dx, dy = bx - ax, by - ay
            L = dx * dx + dy * dy
            f = 0 if L == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L))
            d = min(d, math.hypot(x - ax - f * dx, y - ay - f * dy))
        if area and d > 0:
            inside = False
            for (ax, ay), (bx, by) in segs:
                if (ay > y) != (by > y) and x < ax + (y - ay) * (bx - ax) / (by - ay):
                    inside = not inside
            d = 0.0 if inside else d
        if d < best[0]:
            best = (d, pt)
    return best


def _dark(lat, lon, t) -> bool:
    rise, sset = sun_times(lat, lon, t.astimezone(LOCAL_TZ).date())
    return not (rise <= t <= sset)


CODES = {"EXT": "extinguished", "TRLB": "temporarily replaced by a lighted buoy", "TRUB": "temporarily replaced by an unlighted buoy",
         "DIM": "dim", "MISSING": "missing", "OFF STA": "off station", "DMGD": "damaged", "DEST": "destroyed", "STRUCT": "structure",
         "DAYMK": "daymark", "IMCH": "improper characteristic", "UNLIT": "unlit", "SINKING": "sinking", "ADRIFT": "adrift"}


def _plain(code: str) -> str:
    """A discrepancy code in words: "DAYMK MISSING/STRUCT DMGD" -> "daymark missing, structure damaged"."""
    parts = [" ".join(CODES.get(w, w.lower()) for w in re.split(r"\s+", c.strip()) if w) for c in code.split("/")]
    return ", ".join(p for p in parts if p)


def _line(it, pt) -> str:
    """One item: passing time, the notice's place (linked to its position), what it is, its text, whole up to
    4 printed lines (LINE_MAX), cut there at a sentence or a word (the user, 2026-12-23), how far off, the source."""
    t = pt[2]
    lon, lat = next(_coords(it["geom"]["coordinates"]))[:2]
    if it["src"] == "US" and "/General/" in it["title"]:
        place, kind = it["title"].split("/General/", 1)
        kind = kind.replace("/", ", ")
        text = re.sub(r"^General/[^\n]*\n+|From:[^\n]*\n+|Location:\s*\n[^\n]*\n+", "", it["desc"])
    elif it["src"] == "US":
        place, kind, text = it["title"], "", _plain(it["what"])
    else:
        place, kind, text = it["title"], it["kind"], it["desc"]
    text = re.sub(r"\s+", " ", text).strip()
    kind = re.sub(r"\s*\([^)]*\)", "", kind).replace("Miscellaneous", "").strip(" ,")
    body = f"{kind}: {text}" if kind else text
    who = "USCG" if it["src"] == "US" else f"CCG {it['id']}"
    room = LINE_MAX - len(f"{clock(t)} {place.strip()}: ") - len(f" ({it['d']:.1f} nm off; {who})")
    if len(body) > room:                       # over 4 lines: cut at the last full sentence, else at a word
        cut = body[:room - 1]
        end = max(cut.rfind(". "), cut.rfind("; "))
        body = cut[:end + 1] if end > room * 0.6 else cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return (f"{clock(t)} [{place.strip()}]({position_link(lat, lon, place.strip()[:40] or 'notice')}): {body} "
            f"({it['d']:.1f} nm off; [{who}]({it['link']}))")


def along_route(points: list[tuple[float, float, datetime]], us: bool = True, ca: bool = True) -> tuple[list[str], list[str]]:
    """The notices for the passage (points: every step's lat, lon, time) and a note per source that failed."""
    if not points:
        return [], []
    la = [p[0] for p in points]
    lo = [p[1] for p in points]
    m = NEAR_NM / 60 + 0.02
    box = (min(la) - m, min(lo) - 2 * m, max(la) + m, max(lo) + 2 * m)
    items, failed = [], []
    for name, on, fn in (("US Coast Guard Local Notice to Mariners", us, _us_items),
                         ("Canadian Coast Guard navigational warnings", ca, lambda: _ca_items(box))):
        if not on:
            continue
        try:
            items += fn()
        except Exception as ex:                      # a source down: the plan goes on, the section says so
            failed.append(f"{name} could not be read ({str(ex)[:80] or type(ex).__name__}): check them before leaving.")
    lat0 = sum(la) / len(la)
    kx = 60 * math.cos(math.radians(lat0))
    P = [(p[1] * kx, p[0] * 60, p) for p in points]
    rows, seen = [], set()
    for it in items:
        cs = list(_coords(it["geom"]["coordinates"]))
        if not any(box[0] <= c[1] <= box[2] and box[1] <= c[0] <= box[3] for c in cs) and len(cs) < 3:
            continue
        if it["id"] in seen:
            continue
        d, pt = _nearest(it["geom"], P, kx)
        if d > NEAR_NM:
            continue
        t = pt[2]
        if (it["begin"] and it["begin"] > t) or (it["end"] and it["end"] < t):
            continue
        text = f"{it['title']} {it['what']} {it['desc'][:300]}"
        if SKIP_TEXT.search(text) or RESTORED.search(f"{it['what']} {it['desc'][:300]}") or (CHANGED.search(it['desc'][:300]) and not OUT.search(it['desc'][:300])) or CA_SKIP_CAT.search(it.get("cat", "")):
            continue
        light_only = LIGHT_FAULT.search(it["what"]) and not NOT_LIGHT_ONLY.search(it["what"])
        if light_only and not _dark(pt[0], pt[1], t):
            continue
        it["d"] = d
        seen.add(it["id"])
        rows.append((t, _line(it, pt)))
    return [line for _, line in sorted(rows)], failed
