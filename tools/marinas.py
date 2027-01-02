"""Marinas of the Salish Sea: position, VHF channel, phone, fuel, pump-out and depth.

The records are in .cache/marinas.json (in git), one per marina, each field with its source:
  - OpenStreetMap (ODbL): the marinas, their names and positions, and any phone, website, VHF,
    fuel or pump-out tag; boat fuel docks and pump-out stations nearby. Fetched with the Overpass
    API, kept in .cache/osm_marinas.json and fetched again after a year (OSM_MAX_AGE_DAYS).
  - the US Coast Pilot and the CHS Sailing Directions PAC 201: the paragraph that describes the
    marina (services, depths, phone, VHF), quoted, as for the anchorages (tools/anchorages.py).
  - the marina's own web site (or its port's): checked by hand, with the date; a record checked
    more than a year ago (RECHECK_DAYS) is listed by --build for checking again.

Depths are as the source gives them: Coast Pilot depths are reported depths in ft at MLLW; PAC 201
gives metres (stored in ft); a marina's "max draft" is its own figure. The boat needs its draft +
anchorage margin over the least depth (entrance and alongside) at the datum, and its draft no more
than a stated max draft (`can_enter`).

CLI:  uv run -m tools.marinas --candidates FILE   OSM marinas with the pilot paragraphs that match
                                                  them by name, for writing the records
      uv run -m tools.marinas --near LAT LON      the marinas nearest a point
      uv run -m tools.marinas --update [--no-crawl] [--limit N]
                                                  rebuild marinas.json from OSM, the pilots and the
                                                  marinas' own sites (those not read for a year)
      uv run -m tools.marinas --build             check the records: quote still in the pilot, web
                                                  check older than a year, VHF.json older than a year
"""
from __future__ import annotations

import argparse
import json
import re
import time
import urllib.parse
from datetime import date, datetime
from pathlib import Path

from .common import CACHE_DIR, distance_m, is_fresh, position_link, record_fetch, utf8_console
from .units import feet_as_published, metres_from_nm, nm_from_metres
from .services import OVERPASS

DATA = CACHE_DIR / "marinas.json"
OSM_FILE = CACHE_DIR / "osm_marinas.json"
ADDED_FILE = CACHE_DIR / "marinas_added.json"   # marinas OSM lacks, written by hand (in git)
OSM_MAX_AGE_DAYS = 365
RECHECK_DAYS = 365
BOX = (46.9, -125.4, 50.5, -122.0)          # s, w, n, e: Olympia to Desolation Sound


# ---------------------------------------------------------------- OpenStreetMap

def osm_data(refresh: bool = False) -> dict:
    """{"fetched", "marinas", "fuel", "dump"}: OSM marinas, boat fuel stations and sanitary dump
    stations in BOX (elements with their tags and centre), kept a year."""
    if OSM_FILE.exists() and not refresh:
        d = json.loads(OSM_FILE.read_text(encoding="utf-8"))
        if is_fresh(OSM_FILE, OSM_MAX_AGE_DAYS):          # age from .cache/fetch_cycle.json (the file is in git)
            return d
    s, w, n, e = BOX
    bb = f"({s},{w},{n},{e})"
    q = (f'[out:json][timeout:180];(nwr["leisure"="marina"]{bb};)->.m;'
         f'(nwr["amenity"="fuel"]["boat"~"yes|only"]{bb};nwr["waterway"="fuel"]{bb};)->.f;'
         f'(nwr["amenity"="sanitary_dump_station"]{bb};nwr["seamark:small_craft_facility:category"~"pump"]{bb};)->.d;'
         f'.m out center tags;.f out center tags;.d out center tags;')
    try:
        raw = OVERPASS.query(q)["elements"]
    except RuntimeError:
        if OSM_FILE.exists():                           # keep the old copy
            return json.loads(OSM_FILE.read_text(encoding="utf-8"))
        raise

    def kind(t):
        if t.get("leisure") == "marina":
            return "marinas"
        if t.get("amenity") == "fuel" or t.get("waterway") == "fuel":
            return "fuel"
        return "dump"
    d = {"fetched": datetime.now().isoformat(timespec="seconds"), "licence": "© OpenStreetMap contributors, ODbL",
         "marinas": [], "fuel": [], "dump": []}
    for el in raw:
        t = el.get("tags", {})
        c = el.get("center") or {"lat": el.get("lat"), "lon": el.get("lon")}
        if c.get("lat") is None:
            continue
        d[kind(t)].append({"osm": f"{el['type']}/{el['id']}", "lat": round(c["lat"], 5), "lon": round(c["lon"], 5), "tags": t})
    OSM_FILE.write_text(json.dumps(d, indent=0, ensure_ascii=False), encoding="utf-8")
    record_fetch(OSM_FILE, OSM_MAX_AGE_DAYS)
    return d


def in_salish_sea(lat: float, lon: float) -> bool:
    """Inside the Salish Sea and its inlets, not the outer coasts in BOX: the Washington coast south
    of Cape Flattery and Vancouver Island's west coast (Barkley Sound, Alberni Inlet)."""
    s, w, n, e = BOX
    if not (s <= lat <= n and w <= lon <= e):
        return False
    if lat < 48.3 and lon < -124.0:                     # La Push, Grays Harbor, the Olympic coast
        return False
    if lon < -124.7 and lat < 49.35:                    # Bamfield, Port Alberni, Ucluelet
        return False
    if lat > 50.1 and lon < -125.0:                     # Discovery Passage north of Campbell River
        return False
    return True


# ---------------------------------------------------------------- pilot text

PILOT_PATTERN = r"marina|small-craft basin|small-boat basin|boat basin|small-craft facilit|guest moorage|transient (berth|moorage)"
PHONE = re.compile(r"\(?\b(\d{3})\)?[\s.–-]{1,3}(\d{3})[\s.–-]{1,3}(\d{4})\b")
VHF = re.compile(r"(?:VHF(?:-FM)?\s*)?channels?\s+(\d{1,2}A?)(?:\s*(?:and|or|,)\s*(\d{1,2}A?))?", re.I)

