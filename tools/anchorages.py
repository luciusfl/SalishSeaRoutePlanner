"""Anchorages from the US Coast Pilot and the Canadian Sailing Directions, with shelter by wind
direction, for the trip plan.

Sources: US Coast Pilot 10, chapters 7 and 8 (US waters), and the CHS Sailing Directions PAC 201,
Juan de Fuca Strait and Strait of Georgia (Canadian waters, Juan de Fuca to Desolation Sound), and
PAC 202, Discovery Passage to Queen Charlotte Strait and West Coast of Vancouver Island. The PDFs are
downloaded from NOAA and the CHS into .cache/pilots/ (local only, not in git) and read into numbered
paragraphs, cached in .cache/coastpilot/<chapter>.json and .cache/sailingdirections_pac201.json and
_pac202.json (in git). The text is checked against the source monthly (Coast Pilot: each chapter's
size and date on NOAA's server; NOAA posts updates weekly) and yearly (the Sailing Directions: the
address on the CHS listing, which changes with each edition); a PDF is downloaded only when its text
has to be read again. Chapter ids: "7", "8", "PAC201-1" ... "PAC201-10", "PAC202-1" ...

Data: .cache/anchorages.json (kept in git; anchorages rarely change, refresh about once a year or
with a new Coast Pilot or Sailing Directions edition).
  - "anchorages": one record per anchorage, written by Claude from the paragraphs (`--extract`):
    position, depth, bottom, the wind sectors the text says it is sheltered from, fair in or exposed
    to, entrance depth, cautions, the quote and its paragraph. The wording of shelter varies too much
    to parse reliably, so these fields are written by hand. Canadian records ("country": "CA") give
    depths above chart datum (LLWLT), as the Canadian charts and tide predictions do.
  - Added by `--build` (curated fields are kept): "check" (quote still in the current paragraph,
    position in water, grid depth in US waters or the Canadian chart's depth, named bay on the chart,
    nearest charted anchorage) and "fetch_nm" (open water in 16 directions from the NOAA ENC land
    areas and the Canadian chart land).
  - "designated": the general, explosives and tug/barge anchorage areas charted in the ENC
    (33 CFR 110.230), for reference; these are for ships.

Rating for a forecast hour, wind V kn from direction D (the 8-point sector of D), in five steps:
great, good, acceptable (offered), not advised, unusable (not offered):
  avoid records are never offered;
  all-weather (landlocked) -> great (acceptable from 35 kn or gusts of 40 kn);
  D in exposed_to -> good under 10 kn, acceptable under 18, else not advised;
  D in sheltered_from -> great (acceptable from 35 kn or gusts of 40 kn);
  D in fair_from -> good under 10 kn, acceptable under 25, else not advised;
  fair-weather only, or an "indifferent" anchorage -> good under 10, acceptable under 15, else not advised;
  otherwise by fetch toward D: up to 1 nm great (acceptable from 35 kn or gusts of 40); up to 3 nm
  good under 15, acceptable under 25, else not advised; longer: good under 10, acceptable under 18,
  else not advised.
Public mooring buoys (.cache/mooring_buoys.json: Washington State Parks, BC Parks, Parks Canada)
lift each hour one step, when they take the boat (its length, and the wind, by the park's limits),
except not advised in 25 kn or more from open water (the seas are the danger, not the holding).
The worst hour of the window (default: from arrival for 12 h) is the rating.
Depth: a shelter stay lasts at least 6 h, so it includes a low water, and the actual tide runs
below the prediction with wind, pressure and river runoff (the largest historical negative residuals
in Puget Sound are about -3 ft). An anchorage is unusable (too shallow) when its depth (the
shallower of the text's and the depth grid's or chart's at the position) plus
the lowest predicted low water of the arrival day (and of the rest of the window, if it runs past
midnight) is less than draft + 4 ft, or when it dries. An entrance with a charted controlling depth
must have draft + 4 ft at the arrival tide, else the rating drops to acceptable ("wait for the tide").

CLI:
  uv run -m tools.anchorages --extract [--grep REGEX] [--which us|ca]   paragraphs about anchoring
  uv run -m tools.anchorages --build                       check positions and quotes, chart cross-check, fetch;
                                                           the mooring buoys too
  uv run -m tools.anchorages --buoys                       the mooring buoys only (State Parks list fetched again)
  uv run -m tools.anchorages --list                        all anchorages with sectors and check results
  uv run -m tools.anchorages --near LAT LON --time "2026-12-16 13:00" [--radius 8] [--hours 12]
"""
from __future__ import annotations

import argparse
import functools
import json
import math
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from . import boat as boat_mod
from .common import (SERVER_DOWN, CACHE_DIR, FT_PER_M, LOCAL_TZ, M_PER_NM, destination, distance_m, http_json, local_str,
                     position_link, parse_time, point_in_rings, utf8_console, M_PER_DEG_LAT)
from .services import NOAA_CHARTS

ROOT = Path(__file__).resolve().parent.parent
DATA = CACHE_DIR / "anchorages.json"
PILOTS = CACHE_DIR / "pilots"     # the PDFs as downloaded: local only (.gitignore), only their text is in git
# US Coast Pilot 10 by chapter, from NOAA (7: Strait of Juan de Fuca and Georgia, 8: Puget Sound)
CP_CHAPTERS = ("7", "8")
CP_URL = "https://nauticalcharts.noaa.gov/publications/coast-pilot/files/cp10/CPB10_C{0:0>2}_WEB.pdf"
# CHS Sailing Directions: the listing links the current PDF of each volume; a new edition, a new address
SD_LIST = "https://charts.gc.ca/publications/sailingdirections-instructionsnautiques-eng.html"
SD_LINK = r"https://waves-vagues\.dfo-mpo\.gc\.ca/library-bibliotheque/chs-shc-{vol}-eng-\d{{6}}-\d+\.pdf"
# the volumes read, with the title of their running header: PAC 201 to Desolation Sound, PAC 202 from
# Discovery Passage on (the Discovery Islands, Johnstone and Queen Charlotte Straits, the west coast)
SD_VOLUMES = {"PAC201": "Juan de Fuca Strait and Strait of Georgia",
              "PAC202": "Discovery Passage to Queen Charlotte Strait and West Coast of Vancouver Island"}


def sd_name(vol: str) -> str:
    """ "PAC201" -> "PAC 201", as the book is cited."""
    return f"{vol[:3]} {vol[3:]}"


def sd_family(vol: str) -> str:
    return f"sailingdirections_{vol.lower()}.json"
CHECK_SOURCES = False   # --build: check the text against NOAA and the CHS now, whatever its age
_checked: set[str] = set()
KEYWORDS = r"anchor|shelter|protect(ed|ion) from|refuge"
SECTORS = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
FETCH_DIRS = 16
FETCH_MAX_NM = 15
BOX = {"xmin": -125.0, "ymin": 46.9, "xmax": -122.0, "ymax": 49.1, "spatialReference": {"wkid": 4326}}
LIGHT_KN, STRONG_KN, GALE_KN = 10, 18, 35
GUST_KN = 40               # gusts this strong make even a sheltered anchorage marginal (dragging)
# with no land in the way, not advised from these gusts (the user, 2027-01-01): a spot exposed or for fair weather
# only, and one partly protected; each about 40 % over the mean wind that rules such a spot out
OPEN_GUST_KN, PART_GUST_KN = 25, 30
OFFERED = ("anchorage", "small_craft", "temporary", "tug", "indifferent", "buoys")


