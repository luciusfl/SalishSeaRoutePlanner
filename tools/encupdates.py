"""When the NOAA chart answers kept on this computer must be fetched again: the ENC Direct answers in
.cache/enc/, the region's hazard list built from them (depth.hazard_layers) and the path finder's
painted tiles (.cache/pathgrid/).

Rocks, soundings and wrecks seldom change, so these are not fetched again by age but when NOAA says
something changed. Two signals, each checked once a month (the user's choice, 2026-12-20), in the first run that needs a chart:

- NOAA's ENC Product Catalog (charts.noaa.gov/ENCs/ENCProdCat.xml, about 10 MB, rewritten nightly):
  every chart cell with its coverage and the issue date of its latest edition or update. A kept
  answer about a box is fetched again when a cell whose coverage reaches into the box was issued
  after the answer was fetched. ENC Direct says its data "will be updated weekly", so it gets
  LAG_DAYS to load a new cell: an answer fetched before the cell's issue date plus LAG_DAYS is fetched
  again, at most once a day during that week (answers younger than a day are kept), and for good
  once the week is over.
- ENC Direct itself: how many features each layer the planner reads holds in the region, per chart
  scale (count-only queries, about 40). ENC Direct does not follow the catalogue cell for cell (on
  2026-12-18 it served 18 harbour cells no longer in the catalogue, US5WA12M among them, and none of
  the 46 approach cells, US4WA1..., the catalogue lists for the region), so it can change without the
  catalogue saying so. When a count differs from the month before, every answer fetched before is
  fetched again.

Without the catalogue (it can't be fetched and the copy kept is older than CATALOG_VALID_DAYS),
answers are kept FALLBACK_DAYS. Nothing is kept longer than MAX_DAYS.
State in .cache/enc/updates.json (local only, like the rest of .cache/enc/).

CLI: uv run -m tools.encupdates  (checks now and says which cells changed lately)
"""
from __future__ import annotations

import json
import sys
import threading
import time
from datetime import datetime, timezone

from .common import ENC_CACHE, http_bytes

CATALOG_URL = "https://charts.noaa.gov/ENCs/ENCProdCat.xml"
STATE_FILE = ENC_CACHE / "updates.json"
REGION = (46.9, -125.4, 50.5, -122.0)   # s, w, n, e: the NOAA charts' part of the path finder's region (cells reaching into it are kept; west of 125.4 W and north of 50.5 N there are no NOAA charts of the routes, only Washington's outer coast)
CATALOG_EVERY_DAYS = 30                 # the catalogue is read once a month (the user's choice, 2026-12-20; NOAA rewrites it nightly)
COUNTS_EVERY_DAYS = 30                  # ENC Direct's counts: once a month too (the user's choice)
LAG_DAYS = 7                            # ENC Direct: "updated weekly"
CATALOG_VALID_DAYS = 60                 # a kept catalogue older than this (two missed monthly reads) is not relied on
FALLBACK_DAYS = 7                       # without the catalogue
MAX_DAYS = 90                           # kept at most this long whatever the signals say
PAD_DEG = 0.02                          # a query's box is widened by this (about 2 km) before it is matched
DAY = 86400.0

_lock = threading.Lock()
_state: dict | None = None
_checked = False                        # checked in this run (once, even when the check failed)


def _load() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save(st: dict) -> None:
    from .common import write_atomic
    try:
        write_atomic(STATE_FILE, json.dumps(st))
    except OSError:
        pass