# a depth as written, "12" or a range, "6 to 12", "2–3", "between 7 and 11": the shallow end counts (shallowest)
DEPTH_NO = r"(?:(\d+(?:\.\d+)?)\s*(?:to|and|or|-|–)\s*)?(\d+(?:\.\d+)?)\s*"
PILOT_DEPTH_AT = re.compile(DEPTH_NO + r"(feet|foot|ft|m)\b((?:(?!\d+(?:\.\d+)?\s*(?:feet|foot|ft|m)\b)[^.]){0,40}?)"
                            r"(alongside|in the (?:entrance|basin|channel|harbor|harbour|approach)|at the (?:floats|piers|berths))")
PILOT_DEPTH = re.compile(r"(?:depths?|dredged)[^.]{0,40}?" + DEPTH_NO + r"(feet|ft|m)\b", re.I)
NO_DEPTH = re.compile(r"clearance|width|wide|length|\blong\b", re.I)      # feet of something else

OTHER_DOCKS = re.compile(r"^(?:The |Two |Three |Several )?[Pp]ublic (?:docks?|wharf|wharves|floats?|piers?)\b")    # another facility beside the marina


def shallowest(a: str | None, b: str) -> float:
    """The lower of a depth range's two ends, or the one figure given (a None)."""
    return min(float(x) for x in (a, b) if x)


def pilot_facts(text: str) -> dict:
    """What a pilot paragraph says about a marina: phones, VHF channels, gasoline, diesel,
    pump-out, depths (ft, as given: feet in the Coast Pilot, metres converted in PAC 201)."""
    low = text.lower()
    f: dict = {}
    phones = ["-".join(m.groups()) for m in PHONE.finditer(text)]
    if phones:
        f["phone"] = phones
    ch = []
    for m in VHF.finditer(text):
        ch += [c.upper() for c in m.groups() if c]
    if ch and ("vhf" in low or "channel" in low):
        f["vhf"] = list(dict.fromkeys(ch))
    if "vhf-fm is not monitored" in low or "vhf is not monitored" in low:
        f["vhf_none"] = True
    if re.search(r"gasoline|\bgas\b|petrol", low):
        f["gasoline"] = True
    if "diesel" in low:
        f["diesel"] = True
    if re.search(r"pump-?out|sewage pump|sanitary pump|holding tank", low):
        f["pumpout"] = True
    depths = []
    text = " ".join(s for s in re.split(r"(?<=[.;])\s+(?=[A-Z])", text) if not OTHER_DOCKS.match(s))
    for m in PILOT_DEPTH_AT.finditer(text):
        before = re.split(r"[.,;]", text[max(0, m.start() - 30):m.start()])[-1]
        if NO_DEPTH.search(before) or NO_DEPTH.search(m.group(4)):
            continue
        v = feet_as_published(shallowest(m.group(1), m.group(2)), m.group(3))
        depths.append({"ft": round(v, 1), "where": m.group(5)})
    for m in PILOT_DEPTH.finditer(text):
        v = feet_as_published(shallowest(m.group(1), m.group(2)), m.group(3))
        if not any(abs(d["ft"] - v) < 0.05 for d in depths):
            depths.append({"ft": round(v, 1), "where": "depth"})
    if depths:
        f["depths"] = depths
    return f


def pilot_paragraphs() -> list[dict]:
    from . import anchorages
    return anchorages.find_paragraphs(PILOT_PATTERN)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower().replace("&", " and ")).strip()


# words a pilot may add to a marina's name ("Silva Bay Resort & Marina" for OSM's "Silva Bay Marina")
NAME_EXTRA = {"resort", "and", "marina", "marine", "moorage", "lodge", "inn", "hotel", "the"}


def _same_name(osm: str, pilot: str) -> bool:
    """The pilot's name for a facility is the OSM name, or it with only NAME_EXTRA words added,
    the words in the same order."""
    a, b = _norm(osm).split(), _norm(pilot).split()
    i = 0
    for w in b:
        if i < len(a) and w == a[i]:
            i += 1
        elif w not in NAME_EXTRA:
            return False
    return i == len(a)


GENERIC = {"marina", "the", "and", "of", "harbor", "harbour", "boat", "yacht", "club", "port", "resort", "moorage",
           "basin", "bay", "inc", "ltd", "marine", "public", "dock", "docks", "wharf", "landing", "park", "state",
           "government", "small", "craft", "boathouse", "boats"}


def _tokens(s: str) -> set[str]:
    return {t for t in _norm(s).split() if t not in GENERIC and len(t) > 2}


SUFFIX = r"(?:\s+(?:marina|marinas|yacht club|boat club|moorage|resort|marine|harbou?r|docks?|wharf|inc|ltd|& marina|and marina))+$"


def _core(name: str) -> str:
    """The distinctive part of a name: "Deer Harbor Marina" -> "deer harbor"."""
    n = _norm(name.replace("&", " and "))
    core = re.sub(SUFFIX, "", n)
    return core if core else n


