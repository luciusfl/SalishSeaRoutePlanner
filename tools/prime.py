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

CLI:  python -m tools.prime
"""
from __future__ import annotations

import argparse
import json
import threading
import time

from .common import utf8_console


def _log(prefix: str, t0: float):
    lock = threading.Lock()

    def log(msg: str) -> None:
        with lock:
            print(f"{time.time() - t0:6.0f} s  {prefix:5} {msg}", flush=True)
    return log


def _reaches_canada(grid) -> bool:
    from . import chs
    e = grid.envelope()
    return e["ymax"] > chs.REGION[0] and e["ymin"] < chs.REGION[2] and e["xmax"] > chs.REGION[1] and e["xmin"] < chs.REGION[3]


def canadian_chart_tiles() -> list[tuple[int, int]]:
    """The CHS chart tiles (chs.py's land tiles) holding Canadian chart water on the Canadian side of
    the boundary, where no NOAA chart covers: the ones the path finder's painting and the Canadian
    leg check ask for. From the land tiles kept in git, so nothing is fetched to choose them."""
    import numpy as np
    from . import chs
    from .ecmarine import canadian
    ni, nj = chs._n_tiles()
    out = []
    step = 15                                   # every 15th cell: about 400 m
    for i in range(ni):
        for j in range(nj):
            t = chs.tile(i, j, fetch=False)
            if t is None:
                continue
            a = np.asarray(t)[::step, ::step]
            rows, cols = np.nonzero(a == chs.WATER)
            if not len(rows):
                continue
            s, w, n, e = chs._tile_box(i, j)
            k = a.shape[0]
            if any(canadian(n - (r + 0.5) * (n - s) / k, w + (c + 0.5) * (e - w) / k) for r, c in zip(rows, cols)):
                out.append((i, j))
    return out


def prime(names: bool = True, depth_tiles: bool = True) -> dict:
    from . import chs, depth, pathfinder
    from .services import CHS_CHART
    t0 = time.time()
    log_n, log_c, log_p = _log("NOAA", t0), _log("CHS", t0), _log("paint", t0)
    paint_lock = threading.Lock()
    tiles = pathfinder.all_tiles()
    due = [k for k in tiles if pathfinder.tile_due(*k)]       # also runs the weekly chart update check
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


OVERNIGHT_REGION = (46.9, -125.6, 50.6, -122.0)   # s, w, n, e: Olympia to Desolation Sound
OUTLINE_SCALES = ("enc_harbour", "enc_approach", "enc_coastal")   # those land_raster and noaa_coverage ask
OUTLINE_OFFSET = 0.0002                                            # as they ask it (the answers' key)
PICTURE_LEVELS = range(8, -1, -1)    # map.chart_tiles resolutions MIN_M_PER_PX x √2^k, coarse first (80 ... 5 m/px)
FINE_FROM = 2                        # at k <= this (10 m/px and finer) only squares over harbour or approach charts
MIN_FREE_GB = 5                      # the pictures stop when the disk has less free space than this


def _low_priority() -> None:
    """Run this process in the background: on Windows its CPU, disk and memory priority lowered
    (PROCESS_MODE_BACKGROUND_BEGIN, then the idle class), elsewhere nice 19, so the computer and any
    plan come first (the user, 2026-12-23)."""
    import os
    import sys
    try:
        if sys.platform == "win32":
            import ctypes
            k = ctypes.windll.kernel32
            k.GetCurrentProcess.restype = ctypes.c_void_p      # a 64-bit handle: without these it is cut to 32 bits
            k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            h = ctypes.c_void_p(k.GetCurrentProcess())
            k.SetPriorityClass(h, 0x00100000)     # PROCESS_MODE_BACKGROUND_BEGIN: CPU, I/O and memory (first:
            k.SetPriorityClass(h, 0x00000040)     # it resets the class) then IDLE_PRIORITY_CLASS
        else:
            os.nice(19)
    except (OSError, AttributeError):
        pass


def _run_file():
    from .common import BUSY_DIR
    return BUSY_DIR / "overnight.run"       # touched while the overnight download runs (not a plan's mark)


def overnight_running() -> bool:
    """Whether an overnight download is running now (its run file touched in the last 90 s)."""
    from .common import BUSY_STALE_S
    f = _run_file()
    try:
        return time.time() - f.stat().st_mtime < BUSY_STALE_S
    except OSError:
        return False


def start_overnight() -> str:
    """Start the overnight download as its own process, detached from this one so it outlives it, its
    output in .cache/busy/overnight.log; nothing when one runs already. Returns what was done."""
    import os
    import subprocess
    import sys
    from .common import BUSY_DIR, PROJECT_DIR
    if overnight_running():
        return "the overnight download is running already"
    BUSY_DIR.mkdir(parents=True, exist_ok=True)
    out = open(BUSY_DIR / "overnight.log", "ab")
    kw = {"cwd": PROJECT_DIR, "stdout": out, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
          "env": {**os.environ, "PYTHONIOENCODING": "utf-8"}}
    if sys.platform == "win32":
        kw["creationflags"] = 0x00000008 | 0x00000200 | 0x08000000   # DETACHED, NEW_PROCESS_GROUP, NO_WINDOW
    else:
        kw["start_new_session"] = True
    p = subprocess.Popen([sys.executable, "-m", "tools.prime", "--overnight"], **kw)
    return f"the overnight download started (process {p.pid}; log .cache/busy/overnight.log)"


RESUME_AFTER_DONE_DAYS = 30          # a finished download is started again by a plan after this many days


def _state_file():
    from .common import BUSY_DIR
    return BUSY_DIR / "overnight.state"     # how the last download ended: {"state": "done" | "stopped", "t"}


def _set_state(state: str | None) -> None:
    f = _state_file()
    try:
        if state is None:
            f.unlink(missing_ok=True)
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps({"state": state, "t": time.time()}), encoding="utf-8")
    except OSError:
        pass


def resume_overnight() -> str | None:
    """Called when a plan starts: the overnight download started again where it stopped when it isn't
    running (the computer was turned off or restarted), unless it was stopped on request (`--stop`,
    `--no-overnight`), finished less than RESUME_AFTER_DONE_DAYS ago, or the disk has less than MIN_FREE_GB
    free. It waits while the plan runs (common.background_mode). Returns what was done, or None."""
    import shutil
    if overnight_running():
        return None
    try:
        st = json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if st.get("state") == "stopped":
        return None
    if st.get("state") == "done" and time.time() - st.get("t", 0) < RESUME_AFTER_DONE_DAYS * 86400:
        return None
    from .common import CACHE_DIR
    try:
        if shutil.disk_usage(CACHE_DIR).free < MIN_FREE_GB * 1e9:
            return None
        return start_overnight()
    except OSError:
        return None


def _pictures(map_mod) -> int:
    """The chart pictures kept (WebP, and PNG not converted yet)."""
    d = map_mod.CHART_IMG_DIR
    return sum(1 for _ in d.glob("*.webp")) + sum(1 for _ in d.glob("*.png")) if d.exists() else 0


def _stop_file():
    from .common import BUSY_DIR
    return BUSY_DIR / "stop-overnight"


def overnight(log=print) -> dict:
    """The background download, slowly, for the nights: the land and coverage outlines of every NOAA
    chart scale the plans ask (anchorages._enc_tiled's fixed squares), then the map page's chart pictures
    (map.chart_tiles's fixed squares, map.kept_chart) from the coarsest resolution to the finest, only the
    squares over charted water (a NOAA chart's coverage, or a Canadian chart tile with water). One request
    at a time, common.BACKGROUND_GAP_S apart, and none while a plan runs (common.background_mode): the
    plan has the servers to itself. Anything kept already is not asked again, so it carries on where it
    stopped. Stops when done, at the next square once `--stop` is given, or when the disk has less
    than MIN_FREE_GB free."""
    import math
    from . import anchorages, chs
    from . import map as map_mod
    from .common import background_mode
    _low_priority()
    background_mode()
    if overnight_running():
        log("an overnight download is running already: this one stops")
        return {"outlines": 0, "pictures": 0, "pictures_new": 0, "stopped": True}
    run = _run_file()
    run.parent.mkdir(parents=True, exist_ok=True)
    run.write_text(str(__import__("os").getpid()), encoding="utf-8")

    def beat():
        while True:
            time.sleep(20)
            try:
                __import__("os").utime(run)
            except OSError:
                return
    threading.Thread(target=beat, daemon=True).start()
    __import__("atexit").register(lambda: run.unlink(missing_ok=True))
    stop = _stop_file()
    stop.unlink(missing_ok=True)
    s, w, n, e = OVERNIGHT_REGION
    done = {"outlines": 0, "pictures": 0, "pictures_new": 0, "stopped": False}
    t0 = time.time()

    def stopped():
        if stop.exists():
            stop.unlink(missing_ok=True)
            done["stopped"] = True
            _set_state("stopped")           # on request: the plans leave it stopped
        return done["stopped"]

    # 0. the chart pictures kept as PNG made into lossless WebP (the same pixels, a third of the room)
    olds = sorted(map_mod.CHART_IMG_DIR.glob("*.png")) if map_mod.CHART_IMG_DIR.exists() else []
    for k, f in enumerate(olds, 1):
        if stopped():
            return done
        map_mod.convert_kept_png(f)
        if k % 100 == 0 or k == len(olds):
            log(f"pictures made into WebP: {k}/{len(olds)}")

    # 1. outlines: what the route finder and the stations by water wait for
    for suffix in ("Coverage_area", "Land_Area"):
        t = anchorages.OUTLINE_TILE_DEG[suffix]
        squares = [(i, j) for i in range(math.floor(s / t), math.ceil(n / t))
                   for j in range(math.floor(w / t), math.ceil(e / t))]
        for svc in OUTLINE_SCALES:
            for k, (i, j) in enumerate(squares, 1):
                if stopped():
                    return done
                try:
                    anchorages._enc_tiled(svc, suffix, i * t, j * t, (i + 1) * t, (j + 1) * t, OUTLINE_OFFSET)
                except Exception as ex:                  # tried again next night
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
    x0, y0 = map_mod._merc(s, w)
    x1, y1 = map_mod._merc(n, e)
    for k in PICTURE_LEVELS:
        res = map_mod.MIN_M_PER_PX * 2 ** (k / 2)
        side = map_mod.TILE_PX * res
        useful = detailed if k <= FINE_FROM else every
        jobs = []
        for i in range(math.floor(x0 / side), math.ceil(x1 / side)):
            for j in range(math.floor(y0 / side), math.ceil(y1 / side)):
                sa, wa = map_mod._unmerc(i * side, j * side)
                na, ea = map_mod._unmerc((i + 1) * side, (j + 1) * side)
                if any(b[0] < na and b[2] > sa and b[1] < ea and b[3] > wa for b in useful):
                    jobs.append((i * side, j * side, (i + 1) * side, (j + 1) * side))
        for m, box in enumerate(jobs, 1):
            if stopped():
                return done
            import shutil
            if shutil.disk_usage(map_mod.CHART_IMG_DIR.parent).free < MIN_FREE_GB * 1e9:
                log(f"less than {MIN_FREE_GB} GB free on the disk: no more pictures")
                done["stopped"] = True
                return done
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
    return done


def main() -> None:
    utf8_console()
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-names", action="store_true", help="leave out the Canadian chart names (waypoint names)")
    ap.add_argument("--no-depth-tiles", action="store_true", help="leave out the depth check's chart tiles")
    ap.add_argument("--overnight", action="store_true",
                    help="the slow background download of the chart outlines and the map's chart pictures for the "
                         "whole region, at idle priority; carries on where it stopped")
    ap.add_argument("--no-overnight", action="store_true", help="don't start the overnight download when done")
    ap.add_argument("--stop", action="store_true", help="stop a running --overnight download at its next square")
    a = ap.parse_args()
    if a.stop:
        f = _stop_file()
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("stop", encoding="utf-8")
        print("The overnight download stops at its next square.")
        return
    if a.overnight:
        t0 = time.time()
        if not overnight_running():
            _set_state(None)                 # started by hand: a stop on request is over
        r = overnight(_log("night", t0))
        if not r["stopped"]:
            _set_state("done")
        print(f"{'Stopped' if r['stopped'] else 'Done'} after {(time.time() - t0) / 3600:.1f} h: {r['outlines']} outline "
              f"squares, {r['pictures']} picture squares ({r['pictures_new']} new).")
        return
    r = prime(names=not a.no_names, depth_tiles=not a.no_depth_tiles)
    m, s = divmod(r["seconds"], 60)
    print(f"Done in {m} min {s} s: {r['painted']} path finder tiles painted, {r['current']} already current"
          + (f", {len(r['partial'])} not kept (Canadian part missing: run again later): {', '.join(r['partial'])}"
             if r["partial"] else "") + ".")
    for e in r["errors"]:
        print("  " + e[:200])
    from . import stationmap
    try:
        due = stationmap.due()
    except Exception as ex:                  # a station list or datum the server would not give: build later
        due, _ = [], print(f"  station maps not checked: {str(ex)[:120]}")
    if due:                                  # in git; built again only when a station list changed
        print(f"Station maps ({', '.join(due)}): building ...")
        stationmap.build(log=lambda m: None)
    if not a.no_overnight:                   # the plans can be made now; the rest comes slowly (the user, 2026-12-23)
        _set_state(None)
        print(start_overnight())
    else:
        _set_state("stopped")


if __name__ == "__main__":
    main()