def _day_end(d: str | None) -> float | None:
    """The end of a catalogue date (YYYY-MM-DD, UTC), as epoch seconds: the hour of issue is not given."""
    try:
        return datetime.strptime(d, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() + DAY
    except (TypeError, ValueError):
        return None


def parse_catalog(xml: bytes) -> list[list]:
    """[[name, issued (epoch, end of the day), s, w, n, e], ...] of the cells whose coverage reaches
    into REGION, active or cancelled; issued is the later of the issue date and the update
    application date of the latest edition or update."""
    import xml.etree.ElementTree as ET
    s0, w0, n0, e0 = REGION
    out = []
    for c in ET.fromstring(xml).iter("cell"):
        la, lo = [], []
        for v in c.iter("vertex"):
            try:
                la.append(float(v.findtext("lat")))
                lo.append(float(v.findtext("long")))
            except (TypeError, ValueError):
                pass
        if not la or max(la) < s0 or min(la) > n0 or max(lo) < w0 or min(lo) > e0:
            continue
        t = [x for x in (_day_end(c.findtext("isdt")), _day_end(c.findtext("uadt"))) if x]
        if t:
            out.append([c.findtext("name"), max(t), min(la), min(lo), max(la), max(lo)])
    return out


def _counts() -> dict[str, int]:
    """Features per chart scale and layer in the region, as ENC Direct serves them now."""
    from concurrent.futures import ThreadPoolExecutor
    from . import depth
    box = {**depth.SALISH_BOX, "xmin": REGION[1], "ymax": REGION[2]}
    keys = ("coverage", "land", "depth", "dredged") + depth.HAZARD_LAYERS
    jobs = [(svc, k, lid) for svc in depth.SCALES for k, lid in depth._layer_ids(svc).items() if k in keys]

    def count(job):
        svc, k, lid = job
        from .services import NOAA_CHARTS
        d = NOAA_CHARTS.answer(f"{depth.ENC}/{svc}/MapServer/{lid}/query",
                               {"geometry": json.dumps(box), "geometryType": "esriGeometryEnvelope", "inSR": 4326,
                                "spatialRel": "esriSpatialRelIntersects", "returnCountOnly": "true", "f": "json"})
        if "count" not in d:
            raise RuntimeError(f"{svc}/{k}: {str(d)[:120]}")
        return f"{svc}|{k}", int(d["count"])
    with ThreadPoolExecutor(max_workers=8) as ex:
        return dict(ex.map(count, jobs))


def check(force: bool = False, log=None) -> dict:
    """The state, with the catalogue and ENC Direct's counts checked if that is due (each monthly, at
    most once a run; in a plan only when no catalogue is kept, else by the background download). A
    failed check keeps the state as it was: tried again in the next run."""
    global _state, _checked
    log = log or (lambda m: print(m, file=sys.stderr))
    with _lock:
        if _state is not None and (_checked and not force):
            return _state
        st = _load()
        now = time.time()
        from . import common
        # a plan does not check (the background download does), unless there is no catalogue kept at all
        due = force or (not _checked and not (common.PLAN and st.get("cells")))
        _checked = True
        if due and now - st.get("catalog_checked", 0) > CATALOG_EVERY_DAYS * DAY:
            try:
                cells = parse_catalog(http_bytes(CATALOG_URL, None))
                if not cells:
                    raise ValueError("no cells in the region")
                st["cells"], st["catalog_checked"] = cells, now
            except Exception as ex:
                log(f"NOAA's chart catalogue could not be read ({str(ex)[:100]}); the copy kept is used")
        if due and now - st.get("counts_checked", 0) > COUNTS_EVERY_DAYS * DAY:
            try:
                counts = _counts()
                old = st.get("counts")
                if old and old != counts:
                    # a layer not counted before (the planner reads it only now) is no change of the charts
                    changed = sorted(k for k in old if counts.get(k) != old[k])
                    if changed:
                        st["reloaded"] = now
                        log(f"ENC Direct changed ({', '.join(changed[:6])}{' ...' if len(changed) > 6 else ''}): "
                            "the chart answers kept are fetched again")
                st["counts"], st["counts_checked"] = counts, now
            except Exception as ex:
                log(f"ENC Direct's feature counts could not be read ({str(ex)[:100]}); checked again next run")
        if due:
            _save(st)
        _state = st
        return st


def last_change(box: tuple | None, st: dict | None = None) -> float | None:
    """The latest issue (epoch) of a cell reaching into box (s, w, n, e; None: the whole region),
    None if no cell does."""
    st = st if st is not None else check()
    t = None
    for _name, issued, s, w, n, e in st.get("cells", []):
        if box is None or not (n < box[0] - PAD_DEG or s > box[2] + PAD_DEG or e < box[1] - PAD_DEG or w > box[3] + PAD_DEG):
            t = issued if t is None or issued > t else t
    return t


def fresh(fetched: float, box: tuple | None = None, settle_days: float = 0) -> bool:
    """Whether something fetched (or built) at epoch `fetched` about box (s, w, n, e; None: the whole
    region) is still current. settle_days: extra wait for what is built from kept answers (a
    path-finder tile, painted from answers up to a day old, waits one day longer)."""
    return due_since(fetched, box, settle_days) is None


def due_since(fetched: float, box: tuple | None = None, settle_days: float = 0) -> float | None:
    """When something fetched at epoch `fetched` about box fell due (epoch s), None while it is current
    (fresh): MAX_DAYS after its fetch; when ENC Direct changed (reloaded); without the catalogue,
    FALLBACK_DAYS after its fetch; else at the issue of the newest cell in its box issued after it
    (or a day after its fetch, while ENC Direct may not have loaded that cell yet). For the plans'
    out-of-date warnings (common.used_due), counted against MAX_DAYS."""
    now = time.time()
    age = now - fetched
    if age > MAX_DAYS * DAY:
        return fetched + MAX_DAYS * DAY
    if age < -DAY:
        return now
    st = check()
    if fetched < st.get("reloaded", 0):
        return st["reloaded"]
    if not st.get("cells") or now - st.get("catalog_checked", 0) > CATALOG_VALID_DAYS * DAY:
        return None if age < FALLBACK_DAYS * DAY else fetched + FALLBACK_DAYS * DAY
    u = last_change(box, st)
    if u is None or fetched >= u + (LAG_DAYS + settle_days) * DAY:
        return None
    if fetched >= u:
        return None if age < DAY else fetched + DAY   # ENC Direct may not have loaded the new cell yet: ask daily
    return u


def query_box(params: dict) -> tuple | None:
    """(s, w, n, e) of an ENC Direct query's geometry (inSR 4326: envelope, polyline, polygon, point,
    multipoint), widened by its buffer distance; None when it has none (a layer description)."""
    try:
        g = json.loads(params["geometry"]) if isinstance(params.get("geometry"), str) else params.get("geometry")
    except (KeyError, ValueError, TypeError):
        return None
    if not isinstance(g, dict):
        return None
    if "xmin" in g:
        s, w, n, e = g["ymin"], g["xmin"], g["ymax"], g["xmax"]
    else:
        pts = [p for k in ("paths", "rings") for part in g.get(k, []) for p in part] + list(g.get("points", []))
        if "x" in g:
            pts.append([g["x"], g["y"]])
        if not pts:
            return None
        s, n = min(p[1] for p in pts), max(p[1] for p in pts)
        w, e = min(p[0] for p in pts), max(p[0] for p in pts)
    try:
        pad = float(params.get("distance") or 0) / 111000.0
    except (TypeError, ValueError):
        pad = 0.0
    return s - pad, w - pad * 1.5, n + pad, e + pad * 1.5


def main():
    from .common import utf8_console
    utf8_console()
    st = check(force=True, log=print)
    cells = sorted(st.get("cells", []), key=lambda c: -c[1])
    when = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if t else "never"
    print(f"Catalogue checked {when(st.get('catalog_checked'))}: {len(cells)} cells in the region")
    print(f"ENC Direct counts checked {when(st.get('counts_checked'))}; last change seen {when(st.get('reloaded'))}")
    print("Latest cell issues:")
    for name, issued, *_ in cells[:10]:
        print(f"  {name}  {datetime.fromtimestamp(issued - DAY, timezone.utc):%Y-%m-%d}")


if __name__ == "__main__":
    main()