def _excerpt(text: str, name: str) -> tuple[str, str] | None:
    """(strength, excerpt) of the part of a paragraph about the marina called name, or None.
    strong: the full name appears; weak: only its distinctive part (two words or more, or one
    of 6 letters or more). The excerpt runs from the sentence naming it to the sentence before the
    next one that names another facility with a phone number (PAC 201 lists marinas one by one),
    or to the paragraph's end."""
    sents = re.split(r"(?<=[.;])\s+(?=[A-Z])", text)
    full, core = _norm(name), _core(name)
    strength, start = None, None
    for i, t in enumerate(sents):
        nt = " " + _norm(t) + " "
        k = nt.find(f" {full} ") if full else -1
        # strong only where the sentence is about it: the name leads ("Lions Bay Marina (604-…) offers"),
        # not "… close north of Lions Bay Marina"
        before = set(nt[:k].split()[-3:]) if k >= 0 else set()
        if k >= 0 and k <= 30 and not before & {"of", "from", "to", "near", "off", "at", "with", "by", "past", "beside", "than"}:
            strength, start = "strong", i
            break
        # "Silva Bay Resort & Marina (250-…) has …" names OSM's "Silva Bay Marina": the name with a
        # phone in brackets, leading its own listing
        lead = re.match(r"^\s*([A-Z][\w'’&. -]{2,60}?)\s*\(", t)
        if lead and PHONE.search(t[lead.end() - 1:lead.end() + 20]):
            names = re.split(r"\s*(?:,|\bhas\b|\boffers\b)\s*", lead.group(1))
            if any(_same_name(name, n) for n in names if n):
                strength, start = "strong", i
                break
        if k >= 0 and start is None:
            strength, start = "weak", i
        if core and (len(core.split()) >= 2 or len(core) >= 6) and f" {core} " in nt and start is None:
            strength, start = "weak", i
    if start is None:
        return None
    end = len(sents)
    for j in range(start + 1, len(sents)):
        if PHONE.search(sents[j]) and re.match(r"^[A-Z][\w'’&. -]{2,60}\(", sents[j]):
            end = j
            break
    return strength, " ".join(sents[start:end])


def candidates() -> list[dict]:
    """The OSM marinas in the Salish Sea, and those written by hand in ADDED_FILE (marinas OSM does
    not tag as such: La Conner Marina), each with the parts of pilot paragraphs that name it (see
    _excerpt), OSM fuel docks and dump stations within 400 m, for writing the records."""
    osm = osm_data()
    paras = pilot_paragraphs()
    added = json.loads(ADDED_FILE.read_text(encoding="utf-8"))["marinas"] if ADDED_FILE.exists() else []
    out = []
    for m in osm["marinas"] + added:
        if not in_salish_sea(m["lat"], m["lon"]):
            continue
        t = m["tags"]
        name = t.get("name") or t.get("seamark:name") or ""
        hits = []
        if name and _tokens(name):                      # not "Boat Basin": no distinctive word to find it by
            for p in paras:
                ex = _excerpt(p["text"], name)
                if ex:
                    hits.append({"chapter": p["chapter"], "para": p["n"], "page": p.get("page"), "match": ex[0],
                                 "facts": pilot_facts(ex[1]), "quote": ex[1]})
        near = lambda xs: [x for x in xs if distance_m(m["lat"], m["lon"], x["lat"], x["lon"]) < 400]
        out.append({"osm": m["osm"], "name": name, "lat": m["lat"], "lon": m["lon"],
                    "tags": {k: v for k, v in t.items() if not k.startswith(("seamark:type", "seamark:harbour", "source"))},
                    "fuel_near": [x["tags"] for x in near(osm["fuel"])], "dump_near": [x["tags"] for x in near(osm["dump"])],
                    "pilot": hits})
    return out


# ---------------------------------------------------------------- the marina's own web site

SITE_KEYWORDS = ("moorage", "guest", "transient", "visitor", "boater", "fuel", "service", "amenit", "facilit",
                 "contact", "about", "marina", "rates", "pump", "harbo", "dock", "info", "location", "direction")
SITE_VHF = re.compile(r"(?:VHF|marine radio|radio)[^\n.]{0,40}?(?:channel|ch\.?)\s*(\d{1,2}[AB]?)\b"
                      r"|(?:channel|ch\.?)\s*(\d{1,2}[AB]?)\b[^\n.]{0,25}?VHF"
                      r"|\bVHF(?:[- ]?FM)?\s*(?:#\s*)?(\d{1,2}[AB]?)\b", re.I)
VHF_OK = lambda c: (1 <= int(re.sub(r"\D", "", c)) <= 28 or 60 <= int(re.sub(r"\D", "", c)) <= 88)
# a fuel word only counts on a line about selling fuel, not "diesel heating systems" or "gas grills"
FUEL_CONTEXT = re.compile(r"fuel|dock|pump|gallon|/gal|litre|liter|price|\$|sell|available|offer|grade|ethanol|octane", re.I)
SITE_DEPTH = re.compile(r"(max(?:imum)?\.?\s+draft|minimum depth|controlling depth|depth at (?:low|zero|0) tide|low[- ]tide depth|"
                        r"at (?:zero|0|low) tide|MLLW|draft)[^\n.]{0,50}?" + DEPTH_NO + r"(ft|feet|foot|'|’|m|meters?|metres?)(?!\w)"
                        r"|" + DEPTH_NO + r"(ft|feet|foot|'|’|m)(?!\w)[^\n.]{0,25}?(?:at (?:zero|0|low) tide|MLLW|minimum depth|max(?:imum)? draft)", re.I)
SITE_PHONE = re.compile(r"(?<![\d-])(?:\+?1[ .-]?)?\(?(\d{3})\)?[ .-]?(\d{3})[.-](\d{4})(?![\d-])")
NO_FUEL = re.compile(r"\bno fuel\b|fuel (?:is )?not available|do(?:es)? not (?:sell|offer|have) fuel", re.I)


def _lines_with(pages: list[dict], rx) -> list[tuple[str, str, re.Match]]:
    out = []
    for p in pages:
        for line in p["text"].splitlines():
            for m in re.finditer(rx, line):
                out.append((p["url"], line[:300], m))
    return out


