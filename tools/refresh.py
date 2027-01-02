"""The background refresh of data due: a plan never waits for it (common.PLAN), the background
download does it (prime.py, step 1 of its run).

A plan that finds kept data due to be fetched again uses it as kept and puts it on a list
(common.want_refresh, .cache/busy/refresh_wanted.json): a family of files (fetch_cycle.json), a
stored answer (common.stored_json), a path-finder tile, the US hazard list. This step then fetches
again, one request at a time like the rest of the background download:

  1. every family of FAMILIES that is due, whether a plan used it or not, each by the tool that
     builds it;
  2. the station maps, when a station list changed (stationmap.due);
  3. NOAA's chart catalogue and ENC Direct's counts (encupdates.check, monthly);
  4. the plans' list: the stored answers, the path-finder tiles and the hazard list still due;
  5. the depth samples older than their age (depth.refresh_samples).

Each item is tried on its own: one that fails stays due and on the list, tried again next time.
The NONNA depth squares a plan used past their age, or could not get, are fetched by the download's
NONNA step (chs.nonna_wanted).

    uv run -m tools.refresh            what is due (nothing fetched)
    uv run -m tools.refresh --run      refresh it now, in this window
    uv run -m tools.refresh --ship     before committing refreshed files: bring this computer's fetch times
                                       (fetch_cycle_local.json) into fetch_cycle.json, which is in git, and
                                       delete the magnetic variation of years gone by
"""
from __future__ import annotations

import argparse
import json
import time

from . import common
from .common import FAMILIES, family_due, refresh_done, refresh_wanted


def _builders() -> dict:
    """family -> the call that fetches it again (for the families no cached_json refetch covers)."""
    from . import anchorages, chs, depth, marinas
    from . import ecmarine, route

    def sailing(fam):
        return lambda: [anchorages.sailing_directions(v) for v in anchorages.SD_VOLUMES if anchorages.sd_family(v) == fam]
    out = {
        "chs_land/": lambda: chs.build(force=True),
        "chs_clearances.json": lambda: chs.build_clearances(),
        "enc_clearances.json": depth.build_clearances,
        "enc_surveys.json": depth.build_surveys,
        "enc_named_waters.json": anchorages.named_waters,
        "nws_zones.json": route.nws_zone_outlines,
        "ec_marine_zones.json": ecmarine.zone_outlines,
        "osm_marinas.json": lambda: marinas.osm_data(refresh=True),
        "bluetopo_scheme.gpkg": lambda: depth._bluetopo_scheme().close(),
        "coastpilot/": lambda: [anchorages.coast_pilot(ch) for ch in anchorages.CP_CHAPTERS],
        "mooring_buoys.json": anchorages.build_buoys,
        # written by hand: the yearly check of their quotes against the pilot text; a quote not found
        # stays due and is listed in records_to_review.json, for a correction by hand
        "bridges.json": anchorages.check_bridge_quotes,
        "passes.json": anchorages.check_bridge_quotes,
    }
    for v in anchorages.SD_VOLUMES:
        out[anchorages.sd_family(v)] = sailing(anchorages.sd_family(v))
    return out


def due_families() -> list[str]:
    """The families of FAMILIES due now that a tool fetches again: not those written by hand, nor
    marinas.json, whose yearly rebuild reads every marina's own site (marinas.py --update): one site
    not answering would hold the background download, which waits for a server."""
    return [name for name, spec in FAMILIES.items()
            if family_due(name) and (spec[2] is not None or name in _BUILT)]


_BUILT = ("chs_land/", "chs_clearances.json", "enc_clearances.json", "enc_surveys.json", "enc_named_waters.json", "nws_zones.json", "ec_marine_zones.json",
          "osm_marinas.json", "bluetopo_scheme.gpkg", "coastpilot/", "mooring_buoys.json", "bridges.json", "passes.json",
          "sailingdirections_pac201.json", "sailingdirections_pac202.json")


def pending() -> list[str]:
    """What is due, in a few words each, without fetching anything (cheap: for prime.resume_background)."""
    from . import stationmap
    out = [f"family {n}" for n in due_families()]
    out += [f"station maps ({', '.join(stationmap.due())})"] if stationmap.due() else []
    w = [e for e in refresh_wanted() if e["kind"] != "family"]
    if w:
        kinds: dict[str, int] = {}
        for e in w:
            kinds[e["kind"]] = kinds.get(e["kind"], 0) + 1
        out.append("used past their age by plans: " + ", ".join(f"{n} {k}" for k, n in sorted(kinds.items())))
    return out