def sector(deg: float) -> str:
    return SECTORS[int(((deg % 360) + 22.5) // 45) % 8]


# ================================================================ Coast Pilot text

def _download(url: str) -> Path:
    """The PDF at url, in .cache/pilots/ under its own name; fetched unless a copy of the server's
    size is already there."""
    from .common import http_bytes, http_head, write_atomic
    PILOTS.mkdir(parents=True, exist_ok=True)
    f = PILOTS / url.rsplit("/", 1)[-1]
    size = http_head(url).get("Content-Length")
    if f.exists() and size and f.stat().st_size == int(size):
        return f
    print(f"downloading {url} ...", file=sys.stderr)
    data = http_bytes(url)
    write_atomic(f, data)
    return f


_parts: dict[str, list[str]] = {}       # family: the start times of its parts checked in this run


def _note_checked(family: str, started: str, parts: int = 1) -> None:
    """One part (a chapter) was checked against its source; once all `parts` of the family were, it
    is recorded in the fetch cycle, from the first check's start."""
    from .common import record_family
    done = _parts.setdefault(family, [])
    done.append(started)
    if len(done) == parts:
        record_family(family, min(done))


def coast_pilot(chapter: str) -> dict:
    """{"chapter", "edition", "url", "paragraphs": [{"n", "page", "text"}]} for one chapter, cached in
    .cache/coastpilot/<chapter>.json (in git). Checked against NOAA's PDF (its size and date) when
    the text is more than a month old or with --build, and read again from the PDF when that changed.
    If NOAA can't be reached, the text kept is used."""
    from . import common
    from .common import _now_iso, family_due, http_head
    cache = CACHE_DIR / "coastpilot" / f"{chapter}.json"
    d = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else None
    if d and common.PLAN and family_due("coastpilot/"):
        common.want_refresh("family", "coastpilot/")    # checked by the background download
        _used_due("coastpilot/")
    if d and not ((CHECK_SOURCES or (family_due("coastpilot/") and not common.PLAN)) and f"cp{chapter}" not in _checked):
        return d
    _checked.add(f"cp{chapter}")
    started = _now_iso()
    url = CP_URL.format(chapter)
    try:
        h = http_head(url)
        key = f"{url}|{h.get('Content-Length')}|{h.get('Last-Modified')}"
        if d and d.get("key") == key:
            _note_checked("coastpilot/", started, len(CP_CHAPTERS))
            return d
        pdf = _download(url)
    except Exception as ex:
        if d:
            print(f"Coast Pilot chapter {chapter} not checked ({str(ex)[:80]}): the text kept is used", file=sys.stderr)
            return d
        raise
    from pypdf import PdfReader
    pages = [p.extract_text() or "" for p in PdfReader(str(pdf)).pages]
    edition = None
    text, starts = "", []
    for i, pg in enumerate(pages):
        lines = []
        for ln in pg.splitlines():
            if "U.S. Coast Pilot 10, Chapter" in ln:           # running page header
                m = re.search(r"\d{1,2} [A-Z]{3} \d{4}", ln)
                edition = edition or (m.group(0) if m else None)
                continue
            lines.append(ln)
        starts.append((len(text), i + 1))
        text += "\n".join(lines) + "\n"
    text = re.sub(r"-\n(?=[a-z])", "-", text)                   # line-break hyphens
    text = re.sub(r"\s*\n\s*", " ", text)

    def page_at(pos):
        return max(p for s, p in starts if s <= pos)

    # paragraph markers "(n) " in sequence; a number missing from the text is skipped
    marks, pos, n = [], 0, 1
    while True:
        for k in range(n, n + 4):
            m = re.compile(rf"\({k}\)\s").search(text, pos, pos + 12000)
            if m:
                marks.append((k, m.start(), m.end()))
                pos, n = m.end(), k + 1
                break
        else:
            break
    paras = [{"n": k, "page": page_at(s), "text": text[e:nxt[1]].strip()}
             for (k, s, e), nxt in zip(marks, marks[1:] + [(None, len(text), None)])]
    d = {"key": key, "chapter": chapter, "edition": edition, "url": url, "pdf": pdf.name, "paragraphs": paras}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps(d, ensure_ascii=False, indent=0), encoding="utf-8")
    _note_checked("coastpilot/", started, len(CP_CHAPTERS))
    return d


def sailing_directions(vol: str = "PAC201") -> dict:
    """{"edition", "url", "chapters": {"1": [{"n", "page", "text"}], ...}} of a volume of the CHS
    Sailing Directions (SD_VOLUMES: PAC 201, PAC 202), cached in .cache/sailingdirections_<vol>.json
    (in git). Checked against the CHS listing when the text is more than a year old or with --build:
    a new edition has a new address, and is then downloaded (PAC 201 about 90 MB, PAC 202 about 34 MB,
    into .cache/pilots/) and read. If the CHS can't be reached, the text kept is used."""
    from . import common
    from .common import _now_iso, family_due, http_bytes, record_family
    fam, name = sd_family(vol), sd_name(vol)
    cache = CACHE_DIR / fam
    d = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else None
    if d and common.PLAN and family_due(fam):
        common.want_refresh("family", fam)               # checked by the background download
        _used_due(fam)
    if d and not ((CHECK_SOURCES or (family_due(fam) and not common.PLAN)) and "sd" + vol not in _checked):
        return d
    _checked.add("sd" + vol)
    started = _now_iso()
    try:
        page = http_bytes(SD_LIST).decode("utf-8", "replace")
        m = re.search(SD_LINK.format(vol=vol), page)
        if not m:
            raise RuntimeError(f"no {name} link on {SD_LIST}")
        url = m.group(0)
        if d and d.get("url") == url:
            record_family(fam, started)
            return d
        pdf = _download(url)
        for old in PILOTS.glob(f"chs-shc-{vol}-*.pdf"):     # a former edition: its text is replaced now
            if old != pdf:
                old.unlink()
    except Exception as ex:
        if d:
            print(f"Sailing Directions {name} not checked ({str(ex)[:80]}): the text kept is used", file=sys.stderr)
            return d
        raise
    key = url
    from pypdf import PdfReader

    def columns(page) -> str:
        """The page's text, left column first: pypdf alone sometimes reads the right column first."""
        w, out, cur = float(page.mediabox.width), ([], []), [0]

        def visit(text, cm, tm, font, size):
            if text.strip():
                cur[0] = 0 if tm[4] * cm[0] + cm[4] < w / 2 else 1
            out[cur[0]].append(text)
        page.extract_text(visitor_text=visit)
        return "".join(out[0]) + "\n" + "".join(out[1])

    reader = PdfReader(str(pdf))
    edition = (re.search(r"\b(20\d\d/\d\d)\b", reader.pages[0].extract_text() or "") or [None, None])[1]
    title = f"{name}: {SD_VOLUMES[vol]}"
    head = re.compile(rf"^(?:(\d+)-(\d+)\s+)?{title}(?:\s+(\d+)-(\d+))?\s*$")
    texts: dict[str, list[tuple[str, str]]] = {}         # chapter -> [(page label, text of the page)]
    for page in reader.pages:
        plain, label = page.extract_text() or "", None
        first = re.match(r"\s*Chapter (\d+)\n", plain)       # a chapter's first page has no running header
        if first:
            label = f"{first.group(1)}-1"
        for ln in plain.splitlines():
            m = head.match(ln.strip())
            if m:
                c, p = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                label = f"{c}-{p}" if c else None
                break
        if not label:                                      # front matter, appendices, index
            continue
        lines = []
        for i, ln in enumerate(columns(page).splitlines()):
            ln = ln.replace(title, "")
            if (first and i == 0) or re.match(r"^\s*(CHAPTER \d+:.*|Chapter \d+|\d+-\d+)\s*$", ln):
                continue
            lines.append(ln)
        texts.setdefault(label.split("-")[0], []).append((label, "\n".join(lines) + "\n"))
    chapters = {}
    for ch, pgs in texts.items():
        text, starts = "", []
        for label, t in pgs:
            starts.append((len(text), label))
            text += t
        # paragraph markers: a line starting with the next paragraph number (1, 2, ... in each chapter)
        marks, pos, n = [], 0, 1
        while True:
            for k in range(n, n + 4):
                m = re.compile(rf"(?m)^{k} (?=\S)").search(text, pos, pos + 12000)
                if m:
                    marks.append((k, m.start(), m.end()))
                    pos, n = m.end(), k + 1
                    break
            else:
                break

        def page_at(p):
            return max((s, lab) for s, lab in starts if s <= p)[1]

        paras = []
        for (k, s, e), nxt in zip(marks, marks[1:] + [(None, len(text), None)]):
            t = re.sub(r"-\n(?=[a-z])", "-", text[e:nxt[1]])
            paras.append({"n": k, "page": page_at(s), "text": re.sub(r"\s*\n\s*", " ", t).strip()})
        chapters[ch] = paras
    d = {"key": key, "edition": edition, "pdf": pdf.name, "url": url, "chapters": chapters}
    cache.write_text(json.dumps(d, ensure_ascii=False, indent=0), encoding="utf-8")
    record_family(fam, started)
    return d


def chapter_ids() -> list[str]:
    """Every chapter the anchorage records can quote: "7", "8" (US Coast Pilot 10), "PAC201-1" …
    "PAC201-10" and "PAC202-1" … (CHS Sailing Directions)."""
    return list(CP_CHAPTERS) + [f"{v}-{c}" for v in SD_VOLUMES for c in sailing_directions(v)["chapters"]]


def paragraphs(chapter: str) -> tuple[list[dict], str | None]:
    """(paragraphs, edition) of one chapter id (see chapter_ids)."""
    if chapter.startswith("PAC"):
        vol, c = chapter.split("-", 1)
        sd = sailing_directions(vol)
        return sd["chapters"].get(c, []), sd["edition"]
    cp = coast_pilot(chapter)
    return cp["paragraphs"], cp["edition"]


def source_label(src: dict, page=None) -> str:
    """How a record's source is cited in the plan: "Coast Pilot ch 7 (58), p. 12" or
    "PAC 201 ch 6 (718), p. 6-66" (PAC 202 likewise)."""
    ch = src.get("chapter")
    if not ch:                                     # a park's buoys: its owner's list
        return src.get("doc", "")
    doc = f"{sd_name(ch.split('-', 1)[0])} ch {ch.split('-', 1)[1]}" if ch.startswith("PAC") else f"Coast Pilot ch {ch}"
    return f"{doc} ({src['para']})" + (f", p. {page}" if page else "")


def _doc(r: dict) -> str:
    """The book a record quotes, for the plan's wording."""
    ch = r["source"].get("chapter")
    if not ch:
        return r["source"].get("doc", "park")
    return "Sailing Directions" if ch.startswith("PAC") else "Coast Pilot"


def find_paragraphs(pattern: str = KEYWORDS, which: str = "all") -> list[dict]:
    """Paragraphs matching pattern; which = "all", "us" (Coast Pilot) or "ca" (the Sailing Directions)."""
    out = []
    for ch in chapter_ids():
        if which == "us" and ch.startswith("PAC") or which == "ca" and not ch.startswith("PAC"):
            continue
        paras, ed = paragraphs(ch)
        out += [{**p, "chapter": ch, "edition": ed} for p in paras if re.search(pattern, p["text"], re.I)]
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def check_bridge_quotes() -> list[str]:
    """The quotes of .cache/bridges.json and .cache/passes.json (written by hand, like the anchorage
    records) that are no longer in their pilot paragraph: "file id: chapter ¶n" each, to review by hand."""
    from .common import record_path, records
    path, passes = record_path("bridges"), record_path("passes")
    if not path.exists():
        return []
    paras = {}
    for ch in chapter_ids():
        ps, _ = paragraphs(ch)
        paras[ch] = {p["n"]: p["text"] for p in ps}
    out = []
    for b in records("bridges"):
        for src in b["sources"]:
            text = paras.get(src["chapter"], {}).get(src["para"])
            if not text or _norm(src["quote"]) not in _norm(text):
                out.append(f"bridges.json {b['id']}: {src['chapter']} ¶{src['para']}")
    for p in records("passes"):
        for c in p.get("cautions", []):
            src = c["source"]
            if src["doc"] == "local":              # the planner's own note: no pilot paragraph to check
                continue
            text = paras.get(src["chapter"], {}).get(src["para"])
            if not text or _norm(c["quote"]) not in _norm(text):
                out.append(f"passes.json {p['name']}: {src['chapter']} ¶{src['para']}")
    from .common import record_fetch
    for f in (path, passes):                       # checked: every quote still in the pilot
        if f.exists() and not any(m.startswith(f.name + " ") for m in out):
            record_fetch(f)
    REVIEW_FILE.parent.mkdir(parents=True, exist_ok=True)
    REVIEW_FILE.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return out


REVIEW_FILE = CACHE_DIR / "busy" / "records_to_review.json"   # local: the quotes the last check did not find


def records_to_review() -> list[str]:
    """The hand-written bridge and pass records whose quote the last check (check_bridge_quotes, run by
    the background download when due) did not find in the pilot text: to correct by hand."""
    try:
        return json.loads(REVIEW_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


# ================================================================ chart data (NOAA ENC)

def _enc_layer(svc: str, suffix: str) -> int | None:
    from .depth import ENC
    from .common import cached_json
    meta = cached_json(f"enc_layers/{svc}.json", f"{ENC}/{svc}/MapServer", {"f": "json"}, max_age_days=30)
    for l in meta["layers"]:
        if l["name"].endswith(suffix) and not l.get("subLayerIds"):
            return l["id"]
    return None


def _enc_query(svc: str, suffix: str, geom: dict, gtype: str, offset: float | None = None,
               any_age: bool = False) -> list[dict]:
    from .depth import ENC
    lid = _enc_layer(svc, suffix)
    if lid is None:
        return []
    out, start = [], 0
    while True:
        p = {"geometry": json.dumps(geom), "geometryType": gtype, "inSR": 4326, "outSR": 4326,
             "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "returnGeometry": "true",
             "resultOffset": start, "resultRecordCount": 1000, "f": "json"}
        if offset:
            p["maxAllowableOffset"] = offset
        d = NOAA_CHARTS.query(f"{ENC}/{svc}/MapServer/{lid}/query", p, any_age=any_age)
        if "error" in d:
            raise RuntimeError(f"{svc} {suffix}: {d['error']}")
        fs = d.get("features", [])
        out += fs
        start += len(fs)
        if not d.get("exceededTransferLimit") or not fs:
            return out


OUTLINE_TILE_DEG = {"Land_Area": 0.25, "Coverage_area": 1.0}   # fixed squares, so every route reuses them
OUTLINE_SQUARES_KEPT = 128   # the outline squares kept in memory during a run (a plan meets about 40)


def _enc_tiled(svc: str, suffix: str, south: float, west: float, north: float, east: float,
               offset: float | None = None) -> list[dict]:
    """The features of a layer meeting the box, asked in fixed squares of OUTLINE_TILE_DEG (aligned on
    whole multiples), each kept whatever NOAA's chart updates (any_age): a later route through the same
    water asks nothing. A feature reaching into several squares comes once (by its OBJECTID)."""
    t = OUTLINE_TILE_DEG.get(suffix, 0.25)
    out, seen = [], set()
    for i in range(math.floor(south / t), math.ceil(north / t)):
        for j in range(math.floor(west / t), math.ceil(east / t)):
            for f in _enc_square(svc, suffix, i, j, t, offset):
                a = f.get("attributes") or {}
                k = a.get("OBJECTID") or a.get("objectid") or json.dumps(f.get("geometry"))[:300]
                if k in seen:
                    continue
                seen.add(k)
                out.append(f)
    return out


@functools.lru_cache(maxsize=OUTLINE_SQUARES_KEPT)
def _enc_square(svc: str, suffix: str, i: int, j: int, t: float, offset: float | None) -> tuple:
    """One square of _enc_tiled, kept in memory for the run: the land rasters of a plan (the anchorages',
    the marinas' and the stations' distances by water) meet the same squares, each read from the
    answer store once."""
    env = {"xmin": j * t, "ymin": i * t, "xmax": (j + 1) * t, "ymax": (i + 1) * t, "spatialReference": {"wkid": 4326}}
    return tuple(_enc_query(svc, suffix, env, "esriGeometryEnvelope", offset, any_age=True))



def charted_anchorages() -> list[dict]:
    """Anchorage points (anchor symbols) and areas in the NOAA ENC, Salish Sea, all scales."""
    out = []
    for svc in ("enc_harbour", "enc_approach", "enc_coastal", "enc_general"):
        for suffix in ("Anchorage_Area_point", "Anchor_Berth_point", "Anchorage_Area", "Anchor_Berth_area"):
            for f in _enc_query(svc, suffix, BOX, "esriGeometryEnvelope", 0.0002):
                a, g = f["attributes"], f.get("geometry") or {}
                item = {"name": a.get("OBJNAM"), "category": (a.get("CATACH") or "").strip().replace("unristricted", "unrestricted"),
                        "info": a.get("INFORM"), "cell": a.get("DSNM"), "scale": svc.split("_")[1]}
                if "x" in g:
                    item.update(lat=round(g["y"], 5), lon=round(g["x"], 5))
                elif g.get("rings"):
                    item["rings"] = g["rings"]
                    r = g["rings"][0]
                    item.update(lat=round(sum(p[1] for p in r) / len(r), 5), lon=round(sum(p[0] for p in r) / len(r), 5))
                else:
                    continue
                out.append(item)
    return out


NAMED_WATERS_MAX_AGE_DAYS = 365   # the charts' names for bays and passages hardly ever change


def named_waters() -> list[dict]:
    """Named bays, coves and passages (ENC sea areas), cached in .cache/enc_named_waters.json (in git)
    and fetched again when the file is older than NAMED_WATERS_MAX_AGE_DAYS (by its modification
    time); if that fails (offline, server down), the old file is used."""
    import time
    path = CACHE_DIR / "enc_named_waters.json"
    from .common import is_fresh, record_fetch
    if is_fresh(path, NAMED_WATERS_MAX_AGE_DAYS):     # age from .cache/fetch_cycle.json (the file is in git)
        return json.loads(path.read_text(encoding="utf-8"))
    try:
        out = []
        for svc in ("enc_harbour", "enc_coastal"):
            for f in _enc_query(svc, "Sea_Area_Named_Water_Area", BOX, "esriGeometryEnvelope", 0.0003):
                n = f["attributes"].get("OBJNAM")
                if n and f.get("geometry", {}).get("rings"):
                    out.append({"name": n, "scale": svc.split("_")[1], "rings": f["geometry"]["rings"]})
        if not out:
            raise RuntimeError("ENC Direct returned no named waters")
    except Exception:
        if path.exists():
            from .common import fetched_at, stale_used
            stale_used("the charted names of bays and channels (US charts)", fetched_at(path), "NOAA chart server")
            return json.loads(path.read_text(encoding="utf-8"))
        raise
    path.write_text(json.dumps(out), encoding="utf-8")
    record_fetch(path, NAMED_WATERS_MAX_AGE_DAYS)
    return out


def fetch_nm(lat: float, lon: float) -> list[float | None]:
    """Open-water distance (nm) from the point toward 0°, 22.5°, ... (the direction a wind from
    there blows across), to the first land in the ENC (harbour scale within 3 nm, coastal beyond),
    or in the Canadian chart land (chs.py), whichever comes first."""
    import numpy as np
    c = math.cos(math.radians(lat))
    segs = []
    for svc, r_nm, off in (("enc_harbour", 3, 0.0002), ("enc_coastal", FETCH_MAX_NM, 0.001)):
        d = r_nm / 60
        env = {"xmin": lon - d / c, "ymin": lat - d, "xmax": lon + d / c, "ymax": lat + d, "spatialReference": {"wkid": 4326}}
        for f in _enc_query(svc, "Land_Area", env, "esriGeometryEnvelope", off):
            for ring in (f.get("geometry") or {}).get("rings", []):
                pts = np.array(ring, dtype=float)
                xy = np.column_stack(((pts[:, 0] - lon) * 60 * c, (pts[:, 1] - lat) * 60))   # nm, local plane
                segs.append(np.column_stack((xy[:-1], xy[1:])))
    canada = _chs_fetch_nm(lat, lon)
    if not segs and canada is None:
        return [None] * FETCH_DIRS
    if segs:
        S = np.vstack(segs)
        ax, ay, bx, by = S[:, 0], S[:, 1], S[:, 2], S[:, 3]
    out = []
    for i in range(FETCH_DIRS):
        best = FETCH_MAX_NM
        if segs:
            th = math.radians(i * 360 / FETCH_DIRS)
            dx, dy = math.sin(th), math.cos(th)
            ex, ey = bx - ax, by - ay
            den = dx * ey - dy * ex
            with np.errstate(divide="ignore", invalid="ignore"):
                t = (ax * ey - ay * ex) / den          # distance along the ray
                u = (ax * dy - ay * dx) / den          # position along the segment
            ok = (np.abs(den) > 1e-12) & (t > 0) & (u >= 0) & (u <= 1)
            if ok.any():
                best = min(best, float(t[ok].min()))
        if canada is not None:
            best = min(best, canada[i])
        out.append(round(best, 2))
    return out


def _chs_fetch_nm(lat: float, lon: float) -> list[float] | None:
    """Open-water distance (nm) per direction to the first Canadian chart land, along rays sampled
    every 25 m (the tiles' cell); None where the rays meet no Canadian chart at all. Only land
    stops a ray: "no Canadian chart" is US water near the border, or inland."""
    import numpy as np
    from . import chs
    step_nm = 25 / M_PER_NM
    t = np.arange(1, int(FETCH_MAX_NM / step_nm) + 1) * step_nm
    th = np.radians(np.arange(FETCH_DIRS) * 360 / FETCH_DIRS)
    c = math.cos(math.radians(lat))
    lats = lat + np.outer(np.cos(th), t) / 60
    lons = lon + np.outer(np.sin(th), t) / 60 / c
    cls = chs.classes(lats, lons)
    if not ((cls == chs.WATER) | (cls == chs.LAND)).any():
        return None
    # where a NOAA chart covers, its land rules (fetch_nm's rays): the Canadian charts draw the
    # US side near the border on coarser scales
    d = FETCH_MAX_NM / 60 + 0.01
    s, w, n, e = lat - d, lon - d / c, lat + d, lon + d / c
    nr = nc = 600
    cov = noaa_coverage(s, w, n, e, nr, nc)
    r = np.clip(((n - lats) / (n - s) * nr).astype(int), 0, nr - 1)
    k = np.clip(((lons - w) / (e - w) * nc).astype(int), 0, nc - 1)
    land = (cls == chs.LAND) & ~cov[r, k]
    return [float(t[row.argmax()]) if row.any() else float(FETCH_MAX_NM) for row in land]


# ================================================================ reachable by water

WATER_CELL_M = 50          # land raster cell for the water distance (m)


def noaa_coverage(south: float, west: float, north: float, east: float, nr: int, nc: int,
                  scales: tuple[str, ...] = ("enc_harbour", "enc_approach", "enc_coastal")):
    """Where a NOAA chart of the given scales covers (its coverage area), on a raster of the box
    with its top-left corner at (north, west), nr x nc cells: bool array."""
    import numpy as np
    from PIL import Image, ImageDraw
    from . import chs
    dlat, dlon = (north - south) / nr, (east - west) / nc
    env = {"xmin": west, "ymin": south, "xmax": east, "ymax": north, "spatialReference": {"wkid": 4326}}
    cov = Image.new("1", (nc, nr), 0)
    cd = ImageDraw.Draw(cov)
    for svc in scales:
        for f in _enc_tiled(svc, "Coverage_area", south, west, north, east, 0.0002):
            if "no coverage" not in str(f["attributes"].get("CATCOV", "")):
                chs._draw(cd, f.get("geometry") or {}, lambda lo, la: ((lo - west) / dlon, (north - la) / dlat))
    return np.array(cov, dtype=bool)


def land_raster(south: float, west: float, north: float, east: float,
                scales: tuple[str, ...] = ("enc_harbour", "enc_approach", "enc_coastal"),
                cell_m: float = WATER_CELL_M):
    """Land raster of a box at cell_m (square cells): (mask[row, col] True on land,
    to_cell(lat, lon) -> (row, col), rows, cols).
    Land: the NOAA ENC land areas of the given scales. In the region of the Canadian chart land
    (chs.py), the NOAA land counts only inside the NOAA charts' coverage (a US coastal chart draws
    the Canadian islands roughly, outside its coverage, and that closes Active Pass), and outside
    it the Canadian chart land at each cell's centre counts instead; a cell that no chart covers,
    NOAA or Canadian, counts as land: inland, beyond every chart."""
    import numpy as np
    from PIL import Image, ImageDraw
    from . import chs
    c = math.cos(math.radians((south + north) / 2))
    dlat = cell_m / (M_PER_NM * 60)
    dlon = dlat / c
    nr, nc = int((north - south) / dlat) + 1, int((east - west) / dlon) + 1
    env = {"xmin": west, "ymin": south, "xmax": east, "ymax": north, "spatialReference": {"wkid": 4326}}
    def to_cell(la, lo):
        return int((north - la) / dlat), int((lo - west) / dlon)
    img = Image.new("1", (nc, nr), 0)
    draw = ImageDraw.Draw(img)
    for svc in scales:
        for f in _enc_tiled(svc, "Land_Area", south, west, north, east, 0.0002):
            for ring in (f.get("geometry") or {}).get("rings", []):
                pts = [(x, y) for y, x in (to_cell(la, lo) for lo, la in ring)]
                if len(pts) > 2:
                    draw.polygon(pts, fill=1)
    mask = np.array(img, dtype=bool)
    # the raster's own extent: nr x nc cells of dlat x dlon from the top-left corner
    cls = chs.grid_classes(south, west, north, east, nr, nc, dlat, dlon)
    if cls is not None:
        cov = noaa_coverage(north - nr * dlat, west, north, west + nc * dlon, nr, nc, scales)
        canada = cls != chs.UNKNOWN
        mask = np.where(canada & ~cov, (cls == chs.LAND) | (cls == chs.NO_CHART), mask)
    return mask, to_cell, nr, nc


def _land_mask(lat: float, lon: float, r_nm: float):
    """Land raster of the square r_nm around a point."""
    d = r_nm / 60
    c = math.cos(math.radians(lat))
    return land_raster(lat - d, lon - d / c, lat + d, lon + d / c)


SQUEEZE_CELLS = 2          # an entrance narrower than the raster: cross up to this many land cells...
SQUEEZE_NM = 1.0           # ...within this distance of the anchorage, and only if no open path exists


def water_distance(lat: float, lon: float, track: list[tuple[float, float, datetime]], max_nm: float,
                   land=None):
    """Shortest distance by water (nm) from the anchorage to the track, and the track index where
    it joins; None if the track can't be reached by water within max_nm (land in between).
    Land: ENC harbour, approach and coastal scale land areas, rasterized at WATER_CELL_M. An A* search
    toward the track (the straight-line distance to its nearest cell as the guide).
    Entrances narrower than about two cells (Mats Mats, Fletcher Bay) close up in the raster:
    when no open path exists, a second search may cross up to SQUEEZE_CELLS land cells within
    SQUEEZE_NM of the anchorage. Every Coast Pilot anchorage has an entrance, so this finds it
    and does not open a route through a large island. land: a land_raster() that covers the
    anchorage and the track within max_nm (shared by all anchorages of a route), else one is
    fetched around the anchorage."""
    import heapq
    near = [(i, p) for i, p in enumerate(track) if distance_m(lat, lon, p[0], p[1]) / M_PER_NM <= max_nm]
    if not near:
        return None
    mask, to_cell, nr, nc = land if land is not None else _land_mask(lat, lon, max_nm + 0.3)
    targets = {}
    for i, (la, lo, _) in near:
        r, c = to_cell(la, lo)
        if 0 <= r < nr and 0 <= c < nc:
            targets.setdefault((r, c), i)
    r0, c0 = to_cell(lat, lon)
    # the anchorage may sit in a land cell next to the shore: start from the nearest water cell
    if mask[r0, c0]:
        cand = [(abs(dr) + abs(dc), r0 + dr, c0 + dc) for dr in range(-3, 4) for dc in range(-3, 4)
                if 0 <= r0 + dr < nr and 0 <= c0 + dc < nc and not mask[r0 + dr, c0 + dc]]
        if not cand:
            return None
        _, r0, c0 = min(cand)
    step = WATER_CELL_M / M_PER_NM
    limit = max_nm / step
    sq_r2 = (SQUEEZE_NM / step) ** 2
    # A* on flat cell numbers (row * nc + col) and a bytes mask (numpy element access in this loop
    # costs several times the search itself), guided by the straight-line distance to the nearest
    # track cell: the same shortest way as a full search, found without spreading out in a circle,
    # and a cell that can't reach the track within the limit is not looked at.
    import numpy as np
    land_b = mask.tobytes() if mask.dtype == bool else mask.astype(bool).tobytes()
    goal = {r * nc + c: i for (r, c), i in targets.items()}
    k_lim = int(limit) + 2
    wr0, wr1 = max(0, r0 - k_lim), min(nr, r0 + k_lim + 1)
    wc0, wc1 = max(0, c0 - k_lim), min(nc, c0 + k_lim + 1)
    W = wc1 - wc0
    tr = np.array([r for r, c in targets], dtype=np.float32)
    tc = np.array([c for r, c in targets], dtype=np.float32)
    rows = np.arange(wr0, wr1, dtype=np.float32)[:, None]
    hgrid = np.full((wr1 - wr0, W), np.inf, dtype=np.float32)
    cols = np.arange(wc0, wc1, dtype=np.float32)[None, :]
    for i in range(0, len(tr), 64):            # in chunks: window x targets would be large
        d2 = (rows[..., None] - tr[i:i + 64]) ** 2 + (cols[..., None] - tc[i:i + 64]) ** 2
        np.minimum(hgrid, np.sqrt(d2.min(axis=2)), out=hgrid)
    hgrid *= 0.9999                            # under the step costs (a diagonal costs 1.4142)
    h = hgrid.ravel().tolist()
    moves = [(-1, 0, 1.0), (1, 0, 1.0), (0, -1, 1.0), (0, 1, 1.0),
             (-1, -1, 1.4142), (-1, 1, 1.4142), (1, -1, 1.4142), (1, 1, 1.4142)]

    def search(squeeze: int):
        layers = squeeze + 1                   # state = cell * layers + land cells crossed
        c_start = r0 * nc + c0
        dist = {c_start * layers: 0.0}
        heap = [(h[(r0 - wr0) * W + c0 - wc0], 0.0, c_start, 0)]
        pop, push, get = heapq.heappop, heapq.heappush, dist.get
        while heap:
            _, dd, cell, k = pop(heap)
            if dd > get(cell * layers + k, 1e18):
                continue
            if cell in goal:
                return round(dd * step, 1), goal[cell]
            r, c = divmod(cell, nc)
            for dr, dc, w in moves:
                rr, cc = r + dr, c + dc
                if rr < wr0 or rr >= wr1 or cc < wc0 or cc >= wc1:
                    continue                   # outside the window: farther than the limit
                nd = dd + w
                f = nd + h[(rr - wr0) * W + cc - wc0]
                if f > limit:
                    continue
                n = rr * nc + cc
                kk = k
                # track cells count as water even where the line runs close to shore
                if land_b[n] and n not in goal:
                    if k >= squeeze or (rr - r0) ** 2 + (cc - c0) ** 2 > sq_r2:
                        continue
                    kk = k + 1
                key = n * layers + kk
                if nd < get(key, 1e18):
                    dist[key] = nd
                    push(heap, (f, nd, n, kk))
        return None

    return search(0) or search(SQUEEZE_CELLS)


PASS_TRACK_M = 150         # a track point this close to a pass's area goes through it (as route.py's PASS_NEAR_M)


def lattice_distances(points: list, cand: list[dict], radius_nm: float) -> dict:
    """{anchorage id: (nm by water to the track, track index where it joins) or None (not within
    radius_nm by water)} for the anchorages the path finder's 75 m lattice holds: each from its own
    distance map (stationmap.distance_field, kept), on the painted tiles' water with the narrow passes
    the track does not take closed (pass_closures), but the one the anchorage lies in open. A track point
    counts from the nearest reached cell within TRACK_SNAP_CELLS (the track runs close to shore where a
    75 m cell is land). An anchorage the lattice doesn't hold (no painted tile, or no water within
    stationmap.SNAP_M) is left out, for water_distance."""
    import numpy as np
    from . import pathfinder as pf, stationmap as sm
    if not cand:
        return {}
    lats = [p[0] for p in points] + [r["lat"] for r in cand]
    lons = [p[1] for p in points] + [r["lon"] for r in cand]
    d = (radius_nm + 0.5) / 60
    c = math.cos(math.radians(sum(lats) / len(lats)))
    try:
        grid = pf.Grid.around(min(lats) - d, min(lons) - d / c, max(lats) + d, max(lons) + d / c)
    except LookupError:
        return {}
    water = sm.water_window(grid)
    if not water.any():
        return {}
    closures = pass_closures(points, (~water, grid.cell, grid.nrow, grid.ncol), cell_m=sm.CELL_M)
    reach_m = radius_nm * M_PER_NM
    k = math.ceil(reach_m / sm.CELL_M) + 2
    out = {}

    def one(r):
        # the anchorage's own window (its reach around it), with the passes it doesn't lie in closed
        y, x = grid.cell(r["lat"], r["lon"])
        a0, a1 = max(0, y - k), min(grid.nrow, y + k + 1)
        b0, b1 = max(0, x - k), min(grid.ncol, x + k + 1)
        if a0 >= a1 or b0 >= b1:
            return r["id"], False
        wg = pf.Grid(grid.r0 + a0, grid.c0 + b0, a1 - a0, b1 - b0, sm.CELL_M)
        w = water[a0:a1, b0:b1].copy()
        shut = [i for i, (p, m) in enumerate(closures)
                if not _in_pass(r["lat"], r["lon"], p) and m[a0:a1, b0:b1].any()]
        for i in shut:
            w &= ~closures[i][1][a0:a1, b0:b1]
        names = ",".join(sorted(str(closures[i][0].get("name")) for i in shut))
        got = sm.distance_field(f"{r['id']}|closed:{names}", r["lat"], r["lon"], reach_m, w, wg)
        if got is None or got[1] is None:
            return r["id"], False
        sub, dist = got
        best = None
        for i, (la, lo, _) in enumerate(points):
            if distance_m(la, lo, r["lat"], r["lon"]) > reach_m:
                continue
            y, x = sub.cell(la, lo)
            a0, a1 = max(0, y - TRACK_SNAP_CELLS), min(sub.nrow, y + TRACK_SNAP_CELLS + 1)
            b0, b1 = max(0, x - TRACK_SNAP_CELLS), min(sub.ncol, x + TRACK_SNAP_CELLS + 1)
            if a0 >= a1 or b0 >= b1:
                continue
            win = dist[a0:a1, b0:b1]
            if not np.isfinite(win).any():
                continue
            yy, xx = np.mgrid[a0:a1, b0:b1]
            tot = win + np.hypot(yy - y, xx - x) * sm.CELL_M      # from the track point to that cell
            m = float(tot.min())
            if best is None or m < best[0]:
                best = (m, i)
        if best is None or best[0] > reach_m:
            return r["id"], None
        return r["id"], (round(best[0] / M_PER_NM, 1), best[1])

    with ThreadPoolExecutor(max_workers=4) as ex:
        for rid, v in ex.map(one, cand):
            if v is not False:
                out[rid] = v
    return out


TRACK_SNAP_CELLS = 2       # a track point reaches the water cells this near it (150 m)


def _in_pass(lat: float, lon: float, p: dict, near_m: float = 0.0) -> bool:
    """The point lies in the narrow pass p (gates.narrow_passes): within its gate's radius of the
    station, or in its area (within near_m of it)."""
    if "radius_m" in p:
        return distance_m(lat, lon, p["lat"], p["lon"]) <= p["radius_m"]
    from .common import point_in_rings
    if any(point_in_rings(lat, lon, a) for a in p["areas"]):
        return True
    if near_m <= 0:
        return False
    from .common import off_rings_m
    return any(off_rings_m(lat, lon, a) <= near_m for a in p["areas"])


def pass_closures(points: list, land, cell_m: float = WATER_CELL_M) -> list[tuple[dict, "object"]]:
    """The narrow passes (gates.narrow_passes) the track does not go through, each with its cells on
    the land raster: (pass, mask). On the way by water to an anchorage these count as land, so an
    anchorage is offered only where the boat gets to it without a tidal pass the route does not take
    itself (Herring Bay, Ruxton Island, through Gabriola Passage from the Strait of Georgia): such a
    pass is run at slack, by local knowledge, not in a hurry for shelter. A gate's cells are those
    within its radius of the station; an area's, those inside it (with every cell its edge touches)."""
    import numpy as np
    from PIL import Image, ImageDraw
    from .gates import narrow_passes
    mask, to_cell, nr, nc = land
    lats = [q[0] for q in points]
    lons = [q[1] for q in points]
    out = []
    for p in narrow_passes():
        if "radius_m" in p:
            pad = p["radius_m"] / M_PER_DEG_LAT + 0.01
            if not (min(lats) - 5 / 60 - pad <= p["lat"] <= max(lats) + 5 / 60 + pad):
                continue
        if any(_in_pass(la, lo, p, PASS_TRACK_M) for la, lo in zip(lats, lons)):
            continue                               # the route goes through it: the way to shelter may too
        m = np.zeros((nr, nc), dtype=bool)
        if "radius_m" in p:
            r0, c0 = to_cell(p["lat"], p["lon"])
            k = int(p["radius_m"] / cell_m) + 1
            rr, cc = np.mgrid[-k:k + 1, -k:k + 1]
            inside = (rr ** 2 + cc ** 2) * cell_m ** 2 <= p["radius_m"] ** 2
            rr, cc = rr[inside] + r0, cc[inside] + c0
            ok = (rr >= 0) & (rr < nr) & (cc >= 0) & (cc < nc)
            m[rr[ok], cc[ok]] = True
        else:
            img = Image.new("1", (nc, nr), 0)
            draw = ImageDraw.Draw(img)
            for a in p["areas"]:
                for ring in a:
                    pts = [(c, r) for r, c in (to_cell(la, lo) for lo, la in ring)]
                    if len(pts) > 2:
                        draw.polygon(pts, fill=1, outline=1)
            m = np.array(img, dtype=bool)
        if m.any():
            out.append((p, m))
    return out


# ================================================================ build

def load() -> dict:
    return json.loads(DATA.read_text(encoding="utf-8"))


def build() -> dict:
    """Check every record and add chart cross-check, grid depth and fetch; keeps curated fields."""
    from .depth import bluetopo_elevations, ncei_elevations
    from .tides import datums
    data = load()
    recs = data["anchorages"]
    from . import chs
    paras, editions = {}, {}
    for ch in chapter_ids():
        ps, editions[ch] = paragraphs(ch)
        paras[ch] = {p["n"]: p for p in ps}
    charted = charted_anchorages()
    waters = named_waters()
    us = [i for i, r in enumerate(recs) if r.get("country") != "CA"]
    elev = [(None, None)] * len(recs)             # NCEI and BlueTopo stop at the border
    pts = [(recs[i]["lat"], recs[i]["lon"]) for i in us]
    try:
        for i, e in zip(us, ncei_elevations(pts)):
            elev[i] = (e, "NCEI")
    except SERVER_DOWN as ex:                      # NCEI down (it answers 503 now and then): BlueTopo for all
        print(f"NCEI failed ({ex}); using BlueTopo", file=sys.stderr)
    missing = [i for i in us if elev[i][0] is None]
    if missing:                                    # NCEI has gaps (e.g. most of the San Juan Islands)
        for i, e in zip(missing, bluetopo_elevations([(recs[i]["lat"], recs[i]["lon"]) for i in missing])):
            elev[i] = (e, "BlueTopo")

    def one(args):
        r, (e, grid_src) = args
        chk = {}
        p = paras[r["source"]["chapter"]].get(r["source"]["para"])
        chk["quote_found"] = bool(p and _norm(r["quote"]) in _norm(p["text"]))
        chk["page"] = p["page"] if p else None
        chk["edition"] = editions[r["source"]["chapter"]]
        inside = sorted({w["name"] for w in waters if point_in_rings(r["lat"], r["lon"], w["rings"])})
        if r.get("country") == "CA":
            # the Canadian chart: its named waters and its depth at the position (m above chart datum)
            inside = sorted(set(inside) | set(chs.named_waters_at(r["lat"], r["lon"])))
            cd = chs.chart_depth_m(r["lat"], r["lon"])
            vals = [v for v in (cd["area"], cd["sounding"]) if v is not None]
            chk["chart_depth_ft"] = round(min(vals) * FT_PER_M, 1) if vals else None
            chk["chart"] = "CHS ENC: depth area (DRVAL1) and least sounding within 50 m, ft above chart datum"
            chk["on_land"] = cd["land"]
        chk["named_water"] = inside
        near = []
        for c in charted:
            if c.get("rings") and point_in_rings(r["lat"], r["lon"], c["rings"]):
                near.append((0.0, c))
            elif "rings" not in c:
                d = distance_m(r["lat"], r["lon"], c["lat"], c["lon"]) / M_PER_NM
                if d <= 0.5:
                    near.append((d, c))
        near.sort(key=lambda x: x[0])
        chk["charted"] = [{"type": "area" if "rings" in c else "symbol", "name": c["name"], "category": c["category"],
                           "nm": round(d, 2)} for d, c in near[:3]]
        if e is not None:
            try:
                dat = datums(r["lat"], r["lon"], need=("NAVD88", "MLLW"))
                chk["grid_depth_ft_mllw"] = round(-e * FT_PER_M - dat["NAVD88"], 1)
                chk["grid"] = f"{grid_src}; NAVD88→MLLW {dat['NAVD88']} ft from {dat['station']}"
            except LookupError:
                chk["grid_depth_ft_mllw"] = None
        else:
            chk["grid_depth_ft_mllw"] = None
        g = chk["grid_depth_ft_mllw"]
        if g is None and chk.get("chart_depth_ft") is not None:
            g = chk["chart_depth_ft"]
        problems = []
        if not chk["quote_found"]:
            problems.append("quote not found in the current paragraph")
        if chk.get("on_land"):
            problems.append("position on the Canadian chart's land")
        if g is not None and g < 0 and not r.get("dries"):
            problems.append(f"position on land or drying ({g:.0f} ft)")
        elif g is not None and r.get("depth_ft") and r["kind"] != "avoid" and not r.get("dries"):
            lo, hi = r["depth_ft"]
            if g < 0.5 * lo - 3 or g > 2 * hi + 15:
                src = "grid" if chk["grid_depth_ft_mllw"] is not None else "chart"
                problems.append(f"{src} depth {g:.0f} ft vs {_doc(r)} {lo}–{hi} ft")
        chk["problems"] = problems
        r["check"] = chk
        r["fetch_nm"] = fetch_nm(r["lat"], r["lon"]) if r["kind"] != "avoid" else None
        return r

    with ThreadPoolExecutor(max_workers=6) as ex:
        data["anchorages"] = list(ex.map(one, zip(recs, elev)))
    data["designated"] = [{k: v for k, v in c.items() if k != "rings"} for c in charted if c.get("name")]
    data["built"] = datetime.now(LOCAL_TZ).isoformat(timespec="seconds")
    data.pop("coast_pilot_edition", None)
    data["editions"] = editions
    DATA.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    from .common import record_fetch
    record_fetch(DATA, refresh="written by hand; checked by --build after an edit or a new edition")
    return data


# ================================================================ public mooring buoys

BUOYS = CACHE_DIR / "mooring_buoys.json"
WA_BUOYS = ("https://services5.arcgis.com/4LKAHwqnBooVDUlX/arcgis/rest/services/Parks_Mooring_Buoys/"
            "FeatureServer/0/query")
WA_RULES = "https://parks.wa.gov/about-us/rules-and-safety/park-rules-and-regulations"
WA_QUOTE = ("Buoys are limited to vessels that are 45 feet in length over all or less and may be less at "
            "certain parks. Buoy limits will be posted at the park.")
BUOY_LINK_NM = 0.25        # a park's buoys belong to the pilot's anchorage within this distance (0.5 nm
                           # tied Sucia's Fox Cove and Snoring Bay to Fossil Bay, across a point)
# The State Parks' names of their buoy areas (AreaName), as the plan names them. A name missing
# here is shown as the State Parks wrote it.
WA_NAMES = {
    "Kitsap Memorial": "Kitsap Memorial State Park", "Potlach": "Potlatch State Park", "Twanoh": "Twanoh State Park",
    "Blake": "Blake Island", "Fort Flagler": "Fort Flagler", "Fort Townsend": "Fort Townsend",
    "Fort Worden": "Fort Worden", "Mystery Bay": "Mystery Bay", "Sequim Bay": "Sequim Bay State Park",
    "Blind": "Blind Island", "Clark": "Clark Island", "James": "James Island", "Jones": "Jones Island",
    "Matia": "Matia Island", "Obstruction": "Obstruction Pass", "Patos": "Patos Island",
    "Spencer Spit": "Spencer Spit", "Stuart- Prevost": "Stuart Island, Prevost Harbor",
    "Stuart- Reid Harbor": "Stuart Island, Reid Harbor", "Sucia- Echo": "Sucia Island, Echo Bay",
    "Sucia- Ewing": "Sucia Island, Ewing Cove", "Sucia- Fossil": "Sucia Island, Fossil Bay",
    "Sucia- Fox": "Sucia Island, Fox Cove", "Sucia- Shallow": "Sucia Island, Shallow Bay",
    "Sucia- Snoring": "Sucia Island, Snoring Bay", "Turn": "Turn Island", "Hope- North": "Hope Island (Skagit Bay)",
    "Skagit": "Skagit Island", "Cutts": "Cutts Island", "Eagle": "Eagle Island",
    "Hope- South": "Hope Island (Squaxin Passage)", "Illahee": "Illahee State Park", "Jarrell": "Jarrell Cove",
    "Joemma": "Joemma Beach", "Kopachuck": "Kopachuck State Park", "McMicken": "McMicken Island",
    "Penrose": "Penrose Point", "Saltwater": "Saltwater State Park", "Stretch": "Stretch Island", "Tolmie": "Tolmie State Park",
}
WA_DAY_USE = {"Saltwater"}  # day use only (State Parks' moorage page): no shelter for a night


_buoy_cache: list | None = None


def buoy_parks() -> list[dict]:
    """The parks with public mooring buoys (.cache/mooring_buoys.json); [] without the file."""
    global _buoy_cache
    if _buoy_cache is None:
        _buoy_cache = json.loads(BUOYS.read_text(encoding="utf-8"))["parks"] if BUOYS.exists() else []
    return _buoy_cache


def build_buoys() -> dict:
    """mooring_buoys.json again: the Washington State Parks buoys fetched from their list (every
    buoy with its position, grouped by the park's area), the Canadian parks kept as written by hand;
    each park tied to the pilot's anchorage within BUOY_LINK_NM, and one without such an anchorage
    given its own fetch, so it can be rated as a shelter. No depth: a park's buoys lie in water deep
    enough for any boat they take (45 ft over all)."""
    from .common import http_json, record_fetch
    old = json.loads(BUOYS.read_text(encoding="utf-8")) if BUOYS.exists() else {"parks": []}
    feats, off = [], 0
    while True:
        page = http_json(WA_BUOYS, {"where": "1=1", "outFields": "AreaName,BuoyNumber", "outSR": 4326,
                                    "resultOffset": off, "resultRecordCount": 1000, "f": "json"})
        feats += page.get("features", [])
        if not page.get("exceededTransferLimit"):
            break
        off += 1000
    if not feats:
        raise RuntimeError("the Washington State Parks buoy list came back empty; mooring_buoys.json kept")
    areas: dict[str, list] = {}
    for f in feats:
        g = f.get("geometry") or {}
        if g.get("x") is not None and g.get("y") is not None:
            areas.setdefault(f["attributes"]["AreaName"].strip(), []).append([round(g["y"], 5), round(g["x"], 5)])
    parks = []
    pages = {p.get("area"): p.get("url") for p in old["parks"]}   # each park's own page: kept from the file
    for area, pts in sorted(areas.items()):
        slug = re.sub(r"[^a-z0-9]+", "-", area.lower()).strip("-")
        parks.append({"id": "wa-" + slug, "name": WA_NAMES.get(area, area), "area": area,
                      "owner": "Washington State Parks", "url": pages.get(area), "country": "US", "count": len(pts), "buoys": pts,
                      "day_use_only": area in WA_DAY_USE,
                      "limits": [{"max_length_ft": 45, "below_kn": None}],
                      "rules": "first come, first served; one boat per buoy, no rafting; 3 nights at most; fee 13:00–08:00",
                      "sources": [{"doc": "Washington State Parks", "what": "buoy positions", "url": WA_BUOYS.rsplit("/query", 1)[0]},
                                  {"doc": "Washington State Parks", "what": "rules", "url": WA_RULES, "quote": WA_QUOTE}]})
    parks += [p for p in old["parks"] if p.get("owner") != "Washington State Parks"]   # written by hand
    recs = load()["anchorages"]
    for p in parks:
        if p.get("buoys"):
            la = sum(x[0] for x in p["buoys"]) / len(p["buoys"])
            lo = sum(x[1] for x in p["buoys"]) / len(p["buoys"])
            p["lat"], p["lon"] = min(p["buoys"], key=lambda x: distance_m(la, lo, *x))   # a buoy, not between two bays
        if p.get("anchorage_set_by_hand"):
            continue
        near = [(min(distance_m(*b, r["lat"], r["lon"]) for b in p["buoys"]) / M_PER_NM, r) for r in recs
                if r["kind"] in OFFERED] if p.get("buoys") else []
        near = [x for x in near if x[0] <= BUOY_LINK_NM]
        p["anchorage"] = min(near, key=lambda x: x[0])[1]["id"] if near else None
    # a park with no pilot anchorage: its own fetch
    for p in parks:
        p.pop("check", None)
        if not p.get("anchorage") and p.get("lat") is not None:
            p["fetch_nm"] = fetch_nm(p["lat"], p["lon"])
    data = {"about": old.get("about") or "", "built": datetime.now(LOCAL_TZ).isoformat(timespec="seconds"), "parks": parks}
    BUOYS.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    record_fetch(BUOYS)
    return data


def _buoy_text(p: dict | None) -> str:
    """"17 public buoys (Washington State Parks, boats to 45 ft)" for the plan's notes; the owner links
    to the park's own page where it has one."""
    if not p:
        return ""
    n = f"{p['count']} public buoys" if p.get("count") else "public buoys"
    lens = sorted({x["max_length_ft"] for x in p.get("limits") or [] if x.get("max_length_ft")})
    owner = f"[{p['owner']}]({p['url']})" if p.get("url") else p["owner"]
    return f"{n} ({owner}" + (f", boats to {lens[-1]:g} ft" if lens else "") + ")"


def _park_record(p: dict, pilot: dict | None = None) -> dict:
    """A park's buoys as an anchorage record. With the pilot's anchorage they lie in (pilot), its
    shelter sectors and entrance; else none, so it is rated by its fetch. No depth: the buoys lie in
    water deep enough for the boats they take."""
    base = {"sheltered_from": [], "fair_from": [], "exposed_to": [], "fetch_nm": p.get("fetch_nm"), "cautions": ""}
    if pilot:
        base = {k: pilot.get(k) for k in ("sheltered_from", "fair_from", "exposed_to", "all_weather", "fair_weather_only",
                                          "entrance_ft", "fetch_nm", "cautions")}
    base.update(depth_ft=None, bottom=None, dries=False, check={})
    pos = (p["lat"], p["lon"]) if pilot is None or p.get("buoys") else (pilot["lat"], pilot["lon"])
    src = next((x for x in p["sources"] if x.get("quote")), p["sources"][-1])
    return {**base, "id": p["id"], "name": p["name"] + " (park buoys)", "lat": pos[0], "lon": pos[1],
            "kind": "buoys", "country": p["country"], "with_pilot": bool(pilot),
            "cautions": "; ".join(x for x in (p.get("rules", ""), base.get("cautions") or "") if x),
            "quote": src.get("quote", ""), "source": {"chapter": None, "doc": p["owner"], "url": src["url"]}}


# ================================================================ rating

# The five steps, best first. Offered: great, good, acceptable (and unknown: no wind forecast).
LEVELS = ("great", "good", "acceptable", "not advised", "unusable")
ORDER = {x: i for i, x in enumerate(LEVELS)}
SEA_KN = 25                # from this wind, waves from an open sector make even a buoy no shelter


def _lvl(speed: float, good_below: float, ok_below: float, gust: float | None, gust_below: float) -> str:
    """The level of a spot open to the wind, by the mean wind and the gusts."""
    if gust is not None and gust >= gust_below:
        return "not advised"
    return "good" if speed < good_below else "acceptable" if speed < ok_below else "not advised"


def rate_hour(r: dict, speed: float, dir_from: float, gust: float | None = None) -> tuple[str, str, bool]:
    """(level, reason, sea) for one hour of wind: level one of LEVELS; sea is True where the wind
    reaches the anchorage over open water (exposed or fair sector, fair-weather spot, fetch over
    1 nm), False where land shelters it and only the holding is at stake."""
    s = sector(dir_from)
    w = f"{speed:.0f} kn {s}" + (f" g{gust:.0f}" if gust is not None and gust >= OPEN_GUST_KN else "")
    very_strong = speed >= GALE_KN or (gust is not None and gust >= GUST_KN)
    if r.get("all_weather"):
        return (("acceptable", f"{w}: sheltered but very strong", False) if very_strong
                else ("great", f"{w}: landlocked", False))
    if s in r.get("exposed_to", []):
        return _lvl(speed, LIGHT_KN, STRONG_KN, gust, OPEN_GUST_KN), f"{w}: {_doc(r)} says exposed to {s}", True
    if s in r.get("sheltered_from", []):
        return (("acceptable", f"{w}: sheltered from {s} but very strong", False) if very_strong
                else ("great", f"{w}: sheltered from {s}", False))
    if s in r.get("fair_from", []):
        # "only fair protection": a shelter from that direction in light air only
        return _lvl(speed, LIGHT_KN, 25, gust, PART_GUST_KN), f"{w}: {_doc(r)} gives only fair protection from {s}", True
    if r.get("fair_weather_only") or r["kind"] == "indifferent":
        return _lvl(speed, LIGHT_KN, 15, gust, OPEN_GUST_KN), f"{w}: " + (
            "fair-weather anchorage" if r.get("fair_weather_only") else f"indifferent anchorage ({_doc(r)})"), True
    f = r.get("fetch_nm")
    if not f or f[0] is None:
        return ("good" if speed < LIGHT_KN and (gust is None or gust < OPEN_GUST_KN) else "acceptable"), f"{w}: no shelter data", True
    fd = f[round(dir_from / (360 / FETCH_DIRS)) % FETCH_DIRS]
    if fd <= 1:
        return (("acceptable", f"{w}: {fd:.1f} nm fetch but very strong", False) if very_strong
                else ("great", f"{w}: {fd:.1f} nm fetch", False))
    lvl = (_lvl(speed, 15, 25, gust, PART_GUST_KN) if fd <= 3 else
           _lvl(speed, LIGHT_KN, STRONG_KN, gust, OPEN_GUST_KN))
    return lvl, (f"{w}: {fd:.0f} nm fetch" if fd >= 3 else f"{w}: {fd:.1f} nm fetch"), True


def buoy_fits(park: dict, speed: float, length: float | None) -> bool:
    """Whether the park's buoys take this boat in this wind: each limit is a length up to which
    boats may use them, in winds under a speed (none: any wind). A boat of unknown length fits."""
    for lim in park.get("limits") or [{"max_length_ft": None, "below_kn": None}]:
        if (length is None or lim.get("max_length_ft") is None or length <= lim["max_length_ft"]) and \
                (lim.get("below_kn") is None or speed < lim["below_kn"]):
            return True
    return False


def with_buoy(lvl: str, why: str, sea: bool, speed: float, park: dict | None, length: float | None) -> tuple[str, str]:
    """A public mooring buoy lifts the hour one step (no dragging, no doubt about the bottom),
    except where it would not help: waves from open water in SEA_KN or more stay not advised. A
    buoy that does not take the boat (its length, in that wind: park.limits) makes the hour
    unusable, so the buoys are not offered."""
    if not park or lvl == "unusable":
        return lvl, why
    if not buoy_fits(park, speed, length):                 # the boat may not use them: not offered
        return "unusable", why + f"; {park['owner']} buoys not for a boat of this length" + (
            f" in {speed:.0f} kn" if any(x.get("below_kn") for x in park.get("limits") or []) else "")
    if lvl == "great":
        return lvl, why + "; on a park buoy"
    if lvl == "not advised" and sea and speed >= SEA_KN:
        return lvl, why + "; a buoy does not help in these seas"
    return LEVELS[ORDER[lvl] - 1], why + "; on a park buoy"


def assess(b: boat_mod.Boat, r: dict, arrive: datetime, hours: int = 12, park: dict | None = None) -> dict:
    """Rating over the window from arrival, with wind summary and tide notes. park: the public
    mooring buoys there (mooring_buoys.json), which lift each hour one step (with_buoy)."""
    from . import wind as wind_mod
    from .tides import depth_tide as tide_at
    key = wind_mod.grid(r["lat"], r["lon"])
    wind_mod.fetch([key])
    worst, rows = None, []
    t0 = arrive.replace(minute=0, second=0, microsecond=0)
    for h in range(hours + 1):
        t = t0 + timedelta(hours=h)
        w = wind_mod.wind_at(*key, t)
        if w is None:
            continue
        lvl, why, sea = rate_hour(r, w.speed_kn, w.dir_from, w.gust_kn)
        lvl, why = with_buoy(lvl, why, sea, w.speed_kn, park, b.length_ft)
        rows.append((t, w, lvl, why))
        if worst is None or ORDER[lvl] > ORDER[worst[2]] or (ORDER[lvl] == ORDER[worst[2]] and w.speed_kn > worst[1].speed_kn):
            worst = (t, w, lvl, why)
    out = {"rating": worst[2] if worst else "unknown", "reason": worst[3] if worst else "no wind forecast",
           "worst_time": worst[0].isoformat() if worst else None}
    if r.get("dries"):
        out.update(rating="unusable", reason="dries at low water")
    if rows:
        sp = [x[1].speed_kn for x in rows]
        gu = [x[1].gust_kn for x in rows if x[1].gust_kn is not None]
        out["wind"] = (f"{min(sp):.0f}–{max(sp):.0f} kn" + (f", gusts {max(gu):.0f}" if gu else "")
                       + ", from " + "/".join(dict.fromkeys(sector(x[1].dir_from) for x in rows)))
        out["model"] = "/".join(dict.fromkeys(x[1].model for x in rows))
    notes = []
    chk = r.get("check") or {}
    g = chk.get("grid_depth_ft_mllw")
    if g is None:
        g = chk.get("chart_depth_ft")                # Canadian chart (no depth grid north of the border)
    datum = "chart datum" if r.get("country") == "CA" else "MLLW"
    grid_name = "chart" if chk.get("grid_depth_ft_mllw") is None and g is not None else "grid"
    shallow = min([x for x in ((r.get("depth_ft") or [None])[0], g) if x is not None], default=None)
    need_ft, draft_ft, margin_ft = b.anchor_depth_ft, b.draft_ft, b.anchorage_margin_ft
    if r.get("entrance_ft") is not None or (shallow is not None and shallow < need_ft + 6):
        # lowest low water of the arrival day and of the stay window, sampled every 15 min
        day0 = arrive.astimezone(LOCAL_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        end = max(day0 + timedelta(days=1), t0 + timedelta(hours=hours))
        times = [day0 + timedelta(minutes=15 * i) for i in range(int((end - day0).total_seconds() // 900) + 1)]
        tides = [(t, tide_at(r["lat"], r["lon"], t)) for t in times]
        tides = [(t, x) for t, x in tides if x]
        arr = tide_at(r["lat"], r["lon"], arrive)
        if not tides and shallow is not None and shallow < need_ft:
            out["rating"] = "unusable"
            out["reason"] = f"too shallow: {shallow:.0f} ft {datum}, less than {draft_ft:g} ft draft + {margin_ft:g} ft (no tide prediction)"
        if tides:
            at_arrival = arr.height_ft if arr else tides[0][1].height_ft
            low_t, low = min(tides, key=lambda x: x[1].height_ft)
            if r.get("entrance_ft") is not None:
                need = need_ft - r["entrance_ft"]
                ok = at_arrival >= need
                if need > 0:                        # else deep enough at any tide
                    notes.append(f"entrance {r['entrance_ft']} ft {datum}: needs tide ≥ {need:.0f} ft, {at_arrival:.1f} ft on arrival"
                             + ("" if ok else " (wait for the tide)"))
                if not ok and out["rating"] in ("great", "good"):
                    out["rating"] = "acceptable"
            if r.get("dries"):
                pass                                # rating and reason already set
            elif shallow is not None and shallow + low.height_ft < need_ft:
                src = grid_name if g is not None and g <= ((r.get("depth_ft") or [999])[0]) else _doc(r)
                out["rating"] = "unusable"
                out["reason"] = (f"too shallow: {shallow:.0f} ft {datum} ({src}) + lowest low water {low.height_ft:.1f} ft "
                                 f"({low_t.astimezone(LOCAL_TZ):%a %H:%M}) = {shallow + low.height_ft:.0f} ft, "
                                 f"less than {draft_ft:g} ft draft + {margin_ft:g} ft")
            elif shallow is not None and shallow < need_ft + 6:
                notes.append(f"{shallow:.0f} ft {datum} + lowest low water {low.height_ft:.1f} ft "
                             f"({low_t.astimezone(LOCAL_TZ):%a %H:%M}) = {shallow + low.height_ft:.0f} ft")
    out["tide_notes"] = notes
    return out


def _used_due(fam: str) -> None:
    """A due family a plan used as kept, for its out-of-date warning (common.used_due)."""
    from . import common
    t = common.fetched_at(next(iter(common.family_files(fam)), CACHE_DIR / fam))
    days = common.FAMILIES[fam][0]
    if t and days:
        common.used_due(common._family_words(fam, "")[0], t, t + days * 86400, days)


def _pilot_note() -> None:
    """A note for the plan when the Coast Pilot or Sailing Directions text is due for its check
    (monthly, yearly), outside a plan: in one the background download checks them (and fetches the
    mooring buoys again), so only the hand-written bridge and pass records get a reminder."""
    from . import common
    from .common import STALE_NOTES, family_due, fetched_at
    for fam, what, f in [("coastpilot/", "Coast Pilot", CACHE_DIR / "coastpilot" / "7.json")] + [
            (sd_family(v), f"Sailing Directions {sd_name(v)}", CACHE_DIR / sd_family(v)) for v in SD_VOLUMES]:
        if family_due(fam) and not common.PLAN:
            t = fetched_at(f)
            when = datetime.fromtimestamp(t).strftime("%Y-%m-%d") if t else "long ago"
            note = (f"The {what} text was last checked against its source on {when}: check it for a new edition "
                    f"(uv run -m tools.anchorages --check-sources); this plan's anchorages use it as it is.")
            if note not in STALE_NOTES:
                STALE_NOTES.append(note)
    for fam in ("bridges.json", "passes.json", "mooring_buoys.json"):
        # the buoys fetched again, the hand-written records' quotes checked, by the background download
        if common.PLAN and (CACHE_DIR / fam).exists() and family_due(fam):
            common.want_refresh("family", fam)
            if fam == "mooring_buoys.json":
                _used_due(fam)


AT_END_NM = 0.3   # an anchorage this near the destination is the destination itself: not listed


def along_route(boat: boat_mod.Boat, points: list[tuple[float, float, datetime]], radius_nm: float = 5, hours: int = 12,
                speed_kn: float = 5.0, include_shallow: bool = False) -> list[dict]:
    """Anchorages within radius_nm of the track by water (land in between is gone around, see
    water_distance), and closer by water than the way back along the track to the departure point,
    from where the boat would turn off (else going back is shorter: so none near the start is
    offered). Those near the destination are kept, as choices for the night (the user's rule,
    2026-12-19); the destination itself (within AT_END_NM of the last point) is not listed.
    Arrival = time at the turn-off + distance by water at speed_kn; rated for the hours after
    arrival. points: the track in order, the first one the departure point, the last one the
    destination."""
    _pilot_note()
    records, park_of = _records()
    # distance along the track back to the start from each point
    back = [0.0] * len(points)
    for i in range(1, len(points)):
        back[i] = back[i - 1] + distance_m(*points[i - 1][:2], *points[i][:2]) / M_PER_NM
    cand = []
    for r in records:
        if r.get("dries") and not include_shallow:
            continue
        straight = min(distance_m(la, lo, r["lat"], r["lon"]) for la, lo, _ in points) / M_PER_NM
        at_end = distance_m(*points[-1][:2], r["lat"], r["lon"]) / M_PER_NM <= AT_END_NM
        if straight <= radius_nm and not at_end:
            cand.append(r)

    # the distance by water from each anchorage's own map on the path finder's lattice (lattice_distance);
    # the search on the land raster (water_distance) only for one the lattice doesn't hold
    by_map = lattice_distances(points, cand, radius_nm)
    rest = [r for r in cand if r["id"] not in by_map]
    land = None
    if rest:                                   # one land raster for the whole route, shared
        lats = [p[0] for p in points] + [r["lat"] for r in rest]
        lons = [p[1] for p in points] + [r["lon"] for r in rest]
        d = (radius_nm + 0.3) / 60
        c = math.cos(math.radians(sum(lats) / len(lats)))
        land = land_raster(min(lats) - d, min(lons) - d / c, max(lats) + d, max(lons) + d / c)
    closures = pass_closures(points, land) if land is not None else []
    lands = {}                                     # the raster with the passes closed, per set closed

    def land_for(r):
        """The land raster with the narrow passes the track doesn't take closed, but the one the
        anchorage lies in (Miners Bay in Active Pass) open."""
        shut = tuple(i for i, (p, _) in enumerate(closures) if not _in_pass(r["lat"], r["lon"], p))
        if not shut:
            return land
        if shut not in lands:
            m = land[0].copy()
            for i in shut:
                m |= closures[i][1]
            lands[shut] = (m,) + tuple(land[1:])
        return lands[shut]

    lands_of = {r["id"]: land_for(r) for r in rest}  # built here, not in the threads below

    def reach(r):
        return r, water_distance(r["lat"], r["lon"], points, radius_nm, lands_of[r["id"]])

    with ThreadPoolExecutor(max_workers=6) as ex:
        reached = [(r, by_map[r["id"]]) for r in cand if r["id"] in by_map] + list(ex.map(reach, rest))
    found = []
    for r, w in reached:
        if w is None:
            continue                               # not reachable by water within radius_nm
        off, i = w
        if len(points) > 1 and off >= back[i]:
            continue                               # going back to the start is closer
        found.append((i, off, points[i][2], r))
    found.sort(key=lambda x: x[0])

    def one(x):
        i, off, t, r = x
        arrive = t + timedelta(hours=off / speed_kn)
        return x, arrive, assess(boat, r, arrive, hours, park_of.get(r["id"]))

    _fetch_wind([r for _, _, _, r in found])
    with ThreadPoolExecutor(max_workers=2) as ex:
        rated = list(ex.map(one, found))
    out = []
    for (i, off, t, r), arrive, a in rated:
        if a["rating"] == "unusable" and not include_shallow:
            continue
        out.append(_entry(r, off, t, arrive, a, park_of))
    return out


def _fetch_wind(records: list[dict]) -> None:
    """The wind at all these anchorages in as few requests as it takes, before each is rated (assess)."""
    from . import wind as wind_mod
    wind_mod.fetch([wind_mod.grid(r["lat"], r["lon"]) for r in records])


def _records() -> tuple[list[dict], dict]:
    """(the anchorages a plan can offer: the pilots' records of an OFFERED kind and each public buoy
    park as a choice of its own, {record id: its park}). A park lies next to the pilot's anchorage:
    there with its shelter, depth and fetch, else with the fetch and grid depth at its buoys."""
    data = load()
    parks = [p for p in buoy_parks() if p.get("lat") is not None and not p.get("day_use_only")]
    by_id = {r["id"]: r for r in data["anchorages"]}
    alone = [_park_record(p, by_id.get(p.get("anchorage"))) for p in parks]
    park_of = {r["id"]: p for r, p in zip(alone, parks)}
    return [r for r in data["anchorages"] + alone if r["kind"] in OFFERED], park_of


def _entry(r: dict, off: float, t: datetime, arrive: datetime, a: dict, park_of: dict) -> dict:
    """One anchorage of a plan: its record, where and when the boat reaches it, and its rating (assess)."""
    return {"id": r["id"], "name": r["name"], "lat": r["lat"], "lon": r["lon"], "kind": r["kind"],
            "off_nm": round(off, 1), "abeam": t.isoformat(), "arrive": arrive.isoformat(), **a,
            "depth_ft": r.get("depth_ft"), "bottom": r.get("bottom"), "cautions": r.get("cautions", ""),
            "quote": r["quote"], "source": r["source"], "page": (r.get("check") or {}).get("page"),
            "link": position_link(r["lat"], r["lon"], r["name"]),
            "buoys": _buoy_text(park_of.get(r["id"]))}


def at_destination(boat: boat_mod.Boat, lat: float, lon: float, arrive: datetime, hours: int = 12) -> list[dict]:
    """The anchorages at the destination itself (within AT_END_NM, which along_route leaves out), rated
    for the night from arrival like those along the route, best first: the night's stop of one day of
    a trip of several days (route.py --day, tools/multiday.py)."""
    records, park_of = _records()
    here = [r for r in records if distance_m(lat, lon, r["lat"], r["lon"]) / M_PER_NM <= AT_END_NM]
    _fetch_wind(here)
    order = {"great": 0, "good": 1, "acceptable": 2, "unknown": 3, "not advised": 4, "unusable": 5}
    out = [_entry(r, 0.0, arrive, arrive, assess(boat, r, arrive, hours, park_of.get(r["id"])), park_of) for r in here]
    return sorted(out, key=lambda x: order.get(x["rating"], 9))


# ================================================================ CLI

def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--extract", action="store_true", help="print Coast Pilot and Sailing Directions paragraphs about anchoring")
    ap.add_argument("--grep", default=KEYWORDS, help="regular expression for --extract")
    ap.add_argument("--which", choices=("all", "us", "ca"), default="all", help="--extract: Coast Pilot (us), the Sailing Directions (ca) or both")
    ap.add_argument("--build", action="store_true", help="check records, add chart cross-check, depth and fetch")
    ap.add_argument("--check-sources", action="store_true",
                    help="check the Coast Pilot and Sailing Directions text against NOAA and the CHS now; "
                         "a new edition is downloaded and read (also done by --build)")
    ap.add_argument("--buoys", action="store_true", help="build mooring_buoys.json again (the State Parks list fetched again)")
    ap.add_argument("--list", action="store_true", help="list all anchorages")
    ap.add_argument("--near", nargs=2, type=float, metavar=("LAT", "LON"))
    ap.add_argument("--time", help="arrival time for --near (default now)")
    ap.add_argument("--radius", type=float, default=8)
    ap.add_argument("--hours", type=int, default=12)
    boat_mod.add_argument(ap)
    a = ap.parse_args()
    boat = boat_mod.chosen(a.boat)
    global CHECK_SOURCES
    CHECK_SOURCES = a.build or a.check_sources
    if a.check_sources:
        for ch in chapter_ids():
            ps, ed = paragraphs(ch)
            if not ch.startswith("PAC") or ch.endswith("-1"):
                print(f"{sd_name(ch.split('-')[0]) if ch.startswith('PAC') else 'Coast Pilot ch ' + ch}: edition {ed}")
    if a.extract:
        for p in find_paragraphs(a.grep, a.which):
            print(f"[{source_label({'chapter': p['chapter'], 'para': p['n']}, p['page'])}] {p['text']}\n")
    if a.build or a.buoys:
        bp = build_buoys()["parks"]
        tied = [p for p in bp if p.get("anchorage")]
        print(f"{len(bp)} parks with public mooring buoys ({sum(p.get('count') or 0 for p in bp)} buoys); "
              f"{len(tied)} tied to a pilot anchorage, {len(bp) - len(tied)} on their own")
        for p in bp:
            print(f"  {p['id']:28} {p.get('count') or '?':>3}  -> " + (p.get("anchorage") or (
                "(not placed)" if p.get("lat") is None else "(own: by its fetch)")))
    if a.build:
        d = build()
        bad = [r for r in d["anchorages"] if r["check"]["problems"]]
        print(f"{len(d['anchorages'])} anchorages, {len(d['designated'])} charted designated areas/symbols; "
              f"{len(bad)} with problems:")
        for r in bad:
            print(f"  {r['id']}: {'; '.join(r['check']['problems'])}  (named water: {', '.join(r['check']['named_water']) or '-'})")
        missing = check_bridge_quotes()
        print(f"bridges.json and passes.json: {len(missing)} quotes not found in the current pilot text" + (":" if missing else ""))
        for m in missing:
            print(f"  {m}")
    if a.list:
        for r in load()["anchorages"]:
            c = r.get("check", {})
            sect = " ".join(x for x in (
                ("all-weather" if r.get("all_weather") else ""),
                ("sheltered " + ",".join(r["sheltered_from"]) if r["sheltered_from"] else ""),
                ("fair " + ",".join(r["fair_from"]) if r["fair_from"] else ""),
                ("exposed " + ",".join(r["exposed_to"]) if r["exposed_to"] else ""),
                ("fair weather only" if r.get("fair_weather_only") else "")) if x)
            ch = "; ".join(f"{x['type']} {x['name'] or x['category']} {x['nm']} nm" for x in c.get("charted", []))
            print(f"{r['kind']:11} {r['name']:48} {r['lat']:.4f},{r['lon']:.4f}  {sect or '-':40} "
                  f"grid {c.get('grid_depth_ft_mllw')} ft  chart: {ch or '-'}  [{source_label(r['source'])}]")
    if a.near:
        t = parse_time(a.time) if a.time else datetime.now(LOCAL_TZ)
        found = along_route(boat, [(a.near[0], a.near[1], t)], a.radius, a.hours, include_shallow=True)
        if not found:
            from . import water
            print(f"No anchorage within {a.radius:g} nm by water" +
                  (": the point is on land; give one in the water" if water.is_land(a.near[0], a.near[1]) else ""))
        for x in found:
            print(f"{x['rating']:8} {x['name']:45} {x['off_nm']:4.1f} nm  {x.get('wind', '')}  — {x['reason']}"
                  + (f"  [{'; '.join(x['tide_notes'])}]" if x["tide_notes"] else ""))


if __name__ == "__main__":
    main()