def site_facts(pages: list[dict], name: str = "", own: bool = False) -> dict:
    """What a marina's own pages say: {"vhf", "phone", "gasoline", "diesel", "pumpout", "depth_ft",
    "evidence": {field: [{"url", "text"}]}}. Only what is stated: a field the pages don't mention
    is left out (unknown), not False, except fuel where the pages say there is none. own: the first
    page is the marina's own page on an operator's site, so its phone comes before the operator's."""
    f: dict = {"evidence": {}}
    ev = lambda k, url, line, m=None: f["evidence"].setdefault(k, []).append({"url": url, "text": _snip(line, m)})
    ch = []
    for url, line, m in _lines_with(pages, SITE_VHF):
        c = (m.group(1) or m.group(2) or m.group(3)).upper()
        if not VHF_OK(c):
            continue
        if c not in ch:
            ch.append(c)
            ev("vhf", url, line, m)
    if ch:
        f["vhf_all"] = ch
        work = [c for c in ch if c != "16"]
        f["vhf"] = work[0] if work else ch[0]
    # a phone written as one ((360) 692-5498, 360-692-5498, 360.692.5498), best on a line that says so
    best = None
    order = (pages[:1] + sorted(pages[1:], key=lambda p: 0 if re.search(r"contact", p["url"], re.I) else 1) if own
             else sorted(pages, key=lambda p: 0 if re.search(r"contact", p["url"], re.I) else 1))
    for i, p in enumerate(order):
        for line in p["text"].splitlines():
            for m in SITE_PHONE.finditer(line):
                rank = _phone_rank(line, name)
                score = (0 if own and i == 0 and rank < 3 else rank, i)
                if best is None or score < best[0]:
                    best = (score, "-".join(m.groups()), p["url"], line[:200])
    if best:
        f["phone"], f["phone_rank"] = best[1], best[0][0]
        ev("phone", best[2], best[3])
    for k, rx in (("gasoline", r"\bgasoline\b|\bgas\b(?! grill| bbq| barbecue| station)|ethanol[- ]free|non[- ]ethanol|unleaded|petrol"),
                  ("diesel", r"\bdiesel\b"), ("pumpout", r"pump[- ]?outs?\b|sewage|holding[- ]tank|dump station")):
        hits = sorted(_lines_with(pages, re.compile(rx, re.I)), key=lambda h: h[1].startswith("[footer]"))
        if k != "pumpout":
            hits = [h for h in hits if FUEL_CONTEXT.search(h[1][max(0, h[2].start() - 80):h[2].end() + 80])
                    and not re.search(r"heat|generator|furnace|stove|grill|bbq|barbecue|engine repair|mechanic",
                                      h[1][max(0, h[2].start() - 30):h[2].end() + 30], re.I)]
        if hits:
            f[k] = True
            for url, line, m in hits[:2]:
                ev(k, url, line, m)
    if "gasoline" not in f and "diesel" not in f:
        no = _lines_with(pages, NO_FUEL)
        if no:
            f["gasoline"] = f["diesel"] = False
            ev("fuel", no[0][0], no[0][1], no[0][2])
    depths = []
    for url, line, m in _lines_with(pages, SITE_DEPTH):
        lo, hi, u = m.group(2, 3, 4) if m.group(3) else m.group(5, 6, 7)
        ft = feet_as_published(shallowest(lo, hi), u)
        if 2 <= ft <= 60:
            kind = "max_draft" if re.search(r"draft", m.group(0), re.I) else "depth"
            depths.append((ft, kind))
            ev("depth", url, line, m)
    if depths:
        f["depth_ft"], f["depth_kind"] = min(depths)
    return f


def _phone_rank(line: str, name: str = "") -> int:
    """How surely a phone on this line is the marina's: 0 the line names the marina or its moorage
    or harbour office, 1 it says phone or call, 2 nothing, 3 a head office, boatyard, admin or fax line."""
    if re.search(r"headquarters|head office|yard|mailing|administrat|\bfax\b|accounting|billing|human resources|commercial|leasing|sales|events?\b|wedding|restaurant|careers|police|emergency|9-1-1|security", line, re.I):
        return 3
    core = _core(name) if name else ""
    if (core and f" {core} " in f" {_norm(line)} ") or re.search(r"moorage|harbou?r ?(office|master)|marina office|dock ?master|guest dock", line, re.I):
        return 0
    if re.search(r"phone|tel\b|call|office", line, re.I):
        return 1
    return 2


def _snip(line: str, m=None, w: int = 110) -> str:
    """The part of a line around a match, for the evidence."""
    line = line.strip()
    if m is None or len(line) <= 2 * w:
        return line[:2 * w]
    a, b = max(0, m.start() - w), min(len(line), m.end() + w)
    return ("…" if a else "") + line[a:b] + ("…" if b < len(line) else "")


LINK_STOP = {"the", "and", "of", "co", "at", "north", "south", "east", "west"}
LINK_COMMON = {"marina", "marinas", "moorage", "boat", "yacht", "club", "harbor", "harbour", "bay", "port", "docks", "dock"}


def _own_page(url: str, links: list, name: str, title: str = "") -> str:
    """The marina's own page when url is the home page of an operator with several (a port: Point
    Hudson and Boat Haven on portofpt.com): the link on it whose address names at least two words of
    the marina's name, one of them not a common word (marina, bay …) nor in the host name; the most
    words win, then the shortest address. Not when the home page's title has those words (the
    marina's own site: vimarina.ca, "… Victoria Moorage …"). Else url."""
    sp = urllib.parse.urlsplit(url)
    if sp.path not in ("", "/"):
        return url
    host = (sp.hostname or "").removeprefix("www.")
    hosts = [(urllib.parse.urlsplit(h).hostname or "").removeprefix("www.") for h, _ in links]
    if host not in hosts and hosts:                    # a page that redirected: its links' site
        host = max(set(hosts), key=hosts.count)
    words = [w for w in re.findall(r"[a-z]+", _norm(name)) if w not in LINK_STOP]
    tw = set(re.findall(r"[a-z]+", _norm(title or "")))
    best = None
    for href, _ in links:
        h = urllib.parse.urlsplit(href)
        if (h.hostname or "").removeprefix("www.") != host or h.query:
            continue
        pw = set(re.findall(r"[a-z]+", h.path.lower()))
        hit = [w for w in words if w in pw]
        decisive = [w for w in hit if w not in LINK_COMMON and w not in host]
        if len(hit) >= 2 and decisive and not any(w in tw for w in decisive):
            key = (-len(hit), len(href))
            if best is None or key < best[0]:
                best = (key, href)
    return best[1] if best else url