def _answer(item: dict) -> None:
    """Fetch a stored answer again (common.stored_json's), if it is still due."""
    folder = common.CACHE_DIR / item["folder"]
    key = common.answer_key(item["url"], item["params"])
    mt = common.answer_fetched(folder, item["max_age_days"], key)
    if mt is not None and time.time() - mt < item["max_age_days"] * 86400:
        if item["folder"] != "enc":
            return                                # fetched again since
        from . import encupdates                  # an ENC answer is also due when a chart in its box changed
        if encupdates.fresh(mt, encupdates.query_box(item["params"])):
            return
    data = common.http_json(item["url"], item["params"], post=item.get("post", False))
    if not (isinstance(data, dict) and "error" in data):
        common._answer_put(folder, item["max_age_days"], key, data)


def _tile(ident: str, log) -> None:
    from . import pathfinder
    ti, tj, cell = ident.split(",")
    if pathfinder.tile_due(int(ti), int(tj), float(cell)):
        pathfinder.tile(int(ti), int(tj), float(cell), log=log)


def _hazards() -> None:
    from . import depth, encupdates
    b = depth.SALISH_BOX
    if not depth.HAZARD_FILE.exists() or not encupdates.fresh(depth.HAZARD_FILE.stat().st_mtime,
                                                                (b["ymin"], b["xmin"], b["ymax"], b["xmax"])):
        depth.build_hazards()


def run(log=print, stopped=lambda: False) -> dict:
    """Refresh what is due (see the module's text); returns {"done": [...], "failed": [...]}. Not in a plan."""
    from . import encupdates, stationmap, depth
    from .retry import Stopped
    assert not common.PLAN, "a plan does not refresh: the background download does"
    res = {"done": [], "failed": []}

    def step(what, fn, done=None):
        if stopped():
            raise Stopped()
        try:
            fn()
        except Stopped:
            raise
        except Exception as ex:                   # stays due: tried again next time
            res["failed"].append(what)
            log(f"refresh {what}: not had ({str(ex)[:100]}); tried again next time")
            return
        res["done"].append(what)
        if done:
            refresh_done(*done)
        log(f"refreshed: {what}")

    builders = _builders()
    for name in due_families():
        spec = FAMILIES[name]
        if spec[2] is not None:
            step(name, lambda n=name: _family(n), ("family", name))
        else:
            step(name, builders[name], ("family", name))
    for e in refresh_wanted():                    # families a plan noted that are no longer due
        if e["kind"] == "family" and not family_due(e["ident"]):
            refresh_done("family", e["ident"])
    if stationmap.due():
        step("station maps", lambda: stationmap.build(log))
    step("chart catalogue and ENC Direct counts", lambda: encupdates.check(log=log))
    for e in refresh_wanted():
        kind, ident, item = e["kind"], e["ident"], e.get("item")
        if kind == "answer":
            step(f"stored answer {ident[:8]} ({item['url'].split('/')[2]})", lambda i=item: _answer(i), (kind, ident))
        elif kind == "tile":
            step(f"path finder tile {ident}", lambda i=ident: _tile(i, log), (kind, ident))
        elif kind == "hazards":
            step("US chart hazard list", _hazards, (kind, ident))
    step("depth samples", lambda: depth.refresh_samples(log, stopped))
    return res


def _family(name: str) -> None:
    """A cached_json family fetched again as a whole (common._refresh_family); raises if it stayed due."""
    common._refresh_tried.discard(name)
    common._refresh_family(name)
    if family_due(name):
        raise RuntimeError("a file of it could not be fetched")


def main() -> None:
    common.utf8_console()
    ap = argparse.ArgumentParser(description="The background refresh of data due (normally run by the background download).")
    ap.add_argument("--run", action="store_true", help="refresh it now, in this window")
    ap.add_argument("--ship", action="store_true",
                    help="bring this computer's fetch times into fetch_cycle.json, before committing refreshed files")
    a = ap.parse_args()
    if a.ship:
        from . import magvar
        if gone := magvar.drop_old_years():
            print("deleted, commit that too: magvar/" + ", magvar/".join(gone))
        names = common.ship_fetch_times()
        print("fetch_cycle.json updated, commit it with the refreshed files: " + ", ".join(names) if names
              else "fetch_cycle.json is up to date")
        return
    if not a.run:
        p = pending()
        print("\n".join(p) if p else "nothing due")
        return
    r = run()
    print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main()
