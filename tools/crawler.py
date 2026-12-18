"""A small, polite web crawler: the text of one site's relevant pages.

`crawl(url, keywords)` reads a site's start page and the pages it links to on the same site whose
link text or address contains one of the keywords (e.g. "moorage", "fuel", "contact"), at most
MAX_PAGES, one link deep. It obeys the site's robots.txt, including the rate it asks for
(Crawl-delay, Request-rate; a site asking more than MAX_CRAWL_DELAY_S between pages is not crawled),
waits at least HOST_GAP_S between two requests to the same host, sends the planner's generic User-Agent, and reads only HTML (no PDFs or images).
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
import json
import re
import threading
import time
import urllib.parse
import urllib.robotparser
from pathlib import Path

from .common import CACHE_DIR, USER_AGENT, HtmlText, http_bytes, utf8_console

CRAWL_DIR = CACHE_DIR / "crawl"
MAX_AGE_DAYS = 30
MAX_PAGES = 8
HOST_GAP_S = 2.0
MAX_CRAWL_DELAY_S = 60.0          # a site asking for more between pages: not crawled (8 pages would take too long)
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
_gap: dict[str, float] = {}                     # per host: the gap its robots.txt asks for, if longer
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
            due = _last.get(host, 0.0) + max(HOST_GAP_S, _gap.get(host, 0.0))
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
            rp.parse(http_bytes(key + "/robots.txt", timeout=PAGE_TIMEOUT_S, retries=1)   # none is normal: asked once
                     .decode("utf-8", "replace").splitlines())
        except Exception:
            rp = None                                   # none, or unreadable: no rules
        _robots[key] = rp
        if rp is not None:
            _gap[_host(url)] = robots_gap(rp)
    rp = _robots[key]
    if rp is not None and _gap.get(_host(url), 0.0) > MAX_CRAWL_DELAY_S:
        return False                                # it asks for a slower pace than a crawl can keep
    return rp is None or rp.can_fetch(USER_AGENT, url)


def robots_gap(rp: urllib.robotparser.RobotFileParser) -> float:
    """Seconds between two pages that robots.txt asks of the planner's User-Agent (or of every
    agent): Crawl-delay, or Request-rate as requests per seconds; 0 when it asks for none."""
    gap = 0.0
    try:
        d = rp.crawl_delay(USER_AGENT)
        if d:
            gap = float(d)
        r = rp.request_rate(USER_AGENT)
        if r and r.requests:
            gap = max(gap, r.seconds / r.requests)
    except (TypeError, ValueError):
        pass
    return gap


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
        raw = http_bytes(url, timeout=PAGE_TIMEOUT_S)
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


BLOCK_TAGS = ("br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article",
              "td", "dd", "dt", "span", "a")
PAGE_FURNITURE = ("nav", "header", "footer", "form", "iframe")     # menus and forms: not the page's own text


class _Page(HtmlText):
    """One pass of the HTML parser over a page: its text without scripts and page furniture, a new
    line at each block, the footer's text on its own, the title and the links."""

    def __init__(self, url: str):
        super().__init__(skip=HtmlText.SKIP + PAGE_FURNITURE, breaks=BLOCK_TAGS)
        self.url, self.title, self.links, self.foot = url, None, [], []
        self._title: list[str] | None = None
        self._a: tuple[str, list[str]] | None = None

    def _in_footer(self) -> bool:
        return self.inside("footer") and not self.inside(*HtmlText.SKIP)

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if self._in_footer():
            self.foot.append("\n" if tag in self.breaks else " ")
        if tag == "title" and self.title is None:
            self._title = []
        elif tag == "a":
            href = (dict(attrs).get("href") or "").strip()     # a link to a place on a page is not followed
            self._a = (urllib.parse.urljoin(self.url, href), []) if href and "#" not in href else None

    def handle_endtag(self, tag):
        super().handle_endtag(tag)
        if self._in_footer():
            self.foot.append(" ")
        if tag == "title" and self._title is not None:
            self.title, self._title = " ".join("".join(self._title).split()), None
        elif tag == "a" and self._a:
            self.links.append((self._a[0], " ".join("".join(self._a[1]).split())))
            self._a = None

    def handle_data(self, data):
        super().handle_data(data)
        if self.inside(*HtmlText.SKIP):
            return
        if self._in_footer():
            self.foot.append(data)
        if self._title is not None:
            self._title.append(data)
        if self._a:
            self._a[1].append(data)


def _lines(text: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", l).strip() for l in text.replace("\xa0", " ").splitlines()]
    return "\n".join(l for l in lines if l)


def parse_html(doc: str, url: str) -> dict:
    """Title, visible text (one line per block) and links of an HTML document."""
    p = _Page(url)
    p.feed(doc)
    p.close()
    text = _lines(p.text())
    # the footer often holds the phone and the VHF channel: kept too, after the rest, marked
    foot = _lines("".join(p.foot))
    if foot:
        text += "\n" + "\n".join("[footer] " + l for l in foot.splitlines())
    return {"url": url, "title": p.title or "", "text": text, "links": p.links}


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