def _read_site(site: str, name: str) -> tuple[list[dict], bool]:
    """The pages of a marina's site, and whether they start at the marina's own page on an
    operator's site (_own_page): then the crawl starts there and follows only links naming the marina,
    so the facts are this marina's, not the operator's other harbours'."""
    from . import crawler
    pages = crawler.crawl(site, SITE_KEYWORDS)
    if pages:
        deep = _own_page(pages[0]["url"], pages[0].get("links") or [], name, pages[0].get("title") or "")
        if deep != pages[0]["url"]:
            host = urllib.parse.urlsplit(deep).hostname or ""
            words = tuple(w for w in re.findall(r"[a-z]+", _norm(name))
                          if w not in LINK_STOP and w not in LINK_COMMON and w not in host)
            own = crawler.crawl(deep, SITE_KEYWORDS, require=words)
            if own:
                return own, True
    return pages, False


def own_website(tags: dict) -> str | None:
    """The marina's own site from its OSM tags, not an aggregator's."""
    from .crawler import is_aggregator
    for k in ("website", "contact:website", "url", "operator:website"):
        u = (tags.get(k) or "").strip()
        if u and not is_aggregator(u):
            return u
    return None


# ---------------------------------------------------------------- records

def load() -> dict:
    if not DATA.exists():
        return {"marinas": []}
    return json.loads(DATA.read_text(encoding="utf-8"))


def entry_depth_ft(r: dict) -> float | None:
    """The least depth the record gives for getting in and lying alongside (ft, at the source's
    datum: MLLW in the US, chart datum in Canada), or the marina's stated max draft."""
    vals = [v for v in (r.get("depth_entrance_ft"), r.get("depth_alongside_ft"), r.get("max_draft_ft")) if v is not None]
    return min(vals) if vals else None


def can_enter(r: dict, draft_ft: float, margin_ft: float, tide_ft: float | None = None) -> tuple[bool | None, str]:
    """Whether the boat can get in: draft + margin over the least depth in the entrance and
    alongside (+ the tide above the datum, when given), and its draft no more than the marina's
    stated max draft (the marina's own figure already holds its allowance). None when the record
    gives neither."""
    depths = [v for v in (r.get("depth_entrance_ft"), r.get("depth_alongside_ft")) if v is not None]
    mx = r.get("max_draft_ft")
    if not depths and mx is None:
        return None, "depth not known"
    texts, ok = [], True
    if depths:
        d = min(depths)
        have = d + (tide_ft or 0.0)
        need = draft_ft + margin_ft
        tide = f" + tide {tide_ft:+.1f} ft" if tide_ft is not None else " at the datum"
        ok &= have >= need
        texts.append(f"{d:g} ft{tide}, {need:g} ft needed")
    if mx is not None:
        ok &= draft_ft <= mx
        texts.append(f"max draft {mx:g} ft")
    return ok, "; ".join(texts)


def nearest(lat: float, lon: float, max_nm: float = 3.0, n: int = 1) -> list[tuple[float, dict]]:
    """The n records nearest a point within max_nm (straight line): [(nm, record)]."""
    rs = [(nm_from_metres(distance_m(lat, lon, r["lat"], r["lon"])), r) for r in load()["marinas"]]
    return sorted([x for x in rs if x[0] <= max_nm], key=lambda x: x[0])[:n]


END_NM = 1.0            # a marina within this of the start or end (straight line) is the departure or destination marina
ALONG_NM = 3.0          # marinas along the way: within this of the track by water
NO_TRANSIENT = re.compile(r"permanent (?:vessel )?moorage only|does not accept transient|no (?:guest|transient) moorage|"
                          r"no facilities for visiting|private|members only|no visitor", re.I)


CLUB = re.compile(r"yacht club|sailing club|boat club|rowing club|power squadron|\bclub\b", re.I)


def transient_note(r: dict) -> str | None:
    """Why a marina takes no visiting boats: set by hand (manual "no_visitors"), else from its pilot
    quote, else None."""
    if r.get("no_visitors"):
        return r["no_visitors"]
    for s in r.get("pilot", []):
        m = NO_TRANSIENT.search(s["quote"])
        if m and not re.search(r"reciprocal", s["quote"], re.I):
            return m.group(0)
    return None


def qualifies(r: dict, draft_ft: float, margin_ft: float) -> tuple[bool | None, str]:
    """Whether the boat can get in at the datum (MLLW, chart datum in Canada) with its margin:
    (True, text), (False, text) or (None, "depth not known")."""
    return can_enter(r, draft_ft, margin_ft)


def label_bearings(lat: float, lon: float) -> list[float]:
    """The 8 directions from a marina, most land first (land cells 120–480 m out), for placing its
    label over the shore rather than the chart's water. Ties keep the compass order."""
    from . import water
    from .common import destination
    score = []
    for b in range(0, 360, 45):
        n = sum(bool(water.is_land(*destination(lat, lon, b, d))) for d in (120, 240, 360, 480))
        score.append((-n, b))
    return [float(b) for _, b in sorted(score)]


