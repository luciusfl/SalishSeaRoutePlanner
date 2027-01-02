"""The multi-day trip page: one plan of a trip of several days, from the day plans.

Each day is planned on its own (route.py ... --day N --prompt "…" --pdf dayN.pdf --map dayN.html
--json dayN.json, the three files side by side). This puts them together:

  - a summary page: per day its date, departure and arrival, route (start, passes and via points,
    end), distance, time underway and average speed, sunset and the motoring; for each night but the
    last, the stop at that day's destination (route.night_stop: its anchorages rated for the night,
    best first; a berth at the destination marina when the best is not advised; else the nearest
    anchorage offered within NEAR_NM), the overnight wind and a minus tide; the trip's own notes;
  - one PDF (--pdf): the summary page, then every day's plan, with the page each day starts on;
  - the map page (--map DIR): DIR/index.html with a box per day, which shows that day's map page
    (DIR/dayN.html) below, for the artifact; and with --html one file holding them all (plans/).

    uv run -m tools.multiday day1.json day2.json day3.json --pdf plans/A-B-2026-12-26.pdf
        --map SCRATCH/trip --html plans/A-B-2026-12-26.html [--title "A → B in three days"] [--note "…"]
"""
from __future__ import annotations

import argparse
import html
import json
import re
from datetime import datetime
from pathlib import Path

from .common import LOCAL_TZ, distance_m
from .units import nm_from_metres
from .map import PRINT_PAGE
from .sun import sun_times

NEAR_NM = 3.0          # without an anchorage at the destination: the nearest offered within this
RED = "<span class='red'>%s</span>"


