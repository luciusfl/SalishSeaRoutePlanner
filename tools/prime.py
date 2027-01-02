"""Fill the local chart caches ahead of the first plan: the NOAA and the CHS charts at the same time.

A fresh clone has none of the local-only chart answers (.cache/enc/, .cache/pathgrid/), and the
first plan would fetch them one stage after another. This fetches them all at once, in two runs
side by side, each within its own server's request limit (tools/services.py), as they ask
different servers:

  NOAA  the chart update check and the region's hazard list; the 16 chart queries of each path
        finder tile that reaches into Canadian waters; the US-only tiles, fetched and painted; then
        the depth check's chart tiles (0.5°) of the US Salish Sea.
  CHS   the depth areas, soundings and dangers of every Canadian chart tile with Canadian water,
        then its named waters and land (the names of waypoints in Canadian waters).

A path finder tile that reaches into Canada is painted once both of its parts are kept. One tile is
painted at a time (memory). Answers already kept and current are not asked again, so a second run
is quick; a tile whose Canadian part could not be read is not kept and is painted again next time.

The fill runs as its own process, detached, so it is not cut off when the agent's session ends or
reaches its usage limit: `uv run -m tools.prime` starts it and returns at once (output in
.cache/busy/prime.log, how it ended in .cache/busy/prime.state), at the lowest priority as the
background download; `--here` runs it in this window, at normal priority.
When done it builds the station maps that are due and starts the background download. A fill cut
off (the computer turned off) is started again when a Claude session opens (`--resume`, from .claude/settings.json)
or the next plan has finished (`resume_fill`).

CLI:  uv run -m tools.prime [--here] [--no-names] [--no-depth-tiles] [--no-background]
      uv run -m tools.prime --status       the chart fill and the background download: running or not, last lines
      uv run -m tools.prime --background | --stop
      uv run -m tools.prime --resume       start again what the computer going off cut short (a Claude session opening)
"""
from __future__ import annotations

import argparse
import threading
import time

from . import common
from .common import merc, unmerc, utf8_console
from .jobs import Job, logger, low_priority


def _reaches_canada(grid) -> bool:
    from . import chs
    e = grid.envelope()
    return e["ymax"] > chs.REGION[0] and e["ymin"] < chs.REGION[2] and e["xmax"] > chs.REGION[1] and e["xmin"] < chs.REGION[3]


def canadian_chart_tiles() -> list[tuple[int, int]]:
    """The CHS chart tiles (chs.py's land tiles) holding Canadian chart water on the Canadian side of
    the boundary, where no NOAA chart covers: the ones the path finder's painting and the Canadian
    leg check ask for. From the land tiles kept in git, so nothing is fetched to choose them."""
    from . import chs
    from .ecmarine import canadian
    out = []
    for i, j, lats, lons in chs.water_points(15):          # every 15th cell: about 400 m
        if any(canadian(la, lo) for la, lo in zip(lats.tolist(), lons.tolist())):
            out.append((i, j))
    return out