def _row(r: dict, role: str, fuel_type: str | None, draft_ft: float, margin_ft: float) -> dict:
    ok, why = qualifies(r, draft_ft, margin_ft)
    fuel = []
    for k in ("diesel", "gasoline"):
        if r.get(k) is True:
            fuel.append(k)
    sells = None if fuel_type is None else (True if r.get(fuel_type) is True else
                                            (False if r.get(fuel_type) is False else None))
    return {"id": r["id"], "name": r["name"], "role": role, "lat": r["lat"], "lon": r["lon"],
            "link": position_link(r["lat"], r["lon"], r["name"]), "website": r.get("website"),
            "vhf": r.get("vhf"), "phone": r.get("phone"), "fuel": fuel, "fuel_dock": bool(r.get("fuel_dock") or fuel),
            "sells_boat_fuel": sells, "no_fuel": r.get("diesel") is False and r.get("gasoline") is False,
            "pumpout": r.get("pumpout"),
            "depth_ft": min([v for v in (r.get("depth_entrance_ft"), r.get("depth_alongside_ft")) if v is not None], default=None),
            "max_draft_ft": r.get("max_draft_ft"),
            "depth_ok": ok, "depth_text": why, "datum": r.get("datum"), "country": r.get("country")}


def along_route(start: tuple[float, float], end: tuple[float, float], track: list[tuple[float, float, object]],
                draft_ft: float, margin_ft: float, fuel_type: str | None = None,
                along_nm: float = ALONG_NM, end_nm: float = END_NM) -> dict:
    """The marinas for a plan: {"departure", "destination", "along", "skipped", "label", "built"}.
    departure / destination: the marina nearest the start / end within end_nm, if the boat can get
    in (a destination in a bay with no marina near has none). along: the named marinas within
    along_nm of the track by water that take visitors and that the boat can get into, in passage
    order with the time abeam; those whose depth is not known are listed with that. skipped: the
    ones left out for draft. label: the destination marina's VHF label and the bearing toward land
    to place it. A marina whose VHF, phone or web site is not known is listed all the same: the list
    is a fallback when the plan goes wrong, and a harbour without a phone is still a harbour."""
    from . import water
    rs = _one_each([r for r in load()["marinas"] if r.get("name")])
    out = {"departure": None, "destination": None, "along": [], "skipped": [], "label": None,
           "built": load().get("built"), "along_nm": along_nm, "end_nm": end_nm,
           "need_ft": draft_ft + margin_ft}
    used = set()
    for role, (la, lo) in (("departure", start), ("destination", end)):
        near = sorted((nm_from_metres(distance_m(la, lo, r["lat"], r["lon"])), i) for i, r in enumerate(rs))
        for nm, i in near:
            if nm > end_nm:
                break
            r = rs[i]
            row = _row(r, role, fuel_type, draft_ft, margin_ft)
            if row["depth_ok"] is False:
                out["skipped"].append({**row, "why": row["depth_text"]})
                used.add(r["id"])
                continue
            out[role] = {**row, "off_nm": round(nm, 1)}
            used.add(r["id"])
            break
    pts = [(p[0], p[1]) for p in track]
    for r in rs:
        if r["id"] in used:
            continue
        if CLUB.search(r["name"]):                      # members and reciprocal clubs only
            continue
        if min(distance_m(r["lat"], r["lon"], p[0], p[1]) for p in pts[::5] + pts[-1:]) > metres_from_nm(along_nm + 0.3):
            continue
        hit = water.to_track(r["lat"], r["lon"], pts, metres_from_nm(along_nm))
        if hit is None:
            continue
        row = _row(r, "along", fuel_type, draft_ft, margin_ft)
        if (nt := transient_note(r)):
            continue
        if row["depth_ok"] is False:
            out["skipped"].append({**row, "why": row["depth_text"]})
            continue
        t = track[hit[1]][2]
        out["along"].append({**row, "off_nm": round(nm_from_metres(hit[0]), 1), "i": hit[1],
                             "abeam": t.isoformat() if hasattr(t, "isoformat") else t})
    out["along"].sort(key=lambda x: x["i"])
    d = out["destination"]
    if d and d.get("vhf"):
        bs = label_bearings(d["lat"], d["lon"])
        out["label"] = {"lat": d["lat"], "lon": d["lon"], "text": f"VHF {d['vhf']}", "bearing": bs[0], "bearings": bs}
    return out


def _one_each(rs: list[dict]) -> list[dict]:
    """One record per marina: OpenStreetMap maps some twice (an area and a relation of areas), so records
    of the same name within 100 m are one, the one with the most facts kept."""
    facts = lambda r: sum(1 for k in ("website", "phone", "vhf", "gasoline", "diesel", "pumpout") if r.get(k) not in (None, ""))
    out = []
    for r in sorted(rs, key=facts, reverse=True):
        if not any(o["name"] == r["name"] and distance_m(o["lat"], o["lon"], r["lat"], r["lon"]) < 100 for o in out):
            out.append(r)
    return out


def vhf_label(r: dict) -> str | None:
    ch = r.get("vhf")
    return f"VHF {ch}" if ch else None


def _country(lat: float, lon: float) -> str:
    from .ecmarine import canadian
    return "CA" if canadian(lat, lon) else "US"


def _slug(name: str, osm: str) -> str:
    return (_norm(name).replace(" ", "-") or "marina") + "-" + osm.split("/")[-1]