def _t(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(LOCAL_TZ)


def _hm(h: float) -> str:
    m = round(h * 60)
    return f"{m // 60} h {m % 60:02d} min" if m >= 60 else f"{m} min"


def _place(name: str) -> str:
    """A waypoint's name as a place: "Off Oak Harbor Marina" -> "Oak Harbor Marina", "Mosquito Pass 3" -> "Mosquito Pass",
    "Swantown Marina,Olympia" -> "Swantown Marina"."""
    name = re.sub(r"^(Off|In) ", "", name.split(",")[0].strip())
    return re.sub(r" \d+$", "", name)


def route_line(j: dict) -> str:
    """Start → the tidal gates and named via points in the order passed → end."""
    legs = j["legs"]
    seen = []
    for t, n in sorted([(g["t"], g["name"]) for g in j.get("gates", [])] +
                       [(l["end"], _place(l["to"]["name"])) for l in legs[:-1]
                        if not re.match(r"(Off|In) |WP\d+$", l["to"]["name"])]):   # named via points only
        if n not in seen:
            seen.append(n)
    ends = [_place(legs[0]["from"]["name"]), _place(legs[-1]["to"]["name"])]
    return " → ".join([ends[0]] + [n for n in seen if n not in ends] + [ends[1]])


def _red_wind(w: str) -> str:
    """Every wind or gust figure over route.WINDY_KN (20 kn) in red: '14–24 kn, gusts 38, from S',
    'up to 34 kn', 'gusts of 25 kn or more (44 kn)'. w is HTML already."""
    from .route import WINDY_KN
    red = lambda s, n: RED % s if int(n) > WINDY_KN else s
    w = re.sub(r"(\d+)–(\d+) kn", lambda m: f"{m[1]}–" + red(f"{m[2]} kn", m[2]), w)
    w = re.sub(r"(?<![–\d])(\d+) kn(?!</span>| or more)", lambda m: red(m[0], m[1]), w)   # not a threshold
    return re.sub(r"(gusts? (?:to )?)(\d+)(?! kn)", lambda m: m[1] + red(m[2], m[2]), w)


def _tide(mt: dict | None) -> str:
    from .route import MINUS_TIDE_FT
    if not mt:                                    # said, not left out: the depth at anchor rests on it
        return "Lowest tide overnight: not known, as no tide station gave a prediction; check it before you stop there"
    s = f"{mt['ft']:+.1f} ft at {_t(mt['time']):%a %H:%M}".replace("-", "−")
    return "Lowest tide overnight: " + (RED % s if mt["ft"] < MINUS_TIDE_FT else s) + f" ({mt['station'].title()} station)"


def night(j: dict, until: datetime | None = None) -> dict | None:
    """The night's stop after a day: {text, wind, tide}, or None. The tide: the lowest from arrival to
    until (the next day's departure; route.overnight_low_tide)."""
    end = j["legs"][-1]["to"]
    anch = j.get("anchorages") or {}
    here = anch.get("at_end") or []
    marina = (j.get("marinas") or {}).get("destination")
    berth = (f"<a href='{marina['link']}'>{html.escape(marina['name'])}</a>" if marina else None)
    if here:
        a = here[0]
        c = a["cells"]
        name = f"<a href='{a['link']}'>{html.escape(a['name'])}</a>"
        if a["rating"] in ("not advised", "unusable") and berth:
            text = (f"{berth}: take a berth; anchoring at {name} is <b>{a['rating']}</b> tonight "
                    f"({html.escape(c['why'])})")
        else:
            text = f"{name} <b>{a['rating']}</b>; {html.escape(c['why'])}"
        return {"text": text, "wind": "Wind overnight: " + _red_wind(html.escape(c["wind"])), "tide": _tide(_low(a, j, until))}
    if berth:
        return {"text": f"{berth} (marina)", "wind": None, "tide": _tide(_low({**marina, "arrive": j["arrive"]}, j, until))}
    near = [a for a in anch.get("offered", [])
            if nm_from_metres(distance_m(a["lat"], a["lon"], end["lat"], end["lon"])) <= NEAR_NM]
    if not near:
        return None
    a = min(near, key=lambda x: distance_m(x["lat"], x["lon"], end["lat"], end["lon"]))
    c = a["cells"]
    return {"text": f"<a href='{a['link']}'>{html.escape(a['name'])}</a> <b>{a['rating']}</b>; {html.escape(c['why'])}",
            "wind": "Wind overnight: " + _red_wind(html.escape(c["wind"])), "tide": _tide(_low(a, j, until))}


def _low(x: dict, j: dict, until: datetime | None) -> dict | None:
    """The lowest tide at x from the day's arrival to until (default: 08:00 the next morning)."""
    from datetime import timedelta
    from .route import overnight_low_tide
    arr = _t(j["arrive"])
    until = until or (arr + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0)
    return overnight_low_tide({"lat": x["lat"], "lon": x["lon"], "arrive": x.get("arrive") or j["arrive"]}, until)


def warnings(j: dict) -> list[str]:
    """The day's warnings, each its first sentence, as HTML (links kept, wind over 20 kn in red)."""
    from .map import _md
    out = []
    for w in j.get("warnings") or []:
        w = str(w.get("text") if isinstance(w, dict) else w)
        first = w.strip()
        for m in re.finditer(r"(?<=[.!?”])(?<!\bU\.S\.)\s+(?=[A-Z“])", first):   # the first sentence end outside a quote, not "U.S." in a zone's name
            if first.count("“", 0, m.start()) == first.count("”", 0, m.start()):
                first = first[:m.start()]
                break
        out.append(_red_wind(_md(first)))
    return out


def day_box(j: dict, n: int, next_depart: datetime | None = None) -> dict:
    """The summary of one day."""
    legs = j["legs"]
    dep, arr = _t(j["depart"]), _t(j["arrive"])
    nm = sum(l["dist_nm"] for l in legs)
    h = (arr - dep).total_seconds() / 3600
    motor = sum(s["dist_nm"] for l in legs for s in l.get("steps", []) if s.get("mode") == "motor")
    end = legs[-1]["to"]
    sunset = sun_times(end["lat"], end["lon"], dep.date()).sunset.astimezone(LOCAL_TZ)   # the departure day's
    gap = (sunset - arr).total_seconds() / 3600
    sun = f"Sunset {sunset:%H:%M} · " + ("arrives right at sunset" if 0 <= gap < 1 else f"arrives {_hm(gap)} before it" if gap >= 0 else RED % f"arrives {_hm(-gap)} after it")
    if (j.get("boat") or {}).get("type") != "powerboat":
        sun += f" · motors {motor:.1f} nm" if motor >= 0.1 else " · all under sail"
    box = {"title": f"Day {j.get('day') or n} · {dep:%a %d %b}",
           "times": f"{dep:%H:%M} → {arr:%H:%M} {arr.tzname()}" + ("" if arr.date() == dep.date() else f" ({arr:%a})"),
           "route": html.escape(route_line(j)), "fig": f"{nm:.1f} nm · {_hm(h)} · avg {nm / h:.1f} kn", "sun": sun}
    if ns := night(j, next_depart):               # the last night too, its tide until 08:00 (_low)
        box["night"] = ns
    box["warn"] = warnings(j)
    return box


CSS = """:root{color-scheme:light dark;--bg:light-dark(#fff,#0e1113);--ink:light-dark(#101418,#e9eef0);--soft:light-dark(#4a545c,#a9b5bd);
--rule:light-dark(#9ab,#3a454d);--sel:light-dark(#f3f7fb,#17212a);--selb:light-dark(#136,#7fb0d9);--red:light-dark(#c00,#ff6b6b);--link:light-dark(#0645ad,#8ab4f8)}
:root[data-theme=light]{color-scheme:light}:root[data-theme=dark]{color-scheme:dark}
body{font:14px/1.35 -apple-system,Segoe UI,Arial,sans-serif;margin:18px;background:var(--bg);color:var(--ink)}h1{font-size:20px;margin:0 0 4px}a{color:var(--link)}
.sub{color:var(--soft);margin:2px 0}.days{display:flex;gap:12px;margin:12px 0;flex-wrap:wrap}.day{flex:1;min-width:230px;border:1px solid var(--rule);border-radius:6px;padding:10px;cursor:pointer}
.day.sel{border:2px solid var(--selb);background:var(--sel)}.day h2{font-size:15px;margin:0 0 4px}.day p{margin:3px 0}.red{color:var(--red);font-weight:600}
.note{margin:10px 0}.day ul{margin:4px 0 0;padding-left:18px}.day li{margin:2px 0}.dz{margin:6px 0}.dz a{font-weight:600}
iframe{width:100%;height:1400px;border:0;margin-top:14px;display:block}
@media print{:root{color-scheme:light}body{margin:0}.day{break-inside:avoid;cursor:auto}.dz{display:none}}"""

# In each day page: the trip's fit (no side padding, the map as wide as the header, no scroll bar of
# its own), its height sent to the trip page and the trip's theme taken. By message, as a page opened
# from a file can't reach into its frames.
CHILD = ("<script>(function(){if(parent===window)return;const st=document.createElement('style');"
         "st.textContent='html{overflow:hidden}body{margin-left:0!important;margin-right:0!important}"
         ".band,.legend,.static figcaption{padding-left:0!important;padding-right:0!important}"
         "#map,.static img{width:100%!important;margin-left:0!important;margin-right:0!important}';document.head.appendChild(st);"
         "let last=0;const send=()=>{const h=document.documentElement.scrollHeight;if(h!==last){last=h;parent.postMessage({tripH:h},'*')}};"
         "new ResizeObserver(send).observe(document.body);addEventListener('load',send);"
         "addEventListener('message',e=>{if(e.source!==parent||!e.data||!('tripTheme' in e.data))return;"
         "const r=document.documentElement,t=e.data.tripTheme;if(t)r.dataset.theme=t;else delete r.dataset.theme;last=0;send()});send()})()</script>")

# the trip page: one day page shown at a time, each frame as tall as its page, the theme passed on
SCRIPT = ("<script>const N=%d,F=[...Array(N).keys()].map(i=>document.getElementById('f'+i));"
          "function pick(i){F.forEach((f,j)=>{f.style.display=j==i?'block':'none';document.getElementById('d'+j).classList.toggle('sel',j==i)});th()}"
          "addEventListener('message',e=>{const f=F.find(f=>f.contentWindow===e.source);if(f&&e.data&&e.data.tripH)f.style.height=e.data.tripH+'px'});"
          "function th(){const t=document.documentElement.dataset.theme||'';F.forEach(f=>{try{f.contentWindow.postMessage({tripTheme:t},'*')}catch(e){}})}"
          "F.forEach(f=>{f.scrolling='no';f.addEventListener('load',th)});"
          "new MutationObserver(th).observe(document.documentElement,{attributes:true,attributeFilter:['data-theme']})</script>")


def with_child(day: str) -> str:
    """A day page with CHILD added."""
    return day.replace("</body>", CHILD + "</body>", 1) if "</body>" in day else day + CHILD


def page(days: list[dict], plans: list[dict], title: str, notes: list[str], mode: str,
         day_html: list[Path], starts: list[int] | None = None) -> str:
    """The trip page. mode: "pdf" (the summary only), "art" (dayN.html beside it) or "html" (one file)."""
    boxes = "".join(
        f"<div class='day{' sel' if i == 0 and mode != 'pdf' else ''}'" + ("" if mode == "pdf" else f" onclick='pick({i})'") + f" id='d{i}'>"
        f"<h2>{d['title']}</h2><p><b>{d['times']}</b></p><p>{d['route']} · {d['fig']}</p>"
        + "".join(f"<p>{p}</p>" for p in ((("Night: " + d["night"]["text"]) if "night" in d else None),
                                          d.get("night", {}).get("wind"), d.get("night", {}).get("tide"), d["sun"]) if p)
        + ("<ul>" + "".join(f"<li>{w}</li>" for w in d["warn"]) + "</ul>" if d.get("warn") else "")
        + "</div>" for i, d in enumerate(days))
    notes = [html.escape(n) for n in notes]
    if mode == "pdf" and starts:
        notes.append("Each day's full plan follows: " + ", ".join(f"day {i + 1} from page {p}" for i, p in enumerate(starts)) + ".")
    frames = ""
    if mode in ("art", "html"):
        src = (lambda i: f"src='day{i + 1}.html'") if mode == "art" else \
              (lambda i: "srcdoc=\"" + html.escape(with_child(day_html[i].read_text(encoding="utf-8")), quote=True) + "\"")
        frames = "".join(f"<iframe id='f{i}' title='Day {i + 1}' style='display:{'block' if i == 0 else 'none'}' {src(i)}></iframe>"
                         for i in range(len(days))) + SCRIPT % len(days)
    b = plans[0]["boat"]
    sub = html.escape(b["header"]) if b.get("header") else (
           f"{html.escape(b['name'])} · draft {b['draft_ft']:g} ft · air draft {b['air_draft_ft']:g} ft")
    prompt = plans[0].get("prompt")
    dz = ""
    if mode != "pdf":           # the whole trip in DeepZoom: one route per day, each with its own departure
        from .map import DEEPZOOM, DEEPZOOM_ROUTE_ID, deepzoom_block, deepzoom_route, deepzoom_trip
        trip = deepzoom_trip([deepzoom_route(j, f"{title}: day {i + 1}", f"{DEEPZOOM_ROUTE_ID}-day{i + 1}")
                              for i, j in enumerate(plans)])
        dz = (f"<p class='dz'><a href='{DEEPZOOM}/' id='dzbtn'>Trip in DeepZoom</a> <span id='dzmsg' class='sub' role='status'></span></p>"
              + deepzoom_block(trip))
    return (f"<!DOCTYPE html><html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
            f"<title>{html.escape(title)}</title>"
            "<meta name='claude:search' content='A multi-day boat trip plan: one box per day with departure, arrival, distance, the night&#39;s anchorage, "
            "overnight wind and tide. Click a day to see its full plan with a chart map, warnings, tidal gates and anchorages. A passage plan or cruise itinerary.'>"
            f"<style>{CSS}@media print{{{PRINT_PAGE}}}</style></head><body><h1>{html.escape(title)}</h1><p class='sub'>{sub}</p>"
            + (f"<p class='sub'>Prompt: “{html.escape(prompt)}”</p>" if prompt else "")
            + dz + f"<div class='days'>{boxes}</div>" + "".join(f"<p class='note'>{x}</p>" for x in notes) + frames + "</body></html>")


def build(day_json: list[Path], pdf: Path | None = None, map_dir: Path | None = None, html_file: Path | None = None,
          title: str | None = None, notes: list[str] = ()) -> dict:
    """Make the trip's outputs from the day plans (each dayN.json with its .pdf and .html beside it)."""
    plans = [json.loads(Path(p).read_text(encoding="utf-8")) for p in day_json]
    stems = [Path(p).with_suffix("") for p in day_json]
    day_html = [s.with_suffix(".html") for s in stems]
    days = [day_box(j, i + 1, _t(plans[i + 1]["depart"]) if i + 1 < len(plans) else None)
            for i, j in enumerate(plans)]
    n = len(plans)
    title = title or (f"{_place(plans[0]['legs'][0]['from']['name'])} → {_place(plans[-1]['legs'][-1]['to']['name'])} "
                      f"in {['', 'one', 'two', 'three', 'four', 'five', 'six', 'seven'][n] if n < 8 else n} days")
    out = {"title": title}
    if pdf is not None:
        import tempfile
        from pypdf import PdfReader, PdfWriter
        from .pdf import write_pdf
        pdfs = [s.with_suffix(".pdf") for s in stems]
        starts, p = [], 2
        for f in pdfs:
            starts.append(p)
            p += len(PdfReader(f).pages)
        with tempfile.TemporaryDirectory() as tmp:
            summary = lambda: write_pdf(page(days, plans, title, notes, "pdf", day_html, starts), Path(tmp) / "summary.pdf")
            summ = summary()
            if (more := len(PdfReader(summ).pages) - 1):      # a long summary: the days start that much later
                starts = [s + more for s in starts]
                summ = summary()
            w = PdfWriter()
            for f in [summ] + pdfs:
                for pg in PdfReader(f).pages:
                    w.add_page(pg)
            Path(pdf).parent.mkdir(parents=True, exist_ok=True)
            with open(pdf, "wb") as fh:
                w.write(fh)
        out["pdf"], out["pages"] = str(pdf), len(w.pages)
    if map_dir is not None:
        d = Path(map_dir)
        d.mkdir(parents=True, exist_ok=True)
        (d / "index.html").write_text(page(days, plans, title, notes, "art", day_html), encoding="utf-8")
        for i, f in enumerate(day_html):
            (d / f"day{i + 1}.html").write_text(with_child(f.read_text(encoding="utf-8")), encoding="utf-8")
        out["map"] = str(d / "index.html")
    if html_file is not None:
        Path(html_file).parent.mkdir(parents=True, exist_ok=True)
        Path(html_file).write_text(page(days, plans, title, notes, "html", day_html), encoding="utf-8")
        out["html"] = str(html_file)
    return out


def main() -> None:
    from .common import utf8_console
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("days", nargs="+", help="each day's route.py --json file, in order (its .pdf and .html beside it)")
    ap.add_argument("--pdf", help="the trip's PDF: the summary page, then each day's plan")
    ap.add_argument("--map", help="folder for the map page: index.html and day1.html ... (for the artifact)")
    ap.add_argument("--html", help="the map page as one file (plans/<From>-<To>-<date>.html)")
    ap.add_argument("--title", help="default: \"<From> → <To> in N days\"")
    ap.add_argument("--note", action="append", default=[], help="a note for the whole trip (repeatable)")
    a = ap.parse_args()
    out = build([Path(p) for p in a.days], a.pdf and Path(a.pdf), a.map and Path(a.map),
                a.html and Path(a.html), a.title, a.note)
    print(f"Your trip is ready: {out['title']}.")
    for key, what in (("pdf", "PDF"), ("map", "Map page"), ("html", "Map page as one file")):
        if key in out:
            print(f"{what}: {out[key]}" + (f" ({out['pages']} pages)" if key == "pdf" else ""))


if __name__ == "__main__":
    main()
