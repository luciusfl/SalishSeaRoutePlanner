"""Notices to Mariners along a track: the ones that matter for this passage, one line each.

Sources (datasources.md): the US Coast Guard's Local Notice to Mariners data, as the GeoJSON files of
the Navigation Center's MSI page (navcen.uscg.gov/msi: aids out of order, temporary changes, hazards,
bridges, marine construction, events, naval activity, safety zones, ...), and the Canadian Coast
Guard's navigational warnings (NAVWARNs), from its e-Navigation WFS service, asked for the whole region.
Each is read once and kept KEEP_H hours in .cache/notices/ (local only). A Reading fetches them in the
background, for MAX_S seconds at most: route.py starts it with the plan, before the route is known.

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
import threading
import time
import urllib.error
from datetime import datetime

from .common import CACHE_DIR, UTC, clock, http_bytes, point_in_rings, position_link, write_atomic, LOCAL_TZ
from .sun import sun_times

NEAR_NM = 0.5
KEEP_H = 6.0                  # an answer is used again for this long (the user, 2026-12-26)
MAX_S = 20.0                  # the download of the notices is given up after this long (the user, 2026-12-26)
US_AT_ONCE = 4                # US files asked at once (services.NavCen)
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


class TooSlow(Exception):
    """MAX_S passed before the server had answered."""


def _path(name: str, url: str, params: dict | None):
    import hashlib
    key = hashlib.sha1((url + json.dumps(params or {}, sort_keys=True)).encode()).hexdigest()[:16]
    return DIR / f"{name}-{key}.bin"


def _names(page: bytes) -> list[str]:
    """The notice files named on the MSI page. ValueError where it names none: not that page (a server's
    "down for maintenance" comes as a good answer too)."""
    names = sorted(set(re.findall(r"/sites/default/files/msi/([A-Za-z]+_\d+)\.geojson", page.decode("utf-8", "replace"))))
    if not names:
        raise ValueError("no notice files on the page")
    return names


def _features(body: bytes) -> list[dict]:
    """The features of a GeoJSON answer. ValueError for anything else."""
    d = json.loads(body)
    if not isinstance(d, dict) or not isinstance(d.get("features"), list):
        raise ValueError("not GeoJSON")
    return d["features"]


def _kept(name: str, url: str, read, params: dict | None = None, deadline: float | None = None):
    """The answer as `read` makes it, from .cache/notices/ when younger than KEEP_H, else fetched, and kept
    once `read` could read it (ValueError where it can't: never taken for "no notices"). deadline
    (time.monotonic): nothing is asked after it (TooSlow), and no wait for the server runs past it."""
    path = _path(name, url, params)
    try:
        if time.time() - path.stat().st_mtime < KEEP_H * 3600:
            return read(path.read_bytes())
    except (OSError, ValueError):
        pass
    left = None if deadline is None else deadline - time.monotonic()
    if left is not None and left <= 0:
        raise TooSlow
    body = http_bytes(url, params, timeout=left)
    out = read(body)
    DIR.mkdir(parents=True, exist_ok=True)
    write_atomic(path, body)
    return out


def _prune() -> None:
    """Delete the answers no longer used (older than KEEP_H, with a day's grace)."""
    for f in DIR.glob("*") if DIR.exists() else []:
        try:
            if time.time() - f.stat().st_mtime > KEEP_H * 3600 + 86400:
                f.unlink()
        except OSError:
            pass


def _us_files(deadline: float | None = None) -> list[str]:
    """The notice files the MSI page lists now (their number per kind changes with the notices)."""
    return [n for n in _kept("msi", US_MSI, _names, deadline=deadline) if re.sub(r"(Line|Poly)?_\d+$", "", n) not in US_SKIP]


def _ms(v):
    return None if v in (None, "") else datetime.fromtimestamp(v / 1000, UTC)


def _us_file_items(n: str, deadline: float | None = None) -> list[dict]:
    """The notices of one US file that concern District 13."""
    try:
        feats = _kept("us-" + n, US_FILE.format(n), _features, deadline=deadline)
    except urllib.error.HTTPError as ex:        # a file the page lists but the server lacks (404): skipped
        if ex.code == 404:
            return []
        raise
    kind = re.sub(r"(Line|Poly)?_\d+$", "", n)
    out = []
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


CA_BOX = "46.90,-128.55,51.20,-122.00"     # the whole region: one answer (about 210 KB) serves every plan


def _ca_items(deadline: float | None = None) -> list[dict]:
    feats = _kept("ca", CA_WFS, _features, {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeName": "nw_en",
                                        "outputFormat": "application/json",
                                        "bbox": f"{CA_BOX},urn:ogc:def:crs:EPSG::4326"}, deadline)
    out = []
    for x in feats:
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


US_NAME = "US Coast Guard Local Notice to Mariners"
CA_NAME = "Canadian Coast Guard navigational warnings"


def _why(ex: Exception) -> str:
    """Why a source was not read, for the plan's reader."""
    cause = ex.__cause__ if isinstance(ex, RuntimeError) and ex.__cause__ else ex
    if isinstance(cause, urllib.error.HTTPError):
        return f"the server answered with HTTP error {cause.code}"
    if isinstance(cause, (TooSlow, TimeoutError)):
        return "the server responded too slowly"
    if isinstance(cause, (ValueError, KeyError)):
        return "the server's answer could not be read"
    return "the server could not be reached"


class Reading:
    """The notices, fetched in the background from the moment it is made, so a plan starts it first and
    asks for the result last (items). Daemon threads: one still waiting for a server never holds up the
    end of the plan. MAX_S after the start nothing more is asked or waited for; the files that came in
    are kept, so the next plan asks only for the rest."""

    def __init__(self, us: bool = True, ca: bool = True):
        self.deadline = time.monotonic() + MAX_S
        self._lock = threading.Lock()
        self._us: list[dict] = []
        self._ca: list[dict] = []
        self._files = self._read = 0           # US files listed, and read
        self._errors: dict[str, Exception] = {}
        self._done = {}
        for name, on, fn in ((US_NAME, us, self._read_us), (CA_NAME, ca, self._read_ca)):
            if on:
                self._done[name] = threading.Event()
                threading.Thread(target=self._run, args=(name, fn), daemon=True).start()

    def _run(self, name, fn) -> None:
        try:
            fn()
        except Exception as ex:
            with self._lock:
                self._errors.setdefault(name, ex)
        finally:
            self._done[name].set()

    def _read_ca(self) -> None:
        got = _ca_items(self.deadline)
        with self._lock:
            self._ca = got

    def _read_us(self) -> None:
        _prune()
        todo = _us_files(self.deadline)
        self._files = len(todo)

        def work():
            while True:
                with self._lock:
                    if not todo:
                        return
                    n = todo.pop(0)
                try:
                    got = _us_file_items(n, self.deadline)
                except Exception as ex:         # the other files are still read
                    with self._lock:
                        self._errors.setdefault(US_NAME, ex)
                    continue
                with self._lock:
                    self._us += got
                    self._read += 1
        ts = [threading.Thread(target=work, daemon=True) for _ in range(US_AT_ONCE)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

    def pending(self) -> bool:
        return time.monotonic() < self.deadline and not all(e.is_set() for e in self._done.values())

    def items(self) -> tuple[list[dict], list[str]]:
        """(the notices read, a line per source not read, or not read whole), waiting for those still
        coming in until MAX_S after the start."""
        failed = []
        for name, ev in self._done.items():
            in_time = ev.wait(max(0.0, self.deadline - time.monotonic()))
            with self._lock:
                ex = self._errors.get(name) or (None if in_time else TooSlow())
                part = name == US_NAME and self._read > 0
                count = f"{self._read} of {self._files}"
            if ex is None:
                continue
            what = f"only partly retrieved ({count} files)" if part else "not retrieved"
            failed.append(f"{name}: {what}, as {_why(ex)}. Check them before leaving.")
        with self._lock:
            return self._us + self._ca, failed


def _coords(c):
    if isinstance(c[0], (int, float)):
        yield c
    else:
        for z in c:
            yield from _coords(z)


def _parts(c):
    """The separate points, lines or rings of a GeoJSON geometry's coordinates, each a list of positions."""
    if isinstance(c[0], (int, float)):
        yield [c]
    elif isinstance(c[0][0], (int, float)):
        yield c
    else:
        for z in c:
            yield from _parts(z)


def _nearest(geom, P, kx):
    """(least nm from the track, the track point then) for a point, line or area. An area's holes are outside it;
    nothing lies between the separate parts of a notice. P: the track's points (x, y in nm, the point)."""
    c = geom["coordinates"]
    parts = [[(q[0] * kx, q[1] * 60) for q in part]
             for part in ([[q] for q in c] if geom["type"] == "MultiPoint" else _parts(c))]
    segs = [s for g in parts for s in (zip(g, g[1:]) if len(g) > 1 else [(g[0], g[0])])]
    area = geom["type"] in ("Polygon", "MultiPolygon")
    best = (1e9, None)
    for x, y, pt in P:
        d = 1e9
        for (ax, ay), (bx, by) in segs:
            dx, dy = bx - ax, by - ay
            L = dx * dx + dy * dy
            f = 0 if L == 0 else max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / L))
            d = min(d, math.hypot(x - ax - f * dx, y - ay - f * dy))
        if area and point_in_rings(y, x, parts):
            d = 0.0
        if d < best[0]:
            best = (d, pt)
    return best


def _dark(lat, lon, t) -> bool:
    sun = sun_times(lat, lon, t.astimezone(LOCAL_TZ).date())
    rise, sset = sun.sunrise, sun.sunset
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


def along_route(points: list[tuple[float, float, datetime]], us: bool = True, ca: bool = True,
                reading: Reading | None = None) -> tuple[list[str], list[str]]:
    """The notices for the passage (points: every step's lat, lon, time) and a note per source that failed.
    reading: the download started earlier (route.py, at the start of the plan); without it, made here."""
    if not points:
        return [], []
    la = [p[0] for p in points]
    lo = [p[1] for p in points]
    m = NEAR_NM / 60 + 0.02
    box = (min(la) - m, min(lo) - 2 * m, max(la) + m, max(lo) + 2 * m)
    items, failed = (reading or Reading(us, ca)).items()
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