def _osm_facts(c: dict) -> dict:
    """What the OSM tags of a marina and the fuel docks and dump stations within 400 m say."""
    t, f = c["tags"], {}
    v = t.get("vhf") or t.get("contact:vhf") or t.get("seamark:radio_station:channel")
    if v:
        f["vhf"] = re.split(r"[;, ]+", v.strip())[0].upper()
    ph = t.get("phone") or t.get("contact:phone")
    if ph:
        m = SITE_PHONE.search(ph)
        if m:
            f["phone"] = "-".join(m.groups())
    fuel = [x for x in [t] + c["fuel_near"] if x.get("waterway") == "fuel" or x.get("amenity") == "fuel"
            or "fuel" in x.get("seamark:small_craft_facility:category", "") or x.get("fuel") == "yes"]
    for x in fuel:
        f["fuel_dock"] = True
        if x.get("fuel:diesel") == "yes":
            f["diesel"] = True
        if any(k.startswith("fuel:octane") and v == "yes" for k, v in x.items()) or x.get("fuel:gasoline") == "yes":
            f["gasoline"] = True
    if t.get("sanitary_dump_station") in ("yes", "customers") or t.get("sanitary_dump_station:pump-out") == "yes" \
            or c["dump_near"] or "pump" in t.get("seamark:small_craft_facility:category", ""):
        f["pumpout"] = True
    if t.get("maxdraft"):
        try:
            f["max_draft_ft"] = feet_as_published(float(re.sub(r"[^\d.]", "", t["maxdraft"])), "ft" if "ft" in t["maxdraft"] or "'" in t["maxdraft"] else "m")
        except ValueError:
            pass
    return f


ENTRANCE_WORDS = ("entrance", "channel", "approach")


def make_record(c: dict, old: dict | None = None, crawl: bool = True, today: date | None = None,
                reparse: bool = False) -> dict:
    """A record from an OSM candidate (see candidates()): the facts of the marina's own site first,
    then of the pilot paragraph that names it in full, then of the OSM tags. Every fact keeps its
    source in "evidence". Fields set by hand in the old record's "manual" are kept and win."""
    from . import crawler
    today = today or date.today()
    old = old or {}
    r = {"id": old.get("id") or _slug(c["name"], c["osm"]), "name": c["name"], "country": _country(c["lat"], c["lon"]),
         "lat": c["lat"], "lon": c["lon"], "osm": c["osm"]}
    r["datum"] = "MLLW" if r["country"] == "US" else "chart datum (LLWLT)"
    ev: list[dict] = []
    manual = old.get("manual") or {}
    site = manual["website"] if "website" in manual else own_website(c["tags"])   # by hand: wins, even "none" (null)
    if site:
        r["website"] = site
    sf: dict = {}
    pages: list[dict] = []
    if site and crawl and (not old.get("web_checked") or (today - date.fromisoformat(old["web_checked"])).days > RECHECK_DAYS
                           or (old.get("website_osm") or old.get("website")) != site):
        try:
            pages, own = _read_site(site, c["name"])
        except Exception as ex:                          # a dead site: keep what we had
            pages = []
            r["web_error"] = str(ex)[:120]
        if pages:
            sf = site_facts(pages, c["name"], own)
            r["web_checked"] = today.isoformat()
            r["web_pages"] = len(pages)
        elif not r.get("web_error"):
            r["web_error"] = "no page could be read (robots.txt or no HTML)"
    elif site and old.get("web_checked") and reparse:   # not due: the pages kept (.cache/crawl/) read again
        pages, own = _read_site(site, c["name"])
        sf = site_facts(pages, c["name"], own) if pages else (old.get("_site") or {})
        r["web_checked"] = old["web_checked"]
        r["web_pages"] = old.get("web_pages")
    elif site and old.get("web_checked"):              # not due: the old site facts stay
        sf = old.get("_site") or {}
        r["web_checked"] = old["web_checked"]
        r["web_pages"] = old.get("web_pages")
    if site and pages:
        live = pages[0]["url"]                         # the page that answered: the OSM address may have moved
        if live.rstrip("/") != site.rstrip("/"):
            r["website"], r["website_osm"] = live, site
    elif old.get("website_osm") == site and old.get("website"):
        r["website"], r["website_osm"] = old["website"], site
    if site and not r.get("web_checked") and not r.get("web_error") and old.get("web_error"):
        r["web_error"] = old["web_error"]              # kept until the site is read
    r["_site"] = {k: v for k, v in sf.items()}
    pf: dict = {}
    pilot = [h for h in c["pilot"] if h["match"] == "strong"]
    for h in pilot:
        for k, v in h["facts"].items():
            pf.setdefault(k, v)
    of = _osm_facts(c)

    def put(k, v, src, text=None, url=None):
        if v is None or k in r:
            return
        r[k] = v
        e = {"field": k, "source": src}
        if url:
            e["url"] = url
        if text:
            e["text"] = text
        ev.append(e)

    sev = sf.get("evidence", {})
    first = lambda k: (sev.get(k) or [{}])[0]
    if "phone" in sf and sf.get("phone_rank", 1) >= 2 and of.get("phone"):
        sf = {k: v for k, v in sf.items() if k != "phone"}      # the marina's own OSM number over a general line
    for k in ("vhf", "phone", "gasoline", "diesel", "pumpout"):
        if k in sf:
            put(k, sf[k], "web", first(k).get("text") or first("fuel").get("text"), first(k).get("url") or first("fuel").get("url"))
    if "depth_ft" in sf:
        put("max_draft_ft" if sf["depth_kind"] == "max_draft" else "depth_alongside_ft", round(sf["depth_ft"], 1),
            "web", first("depth").get("text"), first("depth").get("url"))
    ref = lambda h: f"{h['chapter']} ({h['para']})"
    for h in pilot:
        fx = h["facts"]
        if fx.get("vhf") and not fx.get("vhf_none"):
            work = [x for x in fx["vhf"] if x != "16"]
            put("vhf", (work or fx["vhf"])[0], "pilot", ref(h))
        if fx.get("phone"):
            put("phone", fx["phone"][0], "pilot", ref(h))
        for k in ("gasoline", "diesel", "pumpout"):
            if fx.get(k):
                put(k, True, "pilot", ref(h))
        for d in fx.get("depths", []):
            k = "depth_entrance_ft" if any(w in d["where"] for w in ENTRANCE_WORDS) else "depth_alongside_ft"
            if k not in r or d["ft"] < r[k]:
                r.pop(k, None)
                ev[:] = [e for e in ev if e["field"] != k]
                put(k, d["ft"], "pilot", ref(h))
    for k, v in of.items():                    # a marina added by hand: its tags are ADDED_FILE's, not OSM's
        put(k, v, "added" if c["osm"].startswith("added/") else "osm", c["osm"])
    if pilot:
        r["pilot"] = [{"chapter": h["chapter"], "para": h["para"], "page": h.get("page"), "quote": h["quote"]} for h in pilot]
    weak = [h for h in c["pilot"] if h["match"] == "weak"]
    if weak:
        r["review"] = [f"pilot paragraph {ref(h)} may describe it (name matched in part)" for h in weak[:3]]
    for k, v in (old.get("manual") or {}).items():
        r[k] = v
        ev[:] = [e for e in ev if e["field"] != k] + [{"field": k, "source": "manual"}]
    if old.get("manual"):
        r["manual"] = old["manual"]
    r["evidence"] = ev
    return r


