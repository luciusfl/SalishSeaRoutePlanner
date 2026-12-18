"""A small, polite web crawler: the text of one site's relevant pages.

`crawl(url, keywords)` reads a site's start page and the pages it links to on the same site whose
link text or address contains one of the keywords (e.g. "moorage", "fuel", "contact"), at most
MAX_PAGES, one link deep. It obeys the site's robots.txt, waits HOST_GAP_S between two requests to
the same host, sends the planner's generic User-Agent, and reads only HTML (no PDFs or images).
Each page's text (scripts, styles, navigation and footers removed) is kept in .cache/crawl/ for
MAX_AGE_DAYS (local only, in .gitignore: it is other people's text, so only the facts taken from it
go into git).

`is_aggregator(url)`: whether an address belongs to a site that lists other businesses (directories,
booking and review sites, social media). Callers that want a business's own site refuse those.

CLI:  python -m tools.crawler URL [KEYWORD ...]     the pages read and the first lines of each
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import threading
import time
import urllib.parse
import urllib.robotparser
from pathlib import Path

from .common import CACHE_DIR, USER_AGENT, http_bytes, utf8_console

CRAWL_DIR = CACHE_DIR / "crawl"
MAX_AGE_DAYS = 30
MAX_PAGES = 8
HOST_GAP_S = 2.0
PAGE_TIMEOUT_S = 30

# Sites that list other businesses: never a business's own site. OpenStreetMap is the only
# aggregator the planner uses, and as a data source, not as a web site to crawl.
AGGREGATORS = (
    "marinas.com", "dockwa.com", "snagaslip.com", "waggonerguide.com", "activecaptain.garmin.com", "activecaptain.com",
    "navionics.com", "boatsetter.com", "marinalife.com", "marinamatch", "waterwayguide.com", "boatus.com",
    "facebook.com", "instagram.com", "twitter.com", "x.com", "linkedin.com", "youtube.com", "tiktok.com",
    "yelp.", "tripadvisor.", "google.", "goo.gl", "bing.com", "yahoo.", "mapquest.com", "foursquare.com",
    "expedia.", "booking.com", "hotels.com", "airbnb.", "vrbo.com", "wikipedia.org", "wikimapia.org",
    "openstreetmap.org", "bbb.org", "yellowpages.", "manta.com", "cruisersforum.com", "sailnet.com",
    "boatharbours.com", "boatingbc", "bcmarinas", "nwboat", "48north.com", "salishseaboating",
)

_lock = threading.Lock()
_last: dict[str, float] = {}
_robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def is_aggregator(url: str) -> bool:
    host = (urllib.parse.urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
    return any(a in host for a in AGGREGATORS)


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def _site(host: str) -> str:
    """The registrable part of a host, roughly: the last two labels (three for .co.uk-style)."""
    parts = host.removeprefix("www.").split(".")
    return ".".join(parts[-3:] if len(parts) > 2 and len(parts[-2]) <= 3 and len(parts[-1]) == 2 else parts[-2:])


def _pace(host: str) -> None:
    while True:
        with _lock:
            now = time.monotonic()
            due = _last.get(host, 0.0) + HOST_GAP_S
            if now >= due:
                _last[host] = now
                return
        time.sleep(due - now)


def allowed(url: str) -> bool:
    """Whether robots.txt lets the planner's User-Agent read url (no robots.txt: yes)."""
    u = urllib.parse.urlsplit(url)
    key = f"{u.scheme}://{u.netloc}"
    if key not in _robots:
        rp = urllib.robotparser.RobotFileParser()
        try:
            _pace(_host(url))
            rp.parse(http_bytes(key + "/robots.txt", timeout=PAGE_TIMEOUT_S, retries=1).decode("utf-8", "replace").splitlines())
        except Exception:
            rp = None                                   # none, or unreadable: no rules
        _robots[key] = rp
    rp = _robots[key]
    return rp is None or rp.can_fetch(USER_AGENT, url)


def _cache_path(url: str) -> Path:
    return CRAWL_DIR / (hashlib.sha1(url.encode()).hexdigest()[:20] + ".json")