def prime(names: bool = True, depth_tiles: bool = True) -> dict:
    from . import chs, depth, pathfinder
    from .services import CHS_CHART
    t0 = time.time()
    log_n, log_c, log_p = logger("NOAA"), logger("CHS"), logger("paint")
    paint_lock = threading.Lock()
    tiles = pathfinder.all_tiles()
    due = [k for k in tiles if pathfinder.tile_due(*k)]       # also runs the monthly chart update check
    grids = {k: pathfinder.tile_grid(*k) for k in due}
    ca_tiles = [k for k in due if _reaches_canada(grids[k])]
    us_tiles = [k for k in due if k not in ca_tiles]
    noaa_ca_ready, chs_done = threading.Event(), threading.Event()
    result = {"painted": 0, "partial": [], "current": len(tiles) - len(due), "errors": []}

    def paint(k, log):
        with paint_lock:
            t1 = time.time()
            pathfinder.tile(*k, pathfinder.CELL_M, log=lambda m: None)
            if pathfinder.tile_due(*k):
                result["partial"].append(f"{k[0]},{k[1]}")
                log(f"tile {k[0]},{k[1]}: Canadian part not read; not kept")
            else:
                result["painted"] += 1
                log(f"tile {k[0]},{k[1]} painted, {time.time() - t1:.0f} s")

    def noaa():
        try:
            log_n(f"{len(due)} of {len(tiles)} path finder tiles due ({len(ca_tiles)} reaching into Canada)")
            depth.hazard_layers()
            log_n("hazard list ready")
            for n, k in enumerate(ca_tiles, 1):
                pathfinder.noaa_polygons(grids[k])
                log_n(f"chart answers of tile {k[0]},{k[1]} kept ({n}/{len(ca_tiles)})")
        except Exception as ex:
            result["errors"].append(f"NOAA: {ex}")
            log_n(f"stopped: {str(ex)[:120]}")
            return
        finally:
            noaa_ca_ready.set()
        try:
            for k in us_tiles:
                pathfinder.noaa_polygons(grids[k])
                paint(k, log_n)
            if depth_tiles:
                b = depth.SALISH_BOX
                area = depth.area_tiles(b["ymin"], b["xmin"], b["ymax"], b["xmax"])
                layers = {svc: [(key, lid) for key, lid in depth._layer_ids(svc).items()
                                if key not in depth.CLEARANCES and key not in depth.HAZARD_LAYERS] for svc in depth.SCALES}
                for n, (s, w, nn, e) in enumerate(area, 1):
                    env = {"xmin": w, "ymin": s, "xmax": e, "ymax": nn, "spatialReference": {"wkid": 4326}}
                    from concurrent.futures import ThreadPoolExecutor
                    with ThreadPoolExecutor(max_workers=8) as ex:
                        list(ex.map(lambda j: depth._query_envelope(j[0], j[1], env),
                                    [(svc, lid) for svc in depth.SCALES for _, lid in layers[svc]]))
                    if n % 6 == 0 or n == len(area):
                        log_n(f"depth check chart tiles {n}/{len(area)}")
        except Exception as ex:
            result["errors"].append(f"NOAA: {ex}")
            log_n(f"stopped: {str(ex)[:120]}")

    def canada():
        try:
            from concurrent.futures import ThreadPoolExecutor
            keys = canadian_chart_tiles() if ca_tiles or names else []
            log_c(f"{len(keys)} Canadian chart tiles")
            count_lock, done = threading.Lock(), [0]

            def one(job):
                (i, j), L = job
                if CHS_CHART.down:
                    return
                try:
                    chs.tile_objects(i, j, L)
                except Exception:
                    pass
                with count_lock:
                    done[0] += 1
                    if done[0] % 50 == 0:
                        log_c(f"{done[0]} answers")

            def run(layers, what):
                with ThreadPoolExecutor(max_workers=2) as ex:   # services.ChsChart: 2 at once, its pace and window
                    list(ex.map(one, [(k, L) for L in layers for k in keys]))
                log_c(f"{what} kept" if not CHS_CHART.down else
                      f"stopped: the service stopped answering ({CHS_CHART.down})")
            run([chs.LAYER_DEPTHS, chs.LAYER_HAZARDS], "depths and dangers")
            chs_done.set()                           # painting can start
            if names and not CHS_CHART.down:
                run([chs.LAYER_NAMES], "names")
            if CHS_CHART.down:
                result["errors"].append(f"CHS: {CHS_CHART.down}")
        finally:
            chs_done.set()

    def paint_canadian():
        noaa_ca_ready.wait()
        chs_done.wait()
        for k in ca_tiles:
            paint(k, log_p)

    threads = [threading.Thread(target=f, name=f.__name__) for f in (noaa, canada, paint_canadian)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    result["seconds"] = round(time.time() - t0)
    return result


BACKGROUND_REGION = (46.9, -125.6, 50.6, -122.0)   # s, w, n, e: Olympia to Desolation Sound
OUTLINE_SCALES = ("enc_harbour", "enc_approach", "enc_coastal")   # those land_raster and noaa_coverage ask
OUTLINE_OFFSET = 0.0002                                            # as they ask it (the answers' key)
PICTURE_LEVELS = range(8, -1, -1)    # map.chart_tiles resolutions MIN_M_PER_PX x √2^k, coarse first (80 ... 5 m/px)
FINE_FROM = 2                        # at k <= this (10 m/px and finer) only squares over harbour or approach charts
MIN_FREE_GB = 5                      # the pictures stop when the disk has less free space than this


FILL_JOB = Job("prime", "chart fill", "tools.prime")                       # uv run -m tools.prime (--here --idle)
BACKGROUND_JOB = Job("background", "background download", "tools.prime")   # uv run -m tools.prime --background


def background_running() -> bool:
    return BACKGROUND_JOB.running()


def start_background() -> str:
    """Start the background download as its own process (jobs.Job.start), its output in
    .cache/busy/background.log; nothing when one runs already. Returns what was done."""
    pid = BACKGROUND_JOB.start(["--background"])
    if pid is None:
        return "the background download is running already"
    return f"the background download started (process {pid}; log .cache/busy/background.log)"


def fill_running() -> bool:
    return FILL_JOB.running()


def start_fill(args: list[str]) -> str:
    """Start the chart fill (`--here --idle` with ARGS) as its own process, at the lowest priority, so it
    is not cut off when the agent's session ends or reaches its usage limit; its output in
    .cache/busy/prime.log. Nothing when one runs already. Returns what was done."""
    pid = FILL_JOB.start(["--here", "--idle", *args])
    if pid is None:
        return "The chart fill is running already (uv run -m tools.prime --status shows how far it is)."
    return (f"The chart fill started as its own process ({pid}; log .cache/busy/prime.log). "
            "uv run -m tools.prime --status shows how far it is.")


FILL_RETRY_FAILED_H = 24              # a failed fill is started again by a plan after this many hours


def resume_fill() -> str | None:
    """Called when a plan has finished: the chart fill started again, as its own process, when it was
    cut off (its state still "started" with no process running, as after the computer was turned off),
    or failed more than FILL_RETRY_FAILED_H ago, with the options it was given; it carries on from the
    answers kept. Never when it finished, never ran (setup starts it), or runs now. Returns what was done."""
    if FILL_JOB.running():
        return None
    st = FILL_JOB.state()
    age_h = (time.time() - st.get("t", 0)) / 3600
    if st.get("state") == "started" or (st.get("state") == "failed" and age_h > FILL_RETRY_FAILED_H):
        return start_fill(st.get("args", []))
    return None


def resume_session() -> str | None:
    """Called when a Claude session opens (`--resume`, the SessionStart hook in .claude/settings.json; the
    user, 2026-12-27): the chart fill cut off started again (it starts the background download at its end),
    else the background download, by the rules a plan has. Nothing before the planner is set up (the fill
    never ran): setup starts them. Returns what was done, or None."""
    if (r := resume_fill()):
        return r
    if FILL_JOB.running() or FILL_JOB.state().get("state") != "done":
        return None
    return resume_background()


def status(n: int = 3) -> str:
    """The chart fill and the background download: running or not (with the process id), how each last
    ended, and the last lines of each log."""
    return "\n".join(FILL_JOB.status(n, cut_off="cut off (started again by the next Claude session or plan)")
                     + BACKGROUND_JOB.status(n) + common.server_status_lines())


RESUME_AFTER_DONE_DAYS = 30          # a finished download is started again by a plan after this many days


def answer_stores() -> list[tuple]:
    """(folder, days its answers are kept) of every answer store (common.stored_json), for
    common.prune_answers."""
    from . import chs
    from .common import ENC_CACHE, ENC_MAX_AGE_DAYS, PRED_CACHE, PRED_MAX_AGE_DAYS
    return [(ENC_CACHE, ENC_MAX_AGE_DAYS), (chs.OBJ_CACHE, chs.OBJ_MAX_AGE_DAYS), (PRED_CACHE, PRED_MAX_AGE_DAYS)]


def resume_background() -> str | None:
    """Called when a plan starts and when a Claude session opens (resume_session): the background download started again where it stopped when it isn't
    running (the computer was turned off or restarted), unless it was stopped on request (`--stop`,
    `--no-background`), finished less than RESUME_AFTER_DONE_DAYS ago with nothing due since (the answer
    stores' weekly clearing, common.prune_due; data due that plans leave to it, refresh.pending), or the
    disk has less than MIN_FREE_GB free. Returns what was done, or None."""
    import shutil
    if BACKGROUND_JOB.running():
        return None
    st = BACKGROUND_JOB.state()
    if st.get("state") == "stopped":
        return None
    from .common import CACHE_DIR, prune_due
    if st.get("state") == "done" and time.time() - st.get("t", 0) < RESUME_AFTER_DONE_DAYS * 86400 and not prune_due():
        from . import refresh
        if not refresh.pending():
            return None
    try:
        if shutil.disk_usage(CACHE_DIR).free < MIN_FREE_GB * 1e9:
            return None
        return start_background()
    except OSError:
        return None


def _pictures(map_mod) -> int:
    """The chart pictures kept (WebP, and PNG not converted yet)."""
    d = map_mod.CHART_IMG_DIR
    return sum(1 for _ in d.glob("*.webp")) + sum(1 for _ in d.glob("*.png")) if d.exists() else 0


def background_download(log=print) -> dict:
    """The background download, slowly, day and night, for as many days as it takes: the land and
    coverage outlines of every NOAA chart scale the plans ask (anchorages._enc_tiled's fixed squares),
    then the map page's chart pictures (map.chart_tiles's fixed squares, map.kept_chart) from the
    coarsest resolution to the finest, only the squares over charted water (a NOAA chart's coverage, or
    a Canadian chart tile with water), then the NONNA depth grid's squares (`nonna_squares`). One request
    at a time, common.BACKGROUND_GAP_S apart, at idle priority (common.background_mode). A server that
    does not answer is waited for, 2 s, 4 s, 8 s ... up to an hour, then hourly (tools/retry.py), a
    line in the log each time. Anything kept already is not asked again, so it carries on where it
    stopped. Stops when done, once `--stop` is given (at the next square, or during a wait), or when
    the disk has less than MIN_FREE_GB free."""
    from . import retry
    from .common import background_mode
    low_priority()
    if BACKGROUND_JOB.running():
        log("a background download is running already: this one stops")
        return {"outlines": 0, "pictures": 0, "pictures_new": 0, "nonna": 0, "nonna_new": 0, "stopped": True}
    BACKGROUND_JOB.heartbeat()
    BACKGROUND_JOB.stop_asked()                # an old request to stop is over
    s, w, n, e = BACKGROUND_REGION
    done = {"outlines": 0, "pictures": 0, "pictures_new": 0, "nonna": 0, "nonna_new": 0, "stopped": False}
    t0 = time.time()

    def stopped():
        if BACKGROUND_JOB.stop_asked():
            done["stopped"] = True
            BACKGROUND_JOB.set_state("stopped")   # on request: the plans leave it stopped
        return done["stopped"]
    background_mode(stop=stopped, log=logger("wait"))   # a wait for a server ends on a stop too; each wait a line
    threading.Thread(target=_levels_ahead, args=(log,), daemon=True).start()
    try:
        _download(log, done, stopped, t0)
    except retry.Stopped:
        log("stopped during a wait for a server")
    return done


LEVELS_EVERY_S = 1800         # how often the background download looks for a newer water level forecast


def _levels_ahead(log, wait=time.sleep) -> None:
    """The forecast of water above or below the tide tables (surge.py) kept fresh for the next plans while the
    background download runs, beside its steps: those can wait hours for a server."""
    from . import retry, surge
    while not BACKGROUND_JOB.stop_asked():
        if surge.due():
            try:
                log(f"water level forecast: run {surge.fetch()['run'][:16]}")
            except retry.Stopped:
                return
            except Exception as ex:                      # tried again next time
                log(f"water level forecast not had: {str(ex)[:80]}")
        wait(LEVELS_EVERY_S)


def _download(log, done: dict, stopped, t0: float) -> None:
    """The steps of background_download (see there)."""
    import math
    from . import anchorages, chs
    from . import map as map_mod
    s, w, n, e = BACKGROUND_REGION

    # 0. the chart pictures kept as PNG made into lossless WebP (the same pixels, a third of the room)
    olds = sorted(map_mod.CHART_IMG_DIR.glob("*.png")) if map_mod.CHART_IMG_DIR.exists() else []
    for k, f in enumerate(olds, 1):
        if stopped():
            return
        map_mod.convert_kept_png(f)
        if k % 100 == 0 or k == len(olds):
            log(f"pictures made into WebP: {k}/{len(olds)}")

    # 0b. the answer stores cleared of old answers, weekly (a plan does not: it would wait for it)
    from .common import prune_answers, prune_due
    if prune_due() and not stopped():
        log(f"old answers deleted: {prune_answers(answer_stores(), log)}")
        import sqlite3
        from . import wind
        try:
            wind.shrink_store()
        except (OSError, sqlite3.Error) as ex:       # a plan is using it: next week
            log(f"the kept wind: not shrunk ({ex})")

    # 0c. the data due, which plans use as kept and leave to this download (tools/refresh.py)
    from . import refresh
    if refresh.pending() and not stopped():
        r = refresh.run(log, stopped)
        log(f"refresh: {len(r['done'])} done" + (f", {len(r['failed'])} tried again next time" if r["failed"] else ""))

    # 1. outlines: what the route finder and the stations by water wait for
    for suffix in ("Coverage_area", "Land_Area"):
        t = anchorages.OUTLINE_TILE_DEG[suffix]
        squares = [(i, j) for i in range(math.floor(s / t), math.ceil(n / t))
                   for j in range(math.floor(w / t), math.ceil(e / t))]
        for svc in OUTLINE_SCALES:
            for k, (i, j) in enumerate(squares, 1):
                if stopped():
                    return
                try:
                    anchorages._enc_tiled(svc, suffix, i * t, j * t, (i + 1) * t, (j + 1) * t, OUTLINE_OFFSET)
                except Exception as ex:                  # tried again on the next run
                    log(f"{suffix} {svc} square {i},{j}: {str(ex)[:80]}")
                done["outlines"] += 1
                if k % 25 == 0 or k == len(squares):
                    log(f"outlines {suffix} {svc}: {k}/{len(squares)} squares")

    # where the pictures are worth having: the chart coverage (now kept) and the Canadian chart water
    def boxes(scales):
        out = []
        for svc in scales:
            try:
                feats = anchorages._enc_tiled(svc, "Coverage_area", s, w, n, e, OUTLINE_OFFSET)
            except Exception:
                continue
            for f in feats:
                pts = [p for r in (f.get("geometry") or {}).get("rings", []) for p in r]
                if pts:
                    out.append((min(p[1] for p in pts), min(p[0] for p in pts), max(p[1] for p in pts), max(p[0] for p in pts)))
        return out
    detailed = boxes(("enc_harbour", "enc_approach")) + [chs._tile_box(i, j) for i, j in canadian_chart_tiles()]
    every = detailed + boxes(("enc_coastal",))

    # 2. chart pictures of the map page, coarse first
    x0, y0 = merc(s, w)
    x1, y1 = merc(n, e)
    for k in PICTURE_LEVELS:
        res = map_mod.MIN_M_PER_PX * 2 ** (k / 2)
        side = map_mod.TILE_PX * res
        useful = detailed if k <= FINE_FROM else every
        jobs = []
        for i in range(math.floor(x0 / side), math.ceil(x1 / side)):
            for j in range(math.floor(y0 / side), math.ceil(y1 / side)):
                sa, wa = unmerc(i * side, j * side)
                na, ea = unmerc((i + 1) * side, (j + 1) * side)
                if any(b[0] < na and b[2] > sa and b[1] < ea and b[3] > wa for b in useful):
                    jobs.append((i * side, j * side, (i + 1) * side, (j + 1) * side))
        for m, box in enumerate(jobs, 1):
            if stopped():
                return
            import shutil
            if shutil.disk_usage(map_mod.CHART_IMG_DIR.parent).free < MIN_FREE_GB * 1e9:
                log(f"less than {MIN_FREE_GB} GB free on the disk: no more pictures")
                done["stopped"] = True
                return
            before = _pictures(map_mod)
            try:
                map_mod.kept_chart(box, map_mod.TILE_PX, map_mod.TILE_PX)
            except Exception as ex:
                log(f"picture {res:.0f} m/px square {m}: {str(ex)[:80]}")
            done["pictures"] += 1
            done["pictures_new"] += _pictures(map_mod) - before
            if m % 10 == 0 or m == len(jobs):
                log(f"pictures {res:.0f} m/px: {m}/{len(jobs)} squares ({done['pictures_new']} new so far, "
                    f"{(time.time() - t0) / 3600:.1f} h)")

    # 3. NONNA, the CHS depth grid: what the plans wanted first, then the pass lines, then all Canadian water
    import shutil
    jobs = nonna_squares(log)
    log(f"NONNA: {len(jobs)} squares to have")
    for m, (i, j) in enumerate(jobs, 1):
        if stopped():
            return
        if shutil.disk_usage(chs.NONNA_DIR.parent).free < MIN_FREE_GB * 1e9:
            log(f"less than {MIN_FREE_GB} GB free on the disk: no more NONNA squares")
            done["stopped"] = True
            return
        if not chs.nonna_kept(i, j):
            chs.nonna_square_fetch(i, j)
            done["nonna_new"] += chs.nonna_kept(i, j)
        done["nonna"] += 1
        if m % 50 == 0 or m == len(jobs):
            log(f"NONNA: {m}/{len(jobs)} squares ({done['nonna_new']} new so far, {(time.time() - t0) / 3600:.1f} h)")


NONNA_LINE_MARGIN_M = 300            # the squares within this of a Canadian pass line (its channel, as the path finder keeps)


def nonna_squares(log=print) -> list[tuple[int, int]]:
    """The NONNA squares the background download fetches, in order, each once: those plans asked for
    and could not get (chs.nonna_wanted), those within NONNA_LINE_MARGIN_M of a stored pass line in
    Canadian waters, then every square holding Canadian chart water on the Canadian side (the land
    tiles in git, every 4th cell), south to north."""
    import numpy as np
    from . import chs
    from .common import points_along, records
    from .ecmarine import canadian
    out: dict[tuple[int, int], None] = dict.fromkeys(chs.nonna_wanted())
    for p in records("passes"):
        line = p.get("line") or []
        if not line or not any(canadian(la, lo) for la, lo in line):
            continue
        for (a1, o1), (a2, o2) in zip(line, line[1:]):
            for la, lo in points_along(a1, o1, a2, o2, 100):
                out.update(dict.fromkeys(chs.nonna_squares_near(la, lo, NONNA_LINE_MARGIN_M)))
    water: set[tuple[int, int]] = set()
    for _, _, lats, lons in chs.water_points(4):
        x, y = merc(lats, lons)
        sq = np.unique(np.stack([np.floor(x / chs.NONNA_SQUARE_M), np.floor(y / chs.NONNA_SQUARE_M)], 1), axis=0)
        water.update((int(i), int(j)) for i, j in sq)
    keep = sorted((sq for sq in water if canadian(*chs.nonna_square_centre(*sq))), key=lambda q: (q[1], q[0]))
    out.update(dict.fromkeys(keep))
    return list(out)


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-names", action="store_true", help="leave out the Canadian chart names (waypoint names)")
    ap.add_argument("--no-depth-tiles", action="store_true", help="leave out the depth check's chart tiles")
    ap.add_argument("--background", action="store_true",
                    help="the slow background download of the chart outlines, the map's chart pictures and the NONNA "
                         "depth grid for the whole region, at idle priority, day and night, waiting for a server that "
                         "does not answer; carries on where it stopped")
    ap.add_argument("--no-background", action="store_true", help="don't start the background download when done")
    ap.add_argument("--stop", action="store_true", help="stop a running background download at its next square or during a wait")
    ap.add_argument("--here", action="store_true",
                    help="run the chart fill in this window and wait for it (without it, it starts as its own "
                         "process and this returns at once)")
    ap.add_argument("--idle", action="store_true",
                    help="run at the lowest priority, as the background download (the fill started as its own process does)")
    ap.add_argument("--status", action="store_true",
                    help="how the chart fill and the background download are doing: running or not, the last log lines")
    ap.add_argument("--resume", action="store_true",
                    help="start the chart fill or the background download again if the computer going off cut it short, "
                         "without a word (run when a Claude session opens)")
    a = ap.parse_args()
    if a.resume:                             # its output would go into the session: none
        resume_session()
        return
    if a.status:
        print(status())
        return
    if a.stop:
        BACKGROUND_JOB.ask_stop()
        print("The background download stops at its next square (or within 5 s, if it is waiting for a server).")
        return
    if a.background:
        t0 = time.time()
        if not BACKGROUND_JOB.running():
            BACKGROUND_JOB.set_state(None)                 # started by hand: a stop on request is over
        r = background_download(logger("bg"))
        if not r["stopped"]:
            BACKGROUND_JOB.set_state("done")
        print(f"{'Stopped' if r['stopped'] else 'Done'} after {(time.time() - t0) / 3600:.1f} h: {r['outlines']} outline "
              f"squares, {r['pictures']} picture squares ({r['pictures_new']} new), {r['nonna']} NONNA squares "
              f"({r['nonna_new']} new).")
        return
    if not a.here:                           # its own process: not cut off with the agent's session (the user, 2026-12-25)
        print(start_fill([f for f, on in (("--no-names", a.no_names), ("--no-depth-tiles", a.no_depth_tiles),
                                          ("--no-background", a.no_background)) if on]))
        return
    if fill_running():
        print("The chart fill is running already: this one stops.")
        return
    if a.idle:                               # as its own process: the computer and any plan come first
        low_priority()
    FILL_JOB.heartbeat()
    FILL_JOB.set_state("started", "", [f for f, on in (("--no-names", a.no_names), ("--no-depth-tiles", a.no_depth_tiles),
                                                       ("--no-background", a.no_background)) if on])
    try:
        r = prime(names=not a.no_names, depth_tiles=not a.no_depth_tiles)
    except BaseException as ex:              # the reason in the state for --status, the traceback in the log
        FILL_JOB.set_state("failed", f"{type(ex).__name__}: {str(ex)[:150]}")
        raise
    m, s = divmod(r["seconds"], 60)
    summary = (f"{m} min {s} s, {r['painted']} path finder tiles painted, {r['current']} already current"
               + (f", {len(r['partial'])} not kept (Canadian part missing: run again later)" if r["partial"] else "")
               + (f", {len(r['errors'])} server problems (see the log)" if r["errors"] else ""))
    print(f"Done in {m} min {s} s: {r['painted']} path finder tiles painted, {r['current']} already current"
          + (f", {len(r['partial'])} not kept (Canadian part missing: run again later): {', '.join(r['partial'])}"
             if r["partial"] else "") + ".")
    for e in r["errors"]:
        print("  " + e[:200])
    FILL_JOB.set_state("done", summary)
    from . import stationmap
    try:
        due = stationmap.due()
    except Exception as ex:                  # a station list or datum the server would not give: build later
        due, _ = [], print(f"  station maps not checked: {str(ex)[:120]}")
    if due:                                  # in git; built again only when a station list changed
        print(f"Station maps ({', '.join(due)}): building ...")
        stationmap.build(log=lambda m: None)
    if not a.no_background:                   # the plans can be made now; the rest comes slowly (the user, 2026-12-23)
        st = BACKGROUND_JOB.state()
        if st.get("state") == "done" and time.time() - st.get("t", 0) < RESUME_AFTER_DONE_DAYS * 86400:
            print(f"The background download finished on {time.strftime('%Y-%m-%d', time.localtime(st['t']))}: "
                  "not started again.")
        else:
            BACKGROUND_JOB.set_state(None)
            print(start_background())
    else:
        BACKGROUND_JOB.set_state("stopped")


if __name__ == "__main__":
    main()