def update(crawl: bool = True, limit: int | None = None, log=print, reparse: bool = False) -> dict:
    """Rebuild .cache/marinas.json from the OSM marinas (named ones in the Salish Sea), the pilots
    and the marinas' own sites. A site checked within RECHECK_DAYS is not read again. The file is
    written after every site, so an interrupted run loses nothing."""
    olds = {r["osm"]: r for r in load()["marinas"]}
    out = {"about": "Marinas of the Salish Sea, built by tools/marinas.py --update from OpenStreetMap "
                    "(© OpenStreetMap contributors, ODbL), the US Coast Pilot, the CHS Sailing Directions "
                    "PAC 201 and each marina's own web site. Checked again yearly.",
           "built": date.today().isoformat(), "marinas": []}
    cands = [c for c in candidates() if c["name"]]
    done = 0
    for i, c in enumerate(cands):
        old = olds.get(c["osm"])
        due = crawl and own_website(c["tags"]) and (limit is None or done < limit)
        r = make_record(c, old, crawl=bool(due), reparse=reparse)
        if due and r.get("web_checked") == date.today().isoformat() and (not old or old.get("web_checked") != r["web_checked"]):
            done += 1
            log(f"{i + 1}/{len(cands)} {c['name']}: {r.get('web_pages') or 0} pages, "
                f"VHF {r.get('vhf', '?')}, phone {r.get('phone', '?')}")
        out["marinas"].append(r)
        if due:
            DATA.write_text(json.dumps(out | {"marinas": out["marinas"] + [o for o in olds.values() if o["osm"] not in
                                       {x["osm"] for x in out["marinas"]} and o["osm"] in {x["osm"] for x in cands[i + 1:]}]},
                                       indent=1, ensure_ascii=False), encoding="utf-8")
    DATA.write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    record_fetch(DATA, RECHECK_DAYS, refresh="rebuilt by marinas.py --update; each marina's site read again after a year")
    return out


def build() -> list[str]:
    """Check the records: quote still in its paragraph, position in water or at the shore (not
    inland), web check older than RECHECK_DAYS. Returns the problems."""
    from . import anchorages
    probs = []
    today = date.today()
    for r in load()["marinas"]:
        for s in r.get("pilot", []):
            paras, _ = anchorages.paragraphs(s["chapter"])
            p = next((p for p in paras if str(p.get("n", p.get("para"))) == str(s["para"])), None)
            if not p or _norm(s["quote"][:120]) not in _norm(p["text"]):
                probs.append(f"{r['id']}: quote not found in {s['chapter']} ({s['para']})")
        chk = r.get("web_checked")
        if r.get("website") and not chk:
            probs.append(f"{r['id']}: web site not read ({r.get('web_error') or 'not yet'})")
        elif chk and (today - date.fromisoformat(chk)).days > RECHECK_DAYS:
            probs.append(f"{r['id']}: web check {chk} older than a year")
    vhf = CACHE_DIR / "VHF.json"
    if vhf.exists():
        chk = json.loads(vhf.read_text(encoding="utf-8")).get("checked")
        if chk and (today - date.fromisoformat(chk)).days > RECHECK_DAYS:
            probs.append(f"VHF.json: checked {chk}, more than a year ago: check its sources again")
    return probs


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--candidates", metavar="FILE")
    ap.add_argument("--refresh-osm", action="store_true", help="fetch the OSM data again now")
    ap.add_argument("--near", nargs=2, type=float, metavar=("LAT", "LON"))
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--update", action="store_true", help="rebuild marinas.json; read the sites due for a check")
    ap.add_argument("--no-crawl", action="store_true", help="with --update: don't read the marinas' sites")
    ap.add_argument("--limit", type=int, help="with --update: read at most this many sites")
    ap.add_argument("--reparse", action="store_true",
                    help="with --update: read the facts again from the pages kept (after a change to the patterns)")
    a = ap.parse_args()
    if a.update:
        d = update(crawl=not a.no_crawl, limit=a.limit, reparse=a.reparse)
        print(f"{len(d['marinas'])} marinas written to {DATA}")
    if a.refresh_osm:
        d = osm_data(refresh=True)
        print(f"OSM: {len(d['marinas'])} marinas, {len(d['fuel'])} fuel, {len(d['dump'])} dump stations")
    if a.candidates:
        c = candidates()
        Path(a.candidates).write_text(json.dumps(c, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"{len(c)} marinas in the Salish Sea, {sum(1 for x in c if x['pilot'])} with a pilot paragraph")
    if a.near:
        for nm, r in nearest(*a.near, max_nm=10, n=5):
            print(f"{nm:5.1f} nm  {r['name']}  {vhf_label(r) or 'VHF ?'}  {r.get('phone') or ''}  "
                  f"{position_link(r['lat'], r['lon'], r['name'])}")
    if a.build:
        p = build()
        print("\n".join(p) or "no problems")


if __name__ == "__main__":
    main()