def fetch_page(url: str) -> dict | None:
    """{"url", "title", "text", "links": [(href, link text)], "fetched"} of one HTML page, from the
    cache when younger than MAX_AGE_DAYS; None when robots.txt forbids it, it fails or isn't HTML."""
    p = _cache_path(url)
    if p.exists() and time.time() - p.stat().st_mtime < MAX_AGE_DAYS * 86400:
        return json.loads(p.read_text(encoding="utf-8"))
    if not allowed(url):
        return None
    _pace(_host(url))
    try:
        raw = http_bytes(url, timeout=PAGE_TIMEOUT_S, retries=2)
    except Exception:
        return None
    head = raw[:2000].lower()
    if raw[:5] == b"%PDF-" or not (b"<html" in head or b"<!doctype html" in head or b"<head" in head or b"<body" in head):
        return None
    page = parse_html(raw.decode("utf-8", "replace"), url)
    page["fetched"] = time.strftime("%Y-%m-%d")
    CRAWL_DIR.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
    return page


def parse_html(doc: str, url: str) -> dict:
    """Title, visible text (one line per block) and links of an HTML document."""
    m = re.search(r"<title[^>]*>(.*?)</title>", doc, re.S | re.I)
    title = html.unescape(re.sub(r"\s+", " ", m.group(1))).strip() if m else ""
    links = []
    for m in re.finditer(r"<a\b[^>]*href\s*=\s*[\"']([^\"'#]+)[\"'][^>]*>(.*?)</a>", doc, re.S | re.I):
        href = urllib.parse.urljoin(url, html.unescape(m.group(1).strip()))
        txt = html.unescape(re.sub(r"<[^>]+>|\s+", " ", m.group(2))).strip()
        links.append((href, txt))
    body = re.sub(r"<(script|style|noscript|svg|nav|header|footer|form|iframe)\b.*?</\1>", " ", doc, flags=re.S | re.I)
    text = _text(body)
    # the footer often holds the phone and the VHF channel: kept too, after the rest, marked
    foot = _text(" ".join(re.findall(r"<footer\b.*?</footer>", doc, re.S | re.I)))
    if foot:
        text += "\n" + "\n".join("[footer] " + l for l in foot.splitlines())
    return {"url": url, "title": title, "text": text, "links": links}


def _text(fragment: str) -> str:
    body = re.sub(r"<!--.*?-->", " ", fragment, flags=re.S)
    body = re.sub(r"<(script|style|noscript|svg)\b.*?</\1>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<(br|p|div|li|tr|h\d|section|article|td|dd|dt|span|a)\b[^>]*>", "\n", body, flags=re.I)
    text = html.unescape(re.sub(r"<[^>]+>", " ", body)).replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in text.splitlines()]
    return "\n".join(l for l in lines if l)


def crawl(url: str, keywords: tuple[str, ...] = (), max_pages: int = MAX_PAGES,
          require: tuple[str, ...] = ()) -> list[dict]:
    """The start page and up to max_pages − 1 pages it links to on the same site whose address or
    link text contains a keyword (most matching first); with require, only links that also contain
    one of those words (a marina's name on its operator's site). When the page given is gone, the
    site's home page is the start. Aggregator addresses are not crawled."""
    if not url or is_aggregator(url):
        return []
    if "//" not in url:
        url = "https://" + url
    first = fetch_page(url)
    if first is None and url.startswith("https://"):
        first = fetch_page("http://" + url[8:])
    if first is None:                                  # a moved page (404): the same site's home page
        root = re.match(r"(https?://[^/]+)", url).group(1) + "/"
        if root.rstrip("/") != url.rstrip("/"):
            first = fetch_page(root)
    if first is None:
        return []
    site = _site(_host(first["url"]))
    seen, scored = {first["url"].rstrip("/")}, []
    for href, txt in first["links"]:
        if not href.startswith("http") or _site(_host(href)) != site or re.search(r"\.(pdf|jpe?g|png|gif|zip|docx?)(\?|$)", href, re.I):
            continue
        k = href.split("#")[0].rstrip("/")
        if k in seen:
            continue
        hay = (href + " " + txt).lower()
        if require and not any(w in hay for w in require):
            continue
        score = sum(1 for w in keywords if w in hay)
        if score:
            seen.add(k)
            scored.append((score, k))
    pages = [first]
    for _, href in sorted(scored, key=lambda x: -x[0])[:max_pages - 1]:
        p = fetch_page(href)
        if p:
            pages.append(p)
    return pages


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("url")
    ap.add_argument("keywords", nargs="*")
    a = ap.parse_args()
    for p in crawl(a.url, tuple(a.keywords)):
        print(f"--- {p['url']}  ({p['title']})")
        print(p["text"][:400])


if __name__ == "__main__":
    main()
